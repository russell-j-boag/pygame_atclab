import os
import sys
import math
import random
import pygame

import atclab as task


# =========================================================
# Config
# =========================================================

FULLSCREEN = True
REQUESTED_W = 1280
REQUESTED_H = 720
EXPORT_FINISHED_SLIDES = os.environ.get("ATC_EXPORT_INSTRUCTION_SLIDES", "") == "1"
EXPORT_DIR = os.environ.get("ATC_INSTRUCTION_SLIDE_DIR", "instruction_slide_images")

random.seed(12345)

# Pupil-ready display: the slides use the task's greyscale palette and background
# (atclab.py), so task frames shown here look exactly as in the task and no slide
# is much brighter or darker than the task screens.
HUD_TEXT_COLOR = task.TEXT_COLOR


def toward_element(frac):
    """Grey `frac` of the way from the radar disc to the element colour (negative: lighter than the disc)."""
    disc, elem = task.BG_CIRCLE_COLOR[0], task.ELEMENT_COLOR[0]
    v = max(0, min(255, int(round(disc + frac * (elem - disc)))))
    return (v, v, v)


def relative_luminance(color):
    """WCAG relative luminance of an sRGB colour (linearised sRGB, Rec.709 weights)."""
    lin = []
    for c in color[:3]:
        c = c / 255.0
        lin.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast_ratio(a, b):
    """WCAG contrast ratio between two colours (1 to 21)."""
    la, lb = relative_luminance(a), relative_luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def grey_with_contrast(ratio, against):
    """The lightest grey darker than `against` with at least `ratio` WCAG contrast to it."""
    for v in range(against[0], -1, -1):
        if contrast_ratio((v, v, v), against) >= ratio:
            return (v, v, v)
    return (0, 0, 0)


CALL_OUT_BG = toward_element(-0.11)       # callout boxes, slightly lighter than the disc
# Earlier-position aircraft behind the conflict explanations (circles, probe vectors,
# leader lines, info blocks, HUD): about 3:1 against the radar disc, like the route
# lines, so they are clearly visible but secondary to the dark (about 9:1) aircraft
# the callouts point at.
MUTED_CONTRAST = 3.0
MUTED_ELEMENT = grey_with_contrast(MUTED_CONTRAST, task.BG_CIRCLE_COLOR)
MUTED_AIRCRAFT = MUTED_ELEMENT
MUTED_ROUTE = MUTED_ELEMENT              # their probe vectors
MUTED_PROBE_DOT = MUTED_ELEMENT
MUTED_TEXT = MUTED_ELEMENT
MUTED_CONNECTOR = MUTED_ELEMENT
CALL_OUT_BORDER = task.ELEMENT_COLOR
AID_WHITE = task.AID_TEXT_COLOR
GUIDE_COLOR = task.GUIDE_COLOR
ELEMENT_COLOR = task.ELEMENT_COLOR
DEBUG_TEXT = False


# =========================================================
# Init display + scaling
# =========================================================

pygame.init()
pygame.display.set_caption("ATC Instructions - Eye Tracking")

task.configure_display_and_scaling(
    fullscreen=FULLSCREEN,
    requested_w=REQUESTED_W,
    requested_h=REQUESTED_H,
)

if FULLSCREEN and os.environ.get("SDL_VIDEODRIVER") != "dummy":
    screen = pygame.display.set_mode(
        (0, 0),
        pygame.FULLSCREEN | pygame.DOUBLEBUF,
        vsync=1,
    )
else:
    screen = pygame.display.set_mode(
        (REQUESTED_W, REQUESTED_H),
        pygame.DOUBLEBUF,
        vsync=1,
    )

task.configure_scaling_from_surface(screen)
clock = pygame.time.Clock()


# =========================================================
# Fonts
# =========================================================

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TASK_DIR = os.path.dirname(os.path.abspath(task.__file__))

font_candidates = [
    os.path.join(SCRIPT_DIR, "python", "fonts", "Roboto-Light.ttf"),
    os.path.join(SCRIPT_DIR, "fonts", "Roboto-Light.ttf"),
    os.path.join(TASK_DIR, "fonts", "Roboto-Light.ttf"),
]

base_font_path = next((p for p in font_candidates if os.path.exists(p)), None)


def make_font(px, bold=False):
    px = max(10, int(px))
    if base_font_path and os.path.exists(base_font_path):
        f = pygame.font.Font(base_font_path, px)
    else:
        f = pygame.font.SysFont("arial", px)
    if bold:
        f.set_bold(True)
    return f


font = make_font(task.ui(24), bold=False)
title_font = make_font(task.ui(36), bold=False)
small_body_font = make_font(task.ui(30), bold=False)
# Same sizes as the task's (enlarged for gaze localisation; see atclab.py layout constants).
aid_label_font = make_font(task.ui(task.AID_LABEL_FONT_BASE), bold=False)
aid_font = make_font(task.ui(task.AID_FONT_BASE), bold=True)
info_font = make_font(task.ui(task.INFO_FONT_BASE), bold=False)
label_font = make_font(task.ui(18), bold=False)
callout_title_font = make_font(task.ui(26), bold=False)
callout_font = make_font(task.ui(22), bold=False)

# =========================================================
# Slides
# =========================================================

SLIDES = [
    {
        "kind": "text",
        "title": "CONFLICT DETECTION TASK",
        "center_title": True,
        "small_body": True,
        "body": (
            "In this study, you will take on the role of an air traffic controller. "
            "Your task is to detect conflicts, that is, judge whether aircraft will get "
            "too close to each other or not. \n\n"
            "On each trial you will see two aircraft moving on converging flight paths toward a central crossing point. "
            "You’ll be shown a similar number of conflict and non-conflict pairs. "
            "You must judge whether you think each pair will conflict or not at any point during their flights.\n\n"
            "The following screens will help you get familiar with the task"
        ),
    },
    {
        "kind": "text",
        "title": "EYE TRACKING",
        "center_title": True,
        "small_body": True,
        "body": (
            "From the second block onwards, we will record where you look on the screen with an eye tracker, "
            "a small camera below the display.\n\n"
            "In those blocks, please rest your chin on the chin rest and your forehead against the bar, and keep "
            "your head as still as you can while the trials are running.\n\n"
            "You can blink as usual. If you need to move or take a break, wait until the end of a trial."
        ),
    },
    {
        "kind": "text",
        "title": "EYE TRACKING",
        "center_title": True,
        "small_body": True,
        "body": (
            "After the first block, you will move to the chin rest and see a series of dots. "
            "You may see them again between blocks. Look at the centre of each dot until it moves.\n\n"
            "A single dot will also appear at the start of every block from then on, and after the break "
            "in the middle of each block. Look at it until it disappears.\n\n"
            "The experimenter will check the camera between blocks."
        ),
    },
    {
        "kind": "black_text",
        "body": "TASK DISPLAY",
    },
    {"kind": "display_focus", "title": "", "focus": "airspace"},
    {"kind": "display_focus", "title": "", "focus": "aircraft"},
    {"kind": "display_focus", "title": "", "focus": "route_lines"},
    {"kind": "display_focus", "title": "", "focus": "info_block"},
    {"kind": "display_focus", "title": "", "focus": "airspeed"},
    {"kind": "display_focus", "title": "", "focus": "probe_vector"},
    {"kind": "display_focus", "title": "", "focus": "guide_cross1"},
    {"kind": "display_focus", "title": "", "focus": "guide_cross2_center"},
    {"kind": "display_focus", "title": "", "focus": "guide_cross2_arm"},
    {"kind": "display_focus", "title": "", "focus": "guide_cross3"},
    {"kind": "display_focus", "title": "", "focus": "countdown_timer"},
    {"kind": "display_focus", "title": "", "focus": "masked_aid_banner"},
    {"kind": "display_focus", "title": "", "focus": "progress_counter"},
    # {"kind": "display_focus", "title": "", "focus": "callsign"},
    # {"kind": "display_focus", "title": "", "focus": "type"},
    # {"kind": "display_focus", "title": "", "focus": "flight_level"},
    {
        "kind": "black_text",
        "body": "WHAT IS A CONFLICT?",
    },
    {
        "kind": "conflict_1",
        "title": "WHAT IS A CONFLICT?",
        "body": (
            "When aircraft get closer than 5 nautical miles laterally from each other, "
            "they are in conflict"
        ),
    },
    {
        "kind": "conflict_2",
        "title": "WHAT IS A CONFLICT?",
        "body": (
            "These aircraft will conflict if this distance\n"
            "gets smaller than 5nm at any point\n"
            "during their flights"
        ),
    },
    {
        "kind": "conflict_3",
        "title": "WHAT IS A CONFLICT?",
        "body": (
            "These circles show the\n"
            "aircraft part way through their flights"
        ),
    },
    {
        "kind": "conflict_4",
        "title": "WHAT IS A CONFLICT?",
        "body": (
            "These dark circles show where the\n"
            "aircraft will be at minimum separation\n\n"
            "In this example, that distance is smaller\n"
            "than 5nm, so these aircraft are in conflict"
        ),
    },
    {
        "kind": "conflict_5",
        "title": "WHAT IS A CONFLICT?",
        "body": (
            "In the experiment, on each trial you'll \nsee two aircraft moving on \n"
            "converging flight paths toward a \ncentral crossing point\n\n"
            "You must judge whether you think each \npair will conflict or not at any point\n"
            "during their flights"
        ),
    },
    {
        "kind": "black_text",
        "body": "AUTOMATED DECISION AID",
    },
    {
        "kind": "automation_intro_1",
        "title": "AUTOMATED DECISION AID",
        "hide_title": True,
        "body": (
            "In some parts of this study you will be assisted\n"
            "by an Automated Decision Aid"
        ),
    },
    {
        "kind": "automation_intro_2",
        "title": "AUTOMATED DECISION AID",
        "hide_title": True,
        "body": (
            "The automation will recommend a classification\n"
            "(either conflict or non-conflict)\n"
            "for each aircraft pair"
        ),
    },
    {
        "kind": "automation_example",
        "title": "AUTOMATED DECISION AID",
        "hide_title": True,
        "body": (
            "In this example, the automated decision\n"
            "aid is recommending that you classify the\n"
            "aircraft pair as a conflict"
        ),
        "automation_label": "CONFLICT",
    },
    {
        "kind": "automation_example",
        "title": "AUTOMATED DECISION AID",
        "hide_title": True,
        "body": (
            "In this example, the automated decision\n"
            "aid is recommending that you classify the\n"
            "aircraft pair as a non-conflict"
        ),
        "automation_label": "NON-CONF",
    },
    {
        "kind": "text",
        "title": "PERFORMANCE",
        "center_title": True,
        "small_body": True,
        "body": (
            "We will keep an ongoing tally of your performance. "
            "At the end of the experiment you will receive a point-based bonus, up to $25, based on your performance score.\n\n"
            "You will have up to 10 seconds to respond per trial. "
            "Incorrect responses and responses not made before the deadline will reduce your performance score, so try "
            "to respond as quickly and accurately as possible.\n\n"
            "You may take short breaks at any time between trials\n\n"
        ),
    },
    {
        "kind": "text",
        "title": "INSTRUCTIONS COMPLETE",
        "center_title": True,
        "small_body": True,
        "body": (
            "You will now begin your first block of trials\n\n"
            "Please let the experimenter know if you have any questions"
        ),
    },
]


# =========================================================
# Buttons
# =========================================================

def nav_rects():
    """(BACK, NEXT) button rects; callouts keep clear of them."""
    back_rect = pygame.Rect(
        task.ui(80),
        task.SCREEN_HEIGHT - task.ui(80),
        task.ui(180),
        task.ui(52),
    )
    next_rect = pygame.Rect(
        task.SCREEN_WIDTH - task.ui(260),
        task.SCREEN_HEIGHT - task.ui(80),
        task.ui(180),
        task.ui(52),
    )
    return back_rect, next_rect


def draw_nav_button(surface, rect, label, enabled=True):
    task.draw_button(surface, font, rect, label, enabled=enabled, radius=task.ui(8))


# =========================================================
# Text helpers
# =========================================================

def draw_wrapped_centered_block(surface, font_obj, text, rect, color=None, line_gap=None):
    if color is None:
        color = HUD_TEXT_COLOR
    if line_gap is None:
        line_gap = int(font_obj.get_linesize() * 0.35)

    x, y, w, h = rect
    paragraphs = str(text).split("\n")

    lines = []
    for para in paragraphs:
        if para.strip() == "":
            lines.append("")
        else:
            lines.extend(task.wrap_text_lines(font_obj, para, w))

    heights = []
    for line in lines:
        if line == "":
            heights.append(font_obj.get_linesize())
        else:
            heights.append(font_obj.get_linesize() + line_gap)

    total_h = sum(heights)
    yy = y + max(0, (h - total_h) // 2)

    for line in lines:
        if line == "":
            yy += font_obj.get_linesize()
            continue
        surf = font_obj.render(line, True, color)
        rr = surf.get_rect(center=(x + w // 2, yy + surf.get_height() // 2))
        surface.blit(surf, rr)
        yy += font_obj.get_linesize() + line_gap


def draw_title(surface, title):
    """Draw a slide title; returns the TextInk of the drawn text (None if there is no title)."""
    if not title:
        return None
    surf = title_font.render(title, True, HUD_TEXT_COLOR)
    rect = surf.get_rect(center=(task.SCREEN_WIDTH // 2, task.ui(45)))
    surface.blit(surf, rect)
    return TextInk(surf, rect.topleft)


def draw_guide_cross_instructions(surface, trial,
                                  color=GUIDE_COLOR,
                                  thickness=1,
                                  tick_len=None):
    """
    Instruction version of the task guide cross.
    Uses the exact same geometry as the task implementation.
    """
    if tick_len is None:
        tick_len = 8   # base px, as in the task: atclab.draw_guide_cross applies ui() itself

    center_x = int(task.GUIDE_MARGIN + trial.guide_min_sep)
    center_y = task.SCREEN_HEIGHT // 2

    min_sep = trial.guide_min_sep

    task.draw_guide_cross(
        surface,
        center_x,
        center_y,
        min_sep,
        color=color,
        thickness=thickness,
        tick_len=tick_len,
    )

    return {
        "guide_x": center_x,
        "guide_y": center_y,
        "guide_min_sep": int(min_sep),
        "guide_full_w": int(2 * min_sep),
        "guide_full_h": int(4 * min_sep),
    }
    
    
# =========================================================
# Example trial generation
# =========================================================

def make_example_trial(conflict=True, automation=None):
    for _ in range(500):
        trial = task.build_atc_trial(
            x_dim=task.SCREEN_WIDTH,
            aspect_ratio=task.SCREEN_HEIGHT / task.SCREEN_WIDTH,
            angle_deg=90.0,
            speed_range=(400, 650),
            mu_low_start=2.0,
            mu_high_start=8.0,
            doms_sd=0.25,
            doms_sd_low=0.25,
            doms_sd_high=0.25,
            doms_low_bounds=(0.0, 5.0),
            doms_high_bounds=(5.0, 10.0),
            ttms_range=(170, 190),
            flight_level=370,
            default_deadline=10.0,
            callsigns=None,
            enforce_unique_callsigns=False,
            used_callsigns=None,
            pm_prop=0.0,
            staircase=None,
        )

        if bool(trial.is_conflict) == bool(conflict):
            trial.automation = automation
            if automation is not None:
                trial.auto_delay = 0.0
                trial.auto_fail_prop = None
                true_lbl = "CONFLICT" if trial.is_conflict else "NON-CONF"
                trial.auto_fail = (str(automation).upper() != true_lbl)
            return trial

    raise RuntimeError("Could not generate requested example trial.")


DISPLAY_TRIAL = make_example_trial(conflict=False, automation=None)
CONFLICT_TRIAL = make_example_trial(conflict=True, automation=None)
AUTO_INTRO_TRIAL = make_example_trial(conflict=False, automation=None)
AUTO_CONFLICT_TRIAL = make_example_trial(conflict=True, automation="CONFLICT")
AUTO_NONCONF_TRIAL = make_example_trial(conflict=False, automation="NON-CONF")


# =========================================================
# Custom ATC snapshot drawing
# =========================================================
#
# The snapshot functions draw an example trial as the task does and also return a
# Scene: the geometry of everything they drew (aircraft icons, info-block text,
# route lines, probe vectors, leader lines, guide cross, HUD, aid banner, BACK /
# NEXT). The callouts are placed from that geometry (see "Callout layout"), so
# they stay right if the example trials change.

class TextInk:
    """Where one rendered line of text has ink: `rect`, the tight bounds of its glyphs, and
    `edges`, the rows (left / right side) and columns (top / bottom) where the glyphs reach
    that side of the bounds, so arrows point at a glyph rather than at the gap beside one."""

    def __init__(self, text_surface, topleft):
        self._surface = text_surface
        self._topleft = topleft
        self.rect = text_surface.get_bounding_rect().move(topleft)
        self._edges = None

    @property
    def edges(self):
        # Worked out only when a callout layout needs it (slides are redrawn every frame).
        if self._edges is None:
            self._edges = self._find_edges()
        return self._edges

    def _find_edges(self):
        bound = self._surface.get_bounding_rect()
        mask = pygame.mask.from_surface(self._surface, 128)
        reach = max(1, task.ui(2))
        x0, y0 = self._topleft

        def inked(xs, ys):
            return any(mask.get_at((x, y)) for x in xs for y in ys)

        rows, cols = range(bound.top, bound.bottom), range(bound.left, bound.right)
        lefts = range(bound.left, min(bound.right, bound.left + reach))
        rights = range(max(bound.left, bound.right - reach), bound.right)
        tops = range(bound.top, min(bound.bottom, bound.top + reach))
        bottoms = range(max(bound.top, bound.bottom - reach), bound.bottom)
        return {
            "left": [y0 + y + 0.5 for y in rows if inked(lefts, (y,))],
            "right": [y0 + y + 0.5 for y in rows if inked(rights, (y,))],
            "top": [x0 + x + 0.5 for x in cols if inked((x,), tops)],
            "bottom": [x0 + x + 0.5 for x in cols if inked((x,), bottoms)],
        }


def _blit_text(surface, font_obj, text, color, **position):
    """Blit one line of text. Returns (layout rect, TextInk)."""
    surf = font_obj.render(str(text), True, color)
    rect = surf.get_rect(**position)
    surface.blit(surf, rect)
    return rect, TextInk(surf, rect.topleft)


def draw_info_box_custom(surface, callsign, speed_label, topleft,
                         text_color=ELEMENT_COLOR):
    """Draw an info block. Returns (block rect, TextInks of its three lines, TextInk of the speed)."""
    pad_x = task.ui(task.INFO_PADDING_BASE)
    pad_y = task.ui(task.INFO_PADDING_BASE)
    line_gap = task.ui(task.INFO_LINE_GAP_BASE)

    # callsign, aircraft type, flight level / speed
    surfs = [info_font.render(str(t), True, text_color) for t in (callsign, "B737", speed_label)]
    content_w = max(s.get_width() for s in surfs)
    content_h = sum(s.get_height() for s in surfs) + line_gap * (len(surfs) - 1)

    rect = pygame.Rect(
        int(topleft[0]),
        int(topleft[1]),
        content_w + 2 * pad_x,
        content_h + 2 * pad_y,
    )

    inks = []
    y = rect.top + pad_y
    for surf in surfs:
        line_rect = surf.get_rect(topleft=(rect.left + pad_x, y))
        surface.blit(surf, line_rect)
        inks.append(TextInk(surf, line_rect.topleft))
        y = line_rect.bottom + line_gap

    # The speed is the last word of the third line.
    prefix, _, speed = str(speed_label).rpartition(" ")
    speed_x = rect.left + pad_x + (info_font.size(prefix + " ")[0] if prefix else 0)
    speed_top = y - line_gap - surfs[2].get_height()
    speed_ink = TextInk(info_font.render(speed, True, text_color), (speed_x, speed_top))

    return rect, inks, speed_ink


def draw_masked_aid_banner_custom(surface, y):
    label_up = str(task.MASKED_AID_BANNER_TEXT)

    rect1, ink1 = _blit_text(surface, aid_label_font, "AID JUDGES:", HUD_TEXT_COLOR,
                             midtop=(task.SCREEN_WIDTH // 2, int(y)))
    rect2, ink2 = _blit_text(surface, aid_font, label_up, HUD_TEXT_COLOR,
                             midtop=(task.SCREEN_WIDTH // 2, rect1.bottom + task.ui(4)))

    return {
        "label_rect": rect1,
        "value_rect": rect2,
        "label_ink": ink1,
        "value_ink": ink2,
    }


def draw_aid_banner_custom(surface, label, y):
    label_up = str(label).upper()
    task.draw_aid_banner_top_center(
        surface,
        aid_label_font,
        aid_font,
        label_up,
        y=int(y),
        fg=AID_WHITE,
    )

    rect1, rect2 = task.aid_banner_rects(aid_label_font, aid_font, label_up, int(y))
    ink1 = TextInk(aid_label_font.render("AID JUDGES:", True, AID_WHITE), rect1.topleft)
    ink2 = TextInk(aid_font.render(label_up, True, AID_WHITE), rect2.topleft)

    return {
        "label_rect": rect1,
        "value_rect": rect2,
        "label_ink": ink1,
        "value_ink": ink2,
    }


def draw_blank_radar_instructions(surface, trial, cx, cy, border_color=None):
    """Instruction-only radar background."""
    surface.fill(task.BG_COLOR)

    # Background circle
    big_radius = task.SCREEN_HEIGHT // 2
    pygame.draw.circle(
        surface,
        task.BG_CIRCLE_COLOR,
        (int(cx), int(cy)),
        big_radius,
        0,
    )

    # Route lines
    pygame.draw.line(
        surface,
        task.ROUTE_COLOR,
        (int(trial.route1_start_x), int(trial.route1_start_y)),
        (int(trial.route1_end_x),   int(trial.route1_end_y)),
        max(1, task.ui(1)),
    )
    pygame.draw.line(
        surface,
        task.ROUTE_COLOR,
        (int(trial.route2_start_x), int(trial.route2_start_y)),
        (int(trial.route2_end_x),   int(trial.route2_end_y)),
        max(1, task.ui(1)),
    )

    # Optional context border
    if border_color is not None:
        pygame.draw.rect(
            surface,
            border_color,
            surface.get_rect(),
            max(1, task.ui(8)),
        )


def _draw_leader_line(surface, color, circle_pos, box_rect):
    """Leader line from an aircraft icon toward its info block. Returns its end points."""
    x0, y0 = circle_pos
    x1c, y1c = box_rect.topleft

    vx = x1c - x0
    vy = y1c - y0
    dist = math.hypot(vx, vy)

    if dist <= 1e-6:
        return None

    ux = vx / dist
    uy = vy / dist

    start_pad = task.ui(16)
    end_pad = task.ui(16)

    start = (int(x0 + ux * start_pad), int(y0 + uy * start_pad))
    end = (int(x1c - ux * end_pad), int(y1c - uy * end_pad))

    pygame.draw.line(surface, color, start, end, max(1, task.ui(1)))
    return start, end


SNAPSHOT_COLORS = {
    "aircraft": task.AIRCRAFT_COLOR,     # aircraft icons
    "probe": task.AIRCRAFT_COLOR,        # probe vectors
    "probe_dot": ELEMENT_COLOR,          # probe-vector end points
    "text": ELEMENT_COLOR,               # info blocks
    "connector": task.AIRCRAFT_COLOR,    # leader lines
    "hud": HUD_TEXT_COLOR,               # timer and trial counter
}


def draw_trial_snapshot(surface, trial, *, timer_text="9.8s", trial_text="Trial 1/40",
                        show_aid_banner=True, masked_banner=False, colors=None):
    """Draw the example trial at its start. Returns the drawn geometry (meta["scene"] for the callouts)."""
    c = SNAPSHOT_COLORS if colors is None else colors
    surface.fill(task.BG_COLOR)
    surface.set_clip(None)

    cx = task.SCREEN_WIDTH / 2
    cy = task.SCREEN_HEIGHT / 2

    draw_blank_radar_instructions(surface, trial, cx, cy, border_color=None)
    surface.set_clip(None)

    guide_meta = draw_guide_cross_instructions(surface, trial, color=GUIDE_COLOR)

    guide_x = guide_meta["guide_x"]
    guide_y = guide_meta["guide_y"]

    sep_arm = guide_meta["guide_min_sep"]
    sep_full_w = guide_meta["guide_full_w"]
    sep_full_h = guide_meta["guide_full_h"]

    bar_x1 = guide_x - sep_arm
    bar_x2 = guide_x + sep_arm
    bar_y = guide_y

    line_w = max(1, task.ui(1))

    x1 = int(trial.pos1_start_x)
    y1 = int(trial.pos1_start_y)
    x2 = int(trial.pos2_start_x)
    y2 = int(trial.pos2_start_y)

    pygame.draw.circle(surface, c["aircraft"], (x1, y1), task.CIRCLE_RADIUS, line_w)
    pygame.draw.circle(surface, c["aircraft"], (x2, y2), task.CIRCLE_RADIUS, line_w)

    future_dt = 60.0
    f1_x = int(x1 + trial.vel1_x * future_dt)
    f1_y = int(y1 + trial.vel1_y * future_dt)
    f2_x = int(x2 + trial.vel2_x * future_dt)
    f2_y = int(y2 + trial.vel2_y * future_dt)

    pygame.draw.line(surface, c["probe"], (x1, y1), (f1_x, f1_y), line_w)
    pygame.draw.line(surface, c["probe"], (x2, y2), (f2_x, f2_y), line_w)

    pygame.draw.circle(surface, c["probe_dot"], (f1_x, f1_y), task.ui(2), 0)
    pygame.draw.circle(surface, c["probe_dot"], (f2_x, f2_y), task.ui(2), 0)

    fl1 = int(trial.ac1_fl)
    fl2 = int(trial.ac2_fl)
    sp1 = trial.ac1_speed
    sp2 = trial.ac2_speed

    speed_label1 = f"{fl1}>{fl1} {sp1:.0f}"
    speed_label2 = f"{fl2}>{fl2} {sp2:.0f}"

    box_offset = task.ui(80)
    diag = box_offset / math.sqrt(2.0)

    box1_tl = (x1 + diag, y1 - diag)
    box2_tl = (x2 + diag, y2 - diag)

    box1_rect, info1_inks, speed1_ink = draw_info_box_custom(
        surface, trial.callsign1, speed_label1, box1_tl, text_color=c["text"])
    box2_rect, info2_inks, speed2_ink = draw_info_box_custom(
        surface, trial.callsign2, speed_label2, box2_tl, text_color=c["text"])

    leader1 = _draw_leader_line(surface, c["connector"], (x1, y1), box1_rect)
    leader2 = _draw_leader_line(surface, c["connector"], (x2, y2), box2_rect)

    surface.set_clip(None)

    corner_pad = task.ui(16)

    timer_rect, timer_ink = _blit_text(surface, font, timer_text, c["hud"],
                                       topleft=(corner_pad, corner_pad))
    header_rect, header_ink = _blit_text(surface, font, trial_text, c["hud"],
                                         topright=(task.SCREEN_WIDTH - corner_pad, corner_pad))

    aid_meta = None

    if masked_banner:
        aid_meta = draw_masked_aid_banner_custom(
            surface,
            task.ui(task.MASKED_AID_BANNER_Y),
        )
    elif show_aid_banner and trial.automation is not None:
        aid_meta = draw_aid_banner_custom(surface, str(trial.automation), task.ui(20))

    if DEBUG_TEXT:
        dbg = font.render("DEBUG TEXT", True, (255, 0, 0))
        surface.blit(dbg, (task.ui(200), task.ui(200)))
        pygame.draw.rect(surface, (255, 0, 0), pygame.Rect(task.ui(190), task.ui(190), task.ui(250), task.ui(60)), 2)

    # Everything drawn, for placing the callouts.
    scene = Scene()
    scene.add("airspace", Circle((cx, cy), task.SCREEN_HEIGHT // 2, edge=True), role="target")
    scene.add("route1", Segment((trial.route1_start_x, trial.route1_start_y),
                                (trial.route1_end_x, trial.route1_end_y)), role="route")
    scene.add("route2", Segment((trial.route2_start_x, trial.route2_start_y),
                                (trial.route2_end_x, trial.route2_end_y)), role="route")
    scene.add("guide_cross", Rects([pygame.Rect(guide_x - sep_arm, guide_y - 2 * sep_arm,
                                                2 * sep_arm + 1, 4 * sep_arm + 1)]))
    aircraft = (((x1, y1), (f1_x, f1_y), info1_inks, speed1_ink, leader1),
                ((x2, y2), (f2_x, f2_y), info2_inks, speed2_ink, leader2))
    for k, (pos, probe_end, inks, speed_ink, leader) in enumerate(aircraft, start=1):
        scene.add(f"aircraft{k}", Circle(pos, task.CIRCLE_RADIUS))
        scene.add(f"probe{k}", Segment(pos, probe_end))
        scene.add(f"info{k}", Rects(inks))
        scene.add(f"speed{k}", Rects([speed_ink]), role="target")
        if leader is not None:
            scene.add(f"leader{k}", Segment(*leader))
    scene.add("timer", Rects([timer_ink]))
    scene.add("header", Rects([header_ink]))
    if aid_meta is not None:
        scene.add("aid_label", Rects([aid_meta["label_ink"]]))
        scene.add("aid_value", Rects([aid_meta["value_ink"]]))
    back_rect, next_rect = nav_rects()
    scene.add("nav_back", Rects([back_rect]))
    scene.add("nav_next", Rects([next_rect]))

    meta = {
        "timer_rect": timer_rect,
        "header_rect": header_rect,
        "airspace_center": (int(cx), int(cy)),
        "airspace_radius": task.SCREEN_HEIGHT // 2,
        "aircraft1": (x1, y1),
        "aircraft2": (x2, y2),
        "probe1": (f1_x, f1_y),
        "probe2": (f2_x, f2_y),
        "box1_rect": box1_rect,
        "box2_rect": box2_rect,
        "guide_x": guide_x,
        "guide_y": guide_y,
        "guide_min_sep": int(trial.guide_min_sep),   # 5 nm arm length from centre
        "guide_full_w": sep_full_w,                  # 10 nm total horizontal width
        "guide_full_h": sep_full_h,                  # 20 nm total vertical height
        "sep_bar_start": (bar_x1, bar_y),
        "sep_bar_end": (bar_x2, bar_y),
        "sep_bar_mid": ((bar_x1 + bar_x2) // 2, bar_y),
        "aid_meta": aid_meta,
        "scene": scene,
    }
    return meta


def draw_trial_snapshot_muted(surface, trial, *, timer_text="9.8s", trial_text="Trial 1/40",
                              aircraft_color=MUTED_AIRCRAFT,
                              route_color=MUTED_ROUTE,
                              probe_dot_color=MUTED_PROBE_DOT,
                              text_color=MUTED_TEXT,
                              connector_color=MUTED_CONNECTOR):
    """The example trial in the muted greys (earlier positions behind the conflict explanation)."""
    return draw_trial_snapshot(
        surface, trial, timer_text=timer_text, trial_text=trial_text,
        show_aid_banner=False, masked_banner=False,
        colors={
            "aircraft": aircraft_color,
            "probe": route_color,
            "probe_dot": probe_dot_color,
            "text": text_color,
            "connector": connector_color,
            "hud": text_color,
        },
    )


def draw_projected_ghost_aircraft(surface, trial, pos_meta, ghost_color=GUIDE_COLOR):
    """
    Draw ghost aircraft at supplied positions, with their own probe vector lines.
    """
    p1 = pos_meta["p1"]
    p2 = pos_meta["p2"]

    ghost_r = task.CIRCLE_RADIUS
    ghost_w = max(1, task.ui(1))
    dot_r = max(2, task.ui(2))
    line_w = max(1, task.ui(1))

    future_dt = 60.0

    gp1_x = int(round(p1[0] + trial.vel1_x * future_dt))
    gp1_y = int(round(p1[1] + trial.vel1_y * future_dt))
    gp2_x = int(round(p2[0] + trial.vel2_x * future_dt))
    gp2_y = int(round(p2[1] + trial.vel2_y * future_dt))

    # ghost probe vectors
    pygame.draw.line(surface, ghost_color, p1, (gp1_x, gp1_y), line_w)
    pygame.draw.line(surface, ghost_color, p2, (gp2_x, gp2_y), line_w)

    # ghost probe endpoints
    pygame.draw.circle(surface, ghost_color, (gp1_x, gp1_y), dot_r, 0)
    pygame.draw.circle(surface, ghost_color, (gp2_x, gp2_y), dot_r, 0)

    # ghost aircraft outlines
    pygame.draw.circle(surface, ghost_color, p1, ghost_r, ghost_w)
    pygame.draw.circle(surface, ghost_color, p2, ghost_r, ghost_w)

    return {
        "ghost1": p1,
        "ghost2": p2,
        "ghost_mid": ((p1[0] + p2[0]) // 2, (p1[1] + p2[1]) // 2),
        "ghost_probe1": (gp1_x, gp1_y),
        "ghost_probe2": (gp2_x, gp2_y),
    }


def add_ghosts_to_scene(scene, ghost_meta):
    for k in (1, 2):
        scene.add(f"ghost{k}", Circle(ghost_meta[f"ghost{k}"], task.CIRCLE_RADIUS))
        scene.add(f"ghost_probe{k}", Segment(ghost_meta[f"ghost{k}"], ghost_meta[f"ghost_probe{k}"]))


# =========================================================
# Callout drawing (boxes and arrows)
# =========================================================

def _callout_box_parts(text, title=None):
    """Rendered title and body lines of a callout box, and the box size."""
    pad_x = task.ui(10)
    pad_y = task.ui(7)
    line_gap = task.ui(3)
    title_body_gap = task.ui(6)

    body_lines = [line.strip() for line in str(text).split("\n")]
    body_surfs = [callout_font.render(line, True, HUD_TEXT_COLOR) for line in body_lines]

    title_surf = None
    if title:
        title_surf = callout_title_font.render(str(title), True, HUD_TEXT_COLOR)

    text_w = 0
    if title_surf:
        text_w = max(text_w, title_surf.get_width())
    if body_surfs:
        text_w = max(text_w, max(s.get_width() for s in body_surfs))

    text_h = 0
    if title_surf:
        text_h += title_surf.get_height()
        if body_surfs:
            text_h += title_body_gap

    if body_surfs:
        text_h += sum(s.get_height() for s in body_surfs)
        text_h += max(0, len(body_surfs) - 1) * line_gap

    size = (text_w + 2 * pad_x, text_h + 2 * pad_y)
    return size, title_surf, body_surfs, (pad_x, pad_y, line_gap, title_body_gap)


def callout_box_size(text, title=None):
    return _callout_box_parts(text, title)[0]


def draw_callout_box(surface, text, topleft, align="center", title=None):
    size, title_surf, body_surfs, (pad_x, pad_y, line_gap, title_body_gap) = _callout_box_parts(text, title)

    box = pygame.Rect(int(topleft[0]), int(topleft[1]), size[0], size[1])

    pygame.draw.rect(surface, CALL_OUT_BG, box, border_radius=task.ui(6))
    pygame.draw.rect(surface, CALL_OUT_BORDER, box, max(1, task.ui(1)), border_radius=task.ui(6))

    yy = box.top + pad_y

    # title: always left-justified
    if title_surf:
        title_rect = title_surf.get_rect(topleft=(box.left + pad_x, yy))
        surface.blit(title_surf, title_rect)
        yy += title_surf.get_height()
        if body_surfs:
            yy += title_body_gap

    # body
    for surf in body_surfs:
        if align == "left":
            rect = surf.get_rect(topleft=(box.left + pad_x, yy))
        else:
            rect = surf.get_rect(midtop=(box.centerx, yy))
        surface.blit(surf, rect)
        yy += surf.get_height() + line_gap

    return box


def draw_arrow(surface, start, target_xy):
    """Callout arrow: a thin line from the box with a narrow head whose tip is at target_xy."""
    sx, sy = start
    tx, ty = target_xy
    vx = tx - sx
    vy = ty - sy
    dist = math.hypot(vx, vy)

    if dist < 1:
        return

    ux = vx / dist
    uy = vy / dist

    gap_from_target = task.ui(14)
    end_x = tx - ux * gap_from_target
    end_y = ty - uy * gap_from_target

    line_w = max(1, task.ui(1))
    pygame.draw.line(
        surface,
        HUD_TEXT_COLOR,
        (int(sx), int(sy)),
        (int(end_x), int(end_y)),
        line_w,
    )

    head_len = task.ui(5)
    head_w = task.ui(3)

    bx = end_x - ux * head_len
    by = end_y - uy * head_len

    px = -uy
    py = ux

    left = (bx + px * head_w, by + py * head_w)
    right = (bx - px * head_w, by - py * head_w)

    pygame.draw.polygon(
        surface,
        HUD_TEXT_COLOR,
        [
            (int(tx), int(ty)),
            (int(left[0]), int(left[1])),
            (int(right[0]), int(right[1])),
        ],
    )


def _nearest_box_anchor(box, target_xy):
    """Arrows leave the box from the middle of the edge nearest the target."""
    anchors = {
        "top": box.midtop,
        "bottom": box.midbottom,
        "left": box.midleft,
        "right": box.midright,
    }
    tx, ty = target_xy
    best_pt = None
    best_d2 = None
    for pt in anchors.values():
        dx = pt[0] - tx
        dy = pt[1] - ty
        d2 = dx * dx + dy * dy
        if best_d2 is None or d2 < best_d2:
            best_d2 = d2
            best_pt = pt
    return best_pt


# =========================================================
# Callout layout
# =========================================================
#
# Each callout names the scene elements it describes. The layout searches a grid
# of box positions and, for each, the best arrow tip on every described element,
# and keeps the cheapest layout in which
#   * the box is inside the screen and CALLOUT_CLEAR px clear of every other
#     drawn element (aircraft, info blocks, leader lines, probe vectors, guide
#     cross, HUD, aid banner, BACK / NEXT);
#   * every arrow leaves the middle of a box edge roughly square to it, is at
#     least ARROW_MIN long, ends ARROW_TIP_GAP px off its element (or on it, for
#     lines and points; on text, beside a glyph), meets it roughly head-on and
#     passes ARROW_PAD px clear of everything else (a little less of thin lines).
# Soft costs: route line under the box, arrows crossing route lines, gaps below
# CALLOUT_COMFORT, arrow length outside ARROW_IDEAL, distance from the slide's
# preferred box position. Slides in one group (e.g. the four guide-cross slides)
# share one box position. Layouts are computed once per slide and screen size.

CALLOUT_GRID = 10          # box positions searched every this many (base) px
CALLOUT_MARGIN = 12        # boxes stay this far inside the screen
CALLOUT_CLEAR = 14         # minimum gap between a box and any drawn element
CALLOUT_COMFORT = 40       # gaps below this cost a little
ARROW_PAD = 8              # arrows pass at least this far from elements they don't describe
LINE_PAD_FRACTION = 0.75   # ... and 3/4 of that from thin lines (leader lines, probe vectors)
ARROW_MIN = 50             # no stubs
ARROW_IDEAL = (60, 240)    # arrow lengths outside this range cost a little
ARROW_TIP_GAP = 3          # arrow tips stand this far off text and circles
ARROW_LEAVE_DEG = 60       # arrows leave a box edge at most this far from square to it
TIP_KEEP_OFF = 8           # candidate tips keep this far from other elements
ROUTE_TIP_KEEP_OFF = 36    # ... and further for route lines, so they don't point at an aircraft

W_ROUTE_COVER = 3.0        # per 100 px of route line under a box
W_TIGHT = 0.6              # per element at zero gap (falls to 0 at CALLOUT_COMFORT)
W_PREFER = 0.4             # per 400 px from the preferred position
W_ANGLE = 0.5              # arrow meeting its element obliquely
W_LEAVE = 0.3              # arrow leaving its box obliquely
MIDDLE_SPAN = 0.6          # middle=True targets: tips only on the middle 60% of the line
W_MIDDLE = 0.4             # ... and nearer its middle is better
W_ROUTE_CROSS = 0.3        # per route line an arrow crosses
W_ARROW_CROSS = 2.0        # two arrows of one callout crossing
W_ARROW_FAN = 1.0          # two arrows leaving one point less than 15 degrees apart


def _pt_seg_dist(p, a, b):
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    l2 = dx * dx + dy * dy
    if l2 <= 1e-12:
        return math.hypot(p[0] - ax, p[1] - ay)
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / l2))
    return math.hypot(p[0] - (ax + t * dx), p[1] - (ay + t * dy))


def _orient(p, q, r):
    return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])


def _segs_cross(a, b, c, d):
    """True if segments ab and cd properly cross (touching end points do not count)."""
    return (_orient(a, b, c) * _orient(a, b, d) < 0) and (_orient(c, d, a) * _orient(c, d, b) < 0)


def _seg_seg_dist(a, b, c, d):
    if _segs_cross(a, b, c, d):
        return 0.0
    return min(_pt_seg_dist(a, c, d), _pt_seg_dist(b, c, d), _pt_seg_dist(c, a, b), _pt_seg_dist(d, a, b))


def _rect_pt_dist(r, p):
    dx = max(r.left - p[0], 0, p[0] - r.right)
    dy = max(r.top - p[1], 0, p[1] - r.bottom)
    return math.hypot(dx, dy)


def _rect_rect_dist(r, s):
    dx = max(s.left - r.right, 0, r.left - s.right)
    dy = max(s.top - r.bottom, 0, r.top - s.bottom)
    return math.hypot(dx, dy)


def _clip(rect, a, b):
    return rect.clipline(a, b)


def _rect_seg_dist(r, a, b):
    if _clip(r, a, b):
        return 0.0
    corners = (r.topleft, r.topright, r.bottomleft, r.bottomright)
    return min([_rect_pt_dist(r, a), _rect_pt_dist(r, b)] + [_pt_seg_dist(c, a, b) for c in corners])


# Arrow tips are (x, y, mode, vx, vy):
#   "in":     (vx, vy) is the element's outward normal; the arrow must point into it
#   "across": (vx, vy) is the line's direction; the arrow must cross it at >= 30 degrees
#   "any":    no constraint (a point such as the guide-cross centre)

class Circle:
    """An outlined circle (aircraft icon); with edge=True the radar disc's boundary."""

    def __init__(self, centre, radius, edge=False):
        self.c = (float(centre[0]), float(centre[1]))
        self.r = float(radius)
        self.edge = edge
        r = int(math.ceil(self.r))
        cx, cy = int(round(self.c[0])), int(round(self.c[1]))
        self.rects = [pygame.Rect(cx - r, cy - r, 2 * r + 1, 2 * r + 1)]

    def distance(self, p):
        """Distance from p to the drawn outline."""
        return abs(math.hypot(p[0] - self.c[0], p[1] - self.c[1]) - self.r)

    def clearance(self, p):
        """0 inside the circle, else the distance to its outline."""
        return max(0.0, math.hypot(p[0] - self.c[0], p[1] - self.c[1]) - self.r)

    def box_distance(self, box):
        return max(0.0, _rect_pt_dist(box, self.c) - self.r)

    def hits_segment(self, a, b, pad):
        return _pt_seg_dist(self.c, a, b) < self.r + pad

    def tips(self, gap, step, sides=None):
        out = []
        for deg in range(0, 360, 6 if self.edge else 15):
            t = math.radians(deg)
            nx, ny = math.cos(t), math.sin(t)
            if self.edge:     # on the disc's edge, crossing it
                out.append((self.c[0] + nx * self.r, self.c[1] + ny * self.r, "across", -ny, nx))
            else:             # just outside the icon, pointing at its centre
                rr = self.r + gap
                out.append((self.c[0] + nx * rr, self.c[1] + ny * rr, "in", nx, ny))
        return out


def _snap(values, want):
    """The value nearest `want` (`want` itself if there are none)."""
    return min(values, key=lambda v: abs(v - want)) if values else want


class Rects:
    """Drawn rectangles: the lines of a text block (TextInks), a button, the guide cross."""

    def __init__(self, items):
        self.rects, self.inks = [], []
        for item in items:
            ink = isinstance(item, TextInk)
            self.rects.append(pygame.Rect(item.rect if ink else item))
            self.inks.append(item if ink else None)

    def distance(self, p):
        return min(_rect_pt_dist(r, p) for r in self.rects)

    clearance = distance

    def box_distance(self, box):
        return min(_rect_rect_dist(box, r) for r in self.rects)

    def hits_segment(self, a, b, pad):
        for r in self.rects:
            if _clip(r.inflate(2 * pad, 2 * pad), a, b):
                return True
        return False

    def tips(self, gap, step, sides=("left", "right", "top", "bottom")):
        """Just off the ends of each line, and along the top of the first line and the bottom of the last.

        On text, each tip moves along its side to the nearest place a glyph reaches that side.
        """
        out = []
        edges = [ink.edges if ink else None for ink in self.inks]
        for r, e in zip(self.rects, edges):
            if "left" in sides:
                out.append((r.left - gap, _snap(e["left"] if e else (), r.centery), "in", -1.0, 0.0))
            if "right" in sides:
                out.append((r.right + gap, _snap(e["right"] if e else (), r.centery), "in", 1.0, 0.0))
        ends = ((0, "top", self.rects[0].top - gap, -1.0), (-1, "bottom", self.rects[-1].bottom + gap, 1.0))
        for i, side, y, ny in ends:
            if side in sides:
                r, e = self.rects[i], edges[i]
                n = max(1, min(5, int(r.width // max(1, 2 * step))))
                xs = {_snap(e[side] if e else (), r.left + r.width * (k + 0.5) / n) for k in range(n)}
                out.extend((x, y, "in", 0.0, ny) for x in sorted(xs))
        return out


class Segment:
    """A drawn line (route line, probe vector, leader line, separation line)."""

    rects = ()

    def __init__(self, a, b):
        self.a = (float(a[0]), float(a[1]))
        self.b = (float(b[0]), float(b[1]))

    def distance(self, p):
        return _pt_seg_dist(p, self.a, self.b)

    clearance = distance

    def box_distance(self, box):
        return _rect_seg_dist(box, self.a, self.b)

    def hits_segment(self, a, b, pad):
        return _seg_seg_dist(a, b, self.a, self.b) < max(pad, 0.5)

    def tips(self, gap, step, sides=None):
        dx, dy = self.b[0] - self.a[0], self.b[1] - self.a[1]
        length = math.hypot(dx, dy)
        if length < 1:
            return []
        ux, uy = dx / length, dy / length
        step = max(2.0, step / 2.0)  # lines are thin: try tips closer together
        n = int(length // step)
        return [(self.a[0] + ux * step * k, self.a[1] + uy * step * k, "across", ux, uy) for k in range(1, n)]


class Scene:
    """Geometry of what a slide drew.

    role "hard": callout boxes and arrows keep clear of it (unless pointing at it);
    "route": route lines (soft: boxes may cover and arrows cross them at a cost);
    "target": only pointed at (the radar disc's edge, an info block's speed).
    """

    def __init__(self):
        self.shapes = {}
        self.roles = {}

    def add(self, name, shape, role="hard"):
        self.shapes[name] = shape
        self.roles[name] = role
        return shape

    def named(self, role):
        return [(n, s) for n, s in self.shapes.items() if self.roles[n] == role]


def target(name, tips=None, ignore=(), keep_off=TIP_KEEP_OFF, middle=False, sides=None):
    """A scene element a callout points at.

    tips: explicit (x, y) points on it; ignore: other elements the arrow may touch
    (e.g. the info block around its speed); middle: point at the middle part of a line;
    sides: for text, the sides an arrow may point at it from.
    """
    return {"name": name, "tips": tips, "ignore": tuple(ignore), "keep_off": keep_off, "middle": middle,
            "sides": {} if sides is None else {"sides": tuple(sides)}}


class _Member:
    """One slide's callout while its layout is searched."""

    def __init__(self, scene, spec):
        self.scene = scene
        self.spec = spec
        self.w, self.h = callout_box_size(spec["text"], spec.get("title"))
        self.hard = scene.named("hard")
        self.routes = scene.named("route")
        self.box_rects = [r for _, s in self.hard for r in s.rects]
        self.box_segs = [(s.a, s.b) for _, s in self.hard if isinstance(s, Segment)]
        prefer = spec.get("prefer")
        self.prefer = None if prefer is None else (task.ui(prefer[0]), task.ui(prefer[1]))
        self.targets = [self._target(t) for t in spec.get("targets", ())]

    def _target(self, t):
        shape = self.scene.shapes[t["name"]]
        ignore = {t["name"], *t["ignore"]}
        if t["tips"] is not None:
            tips = [(float(x), float(y), "any", 0.0, 0.0) for x, y in t["tips"]]
        else:
            tips = shape.tips(task.ui(ARROW_TIP_GAP), max(4, task.ui(12)), **t["sides"])
        keep = task.ui(t["keep_off"])
        screen = pygame.Rect(0, 0, task.SCREEN_WIDTH, task.SCREEN_HEIGHT).inflate(
            -2 * task.ui(CALLOUT_MARGIN), -2 * task.ui(CALLOUT_MARGIN))
        others = [s for n, s in self.hard if n not in ignore]
        ok = []
        for tip in tips:
            if not screen.collidepoint(tip[0], tip[1]):
                continue
            if any(s.clearance(tip[:2]) < keep for s in others):
                continue
            extra = 0.0
            if t["middle"] and isinstance(shape, Segment):
                # "this distance": point at the middle part of the line, not near an aircraft
                length = math.dist(shape.a, shape.b)
                along = math.dist(shape.a, tip[:2]) / length if length else 0.5
                if abs(along - 0.5) > MIDDLE_SPAN / 2:
                    continue
                extra = W_MIDDLE * abs(along - 0.5) * 2.0
            ok.append(tip + (extra,))
        own = [self.scene.shapes[n] for n in sorted(ignore)]
        return {"name": t["name"], "ignore": ignore, "own": own, "tips": ok}

    def box_ok(self, box, clear):
        big = box.inflate(2 * clear, 2 * clear)
        if big.collidelist(self.box_rects) != -1:
            return False
        for a, b in self.box_segs:
            if _clip(big, a, b):
                return False
        return True

    def box_cost(self, box):
        cost = 0.0
        zone = box.inflate(2 * task.ui(6), 2 * task.ui(6))
        for _, s in self.routes:
            seg = _clip(zone, s.a, s.b)
            if seg:
                cost += W_ROUTE_COVER * math.dist(seg[0], seg[1]) / task.ui(100)
        comfort = task.ui(CALLOUT_COMFORT)
        for _, s in self.hard:
            d = s.box_distance(box)
            if d < comfort:
                cost += W_TIGHT * (comfort - d) / comfort
        if self.prefer is not None:
            cost += W_PREFER * math.hypot(box.x - self.prefer[0], box.y - self.prefer[1]) / task.ui(400)
        return cost

    def best_arrow(self, box, tgt, bound, arrow_min, arrow_pad):
        """Cheapest valid arrow from box to tgt costing less than bound: (cost, start, tip, name) or None.

        Arrows leave from the middle of a box edge, within ARROW_LEAVE_DEG of square to it.
        """
        best = None
        inner = box.inflate(-2 * task.ui(2), -2 * task.ui(2))
        lo, hi = task.ui(ARROW_IDEAL[0]), task.ui(ARROW_IDEAL[1])
        short = task.ui(6)
        line_pad = arrow_pad * LINE_PAD_FRACTION
        leave_cos = math.cos(math.radians(ARROW_LEAVE_DEG))
        anchors = ((box.midtop, 0.0, -1.0), (box.midbottom, 0.0, 1.0),
                   (box.midleft, -1.0, 0.0), (box.midright, 1.0, 0.0))
        for x, y, mode, vx, vy, extra in tgt["tips"]:
            for s, nx, ny in anchors:
                lim = bound if best is None else min(bound, best[0])
                dx, dy = x - s[0], y - s[1]
                length = math.hypot(dx, dy)
                if length < arrow_min:
                    continue
                ux, uy = dx / length, dy / length
                leave = ux * nx + uy * ny       # 1: square to the edge
                if leave < leave_cos:
                    continue
                cost = (extra + W_LEAVE * (1.0 - leave)
                        + 2.0 * max(0.0, lo - length) / lo + 2.0 * max(0.0, length - hi) / hi)
                if mode == "in":
                    d = ux * vx + uy * vy       # -1: head-on
                    if d > -0.5:
                        continue
                    cost += W_ANGLE * (1.0 + d)
                elif mode == "across":
                    sn = abs(ux * vy - uy * vx)  # 1: at right angles
                    if sn < 0.5:
                        continue
                    cost += W_ANGLE * (1.0 - sn)
                if cost >= lim:
                    continue
                e = (x - ux * short, y - uy * short)
                if _clip(inner, s, e):
                    continue                    # would run back over its own box
                if any(shape.hits_segment(s, e, line_pad if isinstance(shape, Segment) else arrow_pad)
                       for n, shape in self.hard if n not in tgt["ignore"]):
                    continue
                if any(shape.clearance((x, y)) > 0 and shape.hits_segment(s, e, 0) for shape in tgt["own"]):
                    continue                    # would pass through the element it points at
                crossings = sum(1 for n, r in self.routes
                                if n not in tgt["ignore"] and _segs_cross(s, e, r.a, r.b))
                cost += W_ROUTE_CROSS * crossings
                if cost >= lim:
                    continue
                best = (cost, s, (x, y), tgt["name"])
        return best


def _arrow_pair_cost(arrows):
    cost = 0.0
    for i in range(len(arrows)):
        for j in range(i + 1, len(arrows)):
            _, s1, t1, _ = arrows[i]
            _, s2, t2, _ = arrows[j]
            if _segs_cross(s1, t1, s2, t2):
                cost += W_ARROW_CROSS
            if s1 == s2:
                a1 = math.atan2(t1[1] - s1[1], t1[0] - s1[0])
                a2 = math.atan2(t2[1] - s2[1], t2[0] - s2[0])
                diff = abs((a1 - a2 + math.pi) % (2 * math.pi) - math.pi)
                if diff < math.radians(15):
                    cost += W_ARROW_FAN
    return cost


def _solve(members, strict=True):
    """Best shared box position for the members (one per slide) and their arrows, or None."""
    margin = task.ui(CALLOUT_MARGIN)
    clear = task.ui(CALLOUT_CLEAR if strict else 4)
    arrow_min = task.ui(ARROW_MIN if strict else 30)
    arrow_pad = task.ui(ARROW_PAD if strict else 1)
    step = max(4, task.ui(CALLOUT_GRID))
    max_w = max(m.w for m in members)
    max_h = max(m.h for m in members)

    candidates = []
    for y in range(margin, task.SCREEN_HEIGHT - margin - max_h + 1, step):
        for x in range(margin, task.SCREEN_WIDTH - margin - max_w + 1, step):
            lower = 0.0
            for m in members:
                box = pygame.Rect(x, y, m.w, m.h)
                if not m.box_ok(box, clear):
                    break
                lower += m.box_cost(box)
            else:
                candidates.append((lower, x, y))
    candidates.sort()

    best = None
    for lower, x, y in candidates:
        if best is not None and lower >= best[0]:
            break                               # arrows only add cost
        found = _arrows_for(members, x, y, lower, math.inf if best is None else best[0],
                            arrow_min, arrow_pad)
        if found is not None:
            best = found
    return best


def _arrows_for(members, x, y, total, bound, arrow_min, arrow_pad):
    """(total cost, [(box, arrows), ...]) for the box position (x, y) if cheaper than bound, else None."""
    layout = []
    for m in members:
        box = pygame.Rect(x, y, m.w, m.h)
        arrows = []
        for tgt in m.targets:
            arrow = m.best_arrow(box, tgt, bound - total, arrow_min, arrow_pad)
            if arrow is None:
                return None
            total += arrow[0]
            arrows.append(arrow)
        total += _arrow_pair_cost(arrows)
        if total >= bound:
            return None
        layout.append((box, arrows))
    return total, layout


def _layout_callouts(items):
    """Placements for [(scene, spec), ...] sharing one box position (falls back to separate ones)."""
    members = [_Member(scene, spec) for scene, spec in items]
    for strict in (True, False):
        best = _solve(members, strict)
        if best is not None:
            return [{"box": box, "arrows": [(a[1], a[2], a[3]) for a in arrows], "strict": strict}
                    for box, arrows in best[1]]
    if len(items) > 1:
        return [_layout_callouts([item])[0] for item in items]
    # Last resort (no layout keeps everything clear): the preferred position.
    m = members[0]
    box = pygame.Rect(m.prefer or (task.ui(CALLOUT_MARGIN),) * 2, (m.w, m.h))
    arrows = []
    for tgt in m.targets:
        if tgt["tips"]:
            tip = tgt["tips"][0][:2]
            arrows.append((_nearest_box_anchor(box, tip), tip, tgt["name"]))
    return [{"box": box, "arrows": arrows, "strict": None}]


def draw_placed_callout(surface, placement):
    spec = placement["spec"]
    draw_callout_box(surface, spec["text"], placement["box"].topleft,
                     align=spec.get("align", "left"), title=spec.get("title"))
    for start, tip, _ in placement["arrows"]:
        draw_arrow(surface, start, tip)


def draw_dashed_line(surface, color, start, end, width=1, dash_len=10, gap_len=6):
    x1, y1 = start
    x2, y2 = end

    dx = x2 - x1
    dy = y2 - y1
    dist = math.hypot(dx, dy)

    if dist <= 0:
        return

    ux = dx / dist
    uy = dy / dist

    step = dash_len + gap_len
    n_steps = int(dist // step) + 1

    for i in range(n_steps):
        seg_start_dist = i * step
        seg_end_dist = min(seg_start_dist + dash_len, dist)

        if seg_start_dist >= dist:
            break

        sx = x1 + ux * seg_start_dist
        sy = y1 + uy * seg_start_dist
        ex = x1 + ux * seg_end_dist
        ey = y1 + uy * seg_end_dist

        pygame.draw.line(
            surface,
            color,
            (int(sx), int(sy)),
            (int(ex), int(ey)),
            width,
        )


def draw_conflict_overlay_from_points(surface, p1, p2):
    x1, y1 = p1
    x2, y2 = p2

    line_w = max(1, task.ui(2))
    draw_dashed_line(
        surface,
        GUIDE_COLOR,
        (x1, y1),
        (x2, y2),
        width=line_w,
        dash_len=task.ui(12),
        gap_len=task.ui(8),
    )

    dx = x2 - x1
    dy = y2 - y1
    dist = math.hypot(dx, dy)

    if dist > 0:
        ux = dx / dist
        uy = dy / dist

        head_len = task.ui(18)
        head_w = task.ui(5)

        px = -uy
        py = ux

        bx1 = x1 + ux * head_len
        by1 = y1 + uy * head_len
        left1 = (bx1 + px * head_w, by1 + py * head_w)
        right1 = (bx1 - px * head_w, by1 - py * head_w)

        pygame.draw.polygon(
            surface,
            GUIDE_COLOR,
            [
                (int(x1), int(y1)),
                (int(left1[0]), int(left1[1])),
                (int(right1[0]), int(right1[1])),
            ],
        )

        bx2 = x2 - ux * head_len
        by2 = y2 - uy * head_len
        left2 = (bx2 + px * head_w, by2 + py * head_w)
        right2 = (bx2 - px * head_w, by2 - py * head_w)

        pygame.draw.polygon(
            surface,
            GUIDE_COLOR,
            [
                (int(x2), int(y2)),
                (int(left2[0]), int(left2[1])),
                (int(right2[0]), int(right2[1])),
            ],
        )

    midx = (x1 + x2) // 2
    midy = (y1 + y2) // 2

    return {
        "min_sep_mid": (midx, midy),
        "min_sep_endpoints": ((x1, y1), (x2, y2)),
    }


def draw_text_slide(surface, slide):
    surface.fill(task.BG_COLOR)

    title = slide.get("title", "")
    body = slide.get("body", "")
    show_title = bool(title) and not slide.get("hide_title", False)

    body_font = small_body_font if slide.get("small_body", False) else font

    content_w = task.SCREEN_WIDTH - task.ui(300)
    content_x = task.ui(150)

    title_gap = task.ui(40)   # gap between title and body text

    # --- Wrap body first so we know its height ---
    body_paras = str(body).split("\n")
    body_lines = []
    for para in body_paras:
        if para.strip() == "":
            body_lines.append("")
        else:
            body_lines.extend(task.wrap_text_lines(body_font, para, content_w))

    body_line_gap = int(body_font.get_linesize() * 0.35)
    body_heights = []
    for line in body_lines:
        if line == "":
            body_heights.append(body_font.get_linesize())
        else:
            body_heights.append(body_font.get_linesize() + body_line_gap)
    body_h = sum(body_heights)

    # --- Title height ---
    title_h = 0
    title_surf = None
    if show_title:
        title_surf = title_font.render(title, True, HUD_TEXT_COLOR)
        title_h = title_surf.get_height()

    total_h = title_h + (title_gap if show_title else 0) + body_h

    # Vertically centre title+body together
    start_y = (task.SCREEN_HEIGHT - total_h) // 2

    # Slight upward bias if you want the whole block a touch higher:
    start_y -= task.ui(20)

    # --- Draw title ---
    body_top = start_y
    if show_title:
        title_rect = title_surf.get_rect(center=(task.SCREEN_WIDTH // 2, start_y + title_h // 2))
        surface.blit(title_surf, title_rect)
        body_top = title_rect.bottom + title_gap

    # --- Draw body ---
    body_rect = pygame.Rect(
        content_x,
        body_top,
        content_w,
        body_h,
    )
    draw_wrapped_centered_block(surface, body_font, body, body_rect, color=HUD_TEXT_COLOR)


def draw_black_text_slide(surface, slide):
    # Section headers: task background (not black) for the pupil-ready display.
    surface.fill(task.BG_COLOR)

    rect = pygame.Rect(
        task.ui(120),
        task.ui(120),
        task.SCREEN_WIDTH - task.ui(240),
        task.SCREEN_HEIGHT - task.ui(240),
    )
    draw_wrapped_centered_block(surface, title_font, slide["body"], rect, color=HUD_TEXT_COLOR)

# =========================================================
# Slide rendering
# =========================================================

def _guide_cross_points(meta):
    centre = (meta["guide_x"], meta["guide_y"])
    right_arm_end = (meta["guide_x"] + meta["guide_min_sep"], meta["guide_y"])
    return centre, right_arm_end


def _display_focus_callout(focus, meta):
    """Callout for a display_focus slide (wording, the elements it points at, preferred box position)."""
    centre, right_arm_end = _guide_cross_points(meta)
    guide_arm_text = (
        "From the centre, the length of \neach horizontal arm equals the \n5nm minimum separation distance"
    )
    callouts = {
        "airspace": dict(
            title="Airspace",
            text="This circular area\n is the airspace",
            targets=[target("airspace")],
            prefer=(80, 120),
        ),
        "countdown_timer": dict(
            title="Timer",
            text="The countdown timer shows how many \nseconds remain in the trial",
            targets=[target("timer")],
            prefer=(80, 80),
        ),
        "progress_counter": dict(
            title="Progress counter",
            text="The progress counter shows\nwhich trial you are currently on",
            targets=[target("header")],
            prefer=(780, 80),
        ),
        "guide_cross1": dict(
            title="Guide cross",
            text="The guide cross indicates distance\nIt is 10 nautical miles (nm) wide \nand 20 nm tall",
            targets=[target("guide_cross", tips=[centre])],
            prefer=(120, 300),
        ),
        "guide_cross2_center": dict(
            title="Guide cross",
            text=guide_arm_text,
            targets=[target("guide_cross", tips=[centre])],
            prefer=(120, 300),
        ),
        "guide_cross2_arm": dict(
            title="Guide cross",
            text=guide_arm_text,
            targets=[target("guide_cross", tips=[right_arm_end])],
            prefer=(120, 300),
        ),
        "guide_cross3": dict(
            title="Guide cross",
            text="This minimum separation distance \ndefines whether aircraft are in conflict or not",
            targets=[target("guide_cross", tips=[centre]),           # arrow to centre
                     target("guide_cross", tips=[right_arm_end])],   # arrow to end of right horizontal arm
            prefer=(120, 300),
        ),
        "masked_aid_banner": dict(
            title="Automated decision aid",
            text="In automation blocks, the aid's\nrecommendation appears here",
            targets=[target("aid_value")],
            prefer=(80, 90),
        ),
        "aircraft": dict(
            title="Aircraft stimuli",
            text="Circular icons show the \nlocation of the aircraft",
            targets=[target("aircraft1"), target("aircraft2")],
            prefer=(80, 300),
        ),
        "route_lines": dict(
            title="Route lines",
            text="Route lines show the \nflight paths of the aircraft",
            targets=[target("route1", keep_off=ROUTE_TIP_KEEP_OFF),
                     target("route2", keep_off=ROUTE_TIP_KEEP_OFF)],
            prefer=(80, 300),
        ),
        "info_block": dict(
            title="Info block",
            text=("Info blocks show information \nabout the aircraft, including:\n\nCALLSIGN (e.g., KZB238)\n"
                  "AIRCRAFT TYPE (e.g., B737)\nFLIGHT LEVEL (e.g., 370>370)\nAIRSPEED (e.g., 588 knots)"),
            targets=[target("info1"), target("info2")],
            prefer=(780, 370),
        ),
        "airspeed": dict(
            title="Airspeed",
            text=f"This aircraft is travelling at \n{DISPLAY_TRIAL.ac2_speed:.0f} knots (nautical miles per hour)",
            targets=[target("speed2", ignore=("info2",), sides=("right", "bottom"))],
            prefer=(780, 430),
        ),
        "probe_vector": dict(
            title="Probe vector",
            text="Probe vector lines indicate\n the aircraft's projected position\n in 60 seconds",
            targets=[target("probe1"), target("probe2")],
            prefer=(100, 360),
        ),
    }
    return callouts[focus]


def _draw_display_focus_picture(surface, slide):
    focus = slide["focus"]
    meta = draw_trial_snapshot(
        surface,
        DISPLAY_TRIAL,
        timer_text="9.8s",
        trial_text="Trial 1/40",
        show_aid_banner=False,
        masked_banner=(focus == "masked_aid_banner"),
    )
    if not slide.get("hide_title", False):
        title_ink = draw_title(surface, slide["title"])
        if title_ink is not None:
            meta["scene"].add("title", Rects([title_ink]))
    return meta["scene"], _display_focus_callout(focus, meta)


def _draw_conflict_line_picture(surface, slide):
    """conflict_1 / conflict_2: the trial with a dashed line between the two aircraft."""
    meta = draw_trial_snapshot(
        surface,
        CONFLICT_TRIAL,
        timer_text="9.8s",
        trial_text="Trial 1/40",
        show_aid_banner=False,
        masked_banner=False,
    )
    draw_conflict_overlay_from_points(surface, meta["aircraft1"], meta["aircraft2"])
    scene = meta["scene"]
    scene.add("min_sep_line", Segment(meta["aircraft1"], meta["aircraft2"]))

    if slide["kind"] == "conflict_1":
        text = "A conflict occurs when aircraft get closer\nthan 5 nautical miles laterally from\neach other"
    else:
        text = slide["body"]
    return scene, dict(title="Conflict", text=text, targets=[target("min_sep_line", middle=True, keep_off=16)],
                       prefer=(200, 360))


def _draw_conflict_ghost_picture(surface, slide):
    """conflict_3 / 4 / 5: the trial muted, with the aircraft part way through (3) or at minimum separation."""
    meta = draw_trial_snapshot_muted(
        surface,
        CONFLICT_TRIAL,
        timer_text="9.8s",
        trial_text="Trial 1/40",
    )

    cpa_meta = task.compute_cpa(CONFLICT_TRIAL)
    if slide["kind"] == "conflict_3":
        pos_meta = task.compute_positions_at_time(CONFLICT_TRIAL, cpa_meta["t_cpa"] / 2.0)
        ghost_color = HUD_TEXT_COLOR
    else:
        pos_meta = cpa_meta
        ghost_color = GUIDE_COLOR   # dark ghost aircraft at minimum separation

    ghost_meta = draw_projected_ghost_aircraft(surface, CONFLICT_TRIAL, pos_meta, ghost_color=ghost_color)
    scene = meta["scene"]
    add_ghosts_to_scene(scene, ghost_meta)

    targets = [] if slide["kind"] == "conflict_5" else [target("ghost1"), target("ghost2")]
    return scene, dict(title="Conflict", text=slide["body"], targets=targets, prefer=(120, 280))


def _draw_automation_picture(surface, slide):
    kind = slide["kind"]
    if kind == "automation_example":
        trial = AUTO_CONFLICT_TRIAL if slide["automation_label"] == "CONFLICT" else AUTO_NONCONF_TRIAL
        title = "Recommendation"
        prefer = (760, 120) if slide["automation_label"] == "NON-CONF" else (80, 120)
    else:
        trial = AUTO_INTRO_TRIAL
        title = "Automated decision aid"
        prefer = (80, 120) if kind == "automation_intro_1" else (760, 120)

    meta = draw_trial_snapshot(
        surface,
        trial,
        timer_text="9.8s",
        trial_text="Trial 1/40",
        show_aid_banner=(kind == "automation_example"),
        masked_banner=(kind != "automation_example"),
    )
    return meta["scene"], dict(title=title, text=slide["body"], targets=[target("aid_value")], prefer=prefer)


_PICTURE_SLIDES = {
    "display_focus": _draw_display_focus_picture,
    "conflict_1": _draw_conflict_line_picture,
    "conflict_2": _draw_conflict_line_picture,
    "conflict_3": _draw_conflict_ghost_picture,
    "conflict_4": _draw_conflict_ghost_picture,
    "conflict_5": _draw_conflict_ghost_picture,
    "automation_intro_1": _draw_automation_picture,
    "automation_intro_2": _draw_automation_picture,
    "automation_example": _draw_automation_picture,
}


def draw_slide_picture(surface, idx):
    """Draw a trial-display slide without its callout. Returns (scene, callout spec)."""
    slide = SLIDES[idx]
    return _PICTURE_SLIDES[slide["kind"]](surface, slide)


def _callout_group(idx):
    """Slides that share one callout box position (the box stays put while the arrows change)."""
    slide = SLIDES[idx]
    kind = slide["kind"]
    if kind not in _PICTURE_SLIDES:
        return None
    if kind == "display_focus" and slide["focus"].startswith("guide_cross"):
        return "guide_cross"
    if kind in ("conflict_1", "conflict_2"):
        return "conflict_line"
    if kind in ("automation_intro_1", "automation_intro_2"):
        return "automation_intro"
    return idx


_CALLOUT_CACHE = {}


def slide_callout(idx):
    """The callout placement for slide idx at the current screen size, or None for text slides.

    {"spec", "scene", "box", "arrows": [(start, tip, element name), ...], "strict"}; "strict" is
    False if the layout had to relax the clearances, None if it fell back to the preferred position.
    """
    group = _callout_group(idx)
    if group is None:
        return None
    cache = _CALLOUT_CACHE.setdefault((task.SCREEN_WIDTH, task.SCREEN_HEIGHT), {})
    if idx not in cache:
        members = [j for j in range(len(SLIDES)) if _callout_group(j) == group]
        scratch = pygame.Surface((task.SCREEN_WIDTH, task.SCREEN_HEIGHT))
        items = [draw_slide_picture(scratch, j) for j in members]
        for j, (scene, spec), placement in zip(members, items, _layout_callouts(items)):
            cache[j] = dict(placement, spec=spec, scene=scene)
    return cache[idx]


def draw_slide(surface, idx):
    slide = SLIDES[idx]
    kind = slide["kind"]

    if kind == "text":
        draw_text_slide(surface, slide)
    elif kind == "black_text":
        draw_black_text_slide(surface, slide)
    elif kind in _PICTURE_SLIDES:
        draw_slide_picture(surface, idx)
        draw_placed_callout(surface, slide_callout(idx))
    else:
        raise ValueError(f"Unknown slide kind: {kind}")


# =========================================================
# Optional export of finished slides
# =========================================================

def export_finished_slides():
    os.makedirs(EXPORT_DIR, exist_ok=True)
    for i in range(len(SLIDES)):
        surf = pygame.Surface((task.SCREEN_WIDTH, task.SCREEN_HEIGHT))
        draw_slide(surf, i)
        out_path = os.path.join(EXPORT_DIR, f"slide_{i+1:02d}.png")
        pygame.image.save(surf, out_path)


if EXPORT_FINISHED_SLIDES:
    export_finished_slides()


# =========================================================
# Main loop
# =========================================================

def main():
    slide_idx = 0

    back_rect, next_rect = nav_rects()

    # Lay out every callout up front (well under a second), so changing slide never stalls.
    for i in range(len(SLIDES)):
        slide_callout(i)

    while True:
        clock.tick(task.FPS)

        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pygame.quit()
                sys.exit()

            if event.type == pygame.KEYDOWN:
                if task.is_hard_quit_event(event) or event.key == pygame.K_ESCAPE:
                    pygame.quit()
                    sys.exit()

                if event.key in (pygame.K_RIGHT, pygame.K_SPACE, pygame.K_RETURN):
                    if slide_idx < len(SLIDES) - 1:
                        slide_idx += 1
                    else:
                        pygame.quit()
                        sys.exit()

                if event.key == pygame.K_LEFT and slide_idx > 0:
                    slide_idx -= 1

            if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                if back_rect.collidepoint(event.pos) and slide_idx > 0:
                    slide_idx -= 1
                elif next_rect.collidepoint(event.pos):
                    if slide_idx < len(SLIDES) - 1:
                        slide_idx += 1
                    else:
                        pygame.quit()
                        sys.exit()

        draw_slide(screen, slide_idx)

        draw_nav_button(screen, back_rect, "BACK", enabled=(slide_idx > 0))

        # Change label on final slide
        if slide_idx == len(SLIDES) - 1:
            next_label = "DONE"
        else:
            next_label = "NEXT"

        draw_nav_button(screen, next_rect, next_label, enabled=True)

        pygame.display.flip()


if __name__ == "__main__":
    main()
