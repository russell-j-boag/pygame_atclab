import pygame
import random
import math
import csv
import os
import argparse
import time
import glob
import itertools
from response_timing import AUDIT_FIELDS, FlashResponses, PsychtoolboxKeyboard, TimingError
from display_timing import (DISPLAY_CHECK_FIELDS, DISPLAY_TRIAL_FIELDS, DisplayInfo, DisplayTimingError,
                            FlipStats, create_task_display, display_check_row)
from dataclasses import dataclass
from typing import Optional, List, Dict, Any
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

THEME = "dark"   # options: "grey", "dark"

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
GUIDE_COLOR       = (255, 255, 0)     # pure yellow, super bright

# DOMS (minimum separation) threshold
DOMS_THRESHOLD_NM = 5.0  # global fixed threshold
DOMS_EPS_NM = 1e-6       # small buffer to avoid 5nm exactly

# ---------------- Experiment design: aid confidence -----------------------
#
# Calibration (unaided DOMS-gap staircase targeting 80%) is followed by four
# counterbalanced blocks at each person's calibrated difficulty:
#   MANUAL      - no aid; the banner shows only a masked '########' string
#   AID_NOCONF  - aid without confidence (no confidence row: the aid label only)
#   AID_ALIGNED - aid with honest confidence: advice shown at x% is right x% of the time (mean 80%)
#   AID_OVER    - aid with the same confidence pushed upwards (overconfident; mean 95%)
# The aid is 80% accurate in every aided block.

CALIBRATION_N_TRIALS = 300
MAIN_BLOCK_N_TRIALS = 400
AID_ACCURACY = 0.80

# --pilot shortens the session for end-to-end checks (schedules stay exact).
PILOT_CALIBRATION_N_TRIALS = 40
PILOT_MAIN_BLOCK_N_TRIALS = 20
PILOT_CALIB_EXCLUDE_FIRST = 10
PILOT_CALIB_SUMMARY_LAST_N = 20
PILOT_FILE_TAG = "PILOT"

# Each trial of a confidence block has a true chance that its advice is right,
# p = .5 + .5u, with u ~ Beta and mean(p) = AID_ACCURACY. p is drawn given the
# trial's scheduled correctness, so the exact correct/incorrect counts stay and
# P(advice right | p) = p. Displayed confidence is 100 * (.5 + .5 * u**gamma):
# gamma = 1 shows p itself (aligned); gamma < 1 keeps the trial order but raises
# the values (overconfident). See generate_confidence_schedule().
CONFIDENCE_TRUE_SD = 0.12        # SD of p across trials
CONFIDENCE_MEAN_TOLERANCE = 0.5  # accepted block mean of the displayed values: target +/- tolerance
CONFIDENCE_MIN = 50              # displayed confidence range (integer %)
CONFIDENCE_MAX = 99

CONFIDENCE_CONDITIONS = {
    "none":    {"shown": False, "target_mean": None, "gamma": None},
    "aligned": {"shown": True,  "target_mean": 80.0, "gamma": 1.0},
    "over":    {"shown": True,  "target_mean": 95.0, "gamma": 0.175},
}

MAIN_BLOCK_NAMES = ("MANUAL", "AID_NOCONF", "AID_ALIGNED", "AID_OVER")
AIDED_BLOCK_NAMES = ("AID_NOCONF", "AID_ALIGNED", "AID_OVER")
CONFIDENCE_CONDITION_BY_BLOCK = {
    "AID_NOCONF": "none",
    "AID_ALIGNED": "aligned",
    "AID_OVER": "over",
}

# ---------------- Counterbalancing ----------------------------------------
#
# Full factorial: 24 orders of the four main blocks x 2 key mappings = 48 rows.
# Orders are arranged as six consecutive 4-row Latin squares (left cosets of the
# Klein four-group, which acts regularly on the four conditions), so every
# consecutive set of 4 participants is position-balanced. Key mappings alternate
# within the first 24 rows and reverse in the second 24, so each order is used
# once with each mapping.

COUNTERBALANCE_CYCLE_N = 48
_KLEIN_FOUR = ((0, 1, 2, 3), (1, 0, 3, 2), (2, 3, 0, 1), (3, 2, 1, 0))


def build_condition_orders():
    orders = []
    seen = set()
    for perm in itertools.permutations(range(len(MAIN_BLOCK_NAMES))):
        if perm in seen:
            continue
        for h in _KLEIN_FOUR:
            coset_member = tuple(h[p] for p in perm)
            seen.add(coset_member)
            orders.append(tuple(MAIN_BLOCK_NAMES[i] for i in coset_member))
    return tuple(orders)


CONDITION_ORDERS = build_condition_orders()


def build_counterbalance_table():
    rows = []
    n_orders = len(CONDITION_ORDERS)
    for i in range(COUNTERBALANCE_CYCLE_N):
        rows.append({
            "counterbalance_row": i + 1,
            "condition_order_idx": (i % n_orders) + 1,
            "key_flip": bool(((i // n_orders) + i) % 2),
        })
    return tuple(rows)


COUNTERBALANCE_TABLE = build_counterbalance_table()
if len(CONDITION_ORDERS) != 24 or len(set(CONDITION_ORDERS)) != 24:
    raise RuntimeError("Expected 24 distinct condition orders.")


def counterbalance_allocation_for_participant(participant_id: int) -> Dict[str, Any]:
    """Return the counterbalance row (1-based ids) and block order for a participant."""
    pid = int(participant_id)
    row = dict(COUNTERBALANCE_TABLE[(pid - 1) % COUNTERBALANCE_CYCLE_N])
    order = CONDITION_ORDERS[row["condition_order_idx"] - 1]
    row["block_order"] = order
    row["block_order_str"] = "|".join(order)
    return row


# ---------------- Block definitions --------------------------------------

def _aided_block(name: str) -> Dict[str, Any]:
    return dict(
        name=name,
        N_TRIALS=MAIN_BLOCK_N_TRIALS,
        AUTOMATION_ON=True,
        AUTOMATION_ACC=AID_ACCURACY,
        CONFIDENCE_CONDITION=CONFIDENCE_CONDITION_BY_BLOCK[name],
        STAIRCASE_ON=False,                # staircase off
        TARGET_ACC=0.80,                   # not used (staircase off), but harmless
        TRIAL_FEEDBACK_ON=True,
        FIXATION_ON=True,
        ENABLE_POSTBLOCK_QUESTIONS=True,
        SHOW_BLOCK_FEEDBACK=True,
        RESET_STAIRCASE=False,             # not used (staircase off), but harmless
        DRT_ON=False,
    )


def _manual_block() -> Dict[str, Any]:
    """Unaided block at the calibrated difficulty; a masked string fills the banner."""
    return dict(
        name="MANUAL",
        N_TRIALS=MAIN_BLOCK_N_TRIALS,
        AUTOMATION_ON=False,               # automation off
        AUTOMATION_ACC=1.0,                # not used (automation off), but harmless
        CONFIDENCE_CONDITION=None,
        STAIRCASE_ON=False,                # staircase off
        TARGET_ACC=0.80,                   # not used (staircase off), but harmless
        TRIAL_FEEDBACK_ON=True,
        FIXATION_ON=True,
        ENABLE_POSTBLOCK_QUESTIONS=False,  # trust questions follow aided blocks only
        SHOW_BLOCK_FEEDBACK=True,
        RESET_STAIRCASE=False,             # not used (staircase off), but harmless
        DRT_ON=False,
        MASKED_AID_BANNER_ON=True,
    )


BLOCKS = [
    dict(
        name="CALIBRATION",
        N_TRIALS=CALIBRATION_N_TRIALS,
        AUTOMATION_ON=False,               # automation off
        AUTOMATION_ACC=1.0,                # not used (automation off), but harmless
        CONFIDENCE_CONDITION=None,
        STAIRCASE_ON=True,                 # staircase on
        TARGET_ACC=0.80,                   # target accuracy for adaptive staircase
        TRIAL_FEEDBACK_ON=True,
        FIXATION_ON=True,
        ENABLE_POSTBLOCK_QUESTIONS=False,
        SHOW_BLOCK_FEEDBACK=True,
        RESET_STAIRCASE=True,
        DRT_ON=False,
    ),
    *[_aided_block(name) if name in AIDED_BLOCK_NAMES else _manual_block() for name in MAIN_BLOCK_NAMES],
]

# ---------------- Block instructions -------------------------------------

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
        "Although the automation is very good, it is not perfect, and it will sometimes make incorrect recommendations. "
        "You are free to agree or disagree with it on any trial. "
        "Remember that deciding whether a pair is a conflict or non-conflict is your responsibility."
    ),
}

_CONFIDENCE_SHOWN_SLIDE = {
    "title": "",
    "body": (
        "In this block, the automation will also show how confident it is that its recommendation is correct, "
        "from 50% to 100%. "
        "50% means it is guessing, no better than a coin toss. 100% means it is certain. "
        "For example, 70% means the automation estimates it would be right about 7 times out of 10 "
        "on trials like this."
    ),
}

_CONFIDENCE_RESET_SLIDE = {
    "title": "",
    "body": (
        "The automation's confidence will change from trial to trial. "
        "Its accuracy is the same in every block where it gives advice, "
        "but how confident it says it is can differ between blocks. "
        "Please judge its confidence afresh in this block."
    ),
}

_CONFIDENCE_HIDDEN_SLIDE = {
    "title": "",
    "body": (
        "In this block, the automation will not show its confidence. "
        "Only its recommendation will appear."
    ),
}

_CONFIDENCE_BLOCK_SLIDES = [_AID_INTRO_SLIDE, _CONFIDENCE_SHOWN_SLIDE, _CONFIDENCE_RESET_SLIDE,
                            _AID_RESPONSIBILITY_SLIDE]

BLOCK_INSTRUCTIONS = {
    "CALIBRATION": [
        {
            "title": "MANUAL BLOCK",
            "body": (
                "You will now begin your first block of trials. "
                "In this block there is no decision aid: you will make every judgement on your own."
            ),
        },
    ],
    "MANUAL": [
        {
            "title": "MANUAL BLOCK",
            "body": (
                "In this block there is no decision aid: you will make every judgement on your own. "
                "There is simply a string '########' at the top of the display, which you should ignore."
            ),
        },
    ],
    "AID_NOCONF": [_AID_INTRO_SLIDE, _CONFIDENCE_HIDDEN_SLIDE, _AID_RESPONSIBILITY_SLIDE],
    "AID_ALIGNED": _CONFIDENCE_BLOCK_SLIDES,
    "AID_OVER": _CONFIDENCE_BLOCK_SLIDES,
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

# Confidence display condition for the current block (None = no aid / no bar).
CONFIDENCE_CONDITION: Optional[str] = None

# Confidence bar appearance (base px; scaled with ui() at draw time)
CONF_BAR_WIDTH_BASE = 200
CONF_BAR_HEIGHT_BASE = 14
CONF_BAR_GAP_BASE = 10          # vertical gap below the aid label
CONF_BAR_LABEL_GAP_BASE = 12    # horizontal gap between label/bar/number
CONF_BAR_OUTLINE_COLOR = (230, 230, 230)
CONF_BAR_FILL_COLOR = (190, 190, 190)
CONF_BAR_TRACK_COLOR = (45, 45, 45)
CONF_BAR_WIDEST_VALUE_TEXT = "100%"  # banner clearance reserves room for this value text
# Scale under the bar: a tick every 10%, labels at the two ends only
CONF_SCALE_TICKS = (50, 60, 70, 80, 90, 100)
CONF_SCALE_TICK_LEN_BASE = 6
CONF_SCALE_FONT_BASE = 16
CONF_SCALE_END_LABELS = ((50, "50%", "Guess"), (100, "100%", "Certain"))

# Aid banner position, and the clearance every trial's aircraft keep from it
# (see aid_banner_clear_rect / trial_clears_banner)
AID_BANNER_Y_BASE = 20              # top of 'AID JUDGES:' (base px; ui()'d at draw time)
INFO_BOX_OFFSET_BASE = 80           # symbol-to-info-block offset (base px; ui()'d; block is up-right)
BANNER_CLEAR_PAD_BASE = 10          # margin around each aircraft (base px; ui()'d)
BANNER_CLEAR_MAX_ATTEMPTS = 5000    # geometry re-draws per trial before giving up

# ---------------- Masked aid banner (MANUAL block) -----------------------

MASKED_AID_BANNER_ON   = False
MASKED_AID_BANNER_TEXT = "########"
MASKED_AID_BANNER_Y    = 20  # baseline px (will be ui()'d at draw time)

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

if THEME == "grey":

    BG_COLOR        = (70, 70, 70)      # dark grey background
    BG_CIRCLE_COLOR = (128, 128, 128)   # neutral grey airspace

    ROUTE_COLOR     = (0, 0, 0)         # black routes

    AIRCRAFT_COLOR  = (25, 45, 90)      # navy aircraft
    INFOBOX_COLOR   = (25, 45, 90)

    AC1_CIRCLE_COLOR   = AIRCRAFT_COLOR
    AC2_CIRCLE_COLOR   = AIRCRAFT_COLOR

    TEXT_COLOR      = (235, 235, 235)

elif THEME == "dark":

    # original dark theme
    BG_COLOR        = (20, 20, 20)      # nearly black
    BG_CIRCLE_COLOR = (30, 30, 30)      # slightly lighter airspace

    ROUTE_COLOR     = (100, 100, 100)   # grey routes

    AIRCRAFT_COLOR  = (255, 255, 255)   # white aircraft
    INFOBOX_COLOR   = (255, 255, 255)

    AC1_CIRCLE_COLOR   = AIRCRAFT_COLOR
    AC2_CIRCLE_COLOR   = AIRCRAFT_COLOR

    TEXT_COLOR      = (240, 240, 240)

# Feedback colours
CORRECT_COLOR   = (0, 200, 0)
INCORRECT_COLOR = (220, 50, 50)
TOO_SLOW_COLOR  = (200, 200, 0)
PM_COLOR        = (80, 160, 255)

# ---------------- Pre-trial fixation screen ------------------------------

FIXATION_ON = True              # master switch
FIXATION_DURATION_MS = 750      # e.g., 750 ms

FIX_COLOR = (240, 240, 240)
FIX_SIZE_BASE      = 21             # half-length of each arm (pixels)
FIX_SIZE           = FIX_SIZE_BASE
FIX_THICKNESS_BASE = 1              # line thickness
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

# ---------------- Propensity to trust (once, before the task) ------------
#
# Merritt et al. (2013), six items, 1-5 agreement, fixed order. Higher scored
# values mean a higher propensity to trust machines; reverse-scored items are
# recoded in response_scored. Keep identical in pygame_complementarity.

PROPENSITY_ITEMS = [
    {"key": "ptt_usually_trust", "reverse": False,
     "question": "I usually trust machines until there is a reason not to."},
    {"key": "ptt_distrust", "reverse": True,
     "question": "For the most part, I distrust machines."},
    {"key": "ptt_rely", "reverse": False,
     "question": "In general, I would rely on a machine to assist me."},
    {"key": "ptt_tendency", "reverse": False,
     "question": "My tendency to trust machines is high."},
    {"key": "ptt_easy", "reverse": False,
     "question": "It is easy for me to trust machines to do their job."},
    {"key": "ptt_little_knowledge", "reverse": False,
     "question": "I am likely to trust a machine even when I have little knowledge about it."},
]
PROPENSITY_INTRO_TITLE = "TRUST IN MACHINES"
PROPENSITY_INTRO_BODY = (
    "Before you begin, please tell us how you feel about machines in general. "
    "For each item, the scale ranges from strongly disagree to strongly agree. "
    "Please indicate how much you agree or disagree with the following statements "
    "by dragging the slider."
)
PROPENSITY_FILE_SUFFIX = "_PROPENSITY.csv"
PROPENSITY_FIELDS = ["participant_id", "run_timestamp", "pilot", "item_idx", "item_key",
                     "question", "response", "reverse_scored", "response_scored"]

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
    # Aid confidence (integer %, None when not shown), the trial's true chance that
    # the advice is right, and the block's condition
    aid_confidence: Optional[int] = None
    aid_p_correct: Optional[float] = None
    confidence_condition: Optional[str] = None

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
    # Geometry re-draws needed to keep both aircraft clear of the aid banner
    # (build_atc_trial; console log only, not a CSV column)
    banner_redraws: Optional[int] = None


# ---------------- Results schema (fixed columns across all CSVs) ---------

ALL_RESULT_FIELDS = [
    # identifiers
    "participant_id", "run_timestamp", "block", "block_idx", "trial_idx",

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

    # aid confidence
    "confidence_condition", "aid_confidence", "aid_confidence_shown",
    "conf_target_mean", "aid_p_correct", "followed_aid",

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
    global CONFIDENCE_CONDITION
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

    # Confidence display condition (None outside aided blocks)
    cond = block.get("CONFIDENCE_CONDITION", None)
    if cond is not None and cond not in CONFIDENCE_CONDITIONS:
        raise ValueError(f"Unknown CONFIDENCE_CONDITION {cond!r} in block {block.get('name')!r}")
    CONFIDENCE_CONDITION = cond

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


def confidence_beta_params(mean: float = AID_ACCURACY, sd: float = CONFIDENCE_TRUE_SD) -> tuple:
    """(a, b) of u ~ Beta such that p = .5 + .5u has this mean and SD."""
    mu, var = 2.0 * float(mean) - 1.0, (2.0 * float(sd)) ** 2
    k = mu * (1.0 - mu) / var - 1.0
    if not (0.0 < mu < 1.0) or k <= 0.0:
        raise ValueError("No Beta distribution has this mean and SD on the 50-100% scale.")
    return mu * k, (1.0 - mu) * k


def draw_p_correct(aid_correct: bool, rng, params: Optional[tuple] = None) -> float:
    """
    A trial's true chance that the advice is right, p = .5 + .5u, given whether
    it is right. Sampling u from its posterior (prior Beta(a, b), P(right) = p)
    makes P(right | p) = p over trials. Right: density proportional to
    (1 + u) * Beta(u; a, b), a mixture of Beta(a, b) and Beta(a + 1, b).
    Wrong: Beta(a, b + 1).
    """
    a, b = confidence_beta_params() if params is None else params
    if aid_correct:
        u = rng.betavariate(a if rng.random() < 1.0 / (1.0 + a / (a + b)) else a + 1.0, b)
    else:
        u = rng.betavariate(a, b + 1.0)
    return round(0.5 + 0.5 * u, 6)


def displayed_confidence(p_correct: float, gamma: float) -> int:
    """Integer % shown for a trial: p itself when gamma is 1, higher when gamma < 1."""
    u = clamp(2.0 * float(p_correct) - 1.0, 0.0, 1.0)
    return int(clamp(_round_half_up(100.0 * (0.5 + 0.5 * u ** float(gamma))), CONFIDENCE_MIN, CONFIDENCE_MAX))


def confidence_schedule_stats(confidences: List[Optional[float]],
                              aid_correct: List[bool]) -> Dict[str, Any]:
    """Realised block statistics for a confidence schedule (shown trials only)."""
    pairs = [(float(c), 1.0 if a else 0.0) for c, a in zip(confidences, aid_correct) if c is not None]
    n = len(pairs)
    out: Dict[str, Any] = {
        "n": n, "mean": float("nan"), "sd": float("nan"), "r": float("nan"),
        "mean_correct": float("nan"), "mean_incorrect": float("nan"),
        "min": float("nan"), "max": float("nan"),
    }
    if n == 0:
        return out
    xs = [c for c, _ in pairs]
    ys = [a for _, a in pairs]
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    sxy = sum((x - mx) * (y - my) for x, y in pairs)
    out["mean"] = mx
    out["sd"] = math.sqrt(sxx / (n - 1)) if n > 1 else float("nan")
    out["r"] = sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else float("nan")
    corr = [x for x, y in pairs if y == 1.0]
    inc = [x for x, y in pairs if y == 0.0]
    out["mean_correct"] = sum(corr) / len(corr) if corr else float("nan")
    out["mean_incorrect"] = sum(inc) / len(inc) if inc else float("nan")
    out["min"] = min(xs)
    out["max"] = max(xs)
    return out


def generate_confidence_schedule(aid_correct: List[bool], condition: Optional[str],
                                 rng=None, max_attempts: int = 5000) -> List[tuple]:
    """
    Trial-wise (displayed confidence, true chance of being right) for a block's
    aid-correctness schedule, or (None, None) when the condition shows no
    confidence. Displayed values are integers in CONFIDENCE_MIN..CONFIDENCE_MAX.

    Each trial's p comes from draw_p_correct() and is displayed through the
    condition's gamma. Whole blocks are redrawn until the displayed mean is
    within CONFIDENCE_MEAN_TOLERANCE of the condition's target mean.
    """
    if rng is None:
        rng = random
    flags = [bool(a) for a in aid_correct]
    n = len(flags)
    if condition is None:
        return [(None, None)] * n
    if condition not in CONFIDENCE_CONDITIONS:
        raise ValueError(f"Unknown confidence condition {condition!r}")
    spec = CONFIDENCE_CONDITIONS[condition]
    if not spec["shown"]:
        return [(None, None)] * n
    if n == 0:
        raise ValueError("A confidence schedule needs at least one trial.")

    target_mean = float(spec["target_mean"])
    gamma = float(spec["gamma"])
    params = confidence_beta_params()
    for _ in range(int(max_attempts)):
        ps = [draw_p_correct(flag, rng, params) for flag in flags]
        values = [displayed_confidence(p, gamma) for p in ps]
        if abs(sum(values) / n - target_mean) <= CONFIDENCE_MEAN_TOLERANCE:
            return list(zip(values, ps))

    raise RuntimeError(
        f"Could not generate a confidence schedule for condition {condition!r} "
        f"within {max_attempts} attempts (n={n}, n_correct={sum(flags)})."
    )


def build_block_schedule(n_trials: int, *, automation_on: bool,
                         aid_acc: float = AID_ACCURACY,
                         confidence_condition: Optional[str] = None,
                         rng=None) -> List[Dict[str, Any]]:
    """
    Pre-build a shuffled, exact-count schedule for one block.

    - Conflict vs non-conflict: exactly half each (odd n: the extra trial's class is random).
    - Aid correctness (aided blocks): exactly round(n * aid_acc) correct trials,
      with aid errors split across conflict/non-conflict in proportion to class size.
    - Aid confidence: generate_confidence_schedule() for the block's condition.
    Returns a list of dicts with keys is_conflict_target, aid_correct, aid_confidence, aid_p_correct.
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
        return [{"is_conflict_target": c, "aid_correct": None, "aid_confidence": None, "aid_p_correct": None}
                for c in flags]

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

    confidences = generate_confidence_schedule(
        [t["aid_correct"] for t in trials], confidence_condition, rng=rng
    )
    for t, (shown, p_correct) in zip(trials, confidences):
        t["aid_confidence"] = shown
        t["aid_p_correct"] = p_correct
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
    aid_confidence: Optional[int] = None,
    aid_p_correct: Optional[float] = None,
    confidence_condition: Optional[str] = None,
    banner_layout: Optional["BannerClearLayout"] = None,
    enforce_banner_clearance: bool = True,
) -> TrialSpec:
    """
    Sample ONE trial on demand, using the same math as the R generator.

    Conflict status and aid correctness come from the block schedule when
    is_conflict_target / aid_correct are given (see build_block_schedule());
    otherwise they fall back to 50:50 and P(aid correct)=AUTOMATION_ACC draws.
    OOP is a 50:50 random draw per trial.

    Banner clearance: with a layout (banner_layout or the module
    BANNER_CLEAR_LAYOUT set by ATCLabApp), the trial geometry (OOP, speeds,
    TTMS, bearing) is re-drawn until neither aircraft (symbol, leader line and
    info block, plus a margin) overlaps the aid banner region at any time in
    [0, deadline]. The region is the same in every block. DOMS, conflict
    status, the aid label and its confidence are drawn first and kept, so their
    distributions (and the staircase) are unchanged; the number of re-draws is
    kept on the trial (banner_redraws) and summed per block in the console log.
    """
    y_dim = x_dim * aspect_ratio
    cx = 0.5 * x_dim
    cy = 0.5 * y_dim
    
    # Draw PM trial if PM proportion > 0 supplied
    pm_prop = max(0.0, min(1.0, float(pm_prop)))
    is_PM = (random.random() < pm_prop) if pm_prop > 0 else False

    # Conflict vs nonconflict: scheduled (exact half/half per block) when provided,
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

    # Geometry (OOP, speeds, TTMS, bearing): first draw, in the original random
    # order; re-drawn below until both aircraft stay clear of the aid banner.
    geom = _sample_trial_geometry(
        x_dim=x_dim, y_dim=y_dim, cx=cx, cy=cy, doms=doms, angle_deg=angle_deg,
        speed_range=speed_range, ttms_range=ttms_range,
    )

    # Callsigns per trial with constraints for PM targets:
    # - If PM trial: exactly one callsign must be ABA-style (L1==L3), other must be non-PM (all distinct letters).
    # - If non-PM trial: both callsigns must be non-PM (all distinct letters).
    # (Drawn once: geometry re-draws keep them, so they never use up callsigns.)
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
    if enforce_unique_callsigns and used_callsigns is not None:
        # already handled by used_callsigns (across-block), but still protect within-trial
        tries = 0
        while c2 == c1 and tries < 5000:
            # redraw c2 with the same required type
            if is_PM and pm_aircraft == 2:
                c2 = draw_cs(required_pm=True)
            else:
                c2 = draw_cs(required_pm=False)
            tries += 1
    else:
        while c2 == c1:
            if is_PM and pm_aircraft == 2:
                c2 = draw_cs(required_pm=True)
            else:
                c2 = draw_cs(required_pm=False)

    # Separations
    min_sep = doms * GEOM_SCALE
    guide_min_sep = DOMS_THRESHOLD_NM * GEOM_SCALE

    layout = banner_layout if banner_layout is not None else BANNER_CLEAR_LAYOUT
    redraws = 0
    while True:
        spec = TrialSpec(
            **geom,

            ac1_fl=float(flight_level),
            ac2_fl=float(flight_level),

            callsign1=c1,
            callsign2=c2,

            conflict_status=conflict_status,
            is_conflict=is_conflict,
            min_sep=min_sep,
            guide_min_sep=guide_min_sep,
            deadline=float(default_deadline),

            doms_nm=float(doms),
            angle=float(angle_deg),

            is_PM=bool(is_PM),
            pm_prop=float(pm_prop) if pm_prop > 0 else None,

            automation=automation,
            auto_delay=auto_delay,
            auto_fail_prop=auto_fail_prop,
            auto_fail=auto_fail,
            aid_confidence=(int(aid_confidence) if (AUTOMATION_ON and aid_confidence is not None) else None),
            aid_p_correct=(float(aid_p_correct) if (AUTOMATION_ON and aid_p_correct is not None) else None),
            confidence_condition=(confidence_condition if AUTOMATION_ON else None),

            stair_gap_nm=stair_gap_nm,
            stair_step_nm=stair_step_nm,
            doms_mu_low=mu_low,
            doms_mu_high=mu_high,
            doms_sd_low=sd_low,
            doms_sd_high=sd_high,
            doms_sd=sd_used,
            stair_update_idx=stair_update_idx,

            banner_redraws=(None if layout is None else redraws),
        )
        if layout is None or not enforce_banner_clearance or trial_clears_banner(spec, layout):
            return spec
        redraws += 1
        if redraws >= int(BANNER_CLEAR_MAX_ATTEMPTS):
            raise RuntimeError(f"No trial geometry clear of the aid banner in {BANNER_CLEAR_MAX_ATTEMPTS} attempts "
                               f"(screen {SCREEN_WIDTH}x{SCREEN_HEIGHT}, margin {layout.pad_px:.1f} px).")
        geom = _sample_trial_geometry(
            x_dim=x_dim, y_dim=y_dim, cx=cx, cy=cy, doms=doms, angle_deg=angle_deg,
            speed_range=speed_range, ttms_range=ttms_range,
        )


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


def draw_info_box(screen, font, callsign, speed_text, top_left,
                  auto_text=None, padding=4, fg=TEXT_COLOR):
    """
    Draw left-justified lines:
      callsign
      'B737'
      speed_text
      [optional] auto_text
    """
    cs_surf   = font.render(callsign, True, fg)
    type_surf = font.render("B737",   True, fg)
    sp_surf   = font.render(speed_text, True, fg)

    auto_surf = None
    if auto_text is not None:
        auto_upper = auto_text.upper()
        auto_color = fg

        if "NON-CONF" in auto_upper or "NONCONFLICT" in auto_upper:
            auto_color = CORRECT_COLOR
        elif "CONFLICT" in auto_upper:
            auto_color = INCORRECT_COLOR

        auto_surf = font.render(auto_text, True, auto_color)

    gap = 2

    width = max(
        cs_surf.get_width(),
        type_surf.get_width(),
        sp_surf.get_width(),
        auto_surf.get_width() if auto_surf is not None else 0,
    )
    height = (
        cs_surf.get_height()
        + type_surf.get_height()
        + sp_surf.get_height()
        + (auto_surf.get_height() if auto_surf is not None else 0)
        + 3 * gap
    )

    box_rect = pygame.Rect(
        int(top_left[0]),
        int(top_left[1]),
        int(width + 2 * padding),
        int(height + 2 * padding),
    )

    x = box_rect.left + padding
    y = box_rect.top + padding

    cs_rect   = cs_surf.get_rect(topleft=(x, y))
    type_rect = type_surf.get_rect(topleft=(x, cs_rect.bottom + gap))
    sp_rect   = sp_surf.get_rect(topleft=(x, type_rect.bottom + gap))

    if auto_surf is not None:
        auto_rect = auto_surf.get_rect(topleft=(x, sp_rect.bottom + gap))

    screen.blit(cs_surf, cs_rect)
    screen.blit(type_surf, type_rect)
    screen.blit(sp_surf, sp_rect)
    if auto_surf is not None:
        screen.blit(auto_surf, auto_rect)

    return box_rect


def confidence_display_state(trial: Optional["TrialSpec"] = None,
                             condition: Optional[str] = None) -> Dict[str, Any]:
    """
    What the confidence row under the aid label shows for a trial under a block
    condition: {"draw": bool, "confidence": Optional[int]}.

    No row is drawn outside aided blocks (condition None) or in a condition that
    does not show confidence (AID_NOCONF): the banner is then 'AID JUDGES:' and
    the aid label only. A trial in a confidence-shown condition always has a
    value (build_block_schedule); one without a value raises ValueError rather
    than drawing a row that could be misread as a confidence level.
    """
    cond = condition if condition is not None else (
        getattr(trial, "confidence_condition", None) if trial is not None else None
    )
    if cond is None or cond not in CONFIDENCE_CONDITIONS or not CONFIDENCE_CONDITIONS[cond]["shown"]:
        return {"draw": False, "confidence": None}
    conf = getattr(trial, "aid_confidence", None) if trial is not None else None
    if conf is None:
        raise ValueError(f"Confidence condition {cond!r} shows confidence, but the trial has no aid_confidence.")
    return {"draw": True, "confidence": int(conf)}


_CONF_SCALE_FONTS: Dict[int, Any] = {}


def confidence_scale_font(scale=None):
    """Font of the end labels under the confidence bar (cached by size)."""
    size = max(9, (ui if scale is None else scale)(CONF_SCALE_FONT_BASE))
    if size not in _CONF_SCALE_FONTS:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", "Roboto-Light.ttf")
        _CONF_SCALE_FONTS[size] = pygame.font.Font(path, size)
    return _CONF_SCALE_FONTS[size]


def confidence_bar_layout(font, *, center_x: int, top: int, value_text: str, scale=None) -> Dict[str, Any]:
    """
    Rects of one confidence row, as draw_confidence_bar places them: "label",
    "bar", "value", "ticks" (one x per CONF_SCALE_TICKS), "ends" (one
    [(text, rect), ...] list per CONF_SCALE_END_LABELS) and "bounds" (everything).
    """
    if scale is None:
        scale = ui
    bar_w = max(40, scale(CONF_BAR_WIDTH_BASE))
    bar_h = max(6, scale(CONF_BAR_HEIGHT_BASE))
    gap = max(4, scale(CONF_BAR_LABEL_GAP_BASE))

    row_h = max(bar_h, font.get_linesize())
    row_cy = int(top + row_h / 2)

    bar_rect = pygame.Rect(0, 0, bar_w, bar_h)
    bar_rect.center = (int(center_x), row_cy)
    label_rect = pygame.Rect((0, 0), font.size("CONFIDENCE"))
    label_rect.midright = (bar_rect.left - gap, row_cy)
    value_rect = pygame.Rect((0, 0), font.size(value_text))
    value_rect.midleft = (bar_rect.right + gap, row_cy)

    def x_at(percent):
        return bar_rect.left + int(round((bar_w - 1) * (float(percent) - 50.0) / 50.0))

    tick_bottom = bar_rect.bottom + max(3, scale(CONF_SCALE_TICK_LEN_BASE))
    small = confidence_scale_font(scale)
    ends = []
    for percent, *lines in CONF_SCALE_END_LABELS:
        y, placed = tick_bottom, []
        for text in lines:
            rect = pygame.Rect((0, 0), small.size(text))
            rect.midtop = (x_at(percent), y)
            placed.append((text, rect))
            y += small.get_ascent() + max(1, scale(2))
        ends.append(placed)
    end_rects = [rect for placed in ends for _, rect in placed]
    return {
        "label": label_rect, "bar": bar_rect, "value": value_rect,
        "ticks": [x_at(v) for v in CONF_SCALE_TICKS], "tick_bottom": tick_bottom, "ends": ends,
        "bounds": label_rect.unionall([bar_rect, value_rect, *end_rects]),
    }


def draw_confidence_bar(screen, font, *, center_x: int, top: int,
                        confidence: float, scale=None, fg=TEXT_COLOR) -> pygame.Rect:
    """
    Draw one row: 'CONFIDENCE' [bar filled from 50% to 100%] '87%', with a scale
    under the bar: a tick every 10%, and labels at the two ends only
    (50% Guess, 100% Certain).
    The bar is centred on center_x; returns the bounding rect of the whole row.
    """
    if scale is None:
        scale = ui
    outline_w = max(1, scale(2))

    value = float(clamp(float(confidence), 50.0, 100.0))
    value_text = f"{int(round(float(confidence)))}%"
    frac = (value - 50.0) / 50.0

    layout = confidence_bar_layout(font, center_x=center_x, top=top, value_text=value_text, scale=scale)
    bar_rect = layout["bar"]
    bar_w, bar_h = bar_rect.size
    label_surf = font.render("CONFIDENCE", True, fg)
    value_surf = font.render(value_text, True, fg)

    # Solid track so route lines never show through the empty part of the bar.
    pygame.draw.rect(screen, CONF_BAR_TRACK_COLOR, bar_rect)
    if frac > 0:
        fill_rect = pygame.Rect(bar_rect.left, bar_rect.top, int(round(bar_w * frac)), bar_h)
        pygame.draw.rect(screen, CONF_BAR_FILL_COLOR, fill_rect)
    pygame.draw.rect(screen, CONF_BAR_OUTLINE_COLOR, bar_rect, outline_w)
    screen.blit(label_surf, layout["label"])
    screen.blit(value_surf, layout["value"])

    tick_w = max(1, scale(1))
    for x in layout["ticks"]:
        pygame.draw.line(screen, CONF_BAR_OUTLINE_COLOR, (x, bar_rect.bottom), (x, layout["tick_bottom"]), tick_w)
    small = confidence_scale_font(scale)
    for placed in layout["ends"]:
        for text, rect in placed:
            screen.blit(small.render(text, True, fg), rect)

    return layout["bounds"]


def aid_banner_rects(small_font, big_font, label: str, y: int):
    """Rects of 'AID JUDGES:' and the aid label, as draw_aid_banner_top_center places them."""
    rect1 = pygame.Rect((0, 0), small_font.size("AID JUDGES:"))
    rect1.midtop = (SCREEN_WIDTH // 2, int(y))
    rect2 = pygame.Rect((0, 0), big_font.size(str(label)))
    rect2.midtop = (SCREEN_WIDTH // 2, rect1.bottom + 2)
    return rect1, rect2


def draw_aid_banner_top_center(screen,
                              small_font,
                              big_font,
                              label: str,
                              y: int = 14,
                              fg=TEXT_COLOR,
                              confidence_state: Optional[Dict[str, Any]] = None):
    """
    Draw centered banner at top:
      small:  'Aid judges:'
      large:  CONFLICT / NON-CONF
      row:    'CONFIDENCE' [bar] '87%'   (only when confidence_state["draw"])
    Returns the bottom y of the last drawn element.
    """

    rect1, rect2 = aid_banner_rects(small_font, big_font, label, y)

    # ----- Line 1: small text -----
    line1 = "AID JUDGES:"
    surf1 = small_font.render(line1, True, fg)
    screen.blit(surf1, rect1)

    # ----- Line 2: larger coloured label -----
    label_up = (label or "").upper()
    label_color = fg

    if "NON-CONF" in label_up or "NONCONFLICT" in label_up:
        label_color = CORRECT_COLOR
    elif "CONFLICT" in label_up:
        label_color = INCORRECT_COLOR

    surf2 = big_font.render(label, True, label_color)
    screen.blit(surf2, rect2)

    bottom = rect2.bottom

    # ----- Line 3: confidence bar + number -----
    if confidence_state and confidence_state.get("draw"):
        row = draw_confidence_bar(
            screen,
            small_font,
            center_x=SCREEN_WIDTH // 2,
            top=rect2.bottom + ui(CONF_BAR_GAP_BASE),
            confidence=confidence_state["confidence"],
            fg=fg,
        )
        bottom = row.bottom

    return bottom


# ---------------- Banner clearance -------------------------------------------

@dataclass
class BannerClearLayout:
    """Fonts and margin for the banner-clearance check (set by ATCLabApp; see configure_banner_clearance)."""
    info_font: Any
    aid_label_font: Any
    aid_font: Any
    pad_px: float


BANNER_CLEAR_LAYOUT: Optional[BannerClearLayout] = None


def configure_banner_clearance(info_font, aid_label_font, aid_font) -> BannerClearLayout:
    """Set the module banner-clearance layout from the task fonts and the current screen scale."""
    global BANNER_CLEAR_LAYOUT
    BANNER_CLEAR_LAYOUT = BannerClearLayout(info_font, aid_label_font, aid_font,
                                            float(ui(BANNER_CLEAR_PAD_BASE)))
    return BANNER_CLEAR_LAYOUT


def aid_banner_clear_rect(layout: BannerClearLayout) -> pygame.Rect:
    """
    Banner region the aircraft keep clear of: 'AID JUDGES:', the widest aid
    label and the confidence row with its scale (at its widest value), at their
    drawn positions. It is the same in every block, including blocks that show no
    banner (CALIBRATION) or no confidence row (MANUAL, AID_NOCONF), so the
    geometry distribution does not differ between blocks.
    """
    rects = []
    for label in ("CONFLICT", "NON-CONF"):
        r1, r2 = aid_banner_rects(layout.aid_label_font, layout.aid_font, label, ui(AID_BANNER_Y_BASE))
        rects += [r1, r2]
        rects.append(confidence_bar_layout(layout.aid_label_font, center_x=SCREEN_WIDTH // 2,
                                           top=r2.bottom + ui(CONF_BAR_GAP_BASE),
                                           value_text=CONF_BAR_WIDEST_VALUE_TEXT)["bounds"])
    return rects[0].unionall(rects[1:])


def info_box_size(font, callsign: str, speed_text: str, auto_text: Optional[str] = None,
                  padding: int = 4, gap: int = 2) -> tuple:
    """(w, h) of the rect draw_info_box draws for these lines."""
    texts = [callsign, "B737", speed_text] + ([auto_text] if auto_text is not None else [])
    sizes = [font.size(str(t)) for t in texts]
    w = max(sz[0] for sz in sizes)
    h = sum(sz[1] for sz in sizes) + 3 * gap
    return (int(w + 2 * padding), int(h + 2 * padding))


def aircraft_clear_rect(x: float, y: float, box_size) -> tuple:
    """Aircraft symbol + leader line + info block (up-right of the symbol) at (x, y): (x, y, w, h)."""
    r = float(CIRCLE_RADIUS)
    diag = ui(INFO_BOX_OFFSET_BASE) / math.sqrt(2.0)
    bw, bh = box_size
    x0, y0 = x - r, min(y - r, y - diag)
    x1, y1 = max(x + r, x + diag + bw), max(y + r, y - diag + bh)
    return (x0, y0, x1 - x0, y1 - y0)       # the leader line lies between symbol and block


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


def trial_clears_banner(trial: "TrialSpec", layout: Optional[BannerClearLayout] = None) -> bool:
    """Neither aircraft (plus the layout margin) overlaps the banner region at any t in [0, deadline]."""
    layout = BANNER_CLEAR_LAYOUT if layout is None else layout
    if layout is None:
        return True
    pad = float(layout.pad_px)
    banner = aid_banner_clear_rect(layout)
    b = (float(banner.x), float(banner.y), float(banner.w), float(banner.h), 0.0, 0.0)
    auto_text = str(trial.automation) if (AUTOMATION_IN_INFOBOX and trial.automation is not None) else None
    for x, y, vx, vy, cs, fl, sp in (
        (trial.pos1_start_x, trial.pos1_start_y, trial.vel1_x, trial.vel1_y, trial.callsign1, trial.ac1_fl, trial.ac1_speed),
        (trial.pos2_start_x, trial.pos2_start_y, trial.vel2_x, trial.vel2_y, trial.callsign2, trial.ac2_fl, trial.ac2_speed),
    ):
        speed_text = f"{int(fl)}>{int(fl)} {float(sp):.0f}"
        size = info_box_size(layout.info_font, cs, speed_text, auto_text)
        rx, ry, rw, rh = aircraft_clear_rect(float(x), float(y), size)
        a = (rx - pad, ry - pad, rw + 2 * pad, rh + 2 * pad, float(vx), float(vy))
        if moving_rects_overlap(a, b, 0.0, float(trial.deadline)):
            return False
    return True


def draw_blank_radar(screen, trial: TrialSpec, cx: float, cy: float, border_color=None):
    """Draw background radar + guide cross (no aircraft, no routes)."""
    screen.fill(BG_COLOR)

    # Background circle
    big_radius = SCREEN_HEIGHT // 2
    pygame.draw.circle(
        screen,
        BG_CIRCLE_COLOR,
        (int(cx), int(cy)),
        big_radius,
        0,
    )
    
    # Route lines
    pygame.draw.line(
        screen,
        ROUTE_COLOR,
        (int(trial.route1_start_x), int(trial.route1_start_y)),
        (int(trial.route1_end_x),   int(trial.route1_end_y)),
        1,
    )
    pygame.draw.line(
        screen,
        ROUTE_COLOR,
        (int(trial.route2_start_x), int(trial.route2_start_y)),
        (int(trial.route2_end_x),   int(trial.route2_end_y)),
        1,
    )

    # Optional context border
    if border_color is not None:
        pygame.draw.rect(
            screen,
            border_color,
            screen.get_rect(),
            8
        )

    # Guide cross
    guide_x = int(GUIDE_MARGIN + trial.guide_min_sep)
    guide_y = SCREEN_HEIGHT // 2
    draw_guide_cross(screen, guide_x, guide_y, trial.guide_min_sep)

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
            line_color=(255, 255, 255),
        )
        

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
    confidence_condition: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Draw one static trial frame without running event loops or writing outputs.

    confidence_condition overrides trial.confidence_condition for the
    confidence row under the aid label (None = use the trial's own value).

    This mirrors the live stimulus drawing path in run_trial() closely enough for
    screenshot capture while keeping the experiment runtime behavior untouched.
    """
    if aid_label_font is None:
        aid_label_font = info_font
    if aid_font is None:
        aid_font = font

    elapsed = max(0.0, float(elapsed))

    x1 = float(trial.pos1_start_x) + float(trial.vel1_x) * elapsed
    y1 = float(trial.pos1_start_y) + float(trial.vel1_y) * elapsed
    x2 = float(trial.pos2_start_x) + float(trial.vel2_x) * elapsed
    y2 = float(trial.pos2_start_y) + float(trial.vel2_y) * elapsed

    fl1 = int(trial.ac1_fl)
    fl2 = int(trial.ac2_fl)
    speed_label1 = f"{fl1}>{fl1} {trial.ac1_speed:.0f}"
    speed_label2 = f"{fl2}>{fl2} {trial.ac2_speed:.0f}"

    context_id = trial.context_id
    if context_id == 1:
        border_color = (255, 0, 0)
    elif context_id == 2:
        border_color = (0, 0, 255)
    else:
        border_color = None

    cx = SCREEN_WIDTH / 2
    cy = SCREEN_HEIGHT / 2

    screen.fill(BG_COLOR)

    big_radius = SCREEN_HEIGHT // 2
    pygame.draw.circle(
        screen,
        BG_CIRCLE_COLOR,
        (int(cx), int(cy)),
        big_radius,
        0,
    )

    pygame.draw.line(
        screen,
        ROUTE_COLOR,
        (int(trial.route1_start_x), int(trial.route1_start_y)),
        (int(trial.route1_end_x), int(trial.route1_end_y)),
        max(1, ui(1)),
    )
    pygame.draw.line(
        screen,
        ROUTE_COLOR,
        (int(trial.route2_start_x), int(trial.route2_start_y)),
        (int(trial.route2_end_x), int(trial.route2_end_y)),
        max(1, ui(1)),
    )

    if border_color is not None:
        pygame.draw.rect(
            screen,
            border_color,
            screen.get_rect(),
            max(1, ui(8)),
        )

    if drt_flash_on:
        pygame.draw.circle(
            screen,
            FLASH_COLOR,
            (int(cx), int(cy)),
            big_radius,
            max(1, ui(12)),
        )

    guide_x = int(GUIDE_MARGIN + trial.guide_min_sep)
    guide_y = SCREEN_HEIGHT // 2
    draw_guide_cross(screen, guide_x, guide_y, trial.guide_min_sep)

    if SHOW_DOMS_OVERLAY:
        draw_doms_marker_and_label(
            screen,
            info_font,
            trial=trial,
            guide_x=guide_x,
            guide_y=guide_y,
            guide_min_sep=trial.guide_min_sep,
            doms_px=trial.min_sep,
            doms_nm=trial.doms_nm,
            color=TEXT_COLOR,
            line_color=(255, 255, 255),
        )

    pygame.draw.circle(
        screen,
        AC1_CIRCLE_COLOR,
        (int(x1), int(y1)),
        CIRCLE_RADIUS,
        max(1, ui(1)),
    )
    pygame.draw.circle(
        screen,
        AC2_CIRCLE_COLOR,
        (int(x2), int(y2)),
        CIRCLE_RADIUS,
        max(1, ui(1)),
    )

    future_dt = 60.0
    f1_x = x1 + float(trial.vel1_x) * future_dt
    f1_y = y1 + float(trial.vel1_y) * future_dt
    f2_x = x2 + float(trial.vel2_x) * future_dt
    f2_y = y2 + float(trial.vel2_y) * future_dt

    pygame.draw.line(
        screen,
        AC1_CIRCLE_COLOR,
        (int(x1), int(y1)),
        (int(f1_x), int(f1_y)),
        max(1, ui(1)),
    )
    pygame.draw.line(
        screen,
        AC2_CIRCLE_COLOR,
        (int(x2), int(y2)),
        (int(f2_x), int(f2_y)),
        max(1, ui(1)),
    )

    tip_radius = max(1, ui(2))
    pygame.draw.circle(screen, (255, 255, 255), (int(f1_x), int(f1_y)), tip_radius, 0)
    pygame.draw.circle(screen, (255, 255, 255), (int(f2_x), int(f2_y)), tip_radius, 0)

    box_offset = ui(INFO_BOX_OFFSET_BASE)
    diag = box_offset / math.sqrt(2.0)

    box1_tl = (x1 + diag, y1 - diag)
    box2_tl = (x2 + diag, y2 - diag)

    auto_label1 = None
    auto_label2 = None
    auto_delay = trial.auto_delay if trial.auto_delay is not None else 0.0
    show_visible_aid = (
        bool(show_automation)
        and (trial.automation is not None)
        and elapsed >= max(0.0, float(auto_delay))
    )
    if show_visible_aid and AUTOMATION_IN_INFOBOX:
        auto_label1 = str(trial.automation)
        auto_label2 = str(trial.automation)

    box1_rect = draw_info_box(
        screen,
        info_font,
        trial.callsign1,
        speed_label1,
        box1_tl,
        auto_text=auto_label1,
        fg=INFOBOX_COLOR,
    )
    box2_rect = draw_info_box(
        screen,
        info_font,
        trial.callsign2,
        speed_label2,
        box2_tl,
        auto_text=auto_label2,
        fg=INFOBOX_COLOR,
    )

    def draw_middle_connector(color, circle_pos, box_rect):
        x0, y0 = circle_pos
        x1c, y1c = box_rect.topleft

        vx = x1c - x0
        vy = y1c - y0
        dist = math.hypot(vx, vy)
        if dist <= 1e-6:
            return

        ux = vx / dist
        uy = vy / dist
        start_pad = ui(16)
        end_pad = ui(16)

        start_x = x0 + ux * start_pad
        start_y = y0 + uy * start_pad
        end_x = x1c - ux * end_pad
        end_y = y1c - uy * end_pad

        pygame.draw.line(
            screen,
            color,
            (int(start_x), int(start_y)),
            (int(end_x), int(end_y)),
            max(1, ui(1)),
        )

    draw_middle_connector(AC1_CIRCLE_COLOR, (x1, y1), box1_rect)
    draw_middle_connector(AC2_CIRCLE_COLOR, (x2, y2), box2_rect)

    aid_bottom = None
    if show_visible_aid:
        aid_bottom = draw_aid_banner_top_center(
            screen,
            small_font=aid_label_font,
            big_font=aid_font,
            label=str(trial.automation),
            y=ui(AID_BANNER_Y_BASE),
            confidence_state=confidence_display_state(trial, confidence_condition),
        )
    elif show_masked_banner:
        aid_bottom = draw_aid_banner_top_center(
            screen,
            small_font=aid_label_font,
            big_font=aid_font,
            label=str(MASKED_AID_BANNER_TEXT),
            y=ui(MASKED_AID_BANNER_Y),
        )

    corner_pad = ui(16)
    header_text = f"Trial {trial_idx + 1}/{total_trials}"
    header_surf = font.render(header_text, True, TEXT_COLOR)
    header_rect = header_surf.get_rect()
    header_rect.topright = (SCREEN_WIDTH - corner_pad, corner_pad)
    screen.blit(header_surf, header_rect)

    timer_text = f"{max(0.0, trial.deadline - elapsed):4.1f}s"
    timer_surf = font.render(timer_text, True, TEXT_COLOR)
    timer_rect = timer_surf.get_rect()
    timer_rect.topleft = (corner_pad, corner_pad)
    screen.blit(timer_surf, timer_rect)

    return {
        "aircraft1": (int(x1), int(y1)),
        "aircraft2": (int(x2), int(y2)),
        "probe1": (int(f1_x), int(f1_y)),
        "probe2": (int(f2_x), int(f2_y)),
        "box1_rect": box1_rect,
        "box2_rect": box2_rect,
        "timer_rect": timer_rect,
        "header_rect": header_rect,
        "aid_bottom": aid_bottom,
        "guide_x": guide_x,
        "guide_y": guide_y,
    }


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
        border_col = TEXT_COLOR if active else (140, 140, 140)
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

        # button fill + border (no new colors defined; keep it simple)
        if enabled:
            pygame.draw.rect(screen, (50, 50, 50), btn_rect, 0)
            pygame.draw.rect(screen, TEXT_COLOR, btn_rect, max(1, ui(3)))
            label_col = TEXT_COLOR
        else:
            pygame.draw.rect(screen, (35, 35, 35), btn_rect, 0)
            pygame.draw.rect(screen, (110, 110, 110), btn_rect, max(1, ui(2)))
            label_col = (140, 140, 140)

        draw_text(screen, font, "Continue", label_col, btn_rect.center)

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
            (170, 170, 170),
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

        if enabled:
            pygame.draw.rect(screen, (50, 50, 50), btn_rect, 0, border_radius=ui(8))
            pygame.draw.rect(screen, TEXT_COLOR, btn_rect, max(1, ui(3)), border_radius=ui(8))
            label_col = TEXT_COLOR
        else:
            pygame.draw.rect(screen, (35, 35, 35), btn_rect, 0, border_radius=ui(8))
            pygame.draw.rect(screen, (110, 110, 110), btn_rect, max(1, ui(2)), border_radius=ui(8))
            label_col = (140, 140, 140)

        draw_text(screen, font, "Continue", label_col, btn_rect.center)

        pygame.display.flip()

def run_questionnaire_intro_screen(screen, clock, font, title_font, *, title=None, body=None):
    """
    Pre-questionnaire instruction screen (VERTICALLY CENTERED). The default
    text introduces the post-block trust questions.
    """
    title = "AUTOMATED DECISION AID" if title is None else title
    body = body if body is not None else (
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
    if name in AIDED_BLOCK_NAMES:
        return SLIDER_ITEMS_AUTOMATION
    return []

def run_propensity_questionnaire(screen, clock, font, title_font, label_font=None):
    """
    Propensity-to-trust items (PROPENSITY_ITEMS, fixed order) after an intro
    screen. Returns one dict per item, or {"quit": True}.
    """
    intro = run_questionnaire_intro_screen(screen, clock, font, title_font,
                                           title=PROPENSITY_INTRO_TITLE, body=PROPENSITY_INTRO_BODY)
    if isinstance(intro, dict) and intro.get("quit"):
        return {"quit": True}

    responses = []
    for idx, item in enumerate(PROPENSITY_ITEMS, start=1):
        resp = run_likert_question(screen, clock, font, item,
                                   scale_min=QUESTION_SCALE_MIN, scale_max=QUESTION_SCALE_MAX,
                                   label_font=font if label_font is None else label_font, title_font=font)
        if isinstance(resp, dict) and resp.get("quit"):
            return {"quit": True}
        value = int(resp)
        responses.append({
            "item_idx": idx,
            "item_key": item["key"],
            "question": item["question"],
            "response": value,
            "reverse_scored": int(item["reverse"]),
            "response_scored": QUESTION_SCALE_MIN + QUESTION_SCALE_MAX - value if item["reverse"] else value,
        })
    return responses


def find_propensity_files(results_dir: str, *, participant_tag: str, pilot: bool = False) -> List[str]:
    """This participant's saved propensity files with the same pilot status."""
    paths = glob.glob(os.path.join(results_dir, f"results_{participant_tag}_*{PROPENSITY_FILE_SUFFIX}"))
    marker = f"_{PILOT_FILE_TAG}_"
    return sorted(p for p in paths if (marker in os.path.basename(p)) == bool(pilot))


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
            (170, 170, 170),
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

        if enabled:
            pygame.draw.rect(screen, (50, 50, 50), btn_rect, 0, border_radius=ui(8))
            pygame.draw.rect(screen, TEXT_COLOR, btn_rect, max(1, ui(3)), border_radius=ui(8))
            label_col = TEXT_COLOR
        else:
            pygame.draw.rect(screen, (35, 35, 35), btn_rect, 0, border_radius=ui(8))
            pygame.draw.rect(screen, (110, 110, 110), btn_rect, max(1, ui(2)), border_radius=ui(8))
            label_col = (140, 140, 140)

        draw_text(screen, font_body, "Continue", label_col, btn_rect.center)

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
                          is_conflict: Optional[bool] = None) -> Dict[str, Any]:
    """
    Inter-trial screen with a single keypress to continue.

    If outcome is None -> blank screen with only:
        "Press any key to continue"

    If outcome is "correct"/"incorrect"/"too_slow" -> show the existing feedback text.
    """
    min_show_s = MIN_SCREEN_TIME_MS / 1000.0
    start_time = time.perf_counter()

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

        # ---- Blank variant ----
        if outcome is None:
            draw_text(
                screen,
                font,
                "Press any key to continue",
                TEXT_COLOR,
                (SCREEN_WIDTH // 2, SCREEN_HEIGHT // 2),
            )
            pygame.display.flip()
            continue

        # ---- Outcome variant ----
        if outcome == "too_slow":
            msg = "TOO SLOW"
            msg_color = TOO_SLOW_COLOR
        elif outcome == "correct":
            msg = "CORRECT"
            msg_color = CORRECT_COLOR
        else:
            msg = "INCORRECT"
            msg_color = INCORRECT_COLOR

        prompt = "Press any key to continue"

        # Use font metrics so spacing scales naturally with your font sizes
        msg_h = feedback_font.get_linesize()
        prompt_h = font.get_linesize()
        gap = int(max(6, 0.6 * prompt_h))   # tuned; scales with UI

        # Center the two-line stack vertically
        total_h = msg_h + gap + prompt_h
        top_y = (SCREEN_HEIGHT - total_h) // 2

        # Large feedback word
        draw_text(
            screen,
            feedback_font,
            msg,
            msg_color,
            (SCREEN_WIDTH // 2, top_y + msg_h // 2),
        )

        # Smaller prompt underneath
        draw_text(
            screen,
            font,
            prompt,
            TEXT_COLOR,
            (SCREEN_WIDTH // 2, top_y + msg_h + gap + prompt_h // 2),
        )

        pygame.display.flip()


def run_pretrial_fixation(screen,
                          clock,
                          duration_ms: int = FIXATION_DURATION_MS):
    """
    Show a plain pre-trial fixation cross (no radar, no HUD).
    """
    duration_s = max(0, int(duration_ms)) / 1000.0
    start = time.perf_counter()

    while True:
        clock.tick(FPS)

        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pass  # ignore window close button
            if event.type == pygame.KEYDOWN:
                if is_hard_quit_event(event):
                    return {"quit": True}
                # ignore other keys

        if (time.perf_counter() - start) >= duration_s:
            break

        # ---- Plain background only ----
        screen.fill(BG_COLOR)

        draw_fixation_cross(
            screen,
            (SCREEN_WIDTH // 2, SCREEN_HEIGHT // 2),
            size=FIX_SIZE,
            thickness=FIX_THICKNESS
        )

        pygame.display.flip()

    return {"quit": False}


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
    """Original live geometry and overlays; no clock, events, flip, or writes."""
    # Position is determined by time since the first aircraft flip.
    x1 = trial.pos1_start_x + trial.vel1_x * elapsed
    y1 = trial.pos1_start_y + trial.vel1_y * elapsed
    x2 = trial.pos2_start_x + trial.vel2_x * elapsed
    y2 = trial.pos2_start_y + trial.vel2_y * elapsed

    vel1_x, vel1_y = trial.vel1_x, trial.vel1_y
    vel2_x, vel2_y = trial.vel2_x, trial.vel2_y

    fl1 = int(trial.ac1_fl)
    fl2 = int(trial.ac2_fl)
    sp1 = trial.ac1_speed
    sp2 = trial.ac2_speed

    speed_label1 = f"{fl1}>{fl1} {sp1:.0f}"
    speed_label2 = f"{fl2}>{fl2} {sp2:.0f}"


    context_id = trial.context_id
    if context_id == 1:
        border_color = (255, 0, 0)
    elif context_id == 2:
        border_color = (0, 0, 255)
    else:
        border_color = None

    cx = SCREEN_WIDTH / 2
    cy = SCREEN_HEIGHT / 2

    screen.fill(BG_COLOR)

    big_radius = SCREEN_HEIGHT // 2
    pygame.draw.circle(
        screen,
        BG_CIRCLE_COLOR,
        (int(cx), int(cy)),
        big_radius,
        0,
    )

    pygame.draw.line(
        screen,
        ROUTE_COLOR,
        (int(trial.route1_start_x), int(trial.route1_start_y)),
        (int(trial.route1_end_x),   int(trial.route1_end_y)),
        1,
    )

    pygame.draw.line(
        screen,
        ROUTE_COLOR,
        (int(trial.route2_start_x), int(trial.route2_start_y)),
        (int(trial.route2_end_x),   int(trial.route2_end_y)),
        1,
    )

    if border_color is not None:
        pygame.draw.rect(
            screen,
            border_color,
            screen.get_rect(),
            8
        )

    if flash_on:
        pygame.draw.circle(
            screen,
            FLASH_COLOR,
            (int(cx), int(cy)),
            big_radius,
            12
        )

    guide_x = int(GUIDE_MARGIN + trial.guide_min_sep)
    guide_y = SCREEN_HEIGHT // 2
    draw_guide_cross(screen, guide_x, guide_y, trial.guide_min_sep)

    if SHOW_DOMS_OVERLAY:
        draw_doms_marker_and_label(
            screen,
            info_font,
            trial=trial,
            guide_x=guide_x,
            guide_y=guide_y,
            guide_min_sep=trial.guide_min_sep,
            doms_px=trial.min_sep,
            doms_nm=trial.doms_nm,
            color=TEXT_COLOR,
            line_color=(255, 255, 255),
        )

    pygame.draw.circle(
        screen,
        AC1_CIRCLE_COLOR,
        (int(x1), int(y1)),
        CIRCLE_RADIUS,
        ui(1),
    )
    pygame.draw.circle(
        screen,
        AC2_CIRCLE_COLOR,
        (int(x2), int(y2)),
        CIRCLE_RADIUS,
        ui(1),
    )

    future_dt = 60.0
    f1_x = x1 + vel1_x * future_dt
    f1_y = y1 + vel1_y * future_dt
    f2_x = x2 + vel2_x * future_dt
    f2_y = y2 + vel2_y * future_dt

    pygame.draw.line(
        screen,
        AC1_CIRCLE_COLOR,
        (int(x1), int(y1)),
        (int(f1_x), int(f1_y)),
        ui(1),
    )
    pygame.draw.line(
        screen,
        AC2_CIRCLE_COLOR,
        (int(x2), int(y2)),
        (int(f2_x), int(f2_y)),
        ui(1),
    )

    tip_radius = ui(2)
    pygame.draw.circle(
        screen,
        (255, 255, 255),
        (int(f1_x), int(f1_y)),
        tip_radius,
        0,
    )
    pygame.draw.circle(
        screen,
        (255, 255, 255),
        (int(f2_x), int(f2_y)),
        tip_radius,
        0,
    )

    # Info boxes + connectors
    box_offset = ui(INFO_BOX_OFFSET_BASE)
    diag = box_offset / math.sqrt(2.0)

    box1_tl = (x1 + diag, y1 - diag)
    box2_tl = (x2 + diag, y2 - diag)

    auto_label1 = None
    auto_label2 = None
    if AUTOMATION_ON and AUTOMATION_IN_INFOBOX and (trial.automation is not None) and (elapsed >= auto_delay):
        auto_label1 = str(trial.automation)
        auto_label2 = str(trial.automation)

    box1_rect = draw_info_box(
        screen,
        info_font,
        trial.callsign1,
        speed_label1,
        box1_tl,
        auto_text=auto_label1,
        fg=INFOBOX_COLOR,
    )

    box2_rect = draw_info_box(
        screen,
        info_font,
        trial.callsign2,
        speed_label2,
        box2_tl,
        auto_text=auto_label2,
        fg=INFOBOX_COLOR,
    )

    def draw_middle_connector(color, circle_pos, box_rect):
        x0, y0 = circle_pos
        x1c, y1c = box_rect.topleft   # anchor to top-left corner of the info box

        vx = x1c - x0
        vy = y1c - y0
        dist = math.hypot(vx, vy)

        if dist <= 1e-6:
            return

        ux = vx / dist
        uy = vy / dist

        # scaled padding away from the aircraft circle and box corner
        start_pad = ui(16)
        end_pad   = ui(16)

        start_x = x0 + ux * start_pad
        start_y = y0 + uy * start_pad
        end_x   = x1c - ux * end_pad
        end_y   = y1c - uy * end_pad

        pygame.draw.line(
            screen,
            color,
            (int(start_x), int(start_y)),
            (int(end_x), int(end_y)),
            max(1, ui(1)),
        )

    circle1_pos = (x1, y1)
    circle2_pos = (x2, y2)

    draw_middle_connector(AC1_CIRCLE_COLOR, circle1_pos, box1_rect)
    draw_middle_connector(AC2_CIRCLE_COLOR, circle2_pos, box2_rect)

    # --- Aid banner (top-centre) ---
    if AUTOMATION_ON and (trial.automation is not None) and (elapsed >= auto_delay):
        # Aided blocks: label, plus the confidence row (bar + number) when the block shows confidence
        draw_aid_banner_top_center(
            screen,
            small_font=aid_label_font,
            big_font=aid_font,
            label=str(trial.automation),
            y=ui(AID_BANNER_Y_BASE),
            confidence_state=confidence_display_state(trial),
        )

    elif MASKED_AID_BANNER_ON:
        # MANUAL masked banner (drawing-only; does not touch trial.automation)
        draw_aid_banner_top_center(
            screen,
            small_font=aid_label_font,
            big_font=aid_font,
            label=str(MASKED_AID_BANNER_TEXT),
            y=ui(MASKED_AID_BANNER_Y)
        )

    # Progress counter
    corner_pad = ui(16)
    header_text = f"Trial {trial_idx + 1}/{total_trials}"
    header_surf = font.render(header_text, True, TEXT_COLOR)
    header_rect = header_surf.get_rect()
    header_rect.topright = (SCREEN_WIDTH - corner_pad, corner_pad)
    screen.blit(header_surf, header_rect)

    # Countdown timer
    remaining = max(0.0, trial.deadline - elapsed)
    timer_text = f"{remaining:4.1f}s"
    timer_surf = font.render(timer_text, True, TEXT_COLOR)
    timer_rect = timer_surf.get_rect()
    timer_rect.topleft = (corner_pad, corner_pad)
    screen.blit(timer_surf, timer_rect)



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


def run_trial(screen, clock, font, info_font, feedback_font, 
              trial: TrialSpec, trial_idx: int, total_trials: int,
              has_pm_design: bool, drt_enabled: bool,
              aid_label_font=None, aid_font=None,
              intertrial_every: int = INTERTRIAL_QUESTION_EVERY,
              intertrial_item: Dict[str, str] = INTERTRIAL_QUESTION_ITEM,
              run_ts: Optional[str] = None, timing=None) -> Dict[str, Any]:
    """
    Runs a single trial and returns a result dict.

    BEHAVIOUR:
      - If trial.auto_delay < 0 and trial.automation is not None:
          * Show the automation banner TOP-CENTRE ONLY for abs(auto_delay) seconds
            BEFORE aircraft stimulus onset.
          * RT is always measured from aircraft stimulus onset (not from the pre-cue).
          * During stimulus, automation banner is shown immediately (auto_delay treated as 0.0).
            (If you want it to disappear once stimulus begins, set auto_delay = float("inf") below.)
      - If trial.auto_delay >= 0: unchanged (banner appears after that many seconds from stimulus onset).
    """
    if timing is None:
        keys = set(response_keymap(has_pm_design))
        if drt_enabled:
            keys.add("SPACE")
        with PsychtoolboxKeyboard(keys=keys) as owned_timing:
            return run_trial(screen, clock, font, info_font, feedback_font,
                             trial, trial_idx, total_trials, has_pm_design, drt_enabled,
                             aid_label_font, aid_font, intertrial_every, intertrial_item,
                             run_ts, timing=owned_timing)
    pygame.key.set_repeat()
    if aid_label_font is None:
        aid_label_font = info_font
    if aid_font is None:
        aid_font = font
        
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

    # ---------------- PRE-TRIAL FIXATION ----------------
    if FIXATION_ON and FIXATION_DURATION_MS > 0:
        fx = run_pretrial_fixation(
            screen,
            clock,
            duration_ms=FIXATION_DURATION_MS
        )
        if isinstance(fx, dict) and fx.get("quit"):
            return {"quit": True}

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
                        return {"quit": True}
                    # Ignore all task responses during pre-cue

            # draw blank radar scaffold (no aircraft)
            draw_blank_radar(screen, trial, cx, cy, border_color=border_color)

            # TOP-CENTRE automation banner
            draw_aid_banner_top_center(
                screen,
                small_font=aid_label_font,
                big_font=aid_font,
                label=str(trial.automation),
                y=ui(AID_BANNER_Y_BASE),
                confidence_state=confidence_display_state(trial),
            )

            pygame.display.flip()

        # After pre-cue, show automation immediately during stimulus (explicit)
        auto_delay = 0.0

        # If you instead want it to DISAPPEAR during stimulus, use:
        # auto_delay = float("inf")

    # Acquisition begins before first-frame preparation. Never flush after onset.
    with timing.trial(response_keymap(has_pm_design)) as responses:
        flashes = FlashResponses(responses.start_s, responses.held_keys, timing.backend_version)
        if _trial_quit_requested():
            return {"quit": True}
        draw_response_frame(screen, font, info_font, trial, trial_idx, total_trials,
                            0.0, auto_delay, False, aid_label_font, aid_font)
        pygame.display.flip()
        responses.mark_onset(timing.now(), trial.deadline)
        flip_stats = FlipStats(_response_frame_period_s())
        flip_stats.add(responses.onset_s)
        next_flash_s = responses.onset_s + sample_drt_flash_interval() if drt_enabled else None
        flash_on = False
        flash_off_s = None

        while True:
            if _trial_quit_requested():
                return {"quit": True}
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

        timing_record = responses.result()
        flash_record = flashes.export(responses.onset_s)
        flip_record = flip_stats.result()

    # Native acquisition is stopped before feedback/questions or other waits.
    response = None if timing_record["response"] == "TIMEOUT" else timing_record["response"]
    rt = timing_record["rt_s"]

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

    if TRIAL_FEEDBACK_ON:
        it = run_intertrial_screen(
            screen, clock, font, feedback_font,
            outcome=outcome,
            is_conflict=bool(trial.is_conflict),
        )
        if isinstance(it, dict) and it.get("quit"):
            return {"quit": True}

    elif SHOW_INTERTRIAL_BLANK:
        it = run_intertrial_screen(
            screen, clock, font, feedback_font,
            outcome=None,
            is_conflict=None,
        )
        if isinstance(it, dict) and it.get("quit"):
            return {"quit": True}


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
    if trial.automation is not None:
        result["aid_label"] = trial.automation
    if trial.auto_fail is not None:
        result["aid_correct"] = 1 - int(trial.auto_fail)
    if trial.auto_fail is not None:
        result["auto_fail"] = int(trial.auto_fail)
    if trial.automation is not None:
        result["aid_accuracy_setting"] = AUTOMATION_ACC
    if trial.automation is not None:
        # record the nominal failure probability of the aid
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

    # Aid confidence (condition logged on every aided trial; value only when shown)
    cond = getattr(trial, "confidence_condition", None)
    if trial.automation is not None and cond is not None:
        cond_spec = CONFIDENCE_CONDITIONS.get(cond, {})
        shown = bool(cond_spec.get("shown", False))
        result["confidence_condition"] = cond
        result["aid_confidence_shown"] = int(shown)
        if shown and trial.aid_confidence is not None:
            result["aid_confidence"] = int(trial.aid_confidence)
            result["conf_target_mean"] = cond_spec.get("target_mean")
            result["aid_p_correct"] = "" if trial.aid_p_correct is None else float(trial.aid_p_correct)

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
        self.confidence_summaries: List[Dict[str, Any]] = []
        self.block_schedule: List[Dict[str, Any]] = []

        # pygame.init() already called in main(), but calling again is harmless
        pygame.display.set_caption("ATC Lab - Aid Confidence")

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
        self.aid_label_font = pygame.font.Font(font_path, max(12, ui(20)))
        self.aid_font = pygame.font.Font(font_path, max(18, ui(32)))
        self.aid_font.set_bold(True)

        self.info_font = pygame.font.Font(font_path, max(10, ui(16)))
        # Trial geometry keeps both aircraft clear of the aid banner (build_atc_trial)
        configure_banner_clearance(self.info_font, self.aid_label_font, self.aid_font)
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
        if enabled:
            pygame.draw.rect(self.screen, (50, 50, 50), rect, 0, border_radius=ui(8))
            pygame.draw.rect(self.screen, TEXT_COLOR, rect, max(1, ui(3)), border_radius=ui(8))
            label_col = TEXT_COLOR
        else:
            pygame.draw.rect(self.screen, (35, 35, 35), rect, 0, border_radius=ui(8))
            pygame.draw.rect(self.screen, (110, 110, 110), rect, max(1, ui(2)), border_radius=ui(8))
            label_col = (140, 140, 140)
        draw_text(self.screen, self.font, label, label_col, rect.center)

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

    def _build_block_output_path(self, *, block_order: int, block_name: str, suffix: str = "") -> str:
        base = self.base_with_participant()
        tag = block_tag(block_order)
        bname = str(block_name).upper()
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

        if requested is not None:
            found = self._find_block(requested)
            if found is None:
                valid = ", ".join(str(b.get("name", f"BLOCK{i+1}")) for i, b in enumerate(BLOCKS))
                raise SystemExit(f"[CLI] Unknown --block {requested!r}. Valid block names: {valid}")
            return [found]

        calibration = self._find_block("CALIBRATION")
        main_blocks = {name: self._find_block(name) for name in MAIN_BLOCK_NAMES}
        missing = [name for name, block in [("CALIBRATION", calibration), *main_blocks.items()] if block is None]
        if missing:
            raise SystemExit(f"[BLOCKS] Missing block(s) in BLOCKS: {', '.join(missing)}")

        alloc = self._counterbalance_allocation()
        order_names = alloc["block_order"]
        print(
            f"[CB-BLOCKS] participant_id={self.participant_id} => counterbalance row "
            f"{alloc['counterbalance_row']}, order #{alloc['condition_order_idx']}: {order_names}"
        )
        return [calibration] + [main_blocks[name] for name in order_names]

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

    def _annotate_trial_result(self, result: Dict[str, Any], *, block_name: str, block_idx: int):
        result["block"] = block_name
        result["block_idx"] = int(block_idx)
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

    def _block_n_trials(self, block: Dict[str, Any]) -> int:
        """Trials for a block; --pilot shortens calibration and the main blocks."""
        name = str(block.get("name", "")).upper()
        if self.pilot:
            if name == "CALIBRATION":
                return int(PILOT_CALIBRATION_N_TRIALS)
            if name in MAIN_BLOCK_NAMES:
                return int(PILOT_MAIN_BLOCK_N_TRIALS)
        return int(block.get("N_TRIALS", N_TRIALS))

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

    def _run_propensity_flow(self) -> bool:
        """Ask and save the propensity-to-trust items; True if the experimenter quit."""
        responses = run_propensity_questionnaire(self.screen, self.clock, self.font, self.title_font,
                                                 label_font=self.label_font)
        if isinstance(responses, dict) and responses.get("quit"):
            return True
        self._ensure_results_dir()
        out_path = os.path.join(RESULTS_DIR, f"results_{self.base_with_participant()}{PROPENSITY_FILE_SUFFIX}")
        rows = [dict(r, participant_id=self._participant_value(), run_timestamp=self.run_ts, pilot=int(self.pilot))
                for r in responses]
        self._write_csv_rows(out_path=out_path, fieldnames=PROPENSITY_FIELDS, rows=rows)
        print(f"Propensity to trust saved to: {out_path}")
        return False

    def run_propensity_only(self):
        """--propensity: participant number, the propensity items, then exit (no trials)."""
        pid_res = run_participant_number_screen(self.screen, self.clock, self.font)
        if not (isinstance(pid_res, dict) and pid_res.get("quit")):
            self.participant_id = int(pid_res["participant"])
            self.participant_tag = f"p{self.participant_id:03d}"
            self._run_propensity_flow()
        pygame.quit()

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
        summary_last_n: Optional[int] = CALIB_SUMMARY_LAST_N
    ) -> Dict[str, Any]:
        """
        Compute realised DOMS mean/sd separately for conflict vs non-conflict.

        Rules:
          - exclude PM trials
          - exclude the first `exclude_first_trials` burn-in trials of THIS BLOCK
          - from the remaining eligible trials, optionally keep only the last
            `summary_last_n` trials (across both classes combined)
        """
        def _is_pm_row(r: Dict[str, Any]) -> bool:
            try:
                return int(r.get("is_PM", 0)) == 1
            except Exception:
                return False

        def _get_trial(r: Dict[str, Any]) -> Optional[int]:
            v = r.get("trial_idx", "")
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

        for r in self.results:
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
        Overall accuracy across the four main blocks (calibration excluded).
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
  
    def run_trials(self, n_trials: int, block_name: str, block_idx: int):
        total_trials = n_trials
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

        # Exact-count schedule: conflict balance, aid correctness and confidence.
        self.block_schedule = build_block_schedule(
            total_trials,
            automation_on=bool(AUTOMATION_ON),
            aid_acc=float(AUTOMATION_ACC),
            confidence_condition=CONFIDENCE_CONDITION if AUTOMATION_ON else None,
        )
        if AUTOMATION_ON:
            n_aid_correct = sum(1 for t in self.block_schedule if t["aid_correct"])
            print(
                f"[{block_name}] Schedule: {n_aid_correct}/{total_trials} aid-correct; "
                f"confidence condition={CONFIDENCE_CONDITION}"
            )

        banner_redraws = 0
        n_built = 0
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
                aid_confidence=planned["aid_confidence"],
                aid_p_correct=planned["aid_p_correct"],
                confidence_condition=CONFIDENCE_CONDITION,
            )
            banner_redraws += int(trial.banner_redraws or 0)
            n_built += 1
 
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
            )

            self._annotate_trial_result(res, block_name=block_name, block_idx=block_idx)

            if "quit" in res and res["quit"]:
                break

            self.results.append(res)
            self._update_staircase_from_result(trial, res)

        if BANNER_CLEAR_LAYOUT is None:
            print(f"[{block_name}] Banner clearance off (no layout configured)")
        else:
            print(f"[{block_name}] Banner-clearance geometry re-draws: {banner_redraws} over {n_built} trials")

    def compute_confidence_summary(self, *, block_name: str, block_order: int) -> Optional[Dict[str, Any]]:
        """Planned (whole schedule) and realised (completed trials) confidence statistics."""
        cond = CONFIDENCE_CONDITION
        if not AUTOMATION_ON or cond is None:
            return None
        spec = CONFIDENCE_CONDITIONS[cond]
        sched = list(self.block_schedule or [])
        planned = confidence_schedule_stats(
            [t["aid_confidence"] for t in sched],
            [bool(t["aid_correct"]) for t in sched],
        )
        planned_p = [t["aid_p_correct"] for t in sched if t["aid_p_correct"] is not None]

        def _num(v):
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        done_conf, done_correct = [], []
        n_followed = n_followed_den = 0
        for r in self.results:
            ac = r.get("aid_correct", "")
            if ac in ("", None):
                continue
            c = _num(r.get("aid_confidence", ""))
            if c is not None:
                done_conf.append(c)
                done_correct.append(int(ac) == 1)
            fa = r.get("followed_aid", "")
            if fa not in ("", None):
                n_followed_den += 1
                n_followed += int(fa)
        realised = confidence_schedule_stats(done_conf, done_correct)
        n_aid_correct = sum(1 for t in sched if t["aid_correct"])

        def _r(v, nd=4):
            return "" if (v is None or (isinstance(v, float) and math.isnan(v))) else round(float(v), nd)

        return {
            "participant_id": self._participant_value(),
            "run_timestamp": self.run_ts,
            "block": block_name,
            "block_idx": int(block_order),
            "confidence_condition": cond,
            "confidence_shown": int(bool(spec["shown"])),
            "n_trials_planned": len(sched),
            "n_trials_completed": len(self.results),
            "aid_accuracy_setting": AUTOMATION_ACC,
            "aid_correct_planned_prop": _r(n_aid_correct / len(sched)) if sched else "",
            "conf_target_mean": "" if spec["target_mean"] is None else spec["target_mean"],
            "conf_gamma": "" if spec["gamma"] is None else spec["gamma"],
            "planned_p_correct_mean": _r(sum(planned_p) / len(planned_p)) if planned_p else "",
            "planned_mean": _r(planned["mean"]),
            "planned_r": _r(planned["r"]),
            "planned_mean_correct": _r(planned["mean_correct"]),
            "planned_mean_incorrect": _r(planned["mean_incorrect"]),
            "planned_min": _r(planned["min"], 0),
            "planned_max": _r(planned["max"], 0),
            "realised_n": realised["n"],
            "realised_mean": _r(realised["mean"]),
            "realised_r": _r(realised["r"]),
            "realised_mean_correct": _r(realised["mean_correct"]),
            "realised_mean_incorrect": _r(realised["mean_incorrect"]),
            "followed_aid_prop": _r(n_followed / n_followed_den) if n_followed_den else "",
            "counterbalance_row": (self.counterbalance or {}).get("counterbalance_row", ""),
            "pilot": int(self.pilot),
        }

    def save_confidence_summary_csv(self, *, block_order: int, block_name: str) -> Optional[str]:
        row = self.compute_confidence_summary(block_name=block_name, block_order=block_order)
        if row is None:
            return None
        self._ensure_results_dir()
        out_path = self._build_block_output_path(
            block_order=block_order, block_name=block_name, suffix="_CONFIDENCE_SUMMARY"
        )
        self._write_csv_rows(out_path=out_path, fieldnames=list(row.keys()), rows=[row])
        self.confidence_summaries.append(row)
        print(f"Confidence summary saved to: {out_path}")
        return out_path

    def save_results_csv(self, *, block_order: int, block_name: str):
        if not getattr(self, "results", None):
            print("No results to save.")
            return None

        self._ensure_results_dir()
        out_path = self._build_block_output_path(block_order=block_order, block_name=block_name)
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

        # Normally answered before the instruction slides (--propensity); asked here
        # if a session starts without saved answers.
        if str(blocks_to_run[0][1].get("name", "")).upper() == "CALIBRATION" and not find_propensity_files(
                RESULTS_DIR, participant_tag=self.participant_tag, pilot=self.pilot):
            if self._run_propensity_flow():
                pygame.quit()
                return

        for loop_idx, (b_idx, block) in enumerate(blocks_to_run):
            is_last_block = (loop_idx == len(blocks_to_run) - 1)
            name = str(block.get("name", f"BLOCK{b_idx+1}"))
            n_trials = self._block_n_trials(block)
            self.show_instructions()
            bi = self.show_block_instructions(name)
            if isinstance(bi, dict) and bi.get("quit"):
                pygame.quit()
                return
            pre = run_preblock_screen(self.screen, self.clock, self.font, name)
            if isinstance(pre, dict) and pre.get("quit"):
                pygame.quit()
                return
            self._prepare_block(block, name)

            presented_order = loop_idx + 1
            self.run_trials(n_trials=n_trials, block_name=name, block_idx=presented_order)
            self.save_results_csv(block_order=presented_order, block_name=name)
            self.all_results.extend([dict(r) for r in self.results])
            self.save_confidence_summary_csv(block_order=presented_order, block_name=name)
            self.doms_stats = self.compute_doms_summary(
                exclude_first_trials=self._summary_exclusion_trials(name),
                summary_last_n=self._summary_last_n(name),
            )
            self.save_doms_summary_csv(block_order=presented_order, block_name=name)
            self._cache_calibration_doms_params(name)

            show_fb = bool(block.get("SHOW_BLOCK_FEEDBACK", False))
            did_show_fb = False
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
        help="Run only a single block by name (CALIBRATION/MANUAL/AID_NOCONF/AID_ALIGNED/AID_OVER). "
             "Example: --block CALIBRATION (leading '-' tolerated: --block -calibration)."
    )
    parser.add_argument(
        "--pilot",
        action="store_true",
        default=False,
        help=(f"Short pilot session: {PILOT_CALIBRATION_N_TRIALS} calibration trials and "
              f"{PILOT_MAIN_BLOCK_N_TRIALS} trials per main block; output files are tagged "
              f"_{PILOT_FILE_TAG}_ and pilot/real calibrations are never mixed."),
    )
    parser.add_argument(
        "--propensity",
        action="store_true",
        default=False,
        help="Ask the propensity-to-trust items only (before the instruction slides), save them and exit. "
             "No trials run, so display timing is not verified.",
    )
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
        print(f"[CLI] PILOT session: calibration={PILOT_CALIBRATION_N_TRIALS}, main blocks={PILOT_MAIN_BLOCK_N_TRIALS} trials")

    if args.seed is not None:
        random.seed(args.seed)

    if args.propensity:
        args.allow_no_vsync = True      # no response times are recorded
        try:
            ATCLabApp(False, args, drt_enabled=False, fullscreen=bool(args.fullscreen)).run_propensity_only()
        finally:
            pygame.quit()
        return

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
