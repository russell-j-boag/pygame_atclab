import pygame
import random
import math
import csv
import os
import argparse
import time
import glob
import itertools
from datetime import datetime, timezone
from response_timing import AUDIT_FIELDS, FlashResponses, PsychtoolboxKeyboard, TimingError
from eyetracker import (CALIBRATION_AREA_DEFAULT, ET_BLOCK_FIELDS, ET_MODES, ET_TRIAL_FIELDS, EyeTrackerError, NullTracker,
                        RECOMMENDED_AVG_ERR_DEG, RECOMMENDED_MAX_ERR_DEG, edf_host_name, make_tracker,
                        pixels_per_degree)
from display_timing import (DISPLAY_CHECK_FIELDS, DISPLAY_TRIAL_FIELDS, DisplayInfo, DisplayTimingError,
                            FlipStats, create_task_display, display_check_row)
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional
import warnings
warnings.filterwarnings(
    "ignore",
    message="pkg_resources is deprecated as an API.*",
    category=UserWarning
)

# ---------------- Output directory ---------------------------------------

RESULTS_DIR = "output"
# Set once by ATCLabApp from display_timing.create_task_display (vsync verification).
DISPLAY_INFO: Optional["DisplayInfo"] = None

# ---------------- Display parameters -------------------------------------

BASE_W = 1280
BASE_H = 720
SCREEN_WIDTH  = BASE_W
SCREEN_HEIGHT = BASE_H
FPS = 60


SHOW_DOMS_OVERLAY = False   # set to 'True' to verify aircraft DOMS and guidecross scaled correctly

# Global UI scaling factor (computed at runtime)
UI_SCALE = 1.0

def ui(x: float) -> int:
    """Scale a pixel dimension (int)."""
    return int(round(float(x) * UI_SCALE))

# How much to expand R geometry into pixels
GEOM_SCALE_BASE = 8.0     # tuned for 1280x720
GEOM_SCALE = GEOM_SCALE_BASE

# Aircraft icon radius
CIRCLE_RADIUS_BASE  = 10
CIRCLE_RADIUS  = CIRCLE_RADIUS_BASE

# Guide cross
GUIDE_MARGIN_BASE = 20                # pixels from the left edge
GUIDE_MARGIN      = GUIDE_MARGIN_BASE

# DOMS (minimum separation) threshold
DOMS_THRESHOLD_NM = 5.0  # global fixed threshold
DOMS_EPS_NM = 1e-6       # small buffer to avoid 5nm exactly

# ---------------- Experiment design: reliability x eye tracking -----------
#
# The original pygame_atclab design with eye tracking:
#   CALIBRATION  300 trials, unaided DOMS-gap staircase targeting 80% (NOT eye-tracked)
#   MANUAL       400 trials, no aid (masked banner "########")
#   AUTOMATION1  400 trials, aid 95% correct (high reliability)
#   AUTOMATION2  400 trials, aid 65% correct (low reliability)
# MANUAL / AUTOMATION1 / AUTOMATION2 follow CALIBRATION in the participant's
# counterbalanced order. Each of them runs as N_PARTS consecutive parts of
# PART_N_TRIALS trials with a break between parts; every part has its own
# exact-count schedule (50:50 conflict, exact aid-correct counts within each
# conflict status: build_block_schedule), its own EDF and its own drift check,
# so the condition totals are exact too. Feedback and fixation on every trial.

CALIBRATION_N_TRIALS = 300
N_PARTS = 2                  # parts per main block (condition), run back to back with a break between
PART_N_TRIALS = 200          # trials per part: change this one line to shorten or lengthen the parts
MAIN_BLOCK_N_TRIALS = N_PARTS * PART_N_TRIALS   # trials per condition (400)
AID_ACCURACY_HIGH = 0.95
AID_ACCURACY_LOW = 0.65

# --pilot shortens the session for end-to-end checks (schedules stay exact per part).
PILOT_CALIBRATION_N_TRIALS = 40
PILOT_PART_N_TRIALS = 20
PILOT_CALIB_EXCLUDE_FIRST = 10
PILOT_CALIB_SUMMARY_LAST_N = 20
PILOT_FILE_TAG = "PILOT"

MAIN_BLOCK_NAMES = ("MANUAL", "AUTOMATION1", "AUTOMATION2")
AID_ACCURACY_BY_BLOCK = {"MANUAL": None, "AUTOMATION1": AID_ACCURACY_HIGH, "AUTOMATION2": AID_ACCURACY_LOW}

# The staircase block is not eye-tracked: no EDF and no tracker set-up; its rows
# have et_mode "none" and blank eye-tracking columns. The first tracker set-up
# (camera, calibration, validation) is at part 1 of the first condition.
UNTRACKED_BLOCKS = ("CALIBRATION",)
if not (N_PARTS >= 1 and PART_N_TRIALS >= 1 and len(MAIN_BLOCK_NAMES) * N_PARTS <= 26):
    # One Host PC EDF name letter per recorded part (eyetracker.edf_host_name): at most 26 per launch.
    raise RuntimeError("N_PARTS and PART_N_TRIALS must be >= 1, with at most 26 recorded parts per session.")


def block_is_eye_tracked(block_name: str) -> bool:
    return str(block_name).strip().upper() not in UNTRACKED_BLOCKS


# Between the parts of a block (participant screen; key press to go on). The
# wording assumes N_PARTS == 2 ("first half", "second half"), as does the second
# EYE TRACKING slide in instructions.py ("after the break in the middle of each
# block"): change both if N_PARTS changes. PART_N_TRIALS needs no text change.
BREAK_TITLE = "BREAK"
BREAK_BODY = ("You have finished the first half of this block. "
              "Take a short break, then press any key to start the second half.")

# ---------------- Counterbalancing ----------------------------------------
#
# Reproduces the original pygame_atclab allocation exactly as a 12-row table:
# participant 1 -> (MANUAL, AUTOMATION1, AUTOMATION2), cycling through the six
# orders below (counterbalanced_block_ordering), and the key mapping flips every
# six participants (counterbalanced_key_mapping): rows 1-6 D=CONFLICT, rows
# 7-12 J=CONFLICT. Participant p uses row ((p - 1) mod 12) + 1.

COUNTERBALANCE_CYCLE_N = 12
CONDITION_ORDERS = (
    ("MANUAL",      "AUTOMATION1", "AUTOMATION2"),
    ("MANUAL",      "AUTOMATION2", "AUTOMATION1"),
    ("AUTOMATION1", "MANUAL",      "AUTOMATION2"),
    ("AUTOMATION1", "AUTOMATION2", "MANUAL"),
    ("AUTOMATION2", "MANUAL",      "AUTOMATION1"),
    ("AUTOMATION2", "AUTOMATION1", "MANUAL"),
)


def build_counterbalance_table():
    n_orders = len(CONDITION_ORDERS)
    return tuple(
        {
            "counterbalance_row": i + 1,
            "condition_order_idx": (i % n_orders) + 1,
            "key_flip": bool((i // n_orders) % 2 == 1),
        }
        for i in range(COUNTERBALANCE_CYCLE_N)
    )


COUNTERBALANCE_TABLE = build_counterbalance_table()
if sorted(CONDITION_ORDERS) != sorted(itertools.permutations(MAIN_BLOCK_NAMES)):
    raise RuntimeError("CONDITION_ORDERS must be the six orders of MAIN_BLOCK_NAMES.")


def counterbalance_allocation_for_participant(participant_id: int) -> Dict[str, Any]:
    """Return the counterbalance row (1-based ids) and block order for a participant."""
    pid = int(participant_id)
    row = dict(COUNTERBALANCE_TABLE[(pid - 1) % COUNTERBALANCE_CYCLE_N])
    order = CONDITION_ORDERS[row["condition_order_idx"] - 1]
    row["block_order"] = order
    row["block_order_str"] = "|".join(order)
    return row


# ---------------- Block definitions --------------------------------------

def _main_block(name: str, *, automation_acc: Optional[float]) -> Dict[str, Any]:
    aided = automation_acc is not None
    block = dict(
        name=name,
        N_TRIALS=MAIN_BLOCK_N_TRIALS,      # condition total = N_PARTS x PART_N_TRIALS
        N_PARTS=N_PARTS,
        PART_N_TRIALS=PART_N_TRIALS,
        AUTOMATION_ON=aided,
        AUTOMATION_ACC=float(automation_acc) if aided else 1.0,   # unused when automation is off
        STAIRCASE_ON=False,                # staircase off
        TARGET_ACC=0.80,                   # not used (staircase off), but harmless
        TRIAL_FEEDBACK_ON=True,
        FIXATION_ON=True,
        ENABLE_POSTBLOCK_QUESTIONS=aided,  # trust questionnaire after the aided blocks (as the original)
        SHOW_BLOCK_FEEDBACK=True,
        RESET_STAIRCASE=False,             # not used (staircase off), but harmless
        DRT_ON=False,
    )
    if not aided:
        block["MASKED_AID_BANNER_ON"] = True
    return block


BLOCKS = [
    dict(
        name="CALIBRATION",
        N_TRIALS=CALIBRATION_N_TRIALS,
        N_PARTS=1,                         # one part, not eye-tracked (UNTRACKED_BLOCKS)
        PART_N_TRIALS=CALIBRATION_N_TRIALS,
        AUTOMATION_ON=False,               # automation off
        AUTOMATION_ACC=1.0,                # not used (automation off), but harmless
        STAIRCASE_ON=True,                 # staircase on
        TARGET_ACC=0.80,                   # target accuracy for adaptive staircase
        TRIAL_FEEDBACK_ON=True,
        FIXATION_ON=True,
        ENABLE_POSTBLOCK_QUESTIONS=False,
        SHOW_BLOCK_FEEDBACK=True,
        RESET_STAIRCASE=True,
        DRT_ON=False,
    ),
    _main_block("MANUAL", automation_acc=None),
    _main_block("AUTOMATION1", automation_acc=AID_ACCURACY_HIGH),
    _main_block("AUTOMATION2", automation_acc=AID_ACCURACY_LOW),
]



def block_part_sizes(block: Dict[str, Any], *, pilot: bool = False) -> List[int]:
    """Trials in each part of a block: CALIBRATION is one part; each main block is N_PARTS
    parts of PART_N_TRIALS. --pilot shortens calibration and every part (same N_PARTS)."""
    name = str(block.get("name", "")).upper()
    n_parts = int(block.get("N_PARTS", 1))
    if pilot:
        if name == "CALIBRATION":
            return [int(PILOT_CALIBRATION_N_TRIALS)]
        if name in MAIN_BLOCK_NAMES:
            return [int(PILOT_PART_N_TRIALS)] * n_parts
    if "PART_N_TRIALS" in block:
        return [int(block["PART_N_TRIALS"])] * n_parts
    return [int(block.get("N_TRIALS", N_TRIALS))]


# ---------------- Block instructions -------------------------------------
# Wording restored from pygame_atclab main.

_AID_INTRO_SLIDE = {
    "title": "AUTOMATION BLOCK",
    "body": (
        "You will be provided with an automated decision aid to assist you with this task. "
        "The automation will recommend a classification (either conflict or non-conflict) for each aircraft pair. "
        "The recommended classification will be presented at the top of the display. "
        "If the aid shows 'CONFLICT', this means that the automation recommends you classify that aircraft pair as a conflict. "
        "If it shows 'NON-CONF', this means that the automation recommends you classify the aircraft pair as a non-conflict."
    ),
}

_AID_RESPONSIBILITY_SLIDE = {
    "title": "",
    "body": (
        "In the event that the automation makes an incorrect recommendation, it is essential that you perform the correct action. "
        "Remember that deciding whether a pair is a conflict or non-conflict is your responsibility."
    ),
}

BLOCK_INSTRUCTIONS = {
    "CALIBRATION": [
        {
            "title": "MANUAL BLOCK",
            "body": (
                "You will now begin your first block of trials."
            ),
        },
    ],

    "MANUAL": [
        {
            "title": "MANUAL BLOCK",
            "body": (
                "In this block, there is no special information shown at the top of the display.\n"
                "There is simply a string '########', which you should ignore."
            ),
        },
    ],

    "AUTOMATION1": [
        _AID_INTRO_SLIDE,
        {
            "title": "",
            "body": (
                "In the next block, although the automation is highly reliable, it is not perfect, and automation advice errors are unlikely but still possible."
            ),
        },
        _AID_RESPONSIBILITY_SLIDE,
    ],

    "AUTOMATION2": [
        _AID_INTRO_SLIDE,
        {
            "title": "",
            "body": (
                "In the next block, although the automation is reasonably reliable, it is not perfect, and automation advice errors may be relatively common."
            ),
        },
        _AID_RESPONSIBILITY_SLIDE,
    ],
}

# ---------------- Adaptive staircase (DOMS discriminability) -------------

STAIRCASE_ON   = True
TARGET_ACC     = 0.80

# The controlled quantity is the GAP between mean conflict and non-conflict DOMS distributions.
# Default (0,2.5) and (7.5,10) => gap = 5.0
GAP_INIT_NM    = 5.0
# Harder step (correct response): gap -= STEP_DOWN
GAP_STEP_DOWN  = 0.2  # nm per correct (tune as needed)
# Bounds on the gap
GAP_MIN_NM     = 0.0   # nm (very hard, near threshold)
GAP_MAX_NM     = 10.0  # nm (very easy, far from threshold)
# Step-size annealing (burn-in)
STEP_DOWN_INIT_NM   = 0.5   # larger early step (e.g., 0.5 nm)
STEP_DOWN_MIN_NM    = 0.1   # minimum late step (e.g., 0.1 nm)
# Burn-in period with annealing
STAIRCASE_BURNIN = 50  # reach min step by this update count
# Calibration summary window
# None = use all eligible trials after burn-in exclusion
# int  = use only the most recent N eligible trials after burn-in exclusion
CALIB_SUMMARY_LAST_N = 150

# ---------------- Automation decision aid --------------------------------

AUTOMATION_ON  = True         # master switch
AUTOMATION_ACC = 0.90         # P(aid is correct), e.g., 0.90
AUTOMATION_DELAY_SEC = 0.0    # seconds after trial onset before it appears
# Show/hide the automation label inside each aircraft info box
AUTOMATION_IN_INFOBOX = False

# ---------------- Gaze-friendly layout (base px at 1280x720; ui()-scaled) --
# Data blocks and the aid banner are ~1.5x the original sizes so that gaze can
# be assigned to them reliably; data blocks stay attached by leader lines.

INFO_FONT_BASE = 24            # data-block font (original 16)
INFO_LINE_GAP_BASE = 5         # gap between data-block lines (original 2)
INFO_PADDING_BASE = 6          # padding inside the data block (original 4)
INFO_BOX_OFFSET_BASE = 80      # circle centre -> data block top-left distance (as original)
LEADER_PAD_BASE = 16           # leader-line gap at the circle and at the block (as original)
AID_LABEL_FONT_BASE = 28       # "AID JUDGES:" (original 20)
AID_FONT_BASE = 48             # CONFLICT / NON-CONF / ######## (original 32, bold)
AID_LINE_GAP_BASE = 4          # gap between the banner lines
AID_BANNER_Y_BASE = 20         # banner top (as original)
HUD_FONT_BASE = 24             # timer and trial counter (as original)
HUD_CORNER_PAD_BASE = 16
AID_LABELS = ("CONFLICT", "NON-CONF")

# ---------------- Areas of interest (AOIs) and screen geometry -----------
# The study's viewing distance is 90 cm (2026-12-12): the outer calibration targets are then
# within 16 deg of the centre, the desktop mount's trackable range. The screen width is a
# placeholder. Measure both at the chin rest and pass them with --screen-width-cm /
# --view-distance-cm (R: screen_width_cm / view_distance_cm). px_per_deg uses the actual
# window surface width, which is also the EyeLink screen_pixel_coords space.

SCREEN_WIDTH_CM_DEFAULT = 53.0
VIEW_DISTANCE_CM_DEFAULT = 90.0
SCREEN_WIDTH_CM = SCREEN_WIDTH_CM_DEFAULT
VIEW_DISTANCE_CM = VIEW_DISTANCE_CM_DEFAULT
AOI_PAD_DEG = 1.0
# The aid banner, the two aircraft (moving), the countdown (top left), the trial counter
# (top right) and the distance guide cross (left). Padded AOIs never overlap in the
# response window: the geometry is re-drawn until every pair is apart and both aircraft,
# with their data blocks, are wholly on the screen.
AOI_NAMES = ("AID", "AC1", "AC2", "TIMER", "PROGRESS", "GUIDE")
AOI_SEPARATED_PAIRS = tuple(itertools.combinations(AOI_NAMES, 2))
AOI_MAX_GEOMETRY_ATTEMPTS = 5000
# EyeLink calibration / validation targets: widened at launch from the EyeLink default so they
# reach the centre of every fixed AOI, but kept this far inside the screen edge, where a desktop
# mount loses the eye (one bad target degrades the whole calibration). See calibration_area_proportion().
CALIBRATION_EDGE_MARGIN_DEG = 1.0
SHOW_AOIS = False              # --show-aois (development only): draw the padded AOIs

# ---------------- Masked aid banner (for MANUAL blocks) ------------------

MASKED_AID_BANNER_ON   = False
MASKED_AID_BANNER_TEXT = "########"
MASKED_AID_BANNER_Y    = AID_BANNER_Y_BASE  # same position as the aid banner (ui()'d at draw time)

# Default number of trials
N_TRIALS       = 20

# Trial response deadline
DEADLINE_SEC   = 10.0

# Speeds (pixels/second)
SPEED_MIN = 1
SPEED_MAX = 15

# Minimum time before keypress is accepted on inter-trial screens
MIN_SCREEN_TIME_MS = 250

# ---------------- Display element colours --------------------------------
# Pupil-ready, constant-luminance greyscale. Everything shown during a block
# (background, radar disc, routes, aircraft, data blocks, leader lines, aid
# banner, timer, trial counter, guide cross, fixation cross, feedback words and
# the block screens) uses these greys: the aid labels and the three feedback
# words share one grey and nothing flashes in colour. The fixation and feedback
# screens show the same disc and HUD as the trial screen, so only small elements
# change between fixation, stimulus and feedback; tests/test_eye_tracking_display.py
# checks every frame's mean relative luminance is within +/-2% of the trial screen.
# Light-grey background: dark elements are ~8:1 against it (WCAG contrast ratio),
# route lines ~3:1, and the screen's mean luminance stays well below white.

BG_COLOR        = (176, 176, 176)   # light-grey background
BG_CIRCLE_COLOR = (188, 188, 188)   # radar disc, slightly lighter
ROUTE_COLOR     = (96, 96, 96)      # route lines, lighter than the aircraft
ELEMENT_COLOR   = (30, 30, 30)      # aircraft, probes, data blocks, leader lines, HUD, labels

AIRCRAFT_COLOR  = ELEMENT_COLOR
INFOBOX_COLOR   = ELEMENT_COLOR
AC1_CIRCLE_COLOR   = AIRCRAFT_COLOR
AC2_CIRCLE_COLOR   = AIRCRAFT_COLOR
PROBE_TIP_COLOR = ELEMENT_COLOR
TEXT_COLOR      = ELEMENT_COLOR
AID_TEXT_COLOR  = ELEMENT_COLOR
GUIDE_COLOR     = ELEMENT_COLOR     # scale bar / guide cross (original: yellow)

# Feedback words: one grey for all outcomes (original: green / red / yellow).
CORRECT_COLOR   = ELEMENT_COLOR
INCORRECT_COLOR = ELEMENT_COLOR
TOO_SLOW_COLOR  = ELEMENT_COLOR
PM_COLOR        = ELEMENT_COLOR

# Buttons, input boxes and slider tracks on the screens between trials (greys only).
BUTTON_FILL           = ELEMENT_COLOR       # enabled: dark button, light label
BUTTON_LABEL          = (235, 235, 235)
BUTTON_DISABLED_FILL  = (160, 160, 160)
BUTTON_DISABLED_EDGE  = (130, 130, 130)
BUTTON_DISABLED_LABEL = (115, 115, 115)
INPUT_INACTIVE_EDGE   = (130, 130, 130)
SLIDER_TRACK_COLOR    = (136, 136, 136)

# Operator-only overlays (never shown to participants in a real session).
AOI_DEBUG_COLOR = (255, 0, 255)

# ---------------- Pre-trial fixation screen ------------------------------

FIXATION_ON = True              # master switch
FIXATION_DURATION_MS = 750      # e.g., 750 ms

FIX_COLOR = ELEMENT_COLOR
FIX_SIZE_BASE      = 21             # half-length of each arm (pixels)
FIX_SIZE           = FIX_SIZE_BASE
FIX_THICKNESS_BASE = 2              # line thickness (original 1)
FIX_THICKNESS  = FIX_THICKNESS_BASE

# ---------------- Post-block slider questions -----------------------------

ENABLE_POSTBLOCK_SLIDERS = True

# Question, label and questionnaire wording is identical in all four Semester 1
# 2027 tasks (confidence, complementarity, ATC and virus eye tracking). Own
# accuracy is asked after manual blocks only (decided 2026-12-15).
ACCURACY_SLIDER_ANCHORS = [
    (0,   "All incorrect"),
    (50,  "Half correct and half incorrect\n(guessing at random)"),
    (100, "All correct"),
]

SLIDER_ITEMS_MANUAL = [
    {
        "key": "perc_self_correct",
        "question": "For your responses, what percentage do you think were correct in the preceding block of trials?",
        "anchors": ACCURACY_SLIDER_ANCHORS,
        "italic": ("your",),
    },
]

# On screen, the words in `italic` are in italics (draw_question_line); `question` is saved as plain text.
SLIDER_ITEMS_AUTOMATION = [
    {
        "key": "perc_auto_correct",
        "question": "For the automation's recommendations, what percentage do you think were correct in the preceding block of trials?",
        "anchors": ACCURACY_SLIDER_ANCHORS,
        "italic": ("automation's",),
    },
]

# ---------------- Questionnaire settings ---------------------------------

ENABLE_POSTBLOCK_QUESTIONS = True

QUESTION_SCALE_MIN = 1
QUESTION_SCALE_MAX = 5

QUESTION_ITEMS = [
    {
        "question": "I believe the automated decision aid is a competent performer.",
        "left_anchor": "Strongly disagree",
        "right_anchor": "Strongly agree",
    },
    {
        "question": "I trust the automated decision aid.",
        "left_anchor": "Strongly disagree",
        "right_anchor": "Strongly agree",
    },
    {
        "question": "I have confidence in the advice given by the automated decision aid. ",
        "left_anchor": "Strongly disagree",
        "right_anchor": "Strongly agree",
    },
    {
        "question": "I can depend on the automated decision aid.",
        "left_anchor": "Strongly disagree",
        "right_anchor": "Strongly agree",
    },
    {
        "question": "I can rely on the automated decision aid to behave in consistent ways.",
        "left_anchor": "Strongly disagree",
        "right_anchor": "Strongly agree",
    },
    {
        "question": "I can rely on the automated decision aid to do its best every time I take its advice.",
        "left_anchor": "Strongly disagree",
        "right_anchor": "Strongly agree",
    },
]

# ---------------- Inter-trial question settings --------------------------

INTERTRIAL_QUESTION_EVERY = 0  # set 0/None to disable

INTERTRIAL_QUESTION_ITEM = {
    "question": "Were your thoughts more on-task or off-task?",
    "left_anchor": "More off-task",
    "right_anchor": "More on-task",
}

# ---------------- DRT parameters -----------------------------------------
FLASH_RATE             = 2/3   # e.g., 2/3 -> average 2 flashes per 3 seconds
FLASH_DURATION         = 0.15  # seconds each flash stays on
FLASH_COLOR            = (255, 255, 0)
FLASH_WIDTH_BASE       = 350   # pixels
FLASH_WIDTH            = FLASH_WIDTH_BASE
FLASH_HEIGHT_BASE      = 50    # pixels
FLASH_HEIGHT           = FLASH_HEIGHT_BASE
FLASH_Y_OFFSET_BASE    = 20    # distance from top edge
FLASH_Y_OFFSET         = FLASH_Y_OFFSET_BASE
FLASH_JITTER_FRACTION  = 0.5
FLASH_KEY              = pygame.K_SPACE  # key for flash responses

# ---------------- Response key bindings (counterbalanced) ----------------

KEY_CONFLICT     = pygame.K_d
KEY_NONCONFLICT  = pygame.K_j

# ------------------------ Staircase function -----------------------------

@dataclass
class DomGapStaircase:
    on: bool = STAIRCASE_ON
    target_acc: float = TARGET_ACC

    gap_nm: float = GAP_INIT_NM
    gap_min: float = GAP_MIN_NM
    gap_max: float = GAP_MAX_NM

    # Counts actual staircase updates (annealing clock)
    n_updates: int = 0

    # Burn in: number of early trials to force large step size
    burnin: int = STAIRCASE_BURNIN

    # Distribution width
    sd_nm: float = 0.1

    # Annealed step schedule
    step_init: float = STEP_DOWN_INIT_NM
    step_min: float = STEP_DOWN_MIN_NM
    anneal_trials: int = STAIRCASE_BURNIN

    def current_step_down(self) -> float:
        """
        Linear annealing from step_init → step_min over anneal_trials.
        """
        if self.anneal_trials <= 0:
            return float(self.step_min)

        t = float(self.n_updates)
        frac = min(1.0, max(0.0, t / float(self.anneal_trials)))

        step = float(self.step_init) - (
            float(self.step_init) - float(self.step_min)
        ) * frac

        return clamp(step, float(self.step_min), float(self.step_init))

    def means_from_gap(self, *, mid: float = 5.0) -> tuple[float, float]:
        g = clamp(float(self.gap_nm), float(self.gap_min), float(self.gap_max))
        mu_low  = mid - 0.5 * g
        mu_high = mid + 0.5 * g
        mu_low  = clamp(mu_low,  0.0, mid - DOMS_EPS_NM)
        mu_high = clamp(mu_high, mid + DOMS_EPS_NM, 10.0)
        return mu_low, mu_high

    def update(self, correct: bool):
        if not self.on:
            return

        # ---- Determine step size ----
        step_down_now = self.current_step_down()

        # During first `burnin` updates, force large step
        if self.burnin > 0 and self.n_updates < self.burnin:
            step_down_now = float(self.step_init)

        # ---- Apply update ----
        if correct:
            self.gap_nm -= step_down_now
        else:
            # Weighted up-step to target stationary accuracy
            p = max(1e-6, min(0.999999, float(self.target_acc)))
            step_up_now = step_down_now * (p / (1.0 - p))
            self.gap_nm += step_up_now

        self.gap_nm = clamp(self.gap_nm, self.gap_min, self.gap_max)

        # Advance annealing clock
        self.n_updates += 1


# ------------------------- Trial definition ------------------------------

@dataclass
class TrialSpec:
    # Start positions & velocities (from R)
    pos1_start_x: float
    pos1_start_y: float
    vel1_x: float
    vel1_y: float

    pos2_start_x: float
    pos2_start_y: float
    vel2_x: float
    vel2_y: float

    # Route line endpoints (from R)
    route1_start_x: float
    route1_start_y: float
    route1_end_x: float
    route1_end_y: float

    route2_start_x: float
    route2_start_y: float
    route2_end_x: float
    route2_end_y: float

    # Aircraft flight levels
    ac1_fl: float
    ac2_fl: float

    # Trial properties
    conflict_status: str
    is_conflict: bool
    min_sep: float          # trial-wise min sep (DOMS; gets converted to pixels)
    guide_min_sep: float    # fixed 5 NM threshold, in pixels
    deadline: float
    
    # Design variables straight from R (unscaled)
    doms_nm: float          # DOMS in nautical miles
    ttms: float             # TTMS in seconds
    angle: float            # angle between routes (deg)

    ac1_speed: float
    ac2_speed: float
    
    callsign1: str = "AAA000"
    callsign2: str = "BBB111"
    
    # ATC timing/order variables
    OOP: Optional[int] = None
    TCOP1: Optional[float] = None
    TCOP2: Optional[float] = None
    
    # Bearing angles
    theta1: Optional[float] = None
    theta2: Optional[float] = None
    
    # Optional design flags (may be None if not provided)
    is_PM: Optional[bool] = None
    pm_prop: Optional[float] = None
    automation: Optional[str] = None
    auto_fail: Optional[bool] = None
    auto_fail_prop: Optional[float] = None
    auto_delay: Optional[float] = None
    context_id: Optional[int] = None
    # Padded AOIs at stimulus onset: {name: (x, y, w, h, vx, vy)} in px and px/s
    # (see compute_trial_aois); geometry rejections needed to keep them apart.
    aois: Optional[Dict[str, tuple]] = None
    aoi_rejections: Optional[int] = None

    # Staircase diagnostics
    stair_gap_nm: Optional[float] = None
    stair_step_nm: Optional[float] = None
    # Per-class DOMS mean used for sampling (defined in build_atc_trial)
    doms_mu_low: Optional[float] = None
    doms_mu_high: Optional[float] = None
    # Per-class DOMS SD used for sampling (defined in build_atc_trial)
    doms_sd_low: Optional[float] = None
    doms_sd_high: Optional[float] = None
    # SD used on that trial
    doms_sd: Optional[float] = None
    stair_update_idx: Optional[int] = None


# ---------------- Results schema (fixed columns across all CSVs) ---------

GEOMETRY_TRIAL_FIELDS = (
    "screen_width_px", "screen_height_px", "screen_width_cm", "view_distance_cm",
    "px_per_deg", "aoi_pad_deg", "aoi_pad_px", "aoi_rejections",
)
AOI_TRIAL_FIELDS = tuple(
    f"aoi_{name.lower()}_{part}" for name in AOI_NAMES for part in ("x", "y", "w", "h", "vx", "vy")
)

ALL_RESULT_FIELDS = [
    # identifiers: block_idx = the block's position in the launch (1 = CALIBRATION in a full
    # session), part = 1..N_PARTS within the block, trial_idx = 1..PART_N_TRIALS within the
    # part, block_trial_idx = position in the block (condition) over its parts (1..400)
    "participant_id", "run_timestamp", "block", "block_idx", "part", "trial_idx", "block_trial_idx",

    # counterbalancing / session
    "counterbalance_row", "condition_order_idx", "block_order", "pilot",

    # key mappings
    "key_conflict",
    "key_nonconf",
    "key_pm",
    
    # Native response timing audit (optional in historical files)
    *AUDIT_FIELDS,

    # Display sync (vsync verification) and per-trial flip diagnostics
    *DISPLAY_TRIAL_FIELDS,

    # task vars
    "stimulus", "is_conflict", "response", "rt_s", "rt_ms", "correct", "outcome", "feedback",
    "deadline_s", "doms_thresh_px", "doms_px", "doms_thresh_nm", "DOMS", "TTMS", 
    "angle_deg", "theta1_deg", "theta2_deg",
    "OOP", "TCOP1", "TCOP2", "ac1_speed", "ac2_speed",
    "callsign1", "callsign2",

    # automation
    "automation", "aid_label", "aid_correct", "auto_fail", 
    "aid_accuracy_setting", "auto_fail_prop", "aid_onset_s", "aid_onset_ms",

    "followed_aid",

    # eye tracking (see python/eyetracker.py)
    *ET_TRIAL_FIELDS,

    # screen geometry and padded AOIs at stimulus onset (x, y, w, h px; vx, vy px/s)
    *GEOMETRY_TRIAL_FIELDS,
    *AOI_TRIAL_FIELDS,

    # PM
    "is_PM", "PM_prop",

    # DRT
    "flash_onsets", "flash_rts",

    # intertrial thought probe
    "intertrial_q_shown", "intertrial_q_resp",

    # staircase diagnostics / generation params
    "stair_update_idx", "stair_gap_nm", "stair_step_nm",
    "doms_mu_low", "doms_mu_high",
    "doms_sd_low", "doms_sd_high", "doms_sd",

    # optional context
    "context_id",
]


def normalize_result_row(row: Dict[str, Any], fieldnames: List[str]) -> Dict[str, Any]:
    """
    Ensure:
      - missing keys become ""
      - None becomes ""
    Keeps extras too (writer will ignore extras if extrasaction='ignore').
    """
    out = dict(row)
    for k in fieldnames:
        if k not in out or out[k] is None:
            out[k] = ""
    # Also avoid literal "None" strings sneaking in
    for k, v in list(out.items()):
        if v is None:
            out[k] = ""
    return out


# ----------------------------- Utilities ---------------------------------

def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _apply_scaled_display_dimensions(width: int, height: int):
    """Update global display-dependent dimensions from a resolved surface size."""
    global SCREEN_WIDTH, SCREEN_HEIGHT, UI_SCALE
    global GEOM_SCALE
    global CIRCLE_RADIUS, GUIDE_MARGIN
    global FIX_SIZE, FIX_THICKNESS
    global FLASH_WIDTH, FLASH_HEIGHT, FLASH_Y_OFFSET

    SCREEN_WIDTH = int(width)
    SCREEN_HEIGHT = int(height)
    UI_SCALE = min(SCREEN_WIDTH / float(BASE_W), SCREEN_HEIGHT / float(BASE_H))

    GEOM_SCALE = float(GEOM_SCALE_BASE) * UI_SCALE

    CIRCLE_RADIUS = max(2, ui(CIRCLE_RADIUS_BASE))
    GUIDE_MARGIN = max(0, ui(GUIDE_MARGIN_BASE))

    FIX_SIZE = max(4, ui(FIX_SIZE_BASE))
    FIX_THICKNESS = max(1, ui(FIX_THICKNESS_BASE))

    FLASH_WIDTH = max(50, ui(FLASH_WIDTH_BASE))
    FLASH_HEIGHT = max(10, ui(FLASH_HEIGHT_BASE))
    FLASH_Y_OFFSET = max(0, ui(FLASH_Y_OFFSET_BASE))


def configure_display_and_scaling(*, fullscreen: bool, requested_w: int, requested_h: int):
    """
    Sets SCREEN_WIDTH/SCREEN_HEIGHT based on fullscreen display resolution (or requested window),
    computes UI_SCALE relative to BASE_W/BASE_H, and updates all scale-dependent globals.
    """
    if fullscreen:
        info = pygame.display.Info()
        width = int(info.current_w)
        height = int(info.current_h)
    else:
        width = int(requested_w)
        height = int(requested_h)
    _apply_scaled_display_dimensions(width, height)


def configure_scaling_from_surface(surface: pygame.Surface):
    """
    Use the *actual created* display surface size (important on macOS/Retina),
    then recompute UI_SCALE and all derived globals.
    """
    _apply_scaled_display_dimensions(*surface.get_size())
    
    
def truncnorm_sample(mu: float, sd: float, lo: float, hi: float,
                     max_tries: int = 10000) -> float:
    """
    Simple rejection sampler for a truncated normal.
    For sd=0.1 this is fast and perfectly fine.
    """
    mu = float(mu)
    sd = float(sd)
    lo = float(lo)
    hi = float(hi)

    if sd <= 0:
        return clamp(mu, lo, hi)

    for _ in range(max_tries):
        x = random.gauss(mu, sd)
        if lo <= x <= hi:
            return x

    # Fallback if mu is far outside bounds (should be rare)
    return clamp(mu, lo, hi)


def _round_or_blank(x, ndigits: int):
    if x is None:
        return ""
    if isinstance(x, str):
        return x
    try:
        if isinstance(x, (int, float)) and math.isnan(x):
            return ""
    except Exception:
        pass
    try:
        return round(float(x), ndigits)
    except Exception:
        return x


def str2bool(v):
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("1", "true", "t", "yes", "y", "on"):
        return True
    if s in ("0", "false", "f", "no", "n", "off"):
        return False
    raise argparse.ArgumentTypeError(
        f"Boolean value expected for --automation-on (got {v!r}). Use TRUE/FALSE."
    )


def is_hard_quit_event(event) -> bool:
    """
    Hard quit shortcut:
      - Option + Q (macOS)
      - Alt + Q (Windows/Linux)

    ESC is ignored entirely.
    """
    if event.type != pygame.KEYDOWN:
        return False

    # must press Q
    if event.key != pygame.K_q:
        return False

    mods = event.mod

    # Option on Mac == Alt in pygame
    return bool(mods & (pygame.KMOD_ALT | pygame.KMOD_LALT | pygame.KMOD_RALT))


def get_block_display_title(block_name: str) -> str:
    key = str(block_name).strip().upper()
    spec = BLOCK_INSTRUCTIONS.get(key, {})

    # New format: list of slides
    if isinstance(spec, list):
        if len(spec) > 0 and isinstance(spec[0], dict):
            title = str(spec[0].get("title", "")).strip()
            return title if title else f"{key} BLOCK"
        return f"{key} BLOCK"

    # Old format: single dict
    if isinstance(spec, dict):
        title = str(spec.get("title", "")).strip()
        return title if title else f"{key} BLOCK"

    return f"{key} BLOCK"
  
  
def counterbalanced_block_ordering(participant_id: int):
    """
    Return (block order, 1-based condition_order_idx) for a participant, read
    from COUNTERBALANCE_TABLE (24 orders x 2 key mappings, 48-participant cycle).
    """
    alloc = counterbalance_allocation_for_participant(participant_id)
    return alloc["block_order"], alloc["condition_order_idx"]


def key_mapping_for_flip(key_flip: bool) -> Dict[str, Any]:
    """D=CONFLICT / J=NON-CONFLICT unless key_flip is True."""
    if not key_flip:
        return {
            "conflict_key": pygame.K_d,
            "nonconflict_key": pygame.K_j,
            "conflict_label": "D",
            "nonconflict_label": "J",
            "swapped": False,
        }
    return {
        "conflict_key": pygame.K_j,
        "nonconflict_key": pygame.K_d,
        "conflict_label": "J",
        "nonconflict_label": "D",
        "swapped": True,
    }


def counterbalanced_key_mapping(participant_id: int) -> Dict[str, Any]:
    """Key mapping from the participant's COUNTERBALANCE_TABLE row."""
    alloc = counterbalance_allocation_for_participant(participant_id)
    return key_mapping_for_flip(bool(alloc["key_flip"]))


def apply_block_settings(block: Dict[str, Any]):
    """
    Apply block-specific overrides to the module-level globals.
    This keeps the rest of the code unchanged (it reads globals).
    """
    global AUTOMATION_ON, AUTOMATION_ACC, AUTOMATION_DELAY_SEC
    global STAIRCASE_ON, TARGET_ACC
    global TRIAL_FEEDBACK_ON
    global FIXATION_ON
    global ENABLE_POSTBLOCK_QUESTIONS
    global MASKED_AID_BANNER_ON, MASKED_AID_BANNER_TEXT, MASKED_AID_BANNER_Y

    # Automation
    if "AUTOMATION_ON" in block:
        AUTOMATION_ON = bool(block["AUTOMATION_ON"])
    if "AUTOMATION_ACC" in block:
        AUTOMATION_ACC = float(block["AUTOMATION_ACC"])
    if "AUTOMATION_DELAY_SEC" in block:
        AUTOMATION_DELAY_SEC = float(block["AUTOMATION_DELAY_SEC"])

    # Masked aid banner (drawing-only; does not affect automation logic)
    if "MASKED_AID_BANNER_ON" in block:
        MASKED_AID_BANNER_ON = bool(block["MASKED_AID_BANNER_ON"])
    else:
        MASKED_AID_BANNER_ON = False  # default off unless explicitly enabled

    if "MASKED_AID_BANNER_TEXT" in block:
        MASKED_AID_BANNER_TEXT = str(block["MASKED_AID_BANNER_TEXT"])

    if "MASKED_AID_BANNER_Y" in block:
        MASKED_AID_BANNER_Y = int(block["MASKED_AID_BANNER_Y"])
        
    # Staircase
    if "STAIRCASE_ON" in block:
        STAIRCASE_ON = bool(block["STAIRCASE_ON"])
    if "TARGET_ACC" in block:
        TARGET_ACC = float(block["TARGET_ACC"])

    # Intertrial
    if "TRIAL_FEEDBACK_ON" in block:
        TRIAL_FEEDBACK_ON = bool(block["TRIAL_FEEDBACK_ON"])

    # Fixation / questionnaire convenience toggles
    if "FIXATION_ON" in block:
        FIXATION_ON = bool(block["FIXATION_ON"])
    if "ENABLE_POSTBLOCK_QUESTIONS" in block:
        ENABLE_POSTBLOCK_QUESTIONS = bool(block["ENABLE_POSTBLOCK_QUESTIONS"])


def make_automation_label(is_conflict: bool,
                          acc: Optional[float] = None) -> str:
    """
    Return the automation's displayed judgement as "CONFLICT" or "NON-CONF",
    correct with probability acc.
    """
    if acc is None:
        acc = AUTOMATION_ACC

    acc = max(0.0, min(1.0, float(acc)))

    true_label = "CONFLICT" if is_conflict else "NON-CONF"
    wrong_label = "NON-CONF" if is_conflict else "CONFLICT"

    return true_label if (random.random() < acc) else wrong_label


def automation_label_for(is_conflict: bool, aid_correct: bool) -> str:
    """Aid label for a scheduled trial: the true class if aid_correct, else the other class."""
    true_label = "CONFLICT" if is_conflict else "NON-CONF"
    wrong_label = "NON-CONF" if is_conflict else "CONFLICT"
    return true_label if bool(aid_correct) else wrong_label


def _round_half_up(x: float) -> int:
    return int(math.floor(float(x) + 0.5))


def _round_half_random(x: float, rng) -> int:
    lo = math.floor(x)
    frac = x - lo
    if abs(frac - 0.5) < 1e-12:
        return int(lo + (1 if rng.random() < 0.5 else 0))
    return int(lo + (1 if frac > 0.5 else 0))


def build_block_schedule(n_trials: int, *, automation_on: bool,
                         aid_acc: float = AID_ACCURACY_HIGH,
                         rng=None) -> List[Dict[str, Any]]:
    """
    Pre-build a shuffled, exact-count schedule for one part of a block (each part of a
    main block gets its own, so the condition totals are exact too).

    - Conflict vs non-conflict: exactly half each (odd n: the extra trial's class is random).
    - Aid correctness (aided blocks): exactly round(n * aid_acc) correct trials, with
      the aid errors split across conflict / non-conflict in proportion to class size
      (an odd split is resolved at random). 200-trial part: 95/5 (AUTOMATION1) and 65/35
      (AUTOMATION2) aid-correct/incorrect within EACH conflict status; pilot 20-trial part:
      19/1 and 13/7 overall, crossed with conflict status as evenly as possible.
    Returns a list of dicts with keys is_conflict_target, aid_correct.
    """
    if rng is None:
        rng = random
    n = int(n_trials)
    if n <= 0:
        return []
    n_conf = n // 2 + (1 if (n % 2 == 1 and rng.random() < 0.5) else 0)
    n_non = n - n_conf

    if not automation_on:
        flags = [True] * n_conf + [False] * n_non
        rng.shuffle(flags)
        return [{"is_conflict_target": c, "aid_correct": None} for c in flags]

    n_correct = _round_half_up(n * float(aid_acc))
    n_incorrect = n - n_correct
    inc_conf = _round_half_random(n_incorrect * n_conf / n, rng)
    inc_conf = max(0, min(inc_conf, n_conf, n_incorrect))
    inc_non = n_incorrect - inc_conf
    if inc_non > n_non:
        inc_conf += inc_non - n_non
        inc_non = n_non

    trials = (
        [{"is_conflict_target": True, "aid_correct": True}] * (n_conf - inc_conf)
        + [{"is_conflict_target": True, "aid_correct": False}] * inc_conf
        + [{"is_conflict_target": False, "aid_correct": True}] * (n_non - inc_non)
        + [{"is_conflict_target": False, "aid_correct": False}] * inc_non
    )
    trials = [dict(t) for t in trials]
    rng.shuffle(trials)
    return trials


def sample_drt_flash_interval() -> float:
    """
    Draw a jittered inter-flash interval.

    Mean interval = 1 / FLASH_RATE.
    Actual interval is uniform in [mean*(1 - jitter), mean*(1 + jitter)].
    """
    if FLASH_RATE <= 0:
        return float("inf")

    base = 1.0 / FLASH_RATE                      # mean interval in seconds
    jitter = FLASH_JITTER_FRACTION * base
    lo = max(0.05, base - jitter)
    hi = base + jitter
    return random.uniform(lo, hi)


def load_latest_calibration_doms_params(
    results_dir: str = RESULTS_DIR,
    *,
    participant_tag: str,
    pilot: bool = False,
) -> Optional[Dict[str, float]]:
    """
    Select the newest CALIBRATION DOMS summary for this participant.

    Matches files like:
      results_p007_*_CALIBRATION_DOMS_SUMMARY.csv

    Only the participant tag must match; the timestamp/base name may differ.
    Chooses the newest matching file by modification time (mtime) and uses
    the last row.
    """
    pt = str(participant_tag).strip()
    pattern = os.path.join(results_dir, f"results_{pt}_*_CALIBRATION_DOMS_SUMMARY.csv")
    paths = glob.glob(pattern)
    # Pilot and real sessions never borrow each other's calibration.
    pilot_marker = f"_{PILOT_FILE_TAG}_"
    paths = [p for p in paths if (pilot_marker in os.path.basename(p)) == bool(pilot)]

    if not paths:
        return None

    paths.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    newest = paths[0]
    
    print(f"[DOMS fallback] Using calibration summary: {newest}")

    try:
        with open(newest, newline="") as f:
            rows = list(csv.DictReader(f))
    except Exception:
        return None

    if not rows:
        return None

    r = rows[-1]  # last row in newest file

    def _to_int(x, default=0):
        try:
            return int(float(x))
        except Exception:
            return default

    def _to_float(x):
        try:
            v = float(x)
            if math.isnan(v) or (not math.isfinite(v)):
                return None
            return v
        except Exception:
            return None

    n_c = _to_int(r.get("n_conflict", 0))
    n_n = _to_int(r.get("n_nonconflict", 0))

    mean_absdiff = _to_float(r.get("mean_absdiff", None))
    sd_absdiff   = _to_float(r.get("sd_absdiff", None))

    if not (n_c >= 5 and n_n >= 5):
        return None
    if any(v is None for v in (mean_absdiff, sd_absdiff)):
        return None

    mu_low_start = DOMS_THRESHOLD_NM - float(mean_absdiff)
    mu_high_start = DOMS_THRESHOLD_NM + float(mean_absdiff)
    shared_sd = max(1e-6, float(sd_absdiff))

    return {
        "mu_low_start": mu_low_start,
        "mu_high_start": mu_high_start,
        "doms_sd_low": shared_sd,
        "doms_sd_high": shared_sd,
    }


def load_trials_from_csv(path: str) -> List[TrialSpec]:
    """
    Load trials from an R-generated CSV, scaling geometry
    around the (possibly CSV-specified) screen centre.
    Updates SCREEN_WIDTH/HEIGHT if x_dim/y_dim columns are present.
    """
    global SCREEN_WIDTH, SCREEN_HEIGHT

    trials: List[TrialSpec] = []
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        first_row = True

        fieldnames = reader.fieldnames or []
        print("Trials CSV columns:", fieldnames)

        for row in reader:
            if first_row:
                first_row = False
                # Allow CSV to override window dimensions if present
                if "x_dim" in row and "y_dim" in row:
                    try:
                        w = int(float(row["x_dim"]))
                        h = int(float(row["y_dim"]))
                        # Only override if we're not in fullscreen resolution
                        # (fullscreen should stay at the actual surface size)
                        if (w > 0 and h > 0) and (w != SCREEN_WIDTH or h != SCREEN_HEIGHT):
                            # optional: only do this if you know you're in windowed mode
                            pass
                    except (TypeError, ValueError):
                        pass
                cx = SCREEN_WIDTH / 2.0
                cy = SCREEN_HEIGHT / 2.0

            # --- Basic conflict flag ------------------------------------
            is_conf_str = str(row["is_conflict"]).strip().lower()
            is_conflict = is_conf_str in ("true", "1", "t", "yes", "y")

            # --- Raw geometry from R ------------------------------------
            raw_x1 = float(row["x1"])
            raw_y1 = float(row["y1"])
            raw_x2 = float(row["x2"])
            raw_y2 = float(row["y2"])

            raw_v1x = float(row["ac1_vel_x"])
            raw_v1y = float(row["ac1_vel_y"])
            raw_v2x = float(row["ac2_vel_x"])
            raw_v2y = float(row["ac2_vel_y"])

            # DOMS / min_sep per trial (in NM)
            raw_doms = float(row.get("DOMS", row.get("min_sep", 0.0)))
            
            # TTMS per trial (seconds to min sep)
            ttms = float(row["TTMS"])
            angle = float(row["angle_deg"])
            
            theta1_raw = str(row.get("theta1", "")).strip()
            theta2_raw = str(row.get("theta2", "")).strip()

            theta1 = float(theta1_raw) if theta1_raw != "" else None
            theta2 = float(theta2_raw) if theta2_raw != "" else None
            
            OOP_raw = str(row.get("OOP", "")).strip()
            OOP = int(float(OOP_raw)) if OOP_raw != "" else None

            TCOP1_raw = str(row.get("TCOP1", "")).strip()
            TCOP1 = float(TCOP1_raw) if TCOP1_raw != "" else None

            TCOP2_raw = str(row.get("TCOP2", "")).strip()
            TCOP2 = float(TCOP2_raw) if TCOP2_raw != "" else None

            # -------- Optional PM / automation fields --------------------
            def parse_bool(cell: str) -> Optional[bool]:
                s = str(cell).strip()
                if s == "":
                    return None
                return s.lower() in ("1", "true", "t", "yes", "y")

            def parse_float(cell: str) -> Optional[float]:
                s = str(cell).strip()
                if s == "":
                    return None
                return float(s)

            is_PM          = parse_bool(row.get("is_PM", ""))
            pm_prop        = parse_float(row.get("PM_prop", ""))
            
            automation_raw = str(row.get("automation", "")).strip()
            automation = automation_raw or None
            auto_delay = parse_float(row.get("aid_onset_s", "")) or 0.0
            # If global automation is ON, override / populate automation fields
            if AUTOMATION_ON:
                automation = make_automation_label(is_conflict, acc=AUTOMATION_ACC)
                auto_delay = AUTOMATION_DELAY_SEC
                # auto_fail_prop = 1 - AUTOMATION_ACC
                true_lbl = "CONFLICT" if is_conflict else "NON-CONF"
                # auto_fail = (str(automation).upper() != true_lbl)
                
            auto_fail      = parse_bool(row.get("auto_fail", ""))
            auto_fail_prop = parse_float(row.get("auto_fail_prop", ""))
            context_raw    = str(row.get("context_id", "")).strip()
            context_id     = int(float(context_raw)) if context_raw else None

            # Route endpoints (unscaled from R)
            route1_start_x = float(row["x1start"])
            route1_start_y = float(row["y1start"])
            route1_end_x   = float(row["x1end"])
            route1_end_y   = float(row["y1end"])

            route2_start_x = float(row["x2start"])
            route2_start_y = float(row["y2start"])
            route2_end_x   = float(row["x2end"])
            route2_end_y   = float(row["y2end"])
            
            def scale_about_center(x, y):
                return (cx + (x - cx) * GEOM_SCALE,
                        cy + (y - cy) * GEOM_SCALE)

            route1_start_x, route1_start_y = scale_about_center(route1_start_x, route1_start_y)
            route1_end_x,   route1_end_y   = scale_about_center(route1_end_x,   route1_end_y)
            route2_start_x, route2_start_y = scale_about_center(route2_start_x, route2_start_y)
            route2_end_x,   route2_end_y   = scale_about_center(route2_end_x,   route2_end_y)

            # --- Scale positions and velocities about the centre --------
            dx1 = raw_x1 - cx
            dy1 = raw_y1 - cy
            dx2 = raw_x2 - cx
            dy2 = raw_y2 - cy

            pos1_start_x = cx + dx1 * GEOM_SCALE
            pos1_start_y = cy + dy1 * GEOM_SCALE
            pos2_start_x = cx + dx2 * GEOM_SCALE
            pos2_start_y = cy + dy2 * GEOM_SCALE

            vel1_x = raw_v1x * GEOM_SCALE
            vel1_y = raw_v1y * GEOM_SCALE
            vel2_x = raw_v2x * GEOM_SCALE
            vel2_y = raw_v2y * GEOM_SCALE

            # --- Trial-wise minimum separation (DOMS), in pixels -------
            min_sep = raw_doms * GEOM_SCALE

            # --- Global policy threshold for guide cross, in pixels -----
            guide_min_sep = DOMS_THRESHOLD_NM * GEOM_SCALE

            # Ensure velocities point toward centre
            to_cx1 = cx - pos1_start_x
            to_cy1 = cy - pos1_start_y
            to_cx2 = cx - pos2_start_x
            to_cy2 = cy - pos2_start_y

            dot1 = vel1_x * to_cx1 + vel1_y * to_cy1
            dot2 = vel2_x * to_cx2 + vel2_y * to_cy2

            if dot1 <= 0.0:
                vel1_x = -vel1_x
                vel1_y = -vel1_y
            if dot2 <= 0.0:
                vel2_x = -vel2_x
                vel2_y = -vel2_y

            trial = TrialSpec(
                pos1_start_x=pos1_start_x,
                pos1_start_y=pos1_start_y,
                vel1_x=vel1_x,
                vel1_y=vel1_y,

                pos2_start_x=pos2_start_x,
                pos2_start_y=pos2_start_y,
                vel2_x=vel2_x,
                vel2_y=vel2_y,

                route1_start_x=route1_start_x,
                route1_start_y=route1_start_y,
                route1_end_x=route1_end_x,
                route1_end_y=route1_end_y,

                route2_start_x=route2_start_x,
                route2_start_y=route2_start_y,
                route2_end_x=route2_end_x,
                route2_end_y=route2_end_y,

                ac1_fl=float(row["ac1_fl"]),
                ac2_fl=float(row["ac2_fl"]),
                
                conflict_status=row.get("conflict_status"),
                is_conflict=is_conflict,
                min_sep=min_sep,
                guide_min_sep=guide_min_sep,
                deadline=float(row.get("deadline_s", DEADLINE_SEC)),
                
                doms_nm=raw_doms,
                ttms=ttms,
                angle=angle,
                theta1=theta1,
                theta2=theta2,
                
                OOP=OOP,
                TCOP1=TCOP1,
                TCOP2=TCOP2,

                ac1_speed=float(row["ac1_speed"]),
                ac2_speed=float(row["ac2_speed"]),
                
                callsign1=row.get("callsign1", "AAA000"),
                callsign2=row.get("callsign2", "BBB111"),

                is_PM=is_PM,
                pm_prop=pm_prop,
                automation=automation,
                auto_fail=auto_fail,
                auto_fail_prop=auto_fail_prop,
                auto_delay=auto_delay,
                context_id=context_id,
            )
            trials.append(trial)

    return trials

def _random_callsign_suffix() -> str:
    num = random.randint(1, 999)
    return f"{num:03d}"

def sample_callsign_nonpm() -> str:
    """
    Non-PM constraint: first 3 letters must have NO duplicates.
    Disallow: AAB, BAA, AAA, ABA, etc. => require all three letters distinct.
    """
    letters = random.sample("ABCDEFGHIJKLMNOPQRSTUVWXYZ", 3)  # distinct
    return "".join(letters) + _random_callsign_suffix()

def sample_callsign_pm() -> str:
    """
    PM constraint: pattern L1 == L3 (ABA123).
    Also enforce L2 != L1 to avoid AAA.
    """
    a = random.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
    b = random.choice([c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if c != a])
    return f"{a}{b}{a}{_random_callsign_suffix()}"


def sample_callsign_constrained(is_pm: bool) -> str:
    return sample_callsign_pm() if is_pm else sample_callsign_nonpm()


def degtorad(deg: float) -> float:
    return deg * math.pi / 180.0


def build_atc_trial(
    *,
    x_dim: int,
    aspect_ratio: float,
    angle_deg: float = 90.0,
    speed_range=(450, 650),
    mu_low_start: float = 2.5,
    mu_high_start: float = 7.5,
    doms_sd: float = 0.5, # default/fall-back sd
    doms_sd_low: Optional[float] = None, # sd for conflicts
    doms_sd_high: Optional[float] = None, # sd for non-conflicts
    doms_low_bounds: tuple[float, float] = (0.0, DOMS_THRESHOLD_NM - DOMS_EPS_NM),
    doms_high_bounds: tuple[float, float] = (DOMS_THRESHOLD_NM + DOMS_EPS_NM, 10.0),
    ttms_range=(180, 200),
    flight_level: int = 370,
    default_deadline: float = 10.0,
    callsigns: Optional[List[str]] = None,
    enforce_unique_callsigns: bool = False,
    used_callsigns: Optional[set] = None,
    pm_prop: float = 0.0,
    staircase: Optional[DomGapStaircase] = None,
    is_conflict_target: Optional[bool] = None,
    aid_correct: Optional[bool] = None,
    aoi_layout: Optional["AOILayout"] = None,
    enforce_aoi_separation: bool = True,
) -> TrialSpec:
    """
    Sample ONE trial on demand, using the same math as the R generator.

    Conflict status and aid correctness come from the block schedule when
    is_conflict_target / aid_correct are given (see build_block_schedule());
    otherwise they fall back to 50:50 and P(aid correct)=AUTOMATION_ACC draws.
    OOP is a 50:50 random draw per trial.

    Gaze-friendly constraint: with an AOI layout (aoi_layout or the module
    AOI_LAYOUT set by ATCLabApp), the trial geometry (OOP, speeds, TTMS,
    bearing) is re-drawn until no two padded AOIs overlap at any time in the
    response window [0, deadline] (AOI_SEPARATED_PAIRS) and both aircraft and
    their data blocks stay wholly on the screen, so that the callsign and speed
    can always be read (aircraft_on_screen). DOMS, conflict status
    and the aid label are drawn first and kept, so their distributions (and the
    staircase) are unchanged; the number of re-draws is logged (aoi_rejections).
    """
    y_dim = x_dim * aspect_ratio
    cx = 0.5 * x_dim
    cy = 0.5 * y_dim
    
    # Draw PM trial if PM proportion > 0 supplied
    pm_prop = max(0.0, min(1.0, float(pm_prop)))
    is_PM = (random.random() < pm_prop) if pm_prop > 0 else False

    # Conflict vs nonconflict: scheduled (exact half/half per part) when provided,
    # otherwise a 50:50 draw.
    if is_conflict_target is None:
        is_conflict_target = (random.random() < 0.5)
    is_conflict_target = bool(is_conflict_target)

    # --- Optional staircase override of doms ---
    low_lo, low_hi = float(doms_low_bounds[0]), float(doms_low_bounds[1])
    high_lo, high_hi = float(doms_high_bounds[0]), float(doms_high_bounds[1])

    # Defaults come from args
    mu_low = float(mu_low_start)
    mu_high = float(mu_high_start)
    
    # Per-category SDs (fallback to doms_sd if not provided)
    sd_low  = float(doms_sd if doms_sd_low  is None else doms_sd_low)
    sd_high = float(doms_sd if doms_sd_high is None else doms_sd_high)

    stair_gap_nm = None
    stair_step_nm = None
    stair_update_idx = None

    if staircase is not None and staircase.on:
        mu_low, mu_high = staircase.means_from_gap(mid=5.0)
        stair_gap_nm = float(staircase.gap_nm)
        stair_step_nm = staircase.current_step_down()
        stair_update_idx = int(staircase.n_updates) 

    # Clamp means to their valid sides to keep truncation mild
    mu_low = clamp(mu_low, low_lo, low_hi)
    mu_high = clamp(mu_high, high_lo, high_hi)

    # Clamp SDs to something sane to avoid 0/negative
    sd_low  = max(1e-6, float(sd_low))
    sd_high = max(1e-6, float(sd_high))

    # Sample DOMS from truncated normals
    if is_conflict_target:
        doms = truncnorm_sample(mu_low, sd_low, lo=low_lo, hi=low_hi)
        sd_used = sd_low
    else:
        doms = truncnorm_sample(mu_high, sd_high, lo=high_lo, hi=high_hi)
        sd_used = sd_high

    doms = round(float(doms), 2)

    if doms == DOMS_THRESHOLD_NM:
        if is_conflict_target:
            doms = DOMS_THRESHOLD_NM - 0.01
        else:
            doms = DOMS_THRESHOLD_NM + 0.01

    conflict_status = "conflict" if doms < DOMS_THRESHOLD_NM else "nonconflict"
    is_conflict = (conflict_status == "conflict")
    
    automation = None
    auto_delay = 0.0
    auto_fail_prop = None
    auto_fail = None
    
    if AUTOMATION_ON:
        if aid_correct is None:
            automation = make_automation_label(is_conflict, acc=AUTOMATION_ACC)
        else:
            automation = automation_label_for(is_conflict, bool(aid_correct))
        auto_delay = AUTOMATION_DELAY_SEC
        auto_fail_prop = 1 - AUTOMATION_ACC
        true_lbl = "CONFLICT" if is_conflict else "NON-CONF"
        auto_fail = (str(automation).upper() != true_lbl)

    # Callsigns per trial with constraints for PM targets:
    # - If PM trial: exactly one callsign must be ABA-style (L1==L3), other must be non-PM (all distinct letters).
    # - If non-PM trial: both callsigns must be non-PM (all distinct letters).
    # (Drawn before the geometry so the AOI constraint can use the real data-block size.)
    pm_aircraft = random.choice([1, 2]) if is_PM else None

    def draw_cs(required_pm: bool) -> str:
        # If user provides a pool, we can't guarantee letter-structure constraints.
        # So only enforce constraints when callsigns is None.
        if callsigns:
            return sample_callsign(callsigns)

        for _ in range(20000):
            cs = sample_callsign_constrained(required_pm)
            if not enforce_unique_callsigns or used_callsigns is None:
                return cs
            if cs not in used_callsigns:
                used_callsigns.add(cs)
                return cs
        # fallback
        return sample_callsign_constrained(required_pm)

    if is_PM:
        # One PM-pattern callsign, one non-PM callsign
        if pm_aircraft == 1:
            c1 = draw_cs(required_pm=True)
            c2 = draw_cs(required_pm=False)
        else:
            c1 = draw_cs(required_pm=False)
            c2 = draw_cs(required_pm=True)
    else:
        c1 = draw_cs(required_pm=False)
        c2 = draw_cs(required_pm=False)

    # ensure within-trial different callsigns
    tries = 0
    while c2 == c1 and tries < 5000:
        c2 = draw_cs(required_pm=bool(is_PM and pm_aircraft == 2))
        tries += 1

    # Separations
    min_sep = doms * GEOM_SCALE
    guide_min_sep = DOMS_THRESHOLD_NM * GEOM_SCALE

    layout = aoi_layout if aoi_layout is not None else AOI_LAYOUT
    rejections = 0
    for _attempt in range(int(AOI_MAX_GEOMETRY_ATTEMPTS)):
        trial = _sample_trial_geometry(
            x_dim=x_dim, y_dim=y_dim, cx=cx, cy=cy, doms=doms, angle_deg=angle_deg,
            speed_range=speed_range, ttms_range=ttms_range,
        )
        trial.update(
            ac1_fl=float(flight_level), ac2_fl=float(flight_level),
            callsign1=c1, callsign2=c2,
            conflict_status=conflict_status, is_conflict=is_conflict,
            min_sep=min_sep, guide_min_sep=guide_min_sep, deadline=float(default_deadline),
            doms_nm=float(doms), angle=float(angle_deg),
            is_PM=bool(is_PM), pm_prop=float(pm_prop) if pm_prop > 0 else None,
            automation=automation, auto_delay=auto_delay, auto_fail_prop=auto_fail_prop, auto_fail=auto_fail,
            stair_gap_nm=stair_gap_nm, stair_step_nm=stair_step_nm,
            doms_mu_low=mu_low, doms_mu_high=mu_high, doms_sd_low=sd_low, doms_sd_high=sd_high,
            doms_sd=sd_used, stair_update_idx=stair_update_idx,
        )
        spec = TrialSpec(**trial)
        if layout is None:
            return spec
        spec.aois = compute_trial_aois(spec, layout)
        spec.aoi_rejections = rejections
        if not enforce_aoi_separation or (aois_separated(spec.aois, spec.deadline)
                                          and aircraft_on_screen(spec.aois, layout.pad_px, spec.deadline)):
            return spec
        rejections += 1
    raise RuntimeError(f"No trial geometry with separated AOIs and aircraft on the screen in {AOI_MAX_GEOMETRY_ATTEMPTS} attempts "
                       f"(screen {SCREEN_WIDTH}x{SCREEN_HEIGHT}, AOI pad {layout.pad_px:.1f} px).")


def _sample_trial_geometry(*, x_dim, y_dim, cx, cy, doms, angle_deg, speed_range, ttms_range) -> Dict[str, Any]:
    """OOP, speeds, TTMS and bearing for a fixed DOMS (Lindsay ATC math); positions in px."""
    # 50:50 draw for OOP (instead of alternating 1,2,...)
    OOP = 1 if (random.random() < 0.5) else 2

    # Speeds and TTMS (integers like R sample(a:b))
    ac1_speed = random.randint(int(speed_range[0]), int(speed_range[1]))
    ac2_speed = random.randint(int(speed_range[0]), int(speed_range[1]))
    ttms = random.randint(int(ttms_range[0]), int(ttms_range[1]))

    # Convert to NM/sec
    v1m_sec = ac1_speed / 3600.0
    v2m_sec = ac2_speed / 3600.0

    # Angle radians
    rad = degtorad(angle_deg)

    # Lindsay ATC math
    A = v1m_sec*v1m_sec + v2m_sec*v2m_sec - 2.0*v1m_sec*v2m_sec*math.cos(rad)
    Y = v1m_sec*v2m_sec*math.sin(rad)
    W = v2m_sec - v1m_sec*math.cos(rad)

    if Y == 0.0:
        raise ValueError("Y computed as 0 (angle likely 0 or 180). Choose different angle_deg.")

    absM = doms * math.sqrt(A) / Y
    M = (-1.0 if OOP == 1 else 1.0) * absM

    TCOP1 = ttms - (v2m_sec * M * W) / A
    TCOP2 = TCOP1 + M

    dist1 = TCOP1 * v1m_sec
    dist2 = TCOP2 * v2m_sec

    # Bearing angles
    theta1 = degtorad(random.randint(0, 360))
    theta2 = theta1 + degtorad(angle_deg)

    # Raw starting positions (R-space)
    raw_x1 = cx + math.cos(theta1) * dist1
    raw_y1 = cy + math.sin(theta1) * dist1
    raw_x2 = cx + math.cos(theta2) * dist2
    raw_y2 = cy + math.sin(theta2) * dist2

    # Route endpoints on screen diagonal (R-space)
    screen_diag_radius = 0.5 * math.sqrt(x_dim*x_dim + y_dim*y_dim)

    x1start = cx + math.cos(theta1) * screen_diag_radius
    y1start = cy + math.sin(theta1) * screen_diag_radius
    x1end   = x_dim - x1start
    y1end   = y_dim - y1start

    x2start = cx + math.cos(theta2) * screen_diag_radius
    y2start = cy + math.sin(theta2) * screen_diag_radius
    x2end   = x_dim - x2start
    y2end   = y_dim - y2start

    # ---- Scale route endpoints about centre (match aircraft scaling) ----
    def scale_about_center(x, y):
        return (cx + (x - cx) * GEOM_SCALE,
                cy + (y - cy) * GEOM_SCALE)

    x1start, y1start = scale_about_center(x1start, y1start)
    x1end,   y1end   = scale_about_center(x1end,   y1end)

    x2start, y2start = scale_about_center(x2start, y2start)
    x2end,   y2end   = scale_about_center(x2end,   y2end)

    # Raw velocities (NM/sec)
    raw_v1x = v1m_sec * math.cos(theta1)
    raw_v1y = v1m_sec * math.sin(theta1)
    raw_v2x = v2m_sec * math.cos(theta2)
    raw_v2y = v2m_sec * math.sin(theta2)

    # Apply GEOM_SCALE transform about centre
    dx1, dy1 = raw_x1 - cx, raw_y1 - cy
    dx2, dy2 = raw_x2 - cx, raw_y2 - cy

    pos1_start_x = cx + dx1 * GEOM_SCALE
    pos1_start_y = cy + dy1 * GEOM_SCALE
    pos2_start_x = cx + dx2 * GEOM_SCALE
    pos2_start_y = cy + dy2 * GEOM_SCALE

    vel1_x = raw_v1x * GEOM_SCALE
    vel1_y = raw_v1y * GEOM_SCALE
    vel2_x = raw_v2x * GEOM_SCALE
    vel2_y = raw_v2y * GEOM_SCALE

    # ---- Ensure velocities point toward centre (robust) ----
    to_cx1 = cx - pos1_start_x
    to_cy1 = cy - pos1_start_y
    to_cx2 = cx - pos2_start_x
    to_cy2 = cy - pos2_start_y

    dot1 = vel1_x * to_cx1 + vel1_y * to_cy1
    dot2 = vel2_x * to_cx2 + vel2_y * to_cy2

    if dot1 <= 0.0:
        vel1_x = -vel1_x
        vel1_y = -vel1_y
    if dot2 <= 0.0:
        vel2_x = -vel2_x
        vel2_y = -vel2_y

    return dict(
        pos1_start_x=pos1_start_x, pos1_start_y=pos1_start_y, vel1_x=vel1_x, vel1_y=vel1_y,
        pos2_start_x=pos2_start_x, pos2_start_y=pos2_start_y, vel2_x=vel2_x, vel2_y=vel2_y,
        route1_start_x=x1start, route1_start_y=y1start, route1_end_x=x1end, route1_end_y=y1end,
        route2_start_x=x2start, route2_start_y=y2start, route2_end_x=x2end, route2_end_y=y2end,
        ac1_speed=float(ac1_speed), ac2_speed=float(ac2_speed),
        OOP=int(OOP), TCOP1=float(TCOP1), TCOP2=float(TCOP2), ttms=float(ttms),
        theta1=float(theta1), theta2=float(theta2),
    )


# ---------------------------- Drawing helpers ----------------------------

def draw_text(screen, font, text, color, center, antialias=True):
    surf = font.render(text, antialias, color)
    rect = surf.get_rect(center=center)
    screen.blit(surf, rect)


def compute_positions_at_time(trial: "TrialSpec", t: float) -> Dict[str, Any]:
    """Compute aircraft positions at time t seconds from trial start."""
    return {
        "t": t,
        "p1": (
            int(round(float(trial.pos1_start_x) + float(trial.vel1_x) * t)),
            int(round(float(trial.pos1_start_y) + float(trial.vel1_y) * t)),
        ),
        "p2": (
            int(round(float(trial.pos2_start_x) + float(trial.vel2_x) * t)),
            int(round(float(trial.pos2_start_y) + float(trial.vel2_y) * t)),
        ),
    }


def compute_cpa(trial: "TrialSpec", max_t: Optional[float] = None) -> Dict[str, Any]:
    """
    Compute time of closest point of approach in seconds using screen coordinates.
    If max_t is provided, clamp CPA time into [0, max_t].
    """
    x1 = float(trial.pos1_start_x)
    y1 = float(trial.pos1_start_y)
    x2 = float(trial.pos2_start_x)
    y2 = float(trial.pos2_start_y)

    vx1 = float(trial.vel1_x)
    vy1 = float(trial.vel1_y)
    vx2 = float(trial.vel2_x)
    vy2 = float(trial.vel2_y)

    rx = x2 - x1
    ry = y2 - y1
    rvx = vx2 - vx1
    rvy = vy2 - vy1

    rv2 = rvx * rvx + rvy * rvy
    if rv2 <= 1e-12:
        t_cpa = 0.0
    else:
        t_cpa = -(rx * rvx + ry * rvy) / rv2

    if max_t is None:
        t_cpa = max(0.0, t_cpa)
    else:
        t_cpa = max(0.0, min(float(max_t), t_cpa))

    pos = compute_positions_at_time(trial, t_cpa)
    return {
        "t_cpa": t_cpa,
        "p1": pos["p1"],
        "p2": pos["p2"],
    }


def draw_guide_cross(screen, center_x, center_y, min_sep,
                     color=GUIDE_COLOR, thickness=1, tick_len=8):
    """
    Draw a guide cross whose horizontal arm length from the centre = min_sep
    and vertical arm length from the centre = 2 * min_sep.
    """
    tick_len = ui(tick_len)
    h_half = min_sep
    v_half = min_sep * 2

    pygame.draw.line(
        screen,
        color,
        (center_x - h_half, center_y),
        (center_x + h_half, center_y),
        thickness,
    )

    pygame.draw.line(
        screen,
        color,
        (center_x, center_y - v_half),
        (center_x, center_y + v_half),
        thickness,
    )

    h_segment = h_half / 5.0
    for i in range(1, 5):
        offset = h_segment * i
        x_left = center_x - offset
        x_right = center_x + offset

        pygame.draw.line(
            screen,
            color,
            (x_left, center_y - tick_len / 2.0),
            (x_left, center_y + tick_len / 2.0),
            1,
        )
        pygame.draw.line(
            screen,
            color,
            (x_right, center_y - tick_len / 2.0),
            (x_right, center_y + tick_len / 2.0),
            1,
        )

    long_tick = tick_len * 2.0
    for x_end in (center_x - h_half, center_x + h_half):
        pygame.draw.line(
            screen,
            color,
            (x_end, center_y - long_tick / 2.0),
            (x_end, center_y + long_tick / 2.0),
            1,
        )

    v_segment = v_half / 10.0
    for i in range(1, 10):
        offset = v_segment * i
        y_up = center_y - offset
        y_down = center_y + offset

        pygame.draw.line(
            screen,
            color,
            (center_x - tick_len / 2.0, y_up),
            (center_x + tick_len / 2.0, y_up),
            1,
        )
        pygame.draw.line(
            screen,
            color,
            (center_x - tick_len / 2.0, y_down),
            (center_x + tick_len / 2.0, y_down),
            1,
        )

    for y_end in (center_y - v_half, center_y + v_half):
        pygame.draw.line(
            screen,
            color,
            (center_x - long_tick / 2.0, y_end),
            (center_x + long_tick / 2.0, y_end),
            1,
        )


def draw_doms_marker_and_label(
    screen,
    font,
    *,
    trial: TrialSpec,
    guide_x: float,
    guide_y: float,
    guide_min_sep: float,
    doms_px: float,
    doms_nm: float,
    color=TEXT_COLOR,
    line_color=(255, 255, 255),
):
    """
    Draw the realised DOMS in two places:

    1. A horizontal reference line under the guide cross right arm
    2. The realised minimum-separation segment at the actual point of
       closest approach between the two aircraft trajectories
    """

    # =========================================================
    # 1) DOMS reference line under the guide cross
    # =========================================================
    gap_below_arm = ui(14)
    line_y = int(guide_y + gap_below_arm)

    x0 = int(guide_x)
    x1 = int(guide_x + doms_px)

    if x1 <= x0:
        x1 = x0 + 1

    line_w = max(1, ui(2))
    tick_w = max(1, ui(1))
    tick_h = ui(8)

    pygame.draw.line(screen, line_color, (x0, line_y), (x1, line_y), line_w)

    pygame.draw.line(
        screen, line_color,
        (x0, int(line_y - tick_h / 2)),
        (x0, int(line_y + tick_h / 2)),
        tick_w,
    )

    pygame.draw.line(
        screen, line_color,
        (x1, int(line_y - tick_h / 2)),
        (x1, int(line_y + tick_h / 2)),
        tick_w,
    )

    # =========================================================
    # 2) Realised DOMS segment at point of minimum separation
    # =========================================================
    p1x0 = float(trial.pos1_start_x)
    p1y0 = float(trial.pos1_start_y)
    p2x0 = float(trial.pos2_start_x)
    p2y0 = float(trial.pos2_start_y)

    v1x = float(trial.vel1_x)
    v1y = float(trial.vel1_y)
    v2x = float(trial.vel2_x)
    v2y = float(trial.vel2_y)

    # Relative motion: aircraft 2 relative to aircraft 1
    rx = p2x0 - p1x0
    ry = p2y0 - p1y0
    vx = v2x - v1x
    vy = v2y - v1y

    vv = vx * vx + vy * vy

    if vv > 1e-12:
        t_min = - (rx * vx + ry * vy) / vv
    else:
        t_min = 0.0

    t_min = max(0.0, t_min)

    p1_min_x = p1x0 + v1x * t_min
    p1_min_y = p1y0 + v1y * t_min
    p2_min_x = p2x0 + v2x * t_min
    p2_min_y = p2y0 + v2y * t_min

    # Draw the realised DOMS segment
    pygame.draw.line(
        screen,
        line_color,
        (int(p1_min_x), int(p1_min_y)),
        (int(p2_min_x), int(p2_min_y)),
        max(1, ui(2)),
    )

    # Hollow circles at each end, matching aircraft radius/appearance
    aircraft_outline_w = max(1, ui(1))
    pygame.draw.circle(
        screen,
        line_color,
        (int(p1_min_x), int(p1_min_y)),
        CIRCLE_RADIUS,
        aircraft_outline_w,
    )
    pygame.draw.circle(
        screen,
        line_color,
        (int(p2_min_x), int(p2_min_y)),
        CIRCLE_RADIUS,
        aircraft_outline_w,
    )

    # =========================================================
    # 3) DOMS label under the guide cross
    # =========================================================
    guide_bottom_y = int(guide_y + 2 * guide_min_sep)

    label = f"DOMS: {doms_nm:.2f} nm ({doms_px:.1f} px)"
    label_surf = font.render(label, True, color)

    # shift right so it does not hug the left edge
    label_x = int(guide_x + ui(40))

    label_rect = label_surf.get_rect(
        midtop=(label_x, guide_bottom_y + ui(10))
    )

    screen.blit(label_surf, label_rect)

    return {
        "line_start": (x0, line_y),
        "line_end": (x1, line_y),
        "label_rect": label_rect,
        "closest_seg_start": (p1_min_x, p1_min_y),
        "closest_seg_end": (p2_min_x, p2_min_y),
        "closest_t": t_min,
    }
    
    
def draw_fixation_cross(screen,
                        center,
                        color=FIX_COLOR,
                        size: Optional[int] = None,
                        thickness: Optional[int] = None):
    # IMPORTANT: defaults must be evaluated at call time, not definition time
    if size is None:
        size = FIX_SIZE
    if thickness is None:
        thickness = FIX_THICKNESS

    cx, cy = int(center[0]), int(center[1])
    pygame.draw.line(screen, color, (cx - size, cy), (cx + size, cy), thickness)
    pygame.draw.line(screen, color, (cx, cy - size), (cx, cy + size), thickness)


# ---------------- Data blocks, aid banner, HUD: shared layout -------------
# Drawing and the AOI geometry use the same layout functions, so the logged
# AOIs match what is on screen.

def info_box_layout(font, lines: List[str], top_left, *, padding: Optional[int] = None,
                    gap: Optional[int] = None):
    """Rect of a left-justified data block and the top-left of each line."""
    padding = max(1, ui(INFO_PADDING_BASE)) if padding is None else int(padding)
    gap = max(1, ui(INFO_LINE_GAP_BASE)) if gap is None else int(gap)
    sizes = [font.size(str(line)) for line in lines]
    width = max(w for w, _ in sizes)
    height = sum(h for _, h in sizes) + gap * (len(lines) - 1)
    rect = pygame.Rect(int(top_left[0]), int(top_left[1]), int(width + 2 * padding), int(height + 2 * padding))
    y = rect.top + padding
    positions = []
    for _, h in sizes:
        positions.append((rect.left + padding, y))
        y += h + gap
    return rect, positions


def info_box_lines(callsign, speed_text, auto_text=None) -> List[str]:
    lines = [str(callsign), "B737", str(speed_text)]
    if auto_text is not None:
        lines.append(str(auto_text))
    return lines


def draw_info_box(screen, font, callsign, speed_text, top_left,
                  auto_text=None, padding=None, fg=None, gap=None):
    """
    Draw left-justified lines (one grey, original wording):
      callsign
      'B737'
      speed_text
      [optional] auto_text
    """
    fg = INFOBOX_COLOR if fg is None else fg
    lines = info_box_lines(callsign, speed_text, auto_text)
    rect, positions = info_box_layout(font, lines, top_left, padding=padding, gap=gap)
    for line, pos in zip(lines, positions):
        screen.blit(font.render(line, True, fg), pos)
    return rect


def speed_labels(trial) -> tuple:
    fl1, fl2 = int(trial.ac1_fl), int(trial.ac2_fl)
    return f"{fl1}>{fl1} {trial.ac1_speed:.0f}", f"{fl2}>{fl2} {trial.ac2_speed:.0f}"


def info_box_offset() -> float:
    """Diagonal offset (px) of a data block's top-left from its aircraft (up-right)."""
    return ui(INFO_BOX_OFFSET_BASE) / math.sqrt(2.0)


def aid_banner_rects(small_font, big_font, label: str, y: int):
    """Rects of 'AID JUDGES:' and the label line of the top-centre banner."""
    w1, h1 = small_font.size("AID JUDGES:")
    rect1 = pygame.Rect(0, 0, w1, h1)
    rect1.midtop = (SCREEN_WIDTH // 2, int(y))
    w2, h2 = big_font.size(str(label))
    rect2 = pygame.Rect(0, 0, w2, h2)
    rect2.midtop = (SCREEN_WIDTH // 2, rect1.bottom + max(1, ui(AID_LINE_GAP_BASE)))
    return rect1, rect2


def draw_aid_banner_top_center(screen,
                              small_font,
                              big_font,
                              label: str,
                              y: Optional[int] = None,
                              fg=None):
    """
    Draw the centred banner at the top (one grey for every label):
      small:  'AID JUDGES:'
      large:  CONFLICT / NON-CONF / ########
    Returns the bottom y of the label line.
    """
    fg = AID_TEXT_COLOR if fg is None else fg
    y = ui(AID_BANNER_Y_BASE) if y is None else int(y)
    rect1, rect2 = aid_banner_rects(small_font, big_font, label, y)
    screen.blit(small_font.render("AID JUDGES:", True, fg), rect1)
    screen.blit(big_font.render(str(label), True, fg), rect2)
    return rect2.bottom


def hud_rects(font, trial_text: str, timer_text: str):
    pad = ui(HUD_CORNER_PAD_BASE)
    tw, th = font.size(timer_text)
    timer_rect = pygame.Rect(pad, pad, tw, th)
    hw, hh = font.size(trial_text)
    header_rect = pygame.Rect(0, 0, hw, hh)
    header_rect.topright = (SCREEN_WIDTH - pad, pad)
    return timer_rect, header_rect


def draw_hud(screen, font, trial_text: str, timer_text: str, color=None):
    """Trial counter (top right) and countdown timer (top left)."""
    if font is None:          # headless test harnesses pass no fonts
        return None, None
    color = TEXT_COLOR if color is None else color
    timer_rect, header_rect = hud_rects(font, trial_text, timer_text)
    screen.blit(font.render(trial_text, True, color), header_rect)
    screen.blit(font.render(timer_text, True, color), timer_rect)
    return timer_rect, header_rect


def hud_texts(trial_idx: int, total_trials: int, remaining_s: float):
    return f"Trial {trial_idx + 1}/{total_trials}", f"{max(0.0, remaining_s):4.1f}s"


# ---------------- Areas of interest ----------------------------------------

def current_px_per_deg() -> float:
    return pixels_per_degree(SCREEN_WIDTH, SCREEN_WIDTH_CM, VIEW_DISTANCE_CM)


@dataclass
class AOILayout:
    """Fonts and padding needed to compute AOIs (set by ATCLabApp; see configure_aoi_layout)."""
    info_font: Any
    aid_label_font: Any
    aid_font: Any
    hud_font: Any
    pad_px: float
    px_per_deg: float


AOI_LAYOUT: Optional[AOILayout] = None


def configure_aoi_layout(info_font, aid_label_font, aid_font, hud_font) -> AOILayout:
    """Set the module AOI layout from the task fonts and the current screen geometry."""
    global AOI_LAYOUT
    ppd = current_px_per_deg()
    AOI_LAYOUT = AOILayout(info_font, aid_label_font, aid_font, hud_font, AOI_PAD_DEG * ppd, ppd)
    return AOI_LAYOUT


def _pad(rect, pad: float) -> tuple:
    x, y, w, h = rect
    return (x - pad, y - pad, w + 2 * pad, h + 2 * pad)


def _union(*rects) -> tuple:
    x0 = min(r[0] for r in rects)
    y0 = min(r[1] for r in rects)
    x1 = max(r[0] + r[2] for r in rects)
    y1 = max(r[1] + r[3] for r in rects)
    return (x0, y0, x1 - x0, y1 - y0)


def aid_aoi_rect(layout: AOILayout) -> tuple:
    """Unpadded AID AOI: the banner for the widest of CONFLICT / NON-CONF / ######## (same every trial)."""
    rects = []
    for label in AID_LABELS + (MASKED_AID_BANNER_TEXT,):
        r1, r2 = aid_banner_rects(layout.aid_label_font, layout.aid_font, label, ui(AID_BANNER_Y_BASE))
        rects += [tuple(r1), tuple(r2)]
    return _union(*rects)


def timer_aoi_rect(layout: AOILayout) -> tuple:
    """Unpadded TIMER AOI: the countdown text at its widest ('10.0s')."""
    timer_rect, _ = hud_rects(layout.hud_font, "Trial 1/1", f"{DEADLINE_SEC:4.1f}s")
    return tuple(timer_rect)


def progress_aoi_rect(layout: AOILayout) -> tuple:
    """Unpadded PROGRESS AOI: the trial counter at its widest, for the longest part (same every trial)."""
    n = max(CALIBRATION_N_TRIALS, PART_N_TRIALS)
    _, header_rect = hud_rects(layout.hud_font, f"Trial {n}/{n}", "")
    return tuple(header_rect)


def guide_cross_center(guide_min_sep: float) -> tuple:
    """Centre of the distance guide cross (left edge, mid-height), whole px."""
    return int(GUIDE_MARGIN + guide_min_sep), SCREEN_HEIGHT // 2


def guide_aoi_rect() -> tuple:
    """Unpadded GUIDE AOI: the whole guide cross, 10 nm wide x 20 nm tall."""
    sep = DOMS_THRESHOLD_NM * GEOM_SCALE
    cx, cy = guide_cross_center(sep)
    return (cx - sep, cy - 2 * sep, 2 * sep, 4 * sep)


def static_aoi_rects(layout: AOILayout) -> Dict[str, tuple]:
    """Unpadded AOIs that never move: {name: (x, y, w, h)}."""
    return {"AID": aid_aoi_rect(layout), "TIMER": timer_aoi_rect(layout),
            "PROGRESS": progress_aoi_rect(layout), "GUIDE": guide_aoi_rect()}


def calibration_area_proportion(layout: Optional[AOILayout] = None) -> tuple:
    """(x, y) for the EyeLink calibration_area_proportion / validation_area_proportion.

    Per axis, the smallest multiple of 0.01 whose outer targets, centred on the screen, reach
    the centre of every fixed AOI, capped (to 0.01, rounding down) so they stay
    CALIBRATION_EDGE_MARGIN_DEG inside the screen edge, and never below the EyeLink default.
    The aircraft fly inside this area. Without an AOI layout: the EyeLink default.
    """
    layout = AOI_LAYOUT if layout is None else layout
    if layout is None:
        return CALIBRATION_AREA_DEFAULT
    rects = static_aoi_rects(layout).values()
    margin = CALIBRATION_EDGE_MARGIN_DEG * layout.px_per_deg
    area = []
    for axis, size in enumerate((SCREEN_WIDTH, SCREEN_HEIGHT)):
        half = size / 2.0
        reach = max(abs(r[axis] + r[axis + 2] / 2.0 - half) for r in rects)
        need = math.ceil(round(reach / half * 100.0, 6)) / 100.0
        cap = math.floor(round((half - margin) / half * 100.0, 6)) / 100.0
        area.append(max(CALIBRATION_AREA_DEFAULT[axis], min(need, cap)))
    return tuple(area)


def aircraft_aoi_rect(x: float, y: float, box_size, offset: float) -> tuple:
    """Unpadded aircraft AOI: aircraft symbol + leader line + data block (data block up-right)."""
    r = float(CIRCLE_RADIUS)
    bw, bh = box_size
    circle = (x - r, y - r, 2 * r, 2 * r)
    box = (x + offset, y - offset, float(bw), float(bh))
    return _union(circle, box)       # the leader line lies between the two


def compute_trial_aois(trial, layout: Optional[AOILayout] = None) -> Optional[Dict[str, tuple]]:
    """Padded AOIs at stimulus onset: {name: (x, y, w, h, vx, vy)}, px and px/s.

    AID, TIMER, PROGRESS and GUIDE are static; AC1/AC2 move with their aircraft,
    so the AOI at time t after onset is (x + vx*t, y + vy*t, w, h).
    """
    layout = AOI_LAYOUT if layout is None else layout
    if layout is None:
        return None
    pad = float(layout.pad_px)
    offset = info_box_offset()
    sp1, sp2 = speed_labels(trial)
    out = {name: _pad(rect, pad) + (0.0, 0.0) for name, rect in static_aoi_rects(layout).items()}
    for name, x, y, vx, vy, cs, sp in (
        ("AC1", trial.pos1_start_x, trial.pos1_start_y, trial.vel1_x, trial.vel1_y, trial.callsign1, sp1),
        ("AC2", trial.pos2_start_x, trial.pos2_start_y, trial.vel2_x, trial.vel2_y, trial.callsign2, sp2),
    ):
        rect, _ = info_box_layout(layout.info_font, info_box_lines(cs, sp), (0, 0))
        out[name] = _pad(aircraft_aoi_rect(float(x), float(y), rect.size, offset), pad) + (float(vx), float(vy))
    return out


def _axis_overlap_interval(d0: float, dv: float, lo: float, hi: float):
    """Times t with lo < d0 + dv*t < hi (open interval), as (t_lo, t_hi) or None."""
    if dv == 0.0:
        return (-math.inf, math.inf) if lo < d0 < hi else None
    a, b = (lo - d0) / dv, (hi - d0) / dv
    return (min(a, b), max(a, b))


def moving_rects_overlap(a, b, t0: float, t1: float) -> bool:
    """Do two linearly moving rects (x, y, w, h, vx, vy) overlap at any t in [t0, t1]?"""
    ax, ay, aw, ah, avx, avy = a
    bx, by, bw, bh, bvx, bvy = b
    ix = _axis_overlap_interval(bx - ax, bvx - avx, -bw, aw)
    iy = _axis_overlap_interval(by - ay, bvy - avy, -bh, ah)
    if ix is None or iy is None:
        return False
    lo = max(ix[0], iy[0], t0)
    hi = min(ix[1], iy[1], t1)
    return lo < hi or (lo == hi and ix[0] < lo < ix[1] and iy[0] < lo < iy[1])


def aois_separated(aois: Dict[str, tuple], deadline: float) -> bool:
    """No two padded AOIs overlap at any time in the response window [0, deadline]."""
    return not any(moving_rects_overlap(aois[p], aois[q], 0.0, float(deadline)) for p, q in AOI_SEPARATED_PAIRS)


def aircraft_on_screen(aois: Dict[str, tuple], pad_px: float, deadline: float) -> bool:
    """Both aircraft with their data blocks (the AOIs without padding) are wholly on the screen
    over [0, deadline]. They move in straight lines, so the two ends are enough."""
    for name in ("AC1", "AC2"):
        x, y, w, h, vx, vy = aois[name]
        for t in (0.0, float(deadline)):
            left, top = x + pad_px + vx * t, y + pad_px + vy * t
            if (left < 0 or top < 0 or left + w - 2 * pad_px > SCREEN_WIDTH
                    or top + h - 2 * pad_px > SCREEN_HEIGHT):
                return False
    return True


def aoi_result_fields(trial) -> Dict[str, Any]:
    """Screen geometry and AOI columns for the trial CSV (blank without an AOI layout)."""
    layout = AOI_LAYOUT
    out: Dict[str, Any] = {
        "screen_width_px": SCREEN_WIDTH, "screen_height_px": SCREEN_HEIGHT,
        "screen_width_cm": SCREEN_WIDTH_CM, "view_distance_cm": VIEW_DISTANCE_CM,
        "px_per_deg": round(current_px_per_deg(), 4), "aoi_pad_deg": AOI_PAD_DEG,
        "aoi_pad_px": "" if layout is None else round(layout.pad_px, 4),
        "aoi_rejections": "" if trial.aoi_rejections is None else int(trial.aoi_rejections),
    }
    aois = trial.aois if trial.aois is not None else compute_trial_aois(trial)
    for name in AOI_NAMES:
        vals = aois.get(name) if aois else None
        for part, v in zip(("x", "y", "w", "h", "vx", "vy"), vals or ("",) * 6):
            out[f"aoi_{name.lower()}_{part}"] = "" if v == "" else round(float(v), 4)
    return out


def draw_aoi_overlay(screen, trial, elapsed: float, font=None):
    """--show-aois (development only): outline the padded AOIs at their current positions."""
    aois = trial.aois if trial.aois is not None else compute_trial_aois(trial)
    if not aois:
        return
    for name, (x, y, w, h, vx, vy) in aois.items():
        rect = pygame.Rect(int(round(x + vx * elapsed)), int(round(y + vy * elapsed)), int(round(w)), int(round(h)))
        pygame.draw.rect(screen, AOI_DEBUG_COLOR, rect, max(1, ui(2)))
        if font is not None:
            # Bottom-left corner, kept on screen: the AOIs at the edges run past it.
            label = font.render(name, True, AOI_DEBUG_COLOR)
            screen.blit(label, (max(rect.left, 0) + 5, rect.bottom - label.get_height() - 2))


# ---------------- Screens: background, fixation, trial --------------------

def draw_task_background(screen, trial: Optional[TrialSpec] = None, *, routes: bool = True,
                         border_color=None):
    """Background, radar disc, optional route lines and the guide cross (scale bar)."""
    screen.fill(BG_COLOR)
    cx, cy = SCREEN_WIDTH / 2, SCREEN_HEIGHT / 2
    pygame.draw.circle(screen, BG_CIRCLE_COLOR, (int(cx), int(cy)), SCREEN_HEIGHT // 2, 0)
    if routes and trial is not None:
        for sx, sy, ex, ey in ((trial.route1_start_x, trial.route1_start_y, trial.route1_end_x, trial.route1_end_y),
                               (trial.route2_start_x, trial.route2_start_y, trial.route2_end_x, trial.route2_end_y)):
            pygame.draw.line(screen, ROUTE_COLOR, (int(sx), int(sy)), (int(ex), int(ey)), max(1, ui(1)))
    if border_color is not None:
        pygame.draw.rect(screen, border_color, screen.get_rect(), max(1, ui(8)))
    guide_min_sep = trial.guide_min_sep if trial is not None else DOMS_THRESHOLD_NM * GEOM_SCALE
    guide_x, guide_y = guide_cross_center(guide_min_sep)
    draw_guide_cross(screen, guide_x, guide_y, guide_min_sep)
    return guide_x, guide_y


def draw_blank_radar(screen, trial: TrialSpec, cx: float, cy: float, border_color=None):
    """Draw background radar, routes and guide cross (no aircraft)."""
    guide_x, guide_y = draw_task_background(screen, trial, routes=True, border_color=border_color)
    if SHOW_DOMS_OVERLAY:
        draw_doms_marker_and_label(
            screen,
            font=pygame.font.Font(None, max(14, ui(20))),
            trial=trial,
            guide_x=guide_x,
            guide_y=guide_y,
            guide_min_sep=trial.guide_min_sep,
            doms_px=trial.min_sep,
            doms_nm=trial.doms_nm,
            color=TEXT_COLOR,
            line_color=TEXT_COLOR,
        )


def draw_fixation_frame(screen, hud_font=None, hud: Optional[tuple] = None):
    """Pre-trial fixation: same disc, guide cross and HUD as the trial screen, plus the cross."""
    draw_task_background(screen, None, routes=False)
    if hud_font is not None and hud is not None:
        draw_hud(screen, hud_font, *hud)
    draw_fixation_cross(screen, (SCREEN_WIDTH // 2, SCREEN_HEIGHT // 2), size=FIX_SIZE, thickness=FIX_THICKNESS)


def draw_feedback_frame(screen, font, feedback_font, msg: Optional[str], hud: Optional[tuple] = None):
    """Feedback (or blank 'Press any key') on the same disc / HUD; one grey for every outcome."""
    draw_task_background(screen, None, routes=False)
    if hud is not None:
        draw_hud(screen, font, *hud)
    prompt = "Press any key to continue"
    if msg is None:
        draw_text(screen, font, prompt, TEXT_COLOR, (SCREEN_WIDTH // 2, SCREEN_HEIGHT // 2))
        return
    msg_h = feedback_font.get_linesize()
    prompt_h = font.get_linesize()
    gap = int(max(6, 0.6 * prompt_h))
    top_y = (SCREEN_HEIGHT - (msg_h + gap + prompt_h)) // 2
    draw_text(screen, feedback_font, msg, CORRECT_COLOR, (SCREEN_WIDTH // 2, top_y + msg_h // 2))
    draw_text(screen, font, prompt, TEXT_COLOR, (SCREEN_WIDTH // 2, top_y + msg_h + gap + prompt_h // 2))


def draw_trial_frame(screen, font, info_font, trial: TrialSpec, *, trial_idx: int, total_trials: int,
                     elapsed: float, aid_label_font, aid_font, show_aid: bool, show_masked_banner: bool,
                     drt_flash_on: bool = False) -> Dict[str, Any]:
    """One response-window frame: radar, aircraft, probes, data blocks, aid banner, HUD."""
    elapsed = max(0.0, float(elapsed))
    x1 = trial.pos1_start_x + trial.vel1_x * elapsed
    y1 = trial.pos1_start_y + trial.vel1_y * elapsed
    x2 = trial.pos2_start_x + trial.vel2_x * elapsed
    y2 = trial.pos2_start_y + trial.vel2_y * elapsed
    speed_label1, speed_label2 = speed_labels(trial)

    context_id = trial.context_id
    border_color = (255, 0, 0) if context_id == 1 else (0, 0, 255) if context_id == 2 else None
    guide_x, guide_y = draw_task_background(screen, trial, routes=True, border_color=border_color)
    cx, cy = SCREEN_WIDTH / 2, SCREEN_HEIGHT / 2
    if drt_flash_on:
        pygame.draw.circle(screen, FLASH_COLOR, (int(cx), int(cy)), SCREEN_HEIGHT // 2, max(1, ui(12)))
    if SHOW_DOMS_OVERLAY:
        draw_doms_marker_and_label(
            screen, info_font, trial=trial, guide_x=guide_x, guide_y=guide_y,
            guide_min_sep=trial.guide_min_sep, doms_px=trial.min_sep, doms_nm=trial.doms_nm,
            color=TEXT_COLOR, line_color=TEXT_COLOR,
        )

    line_w = max(1, ui(1))
    pygame.draw.circle(screen, AC1_CIRCLE_COLOR, (int(x1), int(y1)), CIRCLE_RADIUS, line_w)
    pygame.draw.circle(screen, AC2_CIRCLE_COLOR, (int(x2), int(y2)), CIRCLE_RADIUS, line_w)

    future_dt = 60.0
    f1 = (x1 + trial.vel1_x * future_dt, y1 + trial.vel1_y * future_dt)
    f2 = (x2 + trial.vel2_x * future_dt, y2 + trial.vel2_y * future_dt)
    pygame.draw.line(screen, AC1_CIRCLE_COLOR, (int(x1), int(y1)), (int(f1[0]), int(f1[1])), line_w)
    pygame.draw.line(screen, AC2_CIRCLE_COLOR, (int(x2), int(y2)), (int(f2[0]), int(f2[1])), line_w)
    tip_radius = max(1, ui(2))
    pygame.draw.circle(screen, PROBE_TIP_COLOR, (int(f1[0]), int(f1[1])), tip_radius, 0)
    pygame.draw.circle(screen, PROBE_TIP_COLOR, (int(f2[0]), int(f2[1])), tip_radius, 0)

    diag = info_box_offset()
    auto_label = None
    if show_aid and AUTOMATION_IN_INFOBOX:
        auto_label = str(trial.automation)
    box1_rect = draw_info_box(screen, info_font, trial.callsign1, speed_label1, (x1 + diag, y1 - diag),
                              auto_text=auto_label)
    box2_rect = draw_info_box(screen, info_font, trial.callsign2, speed_label2, (x2 + diag, y2 - diag),
                              auto_text=auto_label)

    def leader(color, circle_pos, box_rect):
        x0, y0 = circle_pos
        x1c, y1c = box_rect.topleft          # anchor to the data block's top-left corner
        vx, vy = x1c - x0, y1c - y0
        dist = math.hypot(vx, vy)
        if dist <= 1e-6:
            return
        ux, uy = vx / dist, vy / dist
        pad = ui(LEADER_PAD_BASE)
        pygame.draw.line(screen, color, (int(x0 + ux * pad), int(y0 + uy * pad)),
                         (int(x1c - ux * pad), int(y1c - uy * pad)), line_w)

    leader(AC1_CIRCLE_COLOR, (x1, y1), box1_rect)
    leader(AC2_CIRCLE_COLOR, (x2, y2), box2_rect)

    aid_bottom = None
    if show_aid:
        aid_bottom = draw_aid_banner_top_center(screen, small_font=aid_label_font, big_font=aid_font,
                                                label=str(trial.automation), y=ui(AID_BANNER_Y_BASE))
    elif show_masked_banner:
        aid_bottom = draw_aid_banner_top_center(screen, small_font=aid_label_font, big_font=aid_font,
                                                label=str(MASKED_AID_BANNER_TEXT), y=ui(MASKED_AID_BANNER_Y))

    trial_text, timer_text = hud_texts(trial_idx, total_trials, trial.deadline - elapsed)
    timer_rect, header_rect = draw_hud(screen, font, trial_text, timer_text)

    if SHOW_AOIS:
        draw_aoi_overlay(screen, trial, elapsed, font=info_font)

    return {
        "aircraft1": (int(x1), int(y1)), "aircraft2": (int(x2), int(y2)),
        "probe1": (int(f1[0]), int(f1[1])), "probe2": (int(f2[0]), int(f2[1])),
        "box1_rect": box1_rect, "box2_rect": box2_rect, "timer_rect": timer_rect,
        "header_rect": header_rect, "aid_bottom": aid_bottom, "guide_x": guide_x, "guide_y": guide_y,
    }


def draw_trial_frame_state(
    screen,
    font,
    info_font,
    trial: TrialSpec,
    *,
    trial_idx: int = 0,
    total_trials: int = 1,
    elapsed: float = 0.5,
    aid_label_font=None,
    aid_font=None,
    drt_flash_on: bool = False,
    show_automation: bool = True,
    show_masked_banner: bool = False,
) -> Dict[str, Any]:
    """
    Draw one static trial frame (screenshots, luminance checks) with the same
    drawing code as the live response loop, without events, flips or writes.
    """
    aid_label_font = info_font if aid_label_font is None else aid_label_font
    aid_font = font if aid_font is None else aid_font
    auto_delay = trial.auto_delay if trial.auto_delay is not None else 0.0
    show_aid = (bool(show_automation) and trial.automation is not None
                and float(elapsed) >= max(0.0, float(auto_delay)))
    return draw_trial_frame(screen, font, info_font, trial, trial_idx=trial_idx, total_trials=total_trials,
                            elapsed=elapsed, aid_label_font=aid_label_font, aid_font=aid_font,
                            show_aid=show_aid, show_masked_banner=bool(show_masked_banner) and not show_aid,
                            drt_flash_on=drt_flash_on)


def draw_button(screen, font, rect, label, *, enabled=True, radius=0):
    """Every button participants click: dark with a light label when enabled, faded when not."""
    if enabled:
        pygame.draw.rect(screen, BUTTON_FILL, rect, 0, border_radius=radius)
        label_col = BUTTON_LABEL
    else:
        pygame.draw.rect(screen, BUTTON_DISABLED_FILL, rect, 0, border_radius=radius)
        pygame.draw.rect(screen, BUTTON_DISABLED_EDGE, rect, max(1, ui(2)), border_radius=radius)
        label_col = BUTTON_DISABLED_LABEL
    draw_text(screen, font, label, label_col, rect.center)


def draw_instruction_line(screen, font, line, y, default_color=TEXT_COLOR):
    """
    Draw a single instruction line centred horizontally.
    (Plain: no keyword colouring)
    """
    surf = font.render(str(line), True, default_color)
    rect = surf.get_rect(midtop=(SCREEN_WIDTH // 2, int(y)))
    screen.blit(surf, rect)

TRAILING_PUNCT = ".,;:!?)]}\"'"


def question_line_segments(line, italic_words=()):
    """Split a line into [text, italic] runs, the words in italic_words (trailing punctuation aside) italic."""
    segments = [["", False]]
    for i, token in enumerate(str(line).split(" ")):
        word = token.rstrip(TRAILING_PUNCT)
        parts = [(word, True), (token[len(word):], False)] if word in italic_words else [(token, False)]
        if i:
            parts.insert(0, (" ", False))
        for text, italic in parts:
            if segments[-1][1] == italic:
                segments[-1][0] += text
            else:
                segments.append([text, italic])
    return [(text, italic) for text, italic in segments if text]


def draw_question_line(screen, font, line, y, italic_words=(), default_color=TEXT_COLOR):
    """
    draw_instruction_line with the words in italic_words in italics. An italic word
    keeps its upright width (its slant overhangs into the next space, as in real
    italics), so the line wraps and centres as it does in upright text.
    """
    segments = question_line_segments(line, italic_words)
    if not any(italic for _, italic in segments):
        draw_instruction_line(screen, font, line, y, default_color=default_color)
        return
    x = SCREEN_WIDTH // 2 - sum(font.size(text)[0] for text, _ in segments) // 2
    for text, italic in segments:
        font.italic = italic
        try:
            surf = font.render(text, True, default_color)
        finally:
            font.italic = False
        screen.blit(surf, (x, int(y)))
        x += font.size(text)[0]


def draw_centered_instruction_screen(
    screen,
    title_font,
    body_font,
    bold_font,
    title,
    lines,
    bottom=None,
):
    """
    Draw a centered instruction screen.

    If title == "", the title row is skipped entirely
    so no vertical space is reserved. With `bottom` (e.g. just above a button),
    the text is centred in the space above it instead of on the whole screen.
    """

    cx = SCREEN_WIDTH // 2
    cy = SCREEN_HEIGHT // 2 if bottom is None else int(bottom) // 2

    body_line_h = body_font.get_linesize()
    body_spacing = int(body_line_h * 1.35)

    title_line_h = title_font.get_linesize()

    has_title = bool(title.strip())

    # Compute total content height
    content_h = len(lines) * body_spacing

    if has_title:
        content_h += title_line_h + ui(30)

    y = cy - content_h // 2
    if bottom is not None:
        y = max(ui(20), y)

    # Draw title only if present
    if has_title:
        title_img = title_font.render(title, True, TEXT_COLOR)
        screen.blit(title_img, (cx - title_img.get_width() // 2, y))
        y += title_line_h + ui(30)

    # Draw body lines
    for line in lines:
        if line == "":
            y += body_spacing
            continue

        if line.startswith("Press"):
            font = bold_font
        else:
            font = body_font

        draw_instruction_line(screen, font, line, y)
        y += body_spacing
        
    
def wrap_text_lines(font, text: str, max_width: int) -> List[str]:
    """
    Wrap a block of text to fit within max_width using pygame font metrics.
    Preserves explicit blank lines (paragraph breaks).
    Returns a list of lines, where "" indicates a paragraph break.
    """
    if text is None:
        return []

    # Normalize newlines
    text = str(text).replace("\r\n", "\n").replace("\r", "\n")

    out_lines: List[str] = []
    paragraphs = text.split("\n")

    for p in paragraphs:
        # Preserve explicit blank lines
        if p.strip() == "":
            out_lines.append("")
            continue

        words = p.split()
        cur = ""
        for w in words:
            test = (cur + " " + w).strip()
            if font.size(test)[0] <= max_width:
                cur = test
            else:
                if cur:
                    out_lines.append(cur)
                cur = w

        if cur:
            out_lines.append(cur)

    return out_lines
  
  
def block_tag(order_index_1based: int) -> str:
    """Format presentation-order block tag: b01, b02, ..."""
    return f"b{int(order_index_1based):02d}"


def make_base_name(args: argparse.Namespace, run_ts: str) -> str:
    """
    Base name used in filenames (trial csv base if provided; else timestamp).
    --pilot appends a PILOT tag, e.g. results_p999_20270301_101500_PILOT_b01_CALIBRATION.csv.
    """
    trial_csv_path = getattr(args, "trial_csv", None)
    if trial_csv_path:
        base = os.path.splitext(os.path.basename(trial_csv_path))[0]
    else:
        base = str(run_ts)
    if bool(getattr(args, "pilot", False)):
        base = f"{base}_{PILOT_FILE_TAG}"
    return base


# ------------------------- Questionnaire screens ------------------------

def run_participant_number_screen(screen, clock, font) -> Dict[str, Any]:
    """
    Initial screen before instructions.
    Requires numeric participant number input before continuing.
    Clickable "Continue" button is disabled until a number is entered.

    Returns:
      {"quit": True}                          on quit/escape
      {"quit": False, "participant": <int>}   on success
    """
    prompt = "Enter participant number:"
    entry = ""
    active = True  # input box focused by default

    base_h = font.get_linesize()
    gap = int(base_h * 1.2)

    # Layout
    input_w = ui(260)
    input_h = ui(52)  # was ~ base_h*1.6; make it stable across font sizes

    btn_w = ui(220)
    btn_h = ui(60)

    cx = SCREEN_WIDTH // 2
    cy = SCREEN_HEIGHT // 2

    prompt_y = cy - 2 * gap
    input_rect = pygame.Rect(cx - input_w // 2, cy - input_h // 2, input_w, input_h)
    btn_rect = pygame.Rect(cx - btn_w // 2, input_rect.bottom + gap, btn_w, btn_h)

    # Simple blink cursor
    blink_period = 0.55
    last_blink = time.perf_counter()
    cursor_on = True

    while True:
        clock.tick(FPS)

        now = time.perf_counter()
        if (now - last_blink) >= blink_period:
            cursor_on = not cursor_on
            last_blink = now

        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pass  # ignore window close button

            if event.type == pygame.KEYDOWN:
                if is_hard_quit_event(event):
                    return {"quit": True}

                # Allow Enter as a convenience *only if* valid
                if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                    if entry.isdigit() and len(entry) > 0:
                        return {"quit": False, "participant": int(entry)}
                    continue

                if active:
                    if event.key == pygame.K_BACKSPACE:
                        entry = entry[:-1]
                    else:
                        # digits only
                        ch = event.unicode
                        if ch.isdigit():
                            entry += ch

            if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                mx, my = event.pos

                # click input box toggles focus
                if input_rect.collidepoint(mx, my):
                    active = True
                else:
                    active = False

                # click Continue if enabled
                if btn_rect.collidepoint(mx, my):
                    if entry.isdigit() and len(entry) > 0:
                        return {"quit": False, "participant": int(entry)}

        # --- Draw ---
        screen.fill(BG_COLOR)

        # Prompt
        draw_text(screen, font, prompt, TEXT_COLOR, (cx, prompt_y))

        # Input box
        border_col = TEXT_COLOR if active else INPUT_INACTIVE_EDGE
        pygame.draw.rect(screen, border_col, input_rect, max(1, ui(2)))

        # Render entry + cursor
        show = entry
        if active and cursor_on:
            show = entry + "|"

        # keep text inside the box (simple left padding)
        pad_x = ui(10)
        text_surf = font.render(show, True, TEXT_COLOR)
        text_pos = (input_rect.left + pad_x, input_rect.centery - text_surf.get_height() // 2)
        screen.blit(text_surf, text_pos)

        # Continue button (disabled until valid)
        enabled = entry.isdigit() and len(entry) > 0

        draw_button(screen, font, btn_rect, "Continue", enabled=enabled)

        pygame.display.flip()


def run_likert_question(screen, clock, font, item,
                        scale_min=QUESTION_SCALE_MIN,
                        scale_max=QUESTION_SCALE_MAX,
                        label_font=None,
                        title_font=None,
                        min_show_ms: int = 250):
    """
    Present a single Likert-style question using the same slider-bar style
    as the post-block percentage slider.

    - 5 snapped positions
    - current anchor text shown above the slider
    - Continue button disabled until slider moved at least once
    - returns selected numeric value (e.g., 1..5)
    """
    if label_font is None:
        label_font = font
    if title_font is None:
        title_font = font

    t0 = pygame.time.get_ticks()

    question = str(item["question"])

    valid_values = list(range(scale_min, scale_max + 1))
    anchor_labels = [
        "Strongly disagree",
        "Disagree",
        "Neither agree nor disagree",
        "Agree",
        "Strongly agree",
    ]

    if len(valid_values) != len(anchor_labels):
        raise ValueError("anchor_labels length must match number of scale values")

    # Start in the middle, but this does NOT count as having responded
    current_idx = len(valid_values) // 2
    dragging = False
    slider_moved = False

    # --- Layout ---
    content_w = SCREEN_WIDTH - ui(240)
    content_x = ui(120)
    cx = SCREEN_WIDTH // 2

    # Slider geometry
    track_w = min(ui(760), content_w)
    track_h = max(2, ui(8))
    knob_r  = max(6, ui(12))

    track_x = cx - track_w // 2
    track_y = SCREEN_HEIGHT // 2

    track_rect = pygame.Rect(track_x, track_y, track_w, track_h)

    # 5 snapped positions across the track
    if len(valid_values) == 1:
        tick_xs = [track_x + track_w // 2]
    else:
        tick_xs = [
            track_x + int(round(i * track_w / (len(valid_values) - 1)))
            for i in range(len(valid_values))
        ]

    # Continue button
    btn_w = ui(220)
    btn_h = ui(64)
    btn_rect = pygame.Rect(cx - btn_w // 2, track_y + ui(170), btn_w, btn_h)

    # Question text area above slider
    q_rect = pygame.Rect(content_x, track_y - ui(220), content_w, ui(180))

    def idx_to_value(idx):
        idx = max(0, min(idx, len(valid_values) - 1))
        return valid_values[idx]

    def idx_to_x(idx):
        idx = max(0, min(idx, len(tick_xs) - 1))
        return tick_xs[idx]

    def x_to_idx(mx):
        return min(range(len(tick_xs)), key=lambda i: abs(mx - tick_xs[i]))

    while True:
        clock.tick(FPS)

        for ev in pygame.event.get():
            if ev.type == pygame.QUIT:
                pass

            if ev.type == pygame.KEYDOWN:
                if is_hard_quit_event(ev):
                    return {"quit": True}

            if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                mx, my = ev.pos
                elapsed = pygame.time.get_ticks() - t0

                # Continue button
                if btn_rect.collidepoint(mx, my) and slider_moved and elapsed >= min_show_ms:
                    return int(idx_to_value(current_idx))

                # Click on/near track starts dragging
                track_hit = track_rect.inflate(0, ui(40))
                knob_x = idx_to_x(current_idx)
                knob_y = track_y + track_h // 2
                knob_hit = pygame.Rect(
                    knob_x - knob_r - ui(8),
                    knob_y - knob_r - ui(8),
                    2 * (knob_r + ui(8)),
                    2 * (knob_r + ui(8)),
                )

                if track_hit.collidepoint(mx, my) or knob_hit.collidepoint(mx, my):
                    current_idx = x_to_idx(mx)
                    dragging = True
                    slider_moved = True

            if ev.type == pygame.MOUSEBUTTONUP and ev.button == 1:
                dragging = False

            if ev.type == pygame.MOUSEMOTION and dragging:
                mx, _ = ev.pos
                current_idx = x_to_idx(mx)
                slider_moved = True

        # --- Draw ---
        screen.fill(BG_COLOR)

        # Wrapped question, centered above slider
        max_w = q_rect.width
        q_lines = wrap_text_lines(font, question, max_w)
        line_h = font.get_linesize()
        line_spacing = int(line_h * 1.35)

        total_q_h = len([ln for ln in q_lines if ln != ""]) * line_spacing
        y = q_rect.y + max(0, (q_rect.height - total_q_h) // 2)

        for line in q_lines:
            if line == "":
                y += line_spacing
                continue
            draw_instruction_line(screen, font, line, y)
            y += line_spacing

        # Current selected anchor above slider
        current_label = anchor_labels[current_idx]
        current_img = title_font.render(current_label, True, TEXT_COLOR)
        screen.blit(current_img, (cx - current_img.get_width() // 2, track_y - ui(70)))

        # Track
        pygame.draw.rect(
            screen,
            SLIDER_TRACK_COLOR,
            track_rect,
            border_radius=max(1, ui(6))
        )

        # Fill up to knob
        knob_x = idx_to_x(current_idx)
        fill_w = knob_x - track_x
        if fill_w > 0:
            fill_rect = pygame.Rect(track_x, track_y, fill_w, track_h)
            pygame.draw.rect(
                screen,
                TEXT_COLOR,
                fill_rect,
                border_radius=max(1, ui(6))
            )

        # Tick marks
        for tx in tick_xs:
            pygame.draw.line(
                screen,
                TEXT_COLOR,
                (tx, track_y - ui(10)),
                (tx, track_y + track_h + ui(10)),
                max(1, ui(2))
            )

        # Knob
        knob_y = track_y + track_h // 2
        pygame.draw.circle(screen, TEXT_COLOR, (knob_x, knob_y), knob_r)

        # End labels under the slider
        left_lab = anchor_labels[0]
        right_lab = anchor_labels[-1]

        left_img = label_font.render(left_lab, True, TEXT_COLOR)
        right_img = label_font.render(right_lab, True, TEXT_COLOR)

        labels_y = track_y + ui(26)
        screen.blit(left_img, (track_x, labels_y))
        screen.blit(right_img, (track_x + track_w - right_img.get_width(), labels_y))

        # Hint between slider and button
        hint = "Drag the slider to respond"
        hint_y = track_y + ui(90)
        draw_text(screen, font, hint, TEXT_COLOR, (cx, hint_y))

        # Continue button
        elapsed = pygame.time.get_ticks() - t0
        enabled = slider_moved and elapsed >= min_show_ms

        draw_button(screen, font, btn_rect, "Continue", enabled=enabled, radius=ui(8))

        pygame.display.flip()

def run_questionnaire_intro_screen(screen, clock, font, title_font):
    """
    Pre-questionnaire instruction screen (VERTICALLY CENTERED).
    """
    title = "AUTOMATED DECISION AID"
    body = (
        "The following questionnaire relates to your trust in the Automated Decision Aid. "
        "For each item, the scale ranges from strongly disagree to strongly agree. "
        "Please indicate how much you agree or disagree with the following statements "
        "by dragging the slider."
    )
    prompt = "Press any key to continue"

    min_show_s = float(MIN_SCREEN_TIME_MS) / 1000.0
    start_time = time.perf_counter()

    # ---- Wrap body ----
    side_margin = ui(120)
    max_w = max(ui(600), SCREEN_WIDTH - 2 * side_margin)
    body_lines = wrap_text_lines(font, body, max_w)

    # ---- Metrics ----
    title_h = title_font.get_linesize()
    body_h = font.get_linesize()

    line_spacing = int(body_h * 1.5)
    paragraph_gap = int(body_h * 2.5)

    # ---- Compute total height of all content ----
    total_height = 0

    # Title
    total_height += title_h
    total_height += ui(40)  # gap below title

    # Body
    for line in body_lines:
        if line == "":
            total_height += paragraph_gap
        else:
            total_height += line_spacing

    # Gap before prompt
    total_height += paragraph_gap

    # Prompt line
    total_height += line_spacing

    # ---- Compute vertically centered start Y ----
    y = (SCREEN_HEIGHT - total_height) // 2

    showing = True
    while showing:
        clock.tick(FPS)
        screen.fill(BG_COLOR)

        # ---- Title ----
        title_surf = title_font.render(title, True, TEXT_COLOR)
        title_rect = title_surf.get_rect(center=(SCREEN_WIDTH // 2, y + title_h // 2))
        screen.blit(title_surf, title_rect)

        y_body = title_rect.bottom + ui(40)

        # ---- Body ----
        for line in body_lines:
            if line == "":
                y_body += paragraph_gap
                continue

            draw_instruction_line(screen, font, line, y_body)
            y_body += line_spacing

        # ---- Prompt ----
        y_body += paragraph_gap
        draw_instruction_line(screen, font, prompt, y_body)

        pygame.display.flip()

        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pass
            if event.type == pygame.KEYDOWN:
                if is_hard_quit_event(event):
                    return {"quit": True}
                if (time.perf_counter() - start_time) >= min_show_s:
                    showing = False

    return {"quit": False}
  
def run_postblock_questionnaire(screen, clock, font, base_name=None, label_font=None):
    """
    Present all post-block QUESTION_ITEMS if enabled.
    """
    if label_font is None:
        label_font = font
    
    if not ENABLE_POSTBLOCK_QUESTIONS or not QUESTION_ITEMS:
        return []

    responses = []
    n_q = len(QUESTION_ITEMS)

    for idx, item in enumerate(QUESTION_ITEMS, start=1):
        resp = run_likert_question(
            screen,
            clock,
            font,
            item,
            scale_min=QUESTION_SCALE_MIN,
            scale_max=QUESTION_SCALE_MAX,
            label_font=label_font,
            title_font=font,
        )

        if isinstance(resp, dict) and resp.get("quit"):
            return {"quit": True}

        responses.append({
            # "block_id": base_name if base_name is not None else "",
            "question_idx": idx,
            "question": item["question"],
            "left_anchor": item["left_anchor"],
            "right_anchor": item["right_anchor"],
            "response": int(resp),
            "scale_min": QUESTION_SCALE_MIN,
            "scale_max": QUESTION_SCALE_MAX,
        })

    return responses

def get_postblock_slider_items(block_name: str):
    """
    Choose which slider questions to show for this block.
    """
    name = str(block_name).strip().upper()

    if name in ("CALIBRATION", "MANUAL"):
        return SLIDER_ITEMS_MANUAL
    if name in ("AUTOMATION1", "AUTOMATION2"):
        return SLIDER_ITEMS_AUTOMATION
    return []

def run_slider_question(screen, clock, font_title, font_body, item,
                        initial_value: int = 50,
                        min_show_ms: int = 250):
    """
    Present one 0-100 slider question.
    User must drag the slider, then click Continue.

    Supports optional anchor labels via item["anchors"], e.g.
        "anchors": [
            (0,   "All incorrect"),
            (50,  "Half correct and half incorrect\\n(guessing at random)"),
            (100, "All correct"),
        ]

    Returns:
      int in [0, 100]
      or {"quit": True}
    """
    t0 = pygame.time.get_ticks()

    question = str(item["question"])

    value = int(clamp(int(initial_value), 0, 100))
    dragging = False
    slider_moved = False

    # Optional custom anchors
    anchors = item.get("anchors", None)
    if anchors is None:
        anchors = []

    # --- Layout ---
    content_w = SCREEN_WIDTH - ui(240)
    content_x = ui(120)

    cx = SCREEN_WIDTH // 2

    # Slider geometry
    track_w = min(ui(760), content_w)
    track_h = max(2, ui(8))
    knob_r  = max(6, ui(12))

    track_x = cx - track_w // 2
    track_y = SCREEN_HEIGHT // 2

    track_rect = pygame.Rect(track_x, track_y, track_w, track_h)
    
    # Smaller font for anchor labels
    script_dir = os.path.dirname(os.path.abspath(__file__))
    font_path = os.path.join(script_dir, "fonts", "Roboto-Light.ttf")
    anchor_font = pygame.font.Font(font_path, max(10, ui(18)))

    # Continue button
    btn_w = ui(220)
    btn_h = ui(64)
    btn_rect = pygame.Rect(cx - btn_w // 2, track_y + ui(220), btn_w, btn_h)

    # Question text area above slider
    q_rect = pygame.Rect(content_x, track_y - ui(220), content_w, ui(180))

    def value_to_x(v):
        v = clamp(float(v), 0.0, 100.0)
        return track_x + int(round((v / 100.0) * track_w))

    def x_to_value(mx):
        frac = (mx - track_x) / float(track_w)
        frac = clamp(frac, 0.0, 1.0)
        return int(round(frac * 100.0))

    while True:
        clock.tick(FPS)

        for ev in pygame.event.get():
            if ev.type == pygame.QUIT:
                pass

            if ev.type == pygame.KEYDOWN:
                if is_hard_quit_event(ev):
                    return {"quit": True}

            if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                mx, my = ev.pos
                elapsed = pygame.time.get_ticks() - t0

                # Continue button
                if btn_rect.collidepoint(mx, my) and slider_moved and elapsed >= min_show_ms:
                    return int(value)

                # Click on/near track starts dragging
                hit = track_rect.inflate(0, ui(40))
                if hit.collidepoint(mx, my):
                    value = x_to_value(mx)
                    dragging = True
                    slider_moved = True

            if ev.type == pygame.MOUSEBUTTONUP and ev.button == 1:
                dragging = False

            if ev.type == pygame.MOUSEMOTION and dragging:
                mx, _ = ev.pos
                value = x_to_value(mx)
                slider_moved = True

        # --- Draw ---
        screen.fill(BG_COLOR)

        # Wrapped question, centered above slider
        max_w = q_rect.width
        q_lines = wrap_text_lines(font_body, question, max_w)
        line_h = font_body.get_linesize()
        line_spacing = int(line_h * 1.35)

        total_q_h = len([ln for ln in q_lines if ln != ""]) * line_spacing
        y = q_rect.y + max(0, (q_rect.height - total_q_h) // 2)

        for line in q_lines:
            if line == "":
                y += line_spacing
                continue
            draw_question_line(screen, font_body, line, y, italic_words=item.get("italic", ()))
            y += line_spacing

        # Current value above slider
        val_txt = f"{value}%"
        val_img = font_title.render(val_txt, True, TEXT_COLOR)
        screen.blit(val_img, (cx - val_img.get_width() // 2, track_y - ui(70)))

        # Track
        pygame.draw.rect(
            screen,
            SLIDER_TRACK_COLOR,
            track_rect,
            border_radius=max(1, ui(6))
        )

        # Fill up to knob
        fill_w = value_to_x(value) - track_x
        if fill_w > 0:
            fill_rect = pygame.Rect(track_x, track_y, fill_w, track_h)
            pygame.draw.rect(
                screen,
                TEXT_COLOR,
                fill_rect,
                border_radius=max(1, ui(6))
            )

        # Knob
        knob_x = value_to_x(value)
        knob_y = track_y + track_h // 2
        pygame.draw.circle(screen, TEXT_COLOR, (knob_x, knob_y), knob_r)

        # Optional anchor ticks + labels below slider
        if anchors:
            tick_top = track_y - ui(10)
            tick_bot = track_y + track_h + ui(10)
            labels_y = track_y + ui(28)

            for anchor_value, anchor_text in anchors:
                tx = value_to_x(anchor_value)

                pygame.draw.line(
                    screen,
                    TEXT_COLOR,
                    (tx, tick_top),
                    (tx, tick_bot),
                    max(1, ui(2))
                )

                line_y = labels_y
                for text in str(anchor_text).split("\n"):
                    label_surf = anchor_font.render(text, True, TEXT_COLOR)
                    label_rect = label_surf.get_rect(midtop=(tx, line_y))

                    # Keep labels on screen
                    if label_rect.left < content_x:
                        label_rect.left = content_x
                    if label_rect.right > content_x + content_w:
                        label_rect.right = content_x + content_w

                    screen.blit(label_surf, label_rect)
                    line_y += anchor_font.get_linesize()

            hint_y = track_y + ui(110)
        else:
            # Hint line between slider and button
            hint_y = track_y + ui(38)

        hint = "Drag the slider to respond"
        draw_text(screen, font_body, hint, TEXT_COLOR, (cx, hint_y))

        # Continue button
        elapsed = pygame.time.get_ticks() - t0
        enabled = slider_moved and elapsed >= min_show_ms

        draw_button(screen, font_body, btn_rect, "Continue", enabled=enabled, radius=ui(8))

        pygame.display.flip()

def run_postblock_slider_questions(screen, clock, font, block_name: str, title_font=None):
    """
    Run the block-specific post-block slider questions.
    Returns list of dicts, or {"quit": True}.
    """
    if title_font is None:
        title_font = font

    if not ENABLE_POSTBLOCK_SLIDERS:
        return []

    items = get_postblock_slider_items(block_name)
    if not items:
        return []

    responses = []

    for idx, item in enumerate(items, start=1):
        resp = run_slider_question(
            screen,
            clock,
            title_font,
            font,
            item,
            initial_value=50,
            min_show_ms=250,
        )

        if isinstance(resp, dict) and resp.get("quit"):
            return {"quit": True}

        responses.append({
            "slider_idx": idx,
            "slider_key": str(item["key"]),
            "question": str(item["question"]),
            "response": int(resp),
            "scale_min": 0,
            "scale_max": 100,
        })

    return responses
  

def run_preblock_screen(screen, clock, font, block_name: str):
    """
    Show a simple pre-block screen:
      "<BLOCK> BLOCK"
      "Press any key to begin"
    """
    min_show_s = MIN_SCREEN_TIME_MS / 1000.0
    start_time = time.perf_counter()
    
    title = get_block_display_title(block_name)

    prompt = "Press any key to begin"

    while True:
        clock.tick(FPS)

        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pass  # ignore window close button
            if event.type == pygame.KEYDOWN:
                if is_hard_quit_event(event):
                    return {"quit": True}
                if (time.perf_counter() - start_time) >= min_show_s:
                    return {"quit": False}

        screen.fill(BG_COLOR)

        base_h = font.get_linesize()
        gap = int(base_h * 1.5)

        y0 = SCREEN_HEIGHT // 2 - gap // 2
        draw_text(screen, font, title,  TEXT_COLOR, (SCREEN_WIDTH // 2, y0))
        draw_text(screen, font, prompt, TEXT_COLOR, (SCREEN_WIDTH // 2, y0 + gap))

        pygame.display.flip()


def run_endblock_screen(screen, clock, font, block_name: str):
    """
    End-of-block screen:
      "<BLOCK DISPLAY TITLE> COMPLETE"
      "Press any key to continue"
    """
    min_show_s = MIN_SCREEN_TIME_MS / 1000.0
    start_time = time.perf_counter()

    header = f"{get_block_display_title(block_name)} COMPLETE"
    prompt = "Press any key to continue"

    while True:
        clock.tick(FPS)

        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pass  # ignore window close button
            if event.type == pygame.KEYDOWN:
                if is_hard_quit_event(event):
                    return {"quit": True}

                if (time.perf_counter() - start_time) >= min_show_s:
                    return {"quit": False}

        screen.fill(BG_COLOR)

        base_h = font.get_linesize()
        gap = int(base_h * 1.5)

        y0 = SCREEN_HEIGHT // 2 - gap // 2
        draw_text(screen, font, header, TEXT_COLOR, (SCREEN_WIDTH // 2, y0))
        draw_text(screen, font, prompt,  TEXT_COLOR, (SCREEN_WIDTH // 2, y0 + gap))

        pygame.display.flip()


def break_screen_lines(font) -> List[str]:
    """BREAK screen lines: the title, a gap, then the body with each sentence starting a new line."""
    max_w = max(ui(600), SCREEN_WIDTH - 2 * ui(120))
    body = [ln for sentence in BREAK_BODY.replace(". ", ".\n").split("\n")
            for ln in wrap_text_lines(font, sentence, max_w)]
    return [BREAK_TITLE, ""] + body


def run_break_screen(screen, clock, font):
    """
    Between the parts of a block, in the style of the pre-/end-of-block screens:
      "BREAK"
      "You have finished the first half of this block. ..."
    Any key (after MIN_SCREEN_TIME_MS) goes on to the eye-tracker check and the next part.
    """
    min_show_s = MIN_SCREEN_TIME_MS / 1000.0
    start_time = time.perf_counter()
    lines = break_screen_lines(font)

    while True:
        clock.tick(FPS)

        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pass  # ignore window close button
            if event.type == pygame.KEYDOWN:
                if is_hard_quit_event(event):
                    return {"quit": True}
                if (time.perf_counter() - start_time) >= min_show_s:
                    return {"quit": False}

        screen.fill(BG_COLOR)

        gap = int(font.get_linesize() * 1.5)
        y0 = SCREEN_HEIGHT // 2 - gap * (len(lines) - 1) // 2
        for i, line in enumerate(lines):
            if line:
                draw_text(screen, font, line, TEXT_COLOR, (SCREEN_WIDTH // 2, y0 + i * gap))

        pygame.display.flip()


def run_experiment_complete_screen(screen, clock, font, performance_score_pct: Optional[float] = None):
    """
    Final screen after the last block:
      "EXPERIMENT COMPLETE"
      "Performance score: X% correct"
      "Please alert the experimenter now"

    Only ESC exits here. Other keys are ignored.
    """
    min_show_s = MIN_SCREEN_TIME_MS / 1000.0
    start_time = time.perf_counter()

    title = "EXPERIMENT COMPLETE"
    prompt = "Please alert the experimenter now"

    if performance_score_pct is None:
        score_line = "Performance score: n/a"
    else:
        score_line = f"Performance score: {performance_score_pct:.1f}% correct"

    while True:
        clock.tick(FPS)

        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pass  # ignore window close button

            if event.type == pygame.KEYDOWN:
                if is_hard_quit_event(event):
                    return {"quit": True}

                if event.key == pygame.K_ESCAPE:
                    if (time.perf_counter() - start_time) >= min_show_s:
                        return {"quit": True}

        screen.fill(BG_COLOR)

        base_h = font.get_linesize()
        gap = int(base_h * 1.5)

        y0 = SCREEN_HEIGHT // 2 - gap
        draw_text(screen, font, title,      TEXT_COLOR, (SCREEN_WIDTH // 2, y0))
        draw_text(screen, font, score_line, TEXT_COLOR, (SCREEN_WIDTH // 2, y0 + gap))
        draw_text(screen, font, prompt,     TEXT_COLOR, (SCREEN_WIDTH // 2, y0 + 2 * gap))

        pygame.display.flip()



# ---------------- Inter-trial screen ------------------------------------

# TRIAL_FEEDBACK_ON = False   # existing
SHOW_INTERTRIAL_BLANK   = True   # blank "Press any key" screen when outcome is off

def run_intertrial_screen(screen, clock, font, feedback_font,
                          *,
                          outcome: Optional[str],
                          is_conflict: Optional[bool] = None,
                          hud: Optional[tuple] = None,
                          clock_fn: Optional[Callable[[], float]] = None) -> Dict[str, Any]:
    """
    Inter-trial screen with a single keypress to continue.

    Drawn on the same radar disc and HUD as the trial screen (pupil-ready display).
    outcome None -> only "Press any key to continue"; "correct" / "incorrect" /
    "too_slow" -> the feedback word, in the same grey for every outcome.
    Returns {"quit": bool, "onset_s": GetSecs after the first flip (clock_fn)}.
    """
    clock_fn = clock_fn or time.perf_counter
    min_show_s = MIN_SCREEN_TIME_MS / 1000.0
    start_time = time.perf_counter()
    if outcome is None:
        msg = None
    else:
        msg = {"too_slow": "TOO SLOW", "correct": "CORRECT"}.get(outcome, "INCORRECT")
    onset_s = None

    while True:
        clock.tick(FPS)

        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pass  # ignore window close button
            if event.type == pygame.KEYDOWN:
                if is_hard_quit_event(event):
                    return {"quit": True, "onset_s": onset_s}

                if (time.perf_counter() - start_time) >= min_show_s:
                    return {"quit": False, "onset_s": onset_s}

        draw_feedback_frame(screen, font, feedback_font, msg, hud=hud)
        pygame.display.flip()
        if onset_s is None:
            onset_s = clock_fn()


def run_pretrial_fixation(screen,
                          clock,
                          duration_ms: int = FIXATION_DURATION_MS,
                          *,
                          hud_font=None,
                          hud: Optional[tuple] = None,
                          clock_fn: Optional[Callable[[], float]] = None):
    """
    Pre-trial fixation cross on the trial screen's radar disc, guide cross and HUD
    (only the cross differs from the trial's static elements).
    Returns {"quit": bool, "onset_s": GetSecs after the first flip (clock_fn)}.
    """
    clock_fn = clock_fn or time.perf_counter
    duration_s = max(0, int(duration_ms)) / 1000.0
    start = time.perf_counter()
    onset_s = None

    while True:
        clock.tick(FPS)

        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pass  # ignore window close button
            if event.type == pygame.KEYDOWN:
                if is_hard_quit_event(event):
                    return {"quit": True, "onset_s": onset_s}
                # ignore other keys

        if (time.perf_counter() - start) >= duration_s:
            break

        draw_fixation_frame(screen, hud_font, hud)
        pygame.display.flip()
        if onset_s is None:
            onset_s = clock_fn()

    return {"quit": False, "onset_s": onset_s}


def show_block_feedback(screen, clock, font, results: List[Dict[str, Any]], block_name: str):
    """
    Show end-of-block feedback:
      - Overall accuracy (% correct)
      - Mean RT (s)
      - If PM enabled: PM accuracy (% correct PM responses on PM targets)
      - If automation present: observed automation accuracy (% correct automation labels)
    """
    min_show_s = MIN_SCREEN_TIME_MS / 1000.0
    start_time = time.perf_counter()

    # ---------------- Overall accuracy ----------------
    # Count ALL trials as evaluable, and treat timeouts as incorrect.
    n_evaluable = len(results)
    n_correct = 0

    for r in results:
        c = r.get("correct", "")
        if c in (1, "1"):
            n_correct += 1
        # else: includes 0/""/None => incorrect (timeouts included)

    acc_pct = 100.0 * n_correct / n_evaluable if n_evaluable > 0 else 0.0
    
    # ---------------- Trials completed ----------------
    # Count trials that were actually responded to (exclude hard quits)
    n_completed = len(results)

    # ---------------- Mean RT ----------------
    rts = []
    for r in results:
        rt = r.get("rt", float("nan"))
        if isinstance(rt, (int, float)) and not math.isnan(rt):
            rts.append(rt)

    if rts:
        mean_rt = sum(rts) / len(rts)
        mean_rt_text = f"Mean RT: {mean_rt:5.3f} s"
    else:
        mean_rt_text = "Mean RT: n/a"

    # ---------------- PM accuracy (only if any PM targets occurred) ----------------
    pm_targets = 0
    pm_hits = 0

    for r in results:
        try:
            is_pm_int = int(r.get("is_PM", 0))
        except (TypeError, ValueError):
            continue

        if is_pm_int == 1:
            pm_targets += 1
            c = r.get("correct", "")
            if c in (0, 1, "0", "1") and int(c) == 1:
                pm_hits += 1

    pm_line = None
    if pm_targets > 0:
        pm_pct = 100.0 * pm_hits / pm_targets
        pm_line = f"PM accuracy: {pm_pct:5.1f}% ({pm_hits}/{pm_targets})"

    # ---------------- Automation accuracy (if present) ----------------
    def _parse_is_conflict(val) -> Optional[bool]:
        if val is None:
            return None
        s = str(val).strip().lower()
        if s == "":
            return None
        if s in ("1", "true", "t", "yes", "y"):
            return True
        if s in ("0", "false", "f", "no", "n"):
            return False
        return None

    def _parse_auto_label(val) -> Optional[str]:
        if val is None:
            return None
        s = str(val).strip().upper()
        if s == "":
            return None
        # accept a few variants
        if "NON" in s:   # NON-CONF, NONCONFLICT, etc.
            return "NON-CONF"
        if "CONF" in s:  # CONFLICT
            return "CONFLICT"
        return None

    auto_present = any(_parse_auto_label(r.get("automation", None)) is not None for r in results)

    auto_line = None
    if auto_present:
        n_auto = 0
        n_auto_correct = 0

        # optional breakdown
        # counts = {"TP":0, "TN":0, "FP":0, "FN":0}

        for r in results:
            true_is_conf = _parse_is_conflict(r.get("is_conflict", None))
            auto_lbl = _parse_auto_label(r.get("automation", None))
            if true_is_conf is None or auto_lbl is None:
                continue

            true_lbl = "CONFLICT" if true_is_conf else "NON-CONF"
            n_auto += 1
            if auto_lbl == true_lbl:
                n_auto_correct += 1

            # if auto_lbl == "CONFLICT" and true_lbl == "CONFLICT": counts["TP"] += 1
            # if auto_lbl == "NON-CONF" and true_lbl == "NON-CONF": counts["TN"] += 1
            # if auto_lbl == "CONFLICT" and true_lbl == "NON-CONF": counts["FP"] += 1
            # if auto_lbl == "NON-CONF" and true_lbl == "CONFLICT": counts["FN"] += 1

        if n_auto > 0:
            auto_pct = 100.0 * n_auto_correct / n_auto
            # auto_line = f"Automation accuracy: {auto_pct:5.1f}%"
            # auto_line = f"Automation accuracy: {auto_pct:5.1f}% ({n_auto_correct}/{n_auto}) | TP {counts['TP']} TN {counts['TN']} FP {counts['FP']} FN {counts['FN']}"
        else:
            auto_line = "Automation accuracy: n/a"

    # ---------------- Compose lines ----------------
    lines = [
        f"{get_block_display_title(block_name)} COMPLETE",
        # f"Trials completed: {n_completed}",
        # f"Your accuracy: {acc_pct:5.1f}%",
        # mean_rt_text,
    ]

    if pm_line is not None:
        lines.append(pm_line)

    if auto_line is not None:
        lines.append(auto_line)

    lines.append("Press any key to continue")

    # ---------------- Render screen ----------------
    while True:
        clock.tick(FPS)

        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pass  # ignore window close button
            if event.type == pygame.KEYDOWN:
                if is_hard_quit_event(event):
                    return
                if (time.perf_counter() - start_time) >= min_show_s:
                    return

        screen.fill(BG_COLOR)

        base_height  = font.get_linesize()
        line_spacing = int(base_height * 1.5)
        start_y      = SCREEN_HEIGHT // 2 - line_spacing

        for i, text in enumerate(lines):
            y = start_y + i * line_spacing
            draw_text(screen, font, text, TEXT_COLOR, (SCREEN_WIDTH // 2, y))

        pygame.display.flip()



# --------------------------- Trial execution -----------------------------

def draw_response_frame(screen, font, info_font, trial, trial_idx, total_trials,
                        elapsed, auto_delay, flash_on, aid_label_font, aid_font):
    """Live response-window frame; no clock, events, flip, or writes.

    Positions are determined by the time since the first aircraft flip."""
    show_aid = bool(AUTOMATION_ON and (trial.automation is not None) and (elapsed >= auto_delay))
    draw_trial_frame(screen, font, info_font, trial, trial_idx=trial_idx, total_trials=total_trials,
                     elapsed=elapsed, aid_label_font=aid_label_font, aid_font=aid_font,
                     show_aid=show_aid, show_masked_banner=bool(MASKED_AID_BANNER_ON) and not show_aid,
                     drt_flash_on=flash_on)


def response_keymap(has_pm_design=False):
    mapping = {pygame.key.name(KEY_CONFLICT).upper(): "conflict",
               pygame.key.name(KEY_NONCONFLICT).upper(): "nonconflict"}
    if has_pm_design:
        mapping.update({"9": "pm", "KP9": "pm"})
    return mapping


def _response_frame_period_s() -> float:
    info = DISPLAY_INFO
    return info.frame_period_s(FPS) if info is not None else 1.0 / FPS


def _pace_response_frame(clock):
    """Vsync-verified displays are paced by flip() blocking to the refresh;
    otherwise (dummy driver / override) cap the loop at the task FPS."""
    info = DISPLAY_INFO
    if info is None or not info.flip_paced:
        clock.tick(FPS)


def _display_trial_fields(flip_record: Dict[str, Any]) -> Dict[str, Any]:
    info = DISPLAY_INFO
    base = info.trial_fields() if info is not None else {"display_sync": "", "display_refresh_hz": ""}
    return {**base, **flip_record}


def _trial_quit_requested():
    # Retain the task's Option/Alt+Q shortcut and ignored window-close button.
    return any(is_hard_quit_event(e) for e in pygame.event.get())


def _trial_result_code(outcome: str) -> int:
    return {"correct": 1, "incorrect": 0}.get(outcome, -1)


def _et_trial_vars(trial: TrialSpec, et_context: Dict[str, Any], response: str, rt, outcome: str,
                   aoi_fields: Dict[str, Any]) -> List[tuple]:
    aided = trial.automation is not None
    rel = AUTOMATION_ACC if aided else "NA"
    return [
        ("block", et_context.get("block", "")),
        ("block_idx", et_context.get("block_idx", "")),
        ("part", et_context.get("part", "")),
        ("trial", et_context.get("trial_idx", "")),
        ("block_trial", et_context.get("block_trial_idx", "")),
        ("condition", et_context.get("condition", "")),
        ("reliability", rel),
        ("is_conflict", int(trial.is_conflict)),
        ("aid_label", trial.automation if aided else "NONE"),
        ("aid_correct", (1 - int(trial.auto_fail)) if aided and trial.auto_fail is not None else "NA"),
        ("response", response),
        ("rt_ms", "NA" if rt is None else f"{rt * 1000.0:.3f}"),
        ("outcome", outcome),
        ("DOMS", trial.doms_nm),
        # Exact padded AOIs at onset (px; px/s), as in the CSV: IAREA rectangles are whole
        # pixels and static, so the moving aircraft AOIs are recoverable only from these.
        *[(f"aoi_{name.lower()}_{part}", aoi_fields.get(f"aoi_{name.lower()}_{part}", ""))
          for name in AOI_NAMES for part in ("x", "y", "w", "h", "vx", "vy")],
    ]


def run_trial(screen, clock, font, info_font, feedback_font, 
              trial: TrialSpec, trial_idx: int, total_trials: int,
              has_pm_design: bool, drt_enabled: bool,
              aid_label_font=None, aid_font=None,
              intertrial_every: int = INTERTRIAL_QUESTION_EVERY,
              intertrial_item: Dict[str, str] = INTERTRIAL_QUESTION_ITEM,
              run_ts: Optional[str] = None, timing=None,
              tracker=None, et_context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Runs a single trial and returns a result dict.

    Eye tracking (tracker; NullTracker when None): TRIALID and start_recording
    (with ~100 ms pre-roll) before the fixation cross, FIXATION_ONSET, STIM_ONSET
    at the first response-eligible flip ("<offset_ms> STIM_ONSET", the only
    message sent inside the response window, after the onset timestamp exists),
    then RESPONSE / TIMEOUT (offset from the key timestamp / deadline),
    FEEDBACK_ONSET, then the !V IAREA rectangles (offset to onset) and !V
    TRIAL_VARs (incl. the exact moving AOIs), TRIAL_RESULT and stop_recording
    after feedback. No blocking tracker call happens between the
    onset timestamp and the response or deadline.

    Negative trial.auto_delay (not used in this design) shows the aid banner
    before stimulus onset for abs(auto_delay) s; RT is always from stimulus onset.
    """
    if timing is None:
        keys = set(response_keymap(has_pm_design))
        if drt_enabled:
            keys.add("SPACE")
        with PsychtoolboxKeyboard(keys=keys) as owned_timing:
            return run_trial(screen, clock, font, info_font, feedback_font,
                             trial, trial_idx, total_trials, has_pm_design, drt_enabled,
                             aid_label_font, aid_font, intertrial_every, intertrial_item,
                             run_ts, timing=owned_timing, tracker=tracker, et_context=et_context)
    pygame.key.set_repeat()
    if aid_label_font is None:
        aid_label_font = info_font
    if aid_font is None:
        aid_font = font
    tracker = tracker if tracker is not None else NullTracker(clock_fn=timing.now)
    et_context = dict(et_context or {})
    trialid = str(et_context.get("trialid") or f"T{trial_idx + 1}")
    if trial.aois is None:
        trial.aois = compute_trial_aois(trial)
    aoi_fields = aoi_result_fields(trial)

    auto_delay = trial.auto_delay if trial.auto_delay is not None else 0.0

    context_id = trial.context_id
    if context_id == 1:
        border_color = (255, 0, 0)
    elif context_id == 2:
        border_color = (0, 0, 255)
    else:
        border_color = None

    cx = SCREEN_WIDTH / 2
    cy = SCREEN_HEIGHT / 2
    hud_start = hud_texts(trial_idx, total_trials, trial.deadline)

    def abort():
        tracker.message("TRIAL_ABORTED")
        if tracker.recording:
            tracker.stop_recording()
        return {"quit": True}

    # ---------------- EYE TRACKER: trial start (blocking calls are allowed here) ----------
    tracker.message(f"TRIALID {trialid}")
    tracker.start_recording()
    clock_pair = tracker.clock_pair()

    # ---------------- PRE-TRIAL FIXATION ----------------
    if FIXATION_ON and FIXATION_DURATION_MS > 0:
        fx = run_pretrial_fixation(
            screen,
            clock,
            duration_ms=FIXATION_DURATION_MS,
            hud_font=font,
            hud=hud_start,
            clock_fn=timing.now,
        )
        if isinstance(fx, dict) and fx.get("quit"):
            return abort()
        fix_onset = fx.get("onset_s") if isinstance(fx, dict) else None
        tracker.message("FIXATION_ONSET", None if fix_onset is None else timing.now() - fix_onset)

    # ---------------- PRE-STIM AUTOMATION (negative delay) ----------------
    # If auto_delay < 0: show the top-centre banner BEFORE stimulus for abs(auto_delay) seconds.
    if AUTOMATION_ON and (trial.automation is not None) and (auto_delay < 0.0):
        pre_dur = -auto_delay
        pre_start = time.perf_counter()

        while True:
            clock.tick(FPS)
            now = time.perf_counter()
            pre_elapsed = now - pre_start
            if pre_elapsed >= pre_dur:
                break

            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    pass  # ignore window close button
                if event.type == pygame.KEYDOWN:
                    if is_hard_quit_event(event):
                        return abort()
                    # Ignore all task responses during pre-cue

            draw_blank_radar(screen, trial, cx, cy, border_color=border_color)
            draw_aid_banner_top_center(
                screen,
                small_font=aid_label_font,
                big_font=aid_font,
                label=str(trial.automation),
                y=ui(AID_BANNER_Y_BASE),
            )
            draw_hud(screen, font, *hud_start)
            pygame.display.flip()

        # After pre-cue, show automation immediately during stimulus (explicit)
        auto_delay = 0.0

    # Acquisition begins before first-frame preparation. Never flush after onset.
    quit_requested = False
    window_stats: Dict[str, Any] = {"et_msg_max_send_ms": "", "et_n_msgs_in_window": 0}
    response_key = ""
    with timing.trial(response_keymap(has_pm_design)) as responses:
        flashes = FlashResponses(responses.start_s, responses.held_keys, timing.backend_version)
        if _trial_quit_requested():
            quit_requested = True
        else:
            draw_response_frame(screen, font, info_font, trial, trial_idx, total_trials,
                                0.0, auto_delay, False, aid_label_font, aid_font)
            pygame.display.flip()
            responses.mark_onset(timing.now(), trial.deadline)
            # ---- response window: onset timestamp exists; non-blocking messages only ----
            tracker.begin_response_window(responses.onset_s)
            try:
                tracker.message(f"STIM_ONSET {trialid}", timing.now() - responses.onset_s)
                flip_stats = FlipStats(_response_frame_period_s())
                flip_stats.add(responses.onset_s)
                next_flash_s = responses.onset_s + sample_drt_flash_interval() if drt_enabled else None
                flash_on = False
                flash_off_s = None

                while True:
                    if _trial_quit_requested():
                        quit_requested = True
                        break
                    # A fence BEFORE draining avoids expiring a window while an event
                    # stamped before its deadline is waiting in the native queue.
                    fence_s = timing.now()
                    events = timing.drain()
                    responses.consume(events)
                    responses.expire(fence_s)
                    if drt_enabled:
                        end_s = (responses.response_event.timestamp_s if responses.response_event
                                 else responses.deadline_s)
                        flashes.consume(events, end_s=end_s)
                    if responses.response is not None:
                        break

                    _pace_response_frame(clock)
                    now_s = timing.now()
                    new_flash = drt_enabled and not flash_on and now_s >= next_flash_s
                    if new_flash:
                        flash_on = True
                    elif flash_on and now_s >= flash_off_s:
                        flash_on = False
                        next_flash_s = now_s + sample_drt_flash_interval()

                    draw_response_frame(screen, font, info_font, trial, trial_idx, total_trials,
                                        now_s - responses.onset_s, auto_delay, flash_on,
                                        aid_label_font, aid_font)
                    pygame.display.flip()
                    flip_s = timing.now()
                    flip_stats.add(flip_s)
                    if new_flash:
                        visible_s = flip_s
                        flashes.add_flash(visible_s)
                        flash_off_s = visible_s + FLASH_DURATION
            finally:
                window_stats = tracker.end_response_window()

        if not quit_requested:
            timing_record = responses.result()
            flash_record = flashes.export(responses.onset_s)
            flip_record = flip_stats.result()
            if responses.response_event is not None:
                response_key = str(responses.response_event.key)

    if quit_requested:
        return abort()

    # Native acquisition is stopped before feedback/questions or other waits.
    response = None if timing_record["response"] == "TIMEOUT" else timing_record["response"]
    rt = timing_record["rt_s"]
    onset_s = timing_record["stimulus_onset_s"]
    if response is None:
        tracker.message("TIMEOUT", max(0.0, timing.now() - (onset_s + float(trial.deadline))))
    else:
        tracker.message(f"RESPONSE {response} {response_key}",
                        timing.now() - timing_record["response_timestamp_s"])

    # ----------------- Compute outcome & feedback -------------------------

    if response is None:
        response = "TIMEOUT"
        outcome = "too_slow"
        correct = None
    else:
        if has_pm_design and trial.is_PM is not None:
            if trial.is_PM:
                correct = (response == "pm")
            else:
                if response == "pm":
                    correct = False
                else:
                    if trial.is_conflict and response == "conflict":
                        correct = True
                    elif (not trial.is_conflict) and response == "nonconflict":
                        correct = True
                    else:
                        correct = False
        else:
            if trial.is_conflict and response == "conflict":
                correct = True
            elif (not trial.is_conflict) and response == "nonconflict":
                correct = True
            else:
                correct = False

        outcome = "correct" if correct else "incorrect"

    # Feedback column (only when post-trial feedback is enabled)
    feedback_text = ""
    if TRIAL_FEEDBACK_ON:
        if outcome == "too_slow":
            feedback_text = "TOO SLOW"
        elif outcome == "correct":
            feedback_text = "CORRECT"
        else:
            feedback_text = "INCORRECT"

    # ---------------- Inter-trial outcome / blank screen ------------------
    remaining = float(trial.deadline) - (rt if rt is not None else float(trial.deadline))
    hud_end = hud_texts(trial_idx, total_trials, remaining)
    feedback_onset = None
    if TRIAL_FEEDBACK_ON or SHOW_INTERTRIAL_BLANK:
        it = run_intertrial_screen(
            screen, clock, font, feedback_font,
            outcome=outcome if TRIAL_FEEDBACK_ON else None,
            is_conflict=bool(trial.is_conflict) if TRIAL_FEEDBACK_ON else None,
            hud=hud_end,
            clock_fn=timing.now,
        )
        if isinstance(it, dict) and it.get("quit"):
            return abort()
        feedback_onset = it.get("onset_s") if isinstance(it, dict) else None
        tracker.message("FEEDBACK_ONSET", None if feedback_onset is None else timing.now() - feedback_onset)

    # ---------------- EYE TRACKER: AOIs at onset and trial variables (after feedback, so they
    # never delay it), then the trial result and stop_recording (blocking, post-roll) ----------
    aois = trial.aois or {}
    for i, name in enumerate(AOI_NAMES, 1):
        if name in aois:
            x, y, w, h = aois[name][:4]
            tracker.message(f"!V IAREA RECTANGLE {i} {int(round(x))} {int(round(y))} "
                            f"{int(round(x + w))} {int(round(y + h))} {name}", timing.now() - onset_s)
    for name, value in _et_trial_vars(trial, et_context, response, rt, outcome, aoi_fields):
        tracker.trial_var(name, value)
    tracker.message(f"TRIAL_RESULT {_trial_result_code(outcome)}")
    tracker.stop_recording()

    # --------- Optional inter-trial question ---------------
    
    intertrial_shown = False
    intertrial_resp  = None
    
    if intertrial_every > 0:
        if ((trial_idx + 1) % intertrial_every) == 0:
            resp = run_likert_question(
                screen,
                clock,
                font,
                intertrial_item,
                scale_min=QUESTION_SCALE_MIN,
                scale_max=QUESTION_SCALE_MAX,
                label_font=font,
                title_font=font,
            )

            if isinstance(resp, dict) and resp.get("quit"):
                return {"quit": True}

            intertrial_shown = True
            intertrial_resp  = int(resp)

            waiting = True
            while waiting:
                clock.tick(FPS)

                for event in pygame.event.get():
                    if event.type == pygame.QUIT:
                        pass  # ignore window close button
                    if event.type == pygame.KEYDOWN:
                        if is_hard_quit_event(event):
                            return {"quit": True}
                        waiting = False

                screen.fill(BG_COLOR)
                draw_text(
                    screen,
                    font,
                    "Press any key to continue",
                    TEXT_COLOR,
                    (SCREEN_WIDTH // 2, SCREEN_HEIGHT // 2),
                )
                pygame.display.flip()

    et_onset = ""
    if clock_pair.get("et_clock_tracker_ms", "") != "":
        et_onset = clock_pair["et_clock_tracker_ms"] + (onset_s - clock_pair["et_clock_getsecs_s"]) * 1000.0

    result: Dict[str, Any] = {
        "run_timestamp": run_ts,
        "trial_idx": trial_idx + 1,
        "stimulus": trial.conflict_status,
        "is_conflict": int(trial.is_conflict),
        "response": response if response is not None else "",
        "rt_s": "" if rt is None else rt,
        "rt_ms": rt * 1000 if rt is not None else "",
        "correct": "" if correct is None else int(correct),
        "outcome": outcome,
        "feedback": feedback_text,
        "deadline_s": trial.deadline,
        "doms_thresh_px": trial.guide_min_sep,
        "doms_px": trial.min_sep,
        "doms_thresh_nm": DOMS_THRESHOLD_NM,
        "DOMS": trial.doms_nm,
        "TTMS": trial.ttms,
        "angle_deg": trial.angle,
        "theta1_deg": round(math.degrees(trial.theta1), 3) if trial.theta1 is not None else "",
        "theta2_deg": round(math.degrees(trial.theta2), 3) if trial.theta2 is not None else "",
        "OOP": trial.OOP,
        "TCOP1": trial.TCOP1,
        "TCOP2": trial.TCOP2,
        "ac1_speed": trial.ac1_speed,
        "ac2_speed": trial.ac2_speed,
        "callsign1": trial.callsign1,
        "callsign2": trial.callsign2,
        "aid_onset_s": trial.auto_delay if trial.auto_delay is not None else 0.0,
        "aid_onset_ms": round((trial.auto_delay or 0.0) * 1000, 0),
        **flash_record,
        **{k: "" if timing_record[k] is None else timing_record[k] for k in AUDIT_FIELDS},
        **_display_trial_fields(flip_record),
        "et_mode": tracker.mode,
        "edf_file": tracker.edf_file_for_rows(),
        "et_trialid": trialid if tracker.mode != "none" else "",
        **clock_pair,
        "et_onset_tracker_ms": et_onset,
        **window_stats,
        **aoi_fields,
        "intertrial_q_shown": int(intertrial_shown),
        "intertrial_q_resp": "" if intertrial_resp is None else intertrial_resp,
        "stair_update_idx": "" if trial.stair_update_idx is None else int(trial.stair_update_idx),
    }

    # Staircase diagnostics (if present)
    if getattr(trial, "stair_gap_nm", None) is not None:
        result["stair_gap_nm"] = float(trial.stair_gap_nm)
    if getattr(trial, "stair_step_nm", None) is not None:
        result["stair_step_nm"] = float(trial.stair_step_nm)
    # Per-class mean params used to generate DOMS
    if getattr(trial, "doms_mu_low", None) is not None:
        result["doms_mu_low"] = float(trial.doms_mu_low)
    if getattr(trial, "doms_mu_high", None) is not None:
        result["doms_mu_high"] = float(trial.doms_mu_high)
    # Per-class SD params used to generate DOMS
    if getattr(trial, "doms_sd_low", None) is not None:
        result["doms_sd_low"] = float(trial.doms_sd_low)
    if getattr(trial, "doms_sd_high", None) is not None:
        result["doms_sd_high"] = float(trial.doms_sd_high)
    # SD actually used this trial
    if getattr(trial, "doms_sd", None) is not None:
        result["doms_sd"] = float(trial.doms_sd)

    # PM
    if has_pm_design:
        if trial.is_PM is not None:
            result["is_PM"] = int(trial.is_PM)
        if trial.pm_prop is not None:
            result["PM_prop"] = trial.pm_prop
    
    # Automation
    if trial.automation is not None:
        result["automation"] = trial.automation
        result["aid_label"] = trial.automation
        result["aid_accuracy_setting"] = AUTOMATION_ACC
        # nominal failure probability of the aid
        result["auto_fail_prop"] = (
            float(trial.auto_fail_prop)
            if trial.auto_fail_prop is not None
            else (1.0 - float(AUTOMATION_ACC))
        )
        # followed_aid: 1 = ongoing response matched the aid's label, 0 = the other
        # ongoing response, blank = timeout / PM / no response.
        aid_resp = "conflict" if str(trial.automation).upper() == "CONFLICT" else "nonconflict"
        if response in ("conflict", "nonconflict"):
            result["followed_aid"] = int(response == aid_resp)
    if trial.auto_fail is not None:
        result["aid_correct"] = 1 - int(trial.auto_fail)
        result["auto_fail"] = int(trial.auto_fail)

    # Context
    if trial.context_id is not None:
        result["context_id"] = int(trial.context_id)

    if trial_idx == 0:
        print("Result keys for first trial:", list(result.keys()))

    # --- Formatting / rounding for CSV cleanliness ---
    result["auto_fail_prop"] = _round_or_blank(result.get("auto_fail_prop", ""), 3)

    # staircase + bounds: 3–4 dp is plenty
    for k in (
        "stair_gap_nm", "stair_step_nm",
        "doms_mu_low", "doms_mu_high",
        "doms_sd_low", "doms_sd_high",
        "doms_sd",
    ):
        if k in result:
            result[k] = _round_or_blank(result.get(k, ""), 5)

    return result


# ------------------------------ App class --------------------------------

class ATCLabApp:
    """
    Wrapper class to hold Pygame state and the high-level flow:
    instructions -> trials -> feedback -> questionnaires -> save.
    """
    def __init__(self, has_pm_design: bool, args: argparse.Namespace, drt_enabled: bool, fullscreen: bool = False, timing=None):
        self.timing = timing
        self.run_ts = time.strftime("%Y%m%d_%H%M%S")
        self.has_pm_design = has_pm_design
        self.args = args
        self.drt_enabled = drt_enabled
        self.staircase = DomGapStaircase(on=STAIRCASE_ON, target_acc=TARGET_ACC)
        self.reset_staircase(on=STAIRCASE_ON, target_acc=TARGET_ACC)
        self.doms_stats: Dict[str, Any] = {}
        self.calib_doms_params: Optional[Dict[str, float]] = None
        self.key_conflict_label: str = ""
        self.key_nonconf_label: str = ""
        self.key_pm_label: str = ""
        self.postblock_slider_responses: List[Dict[str, Any]] = []
        self.all_postblock_slider_responses: List[Dict[str, Any]] = []
        self.pilot: bool = bool(getattr(args, "pilot", False))
        self.counterbalance: Optional[Dict[str, Any]] = None
        self.block_schedule: List[Dict[str, Any]] = []
        self.eyetracking_rows: List[Dict[str, Any]] = []
        self._et_calibrated = False
        self._n_edfs = 0                       # EDFs opened in this launch (Host PC name letter)
        self.block_results: List[Dict[str, Any]] = []   # every part of the current block

        # pygame.init() already called in main(), but calling again is harmless
        pygame.display.set_caption("ATC Lab - Eye Tracking")

        # One vsync-locked SCALED window (fullscreen at the desktop size), verified with
        # the PTB clock; raises DisplayTimingError unless --allow-no-vsync was given.
        global DISPLAY_INFO
        self.screen, self.display_info = create_task_display(
            fullscreen=bool(fullscreen),
            windowed_size=(SCREEN_WIDTH, SCREEN_HEIGHT),
            allow_no_vsync=bool(getattr(args, "allow_no_vsync", False)),
            clock_fn=None if timing is None else timing.now,
        )
        DISPLAY_INFO = self.display_info
        # Recompute UI scaling from the REAL surface size.
        configure_scaling_from_surface(self.screen)
        print(f"[DISPLAY] {SCREEN_WIDTH}x{SCREEN_HEIGHT} UI_SCALE={UI_SCALE:.3f} GEOM_SCALE={GEOM_SCALE:.3f}")

        self.clock = pygame.time.Clock()

        script_dir = os.path.dirname(os.path.abspath(__file__))
        font_path = os.path.join(script_dir, "fonts", "Roboto-Light.ttf")

        self.font = pygame.font.Font(font_path, max(14, ui(24)))
        self.font_bold = pygame.font.Font(font_path, max(14, ui(24)))
        self.font_bold.set_bold(True)
        self.aid_label_font = pygame.font.Font(font_path, max(12, ui(AID_LABEL_FONT_BASE)))
        self.aid_font = pygame.font.Font(font_path, max(18, ui(AID_FONT_BASE)))
        self.aid_font.set_bold(True)

        self.info_font = pygame.font.Font(font_path, max(10, ui(INFO_FONT_BASE)))
        self.title_font = pygame.font.Font(font_path, max(18, ui(36)))
        self.feedback_font = pygame.font.Font(font_path, max(18, ui(36)))
        self.feedback_font.set_bold(False)
        self.label_font = pygame.font.Font(font_path, max(10, ui(20)))  

        # participant id (set in run() before instructions)
        self.participant_id: Optional[int] = None
        self.participant_tag: str = "pXXX"

        self.results: List[Dict[str, Any]] = []
        self.all_results: List[Dict[str, Any]] = []
        self.postblock_responses: List[Dict[str, Any]] = []
        self.all_postblock_responses: List[Dict[str, Any]] = []

        # optional uniqueness
        self.used_callsigns = set()

        # Screen geometry -> px_per_deg (from the real surface width) -> padded AOIs.
        global SCREEN_WIDTH_CM, VIEW_DISTANCE_CM, SHOW_AOIS
        SCREEN_WIDTH_CM = float(getattr(args, "screen_width_cm", SCREEN_WIDTH_CM_DEFAULT))
        VIEW_DISTANCE_CM = float(getattr(args, "view_distance_cm", VIEW_DISTANCE_CM_DEFAULT))
        SHOW_AOIS = bool(getattr(args, "show_aois", False))
        configure_aoi_layout(self.info_font, self.aid_label_font, self.aid_font, self.font)
        print(f"[GEOMETRY] {SCREEN_WIDTH} px = {SCREEN_WIDTH_CM} cm at {VIEW_DISTANCE_CM} cm: "
              f"{AOI_LAYOUT.px_per_deg:.2f} px/deg; AOI pad {AOI_PAD_DEG} deg = {AOI_LAYOUT.pad_px:.1f} px")

        # Eye tracker (connects in run(), after the participant number).
        clock_fn = timing.now if timing is not None else time.perf_counter
        self.tracker = make_tracker(
            getattr(args, "eyetracker", "eyelink"),
            ip=getattr(args, "eyelink_ip", None) or "100.1.1.1",
            clock_fn=clock_fn,
        )

    def save_display_check_csv(self) -> str:
        """One row per launch: results_<participant>_<ts>[_PILOT]_DISPLAY_CHECK.csv."""
        self._ensure_results_dir()
        info = getattr(self, "display_info", None) or DISPLAY_INFO
        if info is None:
            return ""
        out_path = os.path.join(RESULTS_DIR, f"results_{self.base_with_participant()}_DISPLAY_CHECK.csv")
        row = display_check_row(info, participant_id=self._participant_value(),
                                run_timestamp=self.run_ts, pilot=int(self.pilot))
        self._write_csv_rows(out_path=out_path, fieldnames=list(DISPLAY_CHECK_FIELDS), rows=[row])
        print(f"[DISPLAY] Saved display check to {out_path}")
        return out_path

    def base_with_participant(self) -> str:
        base = make_base_name(self.args, self.run_ts)
        return f"{self.participant_tag}_{base}"

    def _participant_value(self):
        return "" if self.participant_id is None else int(self.participant_id)

    def _make_continue_button_rect(self) -> pygame.Rect:
        rect = pygame.Rect(0, 0, ui(220), ui(64))
        rect.centerx = SCREEN_WIDTH // 2
        rect.bottom = SCREEN_HEIGHT - ui(90)
        return rect

    def _draw_continue_button(self, rect: pygame.Rect, *, enabled: bool, label: str = "Continue"):
        draw_button(self.screen, self.font, rect, label, enabled=enabled, radius=ui(8))

    def _show_centered_continue_screen(self, *, title: str, lines: List[str]) -> Dict[str, Any]:
        btn_rect = self._make_continue_button_rect()
        min_show_s = float(MIN_SCREEN_TIME_MS) / 1000.0
        start_time = time.perf_counter()

        while True:
            self.clock.tick(FPS)

            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    continue
                if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                    if btn_rect.collidepoint(event.pos) and (time.perf_counter() - start_time) >= min_show_s:
                        return {"quit": False}
                if event.type == pygame.KEYDOWN and is_hard_quit_event(event):
                    return {"quit": True}

            self.screen.fill(BG_COLOR)
            draw_centered_instruction_screen(
                screen=self.screen,
                title_font=self.title_font,
                body_font=self.font,
                bold_font=self.font_bold,
                title=title,
                lines=lines,
                bottom=btn_rect.top - ui(30),
            )
            self._draw_continue_button(
                btn_rect,
                enabled=(time.perf_counter() - start_time) >= min_show_s,
            )
            pygame.display.flip()

    def _ensure_results_dir(self):
        os.makedirs(RESULTS_DIR, exist_ok=True)

    def _build_block_output_path(self, *, block_order: int, block_name: str, suffix: str = "",
                                 part: Optional[int] = None) -> str:
        """results_<base>_bNN_<BLOCK>[_P<part>]<suffix>.csv; the _P<part> tag only for blocks with
        more than one part (the trial CSV and EDF of each part of a main block)."""
        base = self.base_with_participant()
        tag = block_tag(block_order)
        bname = str(block_name).upper()
        if part is not None and self._block_n_parts(bname) > 1:
            bname = f"{bname}_P{int(part)}"
        return os.path.join(RESULTS_DIR, f"results_{base}_{tag}_{bname}{suffix}.csv")

    def _write_csv_rows(
        self,
        *,
        out_path: str,
        fieldnames: List[str],
        rows: List[Dict[str, Any]],
        mode: str = "w",
        write_header: bool = True,
    ):
        with open(out_path, mode, newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            if write_header:
                writer.writeheader()
            if rows:
                writer.writerows(rows)

    def _copy_rows_with_defaults(self, rows: List[Dict[str, Any]], fieldnames: List[str]) -> List[Dict[str, Any]]:
        out = []
        for row in rows:
            rr = dict(row)
            for key in fieldnames:
                if key not in rr or rr[key] is None:
                    rr[key] = ""
            out.append(rr)
        return out

    def _copy_rows_with_block_metadata(
        self,
        rows: List[Dict[str, Any]],
        *,
        block_name: str,
        block_idx: int,
        fieldnames: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        out = []
        for row in rows:
            rr = dict(row)
            rr["participant_id"] = self._participant_value()
            rr["block"] = str(block_name)
            rr["block_idx"] = int(block_idx)
            if fieldnames is not None:
                for key in fieldnames:
                    if key not in rr or rr[key] is None:
                        rr[key] = ""
            out.append(rr)
        return out

    def _normalize_block_name(self, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = str(value).strip()
        if value == "":
            return None
        return value.lstrip("-").strip().upper()

    def _find_block(self, name_upper: str):
        for i, block in enumerate(BLOCKS):
            bname = str(block.get("name", f"BLOCK{i+1}")).strip().upper()
            if bname == name_upper:
                return (i, block)
        return None

    def _resolve_blocks_to_run(self):
        requested = self._normalize_block_name(getattr(self.args, "block", None))
        part = getattr(self.args, "part", None)

        if part is not None and requested is None:
            raise SystemExit("[CLI] --part needs --block (e.g. --block MANUAL --part 2).")

        if requested is not None:
            found = self._find_block(requested)
            if found is None:
                valid = ", ".join(str(b.get("name", f"BLOCK{i+1}")) for i, b in enumerate(BLOCKS))
                raise SystemExit(f"[CLI] Unknown --block {requested!r}. Valid block names: {valid}")
            if part is not None:
                n_parts = len(self._block_part_sizes(found[1]))
                if n_parts < 2 or not 1 <= int(part) <= n_parts:
                    raise SystemExit(f"[CLI] --part {part} is not valid for {requested}: it has {n_parts} "
                                     f"part(s); give --part only for a main block (1..{N_PARTS}).")
            return [found]

        calibration = self._find_block("CALIBRATION")
        main = {name: self._find_block(name) for name in MAIN_BLOCK_NAMES}
        missing = [name for name, block in [("CALIBRATION", calibration), *main.items()] if block is None]
        if missing:
            raise SystemExit(f"[BLOCKS] Missing block(s) in BLOCKS: {', '.join(missing)}")

        alloc = self._counterbalance_allocation()
        order_names = alloc["block_order"]
        print(
            f"[CB-BLOCKS] participant_id={self.participant_id} => counterbalance row "
            f"{alloc['counterbalance_row']}, order #{alloc['condition_order_idx']}: {order_names}"
        )
        return [calibration] + [main[name] for name in order_names]

    def _counterbalance_allocation(self) -> Dict[str, Any]:
        if self.counterbalance is None:
            self.counterbalance = counterbalance_allocation_for_participant(self.participant_id)
        return self.counterbalance

    def _set_key_mapping(self):
        mapping = key_mapping_for_flip(bool(self._counterbalance_allocation()["key_flip"]))

        global KEY_CONFLICT, KEY_NONCONFLICT
        KEY_CONFLICT = mapping["conflict_key"]
        KEY_NONCONFLICT = mapping["nonconflict_key"]

        self.key_conflict_label = pygame.key.name(KEY_CONFLICT).upper()
        self.key_nonconf_label = pygame.key.name(KEY_NONCONFLICT).upper()
        self.key_pm_label = pygame.key.name(pygame.K_9).upper()

        print(
            f"[CB-KEYS] {self.key_conflict_label}=CONFLICT, "
            f"{self.key_nonconf_label}=NON-CONFLICT, "
            f"{self.key_pm_label}=PM"
        )

    def _resolve_trial_generation_params(self, block_name: str) -> Dict[str, Any]:
        params = {
            "mu_low_start": 2.5,
            "mu_high_start": 7.5,
            "doms_sd": 0.5,
            "doms_sd_low": None,
            "doms_sd_high": None,
        }

        if str(block_name).upper() not in MAIN_BLOCK_NAMES:
            return params

        calib = dict(self.calib_doms_params) if self.calib_doms_params else None
        if calib is None:
            calib = load_latest_calibration_doms_params(
                results_dir=RESULTS_DIR,
                participant_tag=self.participant_tag,
                pilot=self.pilot,
            )
            if calib is not None:
                print(f"[{block_name}] Loaded CALIBRATION DOMS params from disk:", calib)

        if calib is not None:
            params["mu_low_start"] = float(calib["mu_low_start"])
            params["mu_high_start"] = float(calib["mu_high_start"])
            params["doms_sd_low"] = float(calib["doms_sd_low"])
            params["doms_sd_high"] = float(calib["doms_sd_high"])
        return params

    def _annotate_trial_result(self, result: Dict[str, Any], *, block_name: str, block_idx: int,
                               part: int = 1, block_trial_idx: Optional[int] = None):
        result["block"] = block_name
        result["block_idx"] = int(block_idx)
        result["part"] = int(part)
        result["block_trial_idx"] = int(block_trial_idx if block_trial_idx is not None
                                        else result.get("trial_idx", 0))
        result["participant_id"] = self._participant_value()
        result["key_conflict"] = self.key_conflict_label
        result["key_nonconf"] = self.key_nonconf_label
        result["key_pm"] = self.key_pm_label if self.has_pm_design else ""
        alloc = self.counterbalance or {}
        result["counterbalance_row"] = alloc.get("counterbalance_row", "")
        result["condition_order_idx"] = alloc.get("condition_order_idx", "")
        result["block_order"] = alloc.get("block_order_str", "")
        result["pilot"] = int(self.pilot)

    def _update_staircase_from_result(self, trial: TrialSpec, result: Dict[str, Any]):
        if not self.staircase.on or bool(getattr(trial, "is_PM", False)):
            return

        correct = result.get("correct", "")
        if correct in (0, 1, "0", "1"):
            self.staircase.update(correct=bool(int(correct)))
        else:
            self.staircase.update(correct=False)

    def _reset_block_buffers(self):
        self.results = []
        self.block_results = []
        self.postblock_slider_responses = []
        self.postblock_responses = []

    def _prepare_block(self, block: Dict[str, Any], block_name: str):
        apply_block_settings(block)
        self.drt_enabled = bool(block.get("DRT_ON", self.args.drt))
        print(f"[{block_name}] DRT_ON={self.drt_enabled}")

        if bool(block.get("RESET_STAIRCASE", True)):
            self.reset_staircase(on=STAIRCASE_ON, target_acc=TARGET_ACC)
        else:
            self.staircase.on = bool(STAIRCASE_ON)
            self.staircase.target_acc = float(TARGET_ACC)

        self._reset_block_buffers()

    def _summary_exclusion_trials(self, block_name: str) -> int:
        if str(block_name).upper() in MAIN_BLOCK_NAMES:
            return 0
        if not bool(STAIRCASE_ON):
            return 0
        return int(PILOT_CALIB_EXCLUDE_FIRST) if self.pilot else int(STAIRCASE_BURNIN)

    def _summary_last_n(self, block_name: str) -> Optional[int]:
        if str(block_name).upper() != "CALIBRATION":
            return None
        return int(PILOT_CALIB_SUMMARY_LAST_N) if self.pilot else int(CALIB_SUMMARY_LAST_N)

    def _block_part_sizes(self, block: Dict[str, Any]) -> List[int]:
        return block_part_sizes(block, pilot=self.pilot)

    def _block_n_trials(self, block: Dict[str, Any]) -> int:
        """Trials in a whole block (condition), over all of its parts."""
        return sum(self._block_part_sizes(block))

    def _block_n_parts(self, block_name: str) -> int:
        found = self._find_block(str(block_name).strip().upper())
        return int(found[1].get("N_PARTS", 1)) if found else 1

    def _parts_to_run(self, block: Dict[str, Any]) -> List[int]:
        """Every part of the block, or only --part N (single-block runs of a main block)."""
        n = len(self._block_part_sizes(block))
        requested = getattr(self.args, "part", None)
        if requested is None:
            return list(range(1, n + 1))
        return [int(requested)]

    def _cache_calibration_doms_params(self, block_name: str):
        if str(block_name).upper() != "CALIBRATION":
            return

        stats = dict(self.doms_stats or {})

        def _ok(value):
            return isinstance(value, (int, float)) and (not math.isnan(value)) and math.isfinite(value)

        if (
            stats.get("n_conflict", 0) >= 5
            and stats.get("n_nonconflict", 0) >= 5
            and _ok(stats.get("mean_conflict"))
            and _ok(stats.get("sd_conflict"))
            and _ok(stats.get("mean_nonconflict"))
            and _ok(stats.get("sd_nonconflict"))
        ):
            self.calib_doms_params = {
                "mu_low_start": float(stats["mean_conflict"]),
                "mu_high_start": float(stats["mean_nonconflict"]),
                "doms_sd_low": max(1e-6, float(stats["sd_conflict"])),
                "doms_sd_high": max(1e-6, float(stats["sd_nonconflict"])),
            }
            print("[CALIBRATION] Cached DOMS params for later blocks:", self.calib_doms_params)
        else:
            self.calib_doms_params = None
            print("[CALIBRATION] DOMS stats insufficient; not caching for later blocks.")

    def _run_postblock_slider_flow(self, *, block_name: str, block_order: int) -> bool:
        if not ENABLE_POSTBLOCK_SLIDERS:
            return False

        slider_responses = run_postblock_slider_questions(
            self.screen,
            self.clock,
            self.font,
            block_name=block_name,
            title_font=self.title_font,
        )
        if isinstance(slider_responses, dict) and slider_responses.get("quit"):
            return True

        self.postblock_slider_responses = slider_responses if isinstance(slider_responses, list) else []
        self.save_postblock_slider_results(
            block_order=block_order,
            block_name=block_name,
            block_idx=block_order,
        )
        self.all_postblock_slider_responses.extend(
            self._copy_rows_with_block_metadata(
                self.postblock_slider_responses,
                block_name=block_name,
                block_idx=block_order,
            )
        )
        return False

    def _run_postblock_questionnaire_flow(self, *, block_name: str, block_order: int) -> bool:
        if not ENABLE_POSTBLOCK_QUESTIONS:
            return False

        intro = run_questionnaire_intro_screen(self.screen, self.clock, self.font, self.title_font)
        if isinstance(intro, dict) and intro.get("quit"):
            return True

        questionnaire = run_postblock_questionnaire(
            self.screen,
            self.clock,
            self.font,
            base_name=block_name,
            label_font=self.label_font,
        )
        if isinstance(questionnaire, dict) and questionnaire.get("quit"):
            return True

        self.postblock_responses = questionnaire if isinstance(questionnaire, list) else []
        self.save_postblock_results(
            block_order=block_order,
            block_name=block_name,
            block_idx=block_order,
        )
        self.all_postblock_responses.extend(
            self._copy_rows_with_block_metadata(
                self.postblock_responses,
                block_name=block_name,
                block_idx=block_order,
            )
        )
        return False

    def _finalize_experiment(self, *, ran_multiple_blocks: bool):
        if ran_multiple_blocks:
            self.save_combined_results_csv(suffix="b00_ALL")

        self.save_postblock_all_results()
        self.save_postblock_slider_all_results()

        final_score_pct = self.compute_final_performance_score()
        run_experiment_complete_screen(
            self.screen,
            self.clock,
            self.font,
            performance_score_pct=final_score_pct,
        )
        pygame.quit()

    def reset_staircase(self, *, on: bool, target_acc: float):
        # preserve starting params from globals
        self.staircase = DomGapStaircase(
            on=bool(on),
            target_acc=float(target_acc),
        )

    def compute_doms_summary(
        self,
        exclude_first_trials: int = STAIRCASE_BURNIN,
        summary_last_n: Optional[int] = CALIB_SUMMARY_LAST_N,
        rows: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Compute realised DOMS mean/sd separately for conflict vs non-conflict.

        Rules:
          - exclude PM trials
          - exclude the first `exclude_first_trials` burn-in trials of THIS BLOCK
          - from the remaining eligible trials, optionally keep only the last
            `summary_last_n` trials (across both classes combined)
        Trials are ordered by their position in the block (block_trial_idx, over
        all parts); rows default to self.results.
        """
        def _is_pm_row(r: Dict[str, Any]) -> bool:
            try:
                return int(r.get("is_PM", 0)) == 1
            except Exception:
                return False

        def _get_trial(r: Dict[str, Any]) -> Optional[int]:
            v = r.get("block_trial_idx", r.get("trial_idx", ""))
            if v in ("", None):
                return None
            try:
                return int(v)  # 1-based
            except Exception:
                return None

        def _get_doms(r: Dict[str, Any]) -> Optional[float]:
            v = r.get("DOMS", None)
            if v is None or v == "":
                return None
            try:
                x = float(v)
                if math.isnan(x):
                    return None
                return x
            except Exception:
                return None

        def _get_is_conflict(r: Dict[str, Any]) -> Optional[bool]:
            try:
                return int(r.get("is_conflict", 0)) == 1
            except Exception:
                return None

        # ---------- collect eligible trials first ----------
        eligible_rows = []

        for r in (self.results if rows is None else rows):
            if _is_pm_row(r):
                continue

            ti = _get_trial(r)
            if ti is None:
                continue
            if ti <= int(exclude_first_trials):
                continue

            doms = _get_doms(r)
            if doms is None:
                continue

            is_conf = _get_is_conflict(r)
            if is_conf is None:
                continue

            eligible_rows.append({
                "trial_idx": ti,
                "DOMS": doms,
                "is_conflict": is_conf,
            })

        # keep chronological order, then take last N if requested
        eligible_rows.sort(key=lambda x: x["trial_idx"])

        last_n_setting = None if summary_last_n is None else int(summary_last_n)
        if last_n_setting is not None and last_n_setting > 0:
            eligible_rows = eligible_rows[-last_n_setting:]

        n_trials_summarised = len(eligible_rows)

        xs_conf = [r["DOMS"] for r in eligible_rows if r["is_conflict"]]
        xs_non  = [r["DOMS"] for r in eligible_rows if not r["is_conflict"]]
        xs_abs  = [abs(r["DOMS"] - DOMS_THRESHOLD_NM) for r in eligible_rows]

        def _mean_sd(xs: List[float]) -> tuple[float, float, int]:
            n = len(xs)
            if n == 0:
                return (float("nan"), float("nan"), 0)
            m = sum(xs) / n
            if n < 2:
                return (m, float("nan"), n)
            var = sum((x - m) ** 2 for x in xs) / (n - 1)
            return (m, math.sqrt(var), n)

        _, _, n_c = _mean_sd(xs_conf)
        _, _, n_n = _mean_sd(xs_non)

        mean_absdiff, sd_absdiff, n_abs = _mean_sd(xs_abs)

        mean_conflict = float("nan")
        mean_nonconflict = float("nan")

        if n_abs > 0 and not math.isnan(mean_absdiff):
            mean_conflict = DOMS_THRESHOLD_NM - mean_absdiff
            mean_nonconflict = DOMS_THRESHOLD_NM + mean_absdiff

        return {
            "exclude_first_trials": int(exclude_first_trials),
            "summary_last_n_setting": "" if last_n_setting is None else int(last_n_setting),
            "n_trials_summarised": int(n_trials_summarised),

            # keep class counts for diagnostics / sanity checks
            "n_conflict": int(n_c),
            "n_nonconflict": int(n_n),

            # symmetric calibration summary
            "mean_absdiff": mean_absdiff,
            "sd_absdiff": sd_absdiff,

            "mean_conflict": mean_conflict,
            "sd_conflict": sd_absdiff,
            "mean_nonconflict": mean_nonconflict,
            "sd_nonconflict": sd_absdiff,
        }

    def save_doms_summary_csv(self, *, block_order: int, block_name: str) -> Optional[str]:
        if not getattr(self, "doms_stats", None):
            return None

        os.makedirs(RESULTS_DIR, exist_ok=True)

        base = self.base_with_participant()
        tag = block_tag(block_order)
        bname = str(block_name).upper()

        out_path = os.path.join(RESULTS_DIR, f"results_{base}_{tag}_{bname}_DOMS_SUMMARY.csv")

        fieldnames = [
            "participant_id",
            "exclude_first_trials",
            "summary_last_n_setting",
            "n_trials_summarised",
            "n_conflict",
            "n_nonconflict",
            "mean_absdiff",
            "sd_absdiff",
            "mean_conflict",
            "sd_conflict",
            "mean_nonconflict",
            "sd_nonconflict",
        ]

        row = dict(self.doms_stats)
        row["participant_id"] = "" if self.participant_id is None else int(self.participant_id)

        for k in (
            "mean_absdiff", "sd_absdiff",
            "mean_conflict", "sd_conflict",
            "mean_nonconflict", "sd_nonconflict"
        ):
            if k in row and isinstance(row[k], (int, float)) and not math.isnan(row[k]):
                row[k] = round(float(row[k]), 5)

        write_header = not os.path.exists(out_path)
        with open(out_path, "a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            if write_header:
                w.writeheader()
            w.writerow(row)

        print(f"DOMS summary saved to: {out_path}")
        return out_path

    def compute_final_performance_score(self) -> float:
        """
        Overall accuracy across MANUAL, AUTOMATION1 and AUTOMATION2 only (as the original).
        Timeouts and missing responses count as incorrect.
        """
        score_blocks = set(MAIN_BLOCK_NAMES)

        rows = [
            r for r in self.all_results
            if str(r.get("block", "")).strip().upper() in score_blocks
        ]

        n_total = len(rows)
        if n_total == 0:
            return 0.0

        n_correct = 0
        for r in rows:
            c = r.get("correct", "")
            if c in (1, "1"):
                n_correct += 1
            # everything else counts as incorrect, including timeout blanks

        return 100.0 * n_correct / n_total
  
    def show_instructions(self):
        conf_letter = pygame.key.name(KEY_CONFLICT).upper()
        nonconf_letter = pygame.key.name(KEY_NONCONFLICT).upper()
        key_line_1 = f"Press {conf_letter} if you think the aircraft will pass within 5nm (CONFLICT)"
        key_line_2 = f"Press {nonconf_letter} if you think the aircraft will not pass within 5nm (NON-CONFLICT)"

        if self.has_pm_design:
            instructions = [
                "As a reminder, on each trial you will see two aircraft moving on converging flight paths ",
                "toward a central crossing point. You’ll be shown a similar number of ",
                "conflict and non-conflict pairs. You must judge whether you think each ",
                "pair will conflict or not at any point during their flights.",

                "",

                key_line_1,
                key_line_2,

                "",

                "On some trials a special PROSPECTIVE MEMORY event will occur.",
                "On those trials press '9' instead of D/J",

                "",

                "Try to respond as quickly and accurately as possible",
            ]
        else:
            instructions = [
                "As a reminder, on each trial you will see two aircraft moving on converging flight paths ",
                "toward a central crossing point. You’ll be shown a similar number of ",
                "conflict and non-conflict pairs. You must judge whether you think each ",
                "pair will conflict or not at any point during their flights.",

                "",

                key_line_1,
                key_line_2,

                "",

                "Try to respond as quickly and accurately as possible",
            ]

        result = self._show_centered_continue_screen(
            title="CONFLICT DETECTION TASK",
            lines=instructions,
        )
        if result.get("quit"):
            pygame.quit()
            raise SystemExit

    def show_block_instructions(self, block_name: str):
        key = str(block_name).strip().upper()
        slides = BLOCK_INSTRUCTIONS.get(key, None)

        if not slides:
            return {"quit": False}

        # Backward compatibility
        if isinstance(slides, dict):
            slides = [slides]

        for slide in slides:
            title = str(slide.get("title", f"{key} BLOCK")).strip()
            body = str(slide.get("body", "")).strip()
            side_margin = ui(120)
            max_w = max(ui(600), SCREEN_WIDTH - 2 * side_margin)
            body_lines = wrap_text_lines(self.font, body, max_w)
            result = self._show_centered_continue_screen(title=title, lines=body_lines)
            if result.get("quit"):
                return {"quit": True}

        return {"quit": False}
  
    def _untracked_tracker(self):
        """NullTracker for blocks that are not eye-tracked (CALIBRATION): rows say et_mode none."""
        if getattr(self, "_null_tracker", None) is None:
            timing = getattr(self, "timing", None)
            self._null_tracker = NullTracker(clock_fn=timing.now if timing is not None else time.perf_counter)
        return self._null_tracker

    def run_trials(self, n_trials: int, block_name: str, block_idx: int, part: int = 1, part_offset: int = 0):
        """One part of a block: n_trials with their own exact-count schedule. The trial counter
        counts within the part; block_trial_idx = part_offset + trial_idx."""
        total_trials = n_trials
        tracker = self.tracker if block_is_eye_tracked(block_name) else self._untracked_tracker()
        params = self._resolve_trial_generation_params(block_name)
        sd_low_label = (
            "NA" if params["doms_sd_low"] is None else f"{params['doms_sd_low']:.3f}"
        )
        sd_high_label = (
            "NA" if params["doms_sd_high"] is None else f"{params['doms_sd_high']:.3f}"
        )

        print(
            f"[{block_name}] DOMS params: "
            f"mu_low={params['mu_low_start']:.3f}, sd_low={sd_low_label}; "
            f"mu_high={params['mu_high_start']:.3f}, sd_high={sd_high_label}"
        )

        # Exact-count schedule: conflict balance and aid correctness.
        self.block_schedule = build_block_schedule(
            total_trials,
            automation_on=bool(AUTOMATION_ON),
            aid_acc=float(AUTOMATION_ACC),
        )
        if AUTOMATION_ON:
            n_aid_correct = sum(1 for t in self.block_schedule if t["aid_correct"])
            print(f"[{block_name} part {part}] Schedule: {n_aid_correct}/{total_trials} aid-correct "
                  f"(aid accuracy setting {AUTOMATION_ACC})")
        n_rejections = 0

        for i in range(total_trials):
            planned = self.block_schedule[i]
            trial = build_atc_trial(
                x_dim=SCREEN_WIDTH,
                aspect_ratio=SCREEN_HEIGHT / SCREEN_WIDTH,
                angle_deg=90.0,
                speed_range=(400, 650),
                mu_low_start=params["mu_low_start"],
                mu_high_start=params["mu_high_start"],
                doms_sd=params["doms_sd"],
                doms_sd_low=params["doms_sd_low"],
                doms_sd_high=params["doms_sd_high"],
                doms_low_bounds=(0.0, DOMS_THRESHOLD_NM - DOMS_EPS_NM),
                doms_high_bounds=(DOMS_THRESHOLD_NM + DOMS_EPS_NM, 10.0),
                ttms_range=(140, 210),
                flight_level=370,
                default_deadline=DEADLINE_SEC,
                callsigns=None,
                enforce_unique_callsigns=True,
                used_callsigns=self.used_callsigns,
                pm_prop=self.args.pm_prop,
                staircase=self.staircase,
                is_conflict_target=planned["is_conflict_target"],
                aid_correct=planned["aid_correct"],
            )
            n_rejections += int(trial.aoi_rejections or 0)
            et_context = {
                "trialid": f"B{int(block_idx)}P{int(part)}T{i + 1}",
                "block": block_name,
                "block_idx": int(block_idx),
                "part": int(part),
                "trial_idx": i + 1,
                "block_trial_idx": int(part_offset) + i + 1,
                "condition": block_condition_label(block_name),
            }
 
            res = run_trial(
                screen=self.screen,
                clock=self.clock,
                font=self.font,
                info_font=self.info_font,
                feedback_font=self.feedback_font,
                trial=trial,
                trial_idx=i,
                total_trials=total_trials,
                has_pm_design=self.has_pm_design,
                drt_enabled=self.drt_enabled,
                aid_label_font=self.aid_label_font,
                aid_font=self.aid_font,
                run_ts=self.run_ts,
                timing=self.timing,
                tracker=tracker,
                et_context=et_context,
            )

            self._annotate_trial_result(res, block_name=block_name, block_idx=block_idx, part=part,
                                        block_trial_idx=int(part_offset) + i + 1)

            if "quit" in res and res["quit"]:
                break

            self.results.append(res)
            self._update_staircase_from_result(trial, res)
        print(f"[{block_name} part {part}] Trial geometry re-draws: {n_rejections} over {len(self.results)} trials")

    # ---------------- Eye tracker: session, blocks, per-launch CSV ----------------

    def _et_geometry(self) -> Dict[str, Any]:
        return {"screen_width_cm": SCREEN_WIDTH_CM, "view_distance_cm": VIEW_DISTANCE_CM,
                "px_per_deg": round(current_px_per_deg(), 4),
                "calibration_area_proportion": calibration_area_proportion()}

    def _et_open_session(self):
        """Connect (fails loudly for eyelink), send the setup commands, set up calibration graphics."""
        self.tracker.open_session(self.screen.get_size(), self._et_geometry(), screen=self.screen,
                                  bg_color=BG_COLOR, fg_color=ELEMENT_COLOR, font=self.font)
        print(f"[EYETRACKER] mode={self.tracker.mode} version={self.tracker.tracker_version!r}")

    def _et_start_part(self, *, block_order: int, block_name: str, part: int = 1) -> Optional[Dict[str, Any]]:
        """Per-part EDF, (re)calibration and drift check, before the part's first trial.

        Blocks that are not eye-tracked (CALIBRATION) get nothing: no EDF, no set-up (None).
        The first recorded part of a launch gets the camera set-up, calibration and validation
        (in a full session: part 1 of the first condition); every later part gets the operator
        screen (C = recalibrate) first. Every recorded part ends its start with a drift check.
        Option/Alt+Q on the operator screen returns {"quit": True} with nothing recorded.
        """
        if not block_is_eye_tracked(block_name):
            return None
        info: Dict[str, Any] = {"calibration_done": 0}
        if self.tracker.mode == "none":
            return info
        self._n_edfs = int(getattr(self, "_n_edfs", 0)) + 1
        host = edf_host_name(self._n_edfs, self.run_ts)
        local = self._build_block_output_path(block_order=block_order, block_name=block_name, part=part)[:-4] + ".edf"
        preamble = (f"ATC eye tracking participant {self._participant_value()} block {block_name} "
                    f"part {int(part)} run {self.run_ts}")
        self.tracker.open_block_file(host, local, preamble=preamble)
        if not self._et_calibrated:
            info.update(self.tracker.calibrate())             # first recorded part: camera setup + calibration + validation
            self._et_calibrated = True
        else:
            choice = run_et_operator_screen(self.screen, self.clock, self.font, block_name)
            if choice == "quit":
                return {"quit": True}
            if choice == "recalibrate":
                info.update(self.tracker.calibrate())
        info.update(self.tracker.drift_check(SCREEN_WIDTH // 2, SCREEN_HEIGHT // 2))
        avg, mx = info.get("validation_avg_err_deg", ""), info.get("validation_max_err_deg", "")
        if avg != "":
            ok = info.get("validation_meets_recommendation", "") == "1"
            print(f"[EYETRACKER] validation avg {avg} deg, max {mx} deg "
                  f"({'meets' if ok else 'DOES NOT meet'} the recommended avg < {RECOMMENDED_AVG_ERR_DEG} / "
                  f"max < {RECOMMENDED_MAX_ERR_DEG} deg)")
        self.tracker.message(f"BLOCK_START {block_name} {block_order} PART {int(part)}")
        return info

    def _et_end_part(self, *, block_order: int, block_name: str, part: int = 1,
                     started: Optional[Dict[str, Any]] = None):
        """Close and transfer the part's EDF; one row per recorded part in the per-launch CSV."""
        if started is None:                     # not eye-tracked (CALIBRATION): nothing to close or log
            return
        self.tracker.message(f"BLOCK_END {block_name} {block_order} PART {int(part)}")
        transfer = self.tracker.close_and_transfer()
        row = {k: "" for k in ET_BLOCK_FIELDS}
        row.update(self.tracker.session_fields())
        row.update({k: v for k, v in started.items() if k in row})
        row.update(
            participant_id=self._participant_value(), run_timestamp=self.run_ts, pilot=int(self.pilot),
            block=block_name, block_idx=int(block_order), part=int(part), edf_host_name=self.tracker.edf_host_name,
            edf_local_path=transfer.get("edf_local_path", ""), edf_transfer_status=transfer.get("edf_transfer_status", ""),
            edf_bytes=transfer.get("edf_bytes", ""), n_trials_recorded=self.tracker.n_trials_recorded,
            blocking_calls_in_window=len(self.tracker.window_violations),
            logged_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self.eyetracking_rows.append(row)
        self.save_eyetracking_csv()
        print(f"[EYETRACKER] {block_name} part {part}: {row['edf_transfer_status']} {row['edf_local_path']}")

    def save_eyetracking_csv(self) -> str:
        """One row per recorded part: results_<participant>_<ts>[_PILOT]_EYETRACKING.csv (rewritten after each part)."""
        self._ensure_results_dir()
        out_path = os.path.join(RESULTS_DIR, f"results_{self.base_with_participant()}_EYETRACKING.csv")
        self._write_csv_rows(out_path=out_path, fieldnames=list(ET_BLOCK_FIELDS), rows=self.eyetracking_rows)
        return out_path

    def save_results_csv(self, *, block_order: int, block_name: str, part: Optional[int] = None):
        """The current part's trials: results_<base>_bNN_<BLOCK>[_P<part>].csv."""
        if not getattr(self, "results", None):
            print("No results to save.")
            return None

        self._ensure_results_dir()
        out_path = self._build_block_output_path(block_order=block_order, block_name=block_name, part=part)
        fieldnames = list(ALL_RESULT_FIELDS)
        rows = [normalize_result_row(r, fieldnames) for r in self.results]
        self._write_csv_rows(out_path=out_path, fieldnames=fieldnames, rows=rows)
        print(f"Results saved to: {out_path}")
        return out_path

    def save_combined_results_csv(self, suffix: str = "b00_ALL"):
        if not getattr(self, "all_results", None):
            print("No combined results to save.")
            return None

        self._ensure_results_dir()
        base = self.base_with_participant()
        out_path = os.path.join(RESULTS_DIR, f"results_{base}_{suffix}.csv")
        fieldnames = list(ALL_RESULT_FIELDS)
        rows = [normalize_result_row(r, fieldnames) for r in self.all_results]
        self._write_csv_rows(out_path=out_path, fieldnames=fieldnames, rows=rows)
        print(f"Combined results saved to: {out_path}")
        return out_path

    def save_postblock_slider_results(self, *, block_order: int, block_name: str, block_idx: int):
        """
        Save ONLY the post-block slider responses for this block.
        """
        if not self.postblock_slider_responses:
            return

        self._ensure_results_dir()
        out_path = self._build_block_output_path(
            block_order=block_order,
            block_name=block_name,
            suffix="_POSTBLOCK_SLIDERS",
        )
        fieldnames = [
            "participant_id",
            "block",
            "block_idx",
            "slider_idx",
            "slider_key",
            "question",
            "response",
            "scale_min",
            "scale_max",
        ]
        rows = self._copy_rows_with_block_metadata(
            self.postblock_slider_responses,
            block_name=block_name,
            block_idx=block_idx,
            fieldnames=fieldnames,
        )
        self._write_csv_rows(out_path=out_path, fieldnames=fieldnames, rows=rows)
        print(f"Saved {len(rows)} post-block slider responses to {out_path}")

    def save_postblock_slider_all_results(self):
        """
        Save all post-block slider responses across blocks into one CSV.
        """
        self._ensure_results_dir()
        base = self.base_with_participant()
        out_path = os.path.join(RESULTS_DIR, f"results_{base}_b00_POSTBLOCK_SLIDERS_ALL.csv")
        fieldnames = [
            "participant_id",
            "block",
            "block_idx",
            "slider_idx",
            "slider_key",
            "question",
            "response",
            "scale_min",
            "scale_max",
        ]
        rows = self._copy_rows_with_defaults(
            getattr(self, "all_postblock_slider_responses", None) or [],
            fieldnames,
        )
        self._write_csv_rows(out_path=out_path, fieldnames=fieldnames, rows=rows)
        print(f"Combined post-block slider responses saved to: {out_path} (n_rows={len(rows)})")
        return out_path
  
    def save_postblock_results(self, *, block_order: int, block_name: str, block_idx: int):
        """
        Saves ONLY the post-block questionnaire responses for this block.
        Includes: participant_id, block, block_idx
        """
        if not self.postblock_responses:
            return

        self._ensure_results_dir()
        q_path = self._build_block_output_path(
            block_order=block_order,
            block_name=block_name,
            suffix="_POSTBLOCK",
        )
        q_fieldnames = [
            "participant_id",
            "block",
            "block_idx",
            "question_idx",
            "question",
            "left_anchor",
            "right_anchor",
            "response",
            "scale_min",
            "scale_max",
        ]

        rows = self._copy_rows_with_block_metadata(
            self.postblock_responses,
            block_name=block_name,
            block_idx=block_idx,
            fieldnames=q_fieldnames,
        )
        self._write_csv_rows(
            out_path=q_path,
            fieldnames=q_fieldnames,
            rows=rows,
            mode="a",
            write_header=not os.path.exists(q_path),
        )
        print(f"Saved {len(rows)} post-block responses to {q_path}")

    def save_postblock_all_results(self):
        """
        Save ALL post-block questionnaire rows across blocks into one CSV.
        Filename ends with: POSTBLOCK_ALL.csv
        Always writes the file (even if zero rows), so you reliably get the header.
        """
        self._ensure_results_dir()
        base = self.base_with_participant()
        out_path = os.path.join(RESULTS_DIR, f"results_{base}_b00_POSTBLOCK_ALL.csv")
        q_fieldnames = [
            "participant_id",
            "block",
            "block_idx",
            "question_idx",
            "question",
            "left_anchor",
            "right_anchor",
            "response",
            "scale_min",
            "scale_max",
        ]
        rows = self._copy_rows_with_defaults(
            getattr(self, "all_postblock_responses", None) or [],
            q_fieldnames,
        )
        self._write_csv_rows(out_path=out_path, fieldnames=q_fieldnames, rows=rows)
        print(f"Combined post-block responses saved to: {out_path} (n_rows={len(rows)})")
        return out_path

    def run(self):
        pid_res = run_participant_number_screen(self.screen, self.clock, self.font)
        if isinstance(pid_res, dict) and pid_res.get("quit"):
            pygame.quit()
            return

        self.participant_id = int(pid_res["participant"])
        self.participant_tag = f"p{self.participant_id:03d}"
        self._set_key_mapping()
        blocks_to_run = self._resolve_blocks_to_run()
        self.save_display_check_csv()
        # Connect at launch (an unreachable Host PC stops the session before the staircase), but
        # only if something in this launch is recorded; nothing is set up or recorded until the
        # first eye-tracked part (in a full session: part 1 of the first condition).
        if any(block_is_eye_tracked(block.get("name", "")) for _, block in blocks_to_run):
            self._et_open_session()
        try:
            self._run_blocks(blocks_to_run)
        finally:
            if self.tracker.session_open:
                self.tracker.close_session()

    def _needs_first_et_setup(self, block_name: str) -> bool:
        """True if this part starts with the launch's first camera set-up (see _et_start_part)."""
        return (block_is_eye_tracked(block_name) and self.tracker.mode != "none"
                and not self._et_calibrated)

    def _run_part(self, *, block_name: str, block_order: int, part: int, sizes: List[int]) -> bool:
        """One part: EDF + set-up / operator screen + drift check, trials, EDF transfer, part CSV.

        The launch's first camera set-up is preceded by the "wait for the experimenter" screen,
        shown before the EDF is opened so that quitting there leaves no empty EDF. Returns True
        if the session was quit on that screen or on the operator screen.
        """
        self.results = []
        if self._needs_first_et_setup(block_name):
            res = run_et_wait_screen(self.screen, self.clock, self.font)
            if isinstance(res, dict) and res.get("quit"):
                return True
        et_started = self._et_start_part(block_order=block_order, block_name=block_name, part=part)
        if et_started is not None and et_started.get("quit"):
            return True
        self.run_trials(n_trials=sizes[part - 1], block_name=block_name, block_idx=block_order,
                        part=part, part_offset=sum(sizes[:part - 1]))
        self._et_end_part(block_order=block_order, block_name=block_name, part=part, started=et_started)
        self.save_results_csv(block_order=block_order, block_name=block_name, part=part)
        self.all_results.extend([dict(r) for r in self.results])
        self.block_results.extend([dict(r) for r in self.results])
        return False

    def _run_blocks(self, blocks_to_run):
        """
        Per block: task reminder, block instructions and the pre-block screen (once, before the
        first part run); then its parts back to back, with the BREAK screen between them (each
        part starts with its own EDF, operator screen and drift check; the launch's first
        recorded part has the "wait for the experimenter" screen and the camera set-up instead
        of the operator screen); then, if the launch ran
        the block's last part, the DOMS summary, the end-of-block screen, the post-block sliders
        and (aid blocks) the trust questionnaire, once. Option/Alt+Q ends the current part early
        and the session goes on.
        """
        for loop_idx, (b_idx, block) in enumerate(blocks_to_run):
            is_last_block = (loop_idx == len(blocks_to_run) - 1)
            name = str(block.get("name", f"BLOCK{b_idx+1}"))
            sizes = self._block_part_sizes(block)
            parts = self._parts_to_run(block)
            ends_block = parts[-1] == len(sizes)
            self.show_instructions()
            bi = self.show_block_instructions(name)
            if isinstance(bi, dict) and bi.get("quit"):
                pygame.quit()
                return
            pre = run_preblock_screen(self.screen, self.clock, self.font, name)
            if isinstance(pre, dict) and pre.get("quit"):
                pygame.quit()
                return

            presented_order = loop_idx + 1
            self._prepare_block(block, name)
            for k, part in enumerate(parts):
                if k > 0:
                    brk = run_break_screen(self.screen, self.clock, self.font)
                    if isinstance(brk, dict) and brk.get("quit"):
                        pygame.quit()
                        return
                if self._run_part(block_name=name, block_order=presented_order, part=part, sizes=sizes):
                    pygame.quit()
                    return
            self.results = list(self.block_results)     # the whole block, for the summary and feedback

            did_show_fb = False
            if ends_block:
                self.doms_stats = self.compute_doms_summary(
                    exclude_first_trials=self._summary_exclusion_trials(name),
                    summary_last_n=self._summary_last_n(name),
                )
                self.save_doms_summary_csv(block_order=presented_order, block_name=name)
                self._cache_calibration_doms_params(name)

                show_fb = bool(block.get("SHOW_BLOCK_FEEDBACK", False))
                if show_fb and self.results:
                    show_block_feedback(self.screen, self.clock, self.font, self.results, block_name=name)
                    did_show_fb = True

                if self._run_postblock_slider_flow(block_name=name, block_order=presented_order):
                    pygame.quit()
                    return
                if self._run_postblock_questionnaire_flow(block_name=name, block_order=presented_order):
                    pygame.quit()
                    return

            if is_last_block:
                self._finalize_experiment(ran_multiple_blocks=len(blocks_to_run) > 1)
                return

            if did_show_fb:
                continue

            if str(name).upper() not in MAIN_BLOCK_NAMES:
                done = run_endblock_screen(self.screen, self.clock, self.font, name)
                if isinstance(done, dict) and done.get("quit"):
                    pygame.quit()
                    return


def block_condition_label(block_name: str) -> str:
    """CALIBRATION / MANUAL / HIGH (95% aid) / LOW (65% aid), as sent in !V TRIAL_VAR condition."""
    name = str(block_name).upper()
    acc = AID_ACCURACY_BY_BLOCK.get(name)
    if acc is None:
        return name
    return "HIGH" if acc == AID_ACCURACY_HIGH else "LOW"


ET_WAIT_LINES = (
    "Eye tracking",
    "",
    "Please let the experimenter know you are ready to move to the chin rest.",
    "",
    "Experimenter: press ENTER to start the camera set-up.",
)


def run_et_wait_screen(screen, clock, font) -> Dict[str, bool]:
    """Before the launch's first camera set-up: the participant calls the experimenter, who seats
    them at the chin rest and presses Enter (main or keypad).

    Only Enter continues, so a participant still tapping response keys cannot skip it: key
    presses queued from the previous screen are dropped and every other key is ignored
    (deliberately stricter than run_et_operator_screen). Option/Alt+Q quits, as on the other
    between-block screens.
    """
    pygame.event.clear()
    while True:
        clock.tick(FPS)
        for event in pygame.event.get():
            if event.type == pygame.KEYDOWN:
                if is_hard_quit_event(event):
                    return {"quit": True}
                if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                    return {"quit": False}
        screen.fill(BG_COLOR)
        gap = int(font.get_linesize() * 1.5)
        y0 = SCREEN_HEIGHT // 2 - gap * len(ET_WAIT_LINES) // 2
        for i, line in enumerate(ET_WAIT_LINES):
            if line:
                draw_text(screen, font, line, TEXT_COLOR, (SCREEN_WIDTH // 2, y0 + i * gap))
        pygame.display.flip()


def run_et_operator_screen(screen, clock, font, block_name: str) -> str:
    """Before every recorded part after the first: the experimenter recalibrates (C) or goes on to
    the drift check (Enter / Space). Returns "recalibrate", "continue" or, on Option/Alt+Q, "quit"
    (closes the task, as on the other between-block screens)."""
    lines = [
        "Eye tracker check",
        "",
        "Experimenter: press C to recalibrate the eye tracker,",
        "or ENTER to continue to the drift check.",
    ]
    while True:
        clock.tick(FPS)
        for event in pygame.event.get():
            if event.type == pygame.KEYDOWN:
                if is_hard_quit_event(event):
                    return "quit"
                if event.key == pygame.K_c:
                    return "recalibrate"
                if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_SPACE):
                    return "continue"
        screen.fill(BG_COLOR)
        gap = int(font.get_linesize() * 1.5)
        y0 = SCREEN_HEIGHT // 2 - gap * len(lines) // 2
        for i, line in enumerate(lines):
            if line:
                draw_text(screen, font, line, TEXT_COLOR, (SCREEN_WIDTH // 2, y0 + i * gap))
        pygame.display.flip()


# ------------------------------ Main / CLI -------------------------------

def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--width", type=int, default=SCREEN_WIDTH)
    parser.add_argument("--height", type=int, default=SCREEN_HEIGHT)
    parser.add_argument("--n-trials", type=int, default=N_TRIALS)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--drt", action="store_true")
    parser.add_argument("--pm-prop", dest="pm_prop", type=float, default=0.0,
                        help="Probability each trial is a PM trial (0..1).")

    parser.add_argument(
        "--automation-on",
        type=str2bool,
        default=AUTOMATION_ON,
        help="Enable/disable automation overlay (TRUE/FALSE)."
    )
    parser.add_argument("--automation-acc", type=float, default=AUTOMATION_ACC)
    parser.add_argument("--automation-delay", type=float, default=AUTOMATION_DELAY_SEC,
                        help="Seconds after stimulus onset to show automation. Negative shows it BEFORE stimulus for abs(value).")
    parser.add_argument("--trial-csv", type=str, default=None,
                        help="Optional path to an input trials CSV (if not generating trials on the fly).")
    parser.add_argument(
        "--block",
        type=str,
        default=None,
        help="Run only a single block by name (CALIBRATION/MANUAL/AUTOMATION1/AUTOMATION2), with "
             "all of its parts unless --part is given. "
             "Example: --block CALIBRATION (leading '-' tolerated: --block -calibration)."
    )
    parser.add_argument(
        "--part",
        type=int,
        default=None,
        help=(f"With --block <main block>: run only this part (1..{N_PARTS}), e.g. to resume after a "
              "crash. Without --part a single-block run runs every part of the block."),
    )
    parser.add_argument(
        "--pilot",
        action="store_true",
        default=False,
        help=(f"Short pilot session: {PILOT_CALIBRATION_N_TRIALS} calibration trials and "
              f"{N_PARTS} x {PILOT_PART_N_TRIALS} trials per main block; output files are tagged "
              f"_{PILOT_FILE_TAG}_ and pilot/real calibrations are never mixed."),
    )
    parser.add_argument("--eyetracker", choices=ET_MODES, default="eyelink",
                        help="eyelink (real tracker; fails loudly if it cannot connect), dummy "
                             "(pylink.EyeLink(None)), simulated (no pylink; Mac pilots and tests) or none.")
    parser.add_argument("--eyelink-ip", dest="eyelink_ip", default="100.1.1.1",
                        help="EyeLink Host PC address (default 100.1.1.1).")
    parser.add_argument("--screen-width-cm", dest="screen_width_cm", type=float, default=SCREEN_WIDTH_CM_DEFAULT,
                        help="Visible width of the task screen in cm (PLACEHOLDER default; measure the lab screen).")
    parser.add_argument("--view-distance-cm", dest="view_distance_cm", type=float, default=VIEW_DISTANCE_CM_DEFAULT,
                        help="Eye-to-screen distance in cm (default 90, the study's distance; measure at the chin rest).")
    parser.add_argument("--show-aois", dest="show_aois", action="store_true", default=False,
                        help="DEVELOPMENT ONLY: draw the padded areas of interest on the trial screen.")
    parser.add_argument("--fullscreen", action="store_true", default=True,
                    help="Run in fullscreen at the display's native resolution.")
    parser.add_argument("--allow-no-vsync", dest="allow_no_vsync", action="store_true", default=False,
                        help="DEVELOPMENT ONLY: continue if vsync-locked flips cannot be verified. "
                             "Rows then record display_sync='unverified_override'.")
    return parser.parse_args()


def main():
    global SCREEN_WIDTH, SCREEN_HEIGHT
    global AUTOMATION_ON, AUTOMATION_ACC, AUTOMATION_DELAY_SEC

    args = parse_args()

    # Minimal init so we can query display resolution
    pygame.init()

    # Configure resolution + UI scale + scaled globals
    # Only pre-compute scaling for WINDOWED mode.
    # Fullscreen sizing must be finalized after set_mode() (macOS/Retina).
    configure_display_and_scaling(
        fullscreen=False if bool(args.fullscreen) else False,
        requested_w=int(args.width),
        requested_h=int(args.height),
    )

    AUTOMATION_ON = bool(args.automation_on)
    AUTOMATION_ACC = float(args.automation_acc)
    AUTOMATION_DELAY_SEC = float(args.automation_delay)

    print(f"[DISPLAY] {SCREEN_WIDTH}x{SCREEN_HEIGHT} UI_SCALE={UI_SCALE:.3f} GEOM_SCALE={GEOM_SCALE:.3f}")
    print(f"[CLI] AUTOMATION_ON={AUTOMATION_ON} AUTOMATION_ACC={AUTOMATION_ACC} AUTOMATION_DELAY_SEC={AUTOMATION_DELAY_SEC}")
    if bool(getattr(args, "pilot", False)):
        print(f"[CLI] PILOT session: calibration={PILOT_CALIBRATION_N_TRIALS}, "
              f"main blocks={N_PARTS} x {PILOT_PART_N_TRIALS} trials")
    print(f"[CLI] eyetracker={args.eyetracker} screen_width_cm={args.screen_width_cm} "
          f"view_distance_cm={args.view_distance_cm} show_aois={args.show_aois}")

    if args.seed is not None:
        random.seed(args.seed)

    has_pm_design = (args.pm_prop is not None and args.pm_prop > 0.0)
    keys = set(response_keymap(has_pm_design))
    if args.drt or any(b.get("DRT_ON", False) for b in BLOCKS):
        keys.add("SPACE")
    try:
        with PsychtoolboxKeyboard(keys=keys) as timing:
            app = ATCLabApp(has_pm_design, args, drt_enabled=args.drt,
                            fullscreen=bool(args.fullscreen), timing=timing)
            app.run()
    finally:
        pygame.quit()


if __name__ == "__main__":
    try:
        main()
    except TimingError as exc:
        raise SystemExit(f"[TIMING ERROR] {exc}") from exc
    except DisplayTimingError as exc:
        raise SystemExit(f"[DISPLAY TIMING ERROR] {exc}") from exc
    except EyeTrackerError as exc:
        raise SystemExit(f"[EYE TRACKER ERROR] {exc}") from exc
