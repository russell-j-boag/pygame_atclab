"""Eye-tracking ATC design: exact schedules (per part), counterbalancing (original
allocation), parts (back to back, a BREAK screen between them, one EDF each), the
untracked CALIBRATION block, the first tracker set-up at part 1 of the first
condition and the "wait for the experimenter" screen before it, a pilot session through
pylink's dummy mode (where pylink is installed), single-block / single-part runs, pilot scaling, AOI-constrained trial
geometry, and block/session integration with a fake timing backend and the
simulated eye tracker.

No native input, no real windows (SDL dummy driver) and no study outputs are
touched (all writes go to temp dirs).
"""

from contextlib import ExitStack
import argparse
import csv
import importlib.util
import itertools
import math
import os
from pathlib import Path
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pygame
import response_timing as rt
import atclab as task
from eyetracker import NullTracker, PylinkTracker, SIM_AOI_NAMES, SimulatedTracker
from test_response_timing import FakeTiming

FONT = str(ROOT / "python" / "fonts" / "Roboto-Light.ttf")


def original_task():
    """The original pygame_atclab main (13a7952) if its reference copy is available."""
    for p in (os.environ.get("ATCLAB_ORIGINAL_MAIN"),):
        if p and Path(p).exists():
            spec = importlib.util.spec_from_file_location("atclab_original", p)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    return None


def task_fonts():
    info = pygame.font.Font(FONT, max(10, task.ui(task.INFO_FONT_BASE)))
    label = pygame.font.Font(FONT, task.ui(task.AID_LABEL_FONT_BASE))
    big = pygame.font.Font(FONT, task.ui(task.AID_FONT_BASE))
    big.set_bold(True)
    hud = pygame.font.Font(FONT, max(14, task.ui(24)))
    return info, label, big, hud


class ScheduleTests(unittest.TestCase):
    def test_exact_counts_per_conflict_status(self):
        rng = random.Random(11)
        cases = ((200, .95, 5), (200, .65, 35))     # n, accuracy, aid errors per conflict status
        for n, acc, err_per_status in cases:
            for _ in range(50):
                sched = task.build_block_schedule(n, automation_on=True, aid_acc=acc, rng=rng)
                self.assertEqual(len(sched), n)
                self.assertEqual(sum(t["is_conflict_target"] for t in sched), n // 2)
                for status in (True, False):
                    errs = sum(1 for t in sched if t["is_conflict_target"] == status and not t["aid_correct"])
                    self.assertEqual(errs, err_per_status)
                self.assertTrue(all("aid_confidence" not in t for t in sched))

    def test_pilot_counts(self):
        rng = random.Random(5)
        for acc, n_correct in ((.95, 19), (.65, 13)):
            for _ in range(50):
                sched = task.build_block_schedule(20, automation_on=True, aid_acc=acc, rng=rng)
                self.assertEqual(sum(t["aid_correct"] for t in sched), n_correct)
                self.assertEqual(sum(t["is_conflict_target"] for t in sched), 10)
                inc_c = sum(1 for t in sched if t["is_conflict_target"] and not t["aid_correct"])
                inc_n = sum(1 for t in sched if not t["is_conflict_target"] and not t["aid_correct"])
                self.assertEqual(inc_c + inc_n, 20 - n_correct)
                self.assertLessEqual(abs(inc_c - inc_n), 1)

    def test_unaided_schedule_balances_conflict_only(self):
        sched = task.build_block_schedule(300, automation_on=False, rng=random.Random(3))
        self.assertEqual(sum(t["is_conflict_target"] for t in sched), 150)
        self.assertTrue(all(t["aid_correct"] is None for t in sched))

    def test_schedule_order_is_shuffled(self):
        sched = task.build_block_schedule(200, automation_on=True, aid_acc=.65, rng=random.Random(5))
        first_errors = [i for i, t in enumerate(sched) if not t["aid_correct"]][:10]
        self.assertNotEqual(first_errors, list(range(130, 140)))


class DesignTests(unittest.TestCase):
    def test_blocks_and_settings(self):
        self.assertEqual(task.MAIN_BLOCK_NAMES, ("MANUAL", "AUTOMATION1", "AUTOMATION2"))
        self.assertEqual(task.AID_ACCURACY_BY_BLOCK, {"MANUAL": None, "AUTOMATION1": .95, "AUTOMATION2": .65})
        blocks = {b["name"]: b for b in task.BLOCKS}
        self.assertTrue(blocks["MANUAL"]["MASKED_AID_BANNER_ON"] and not blocks["MANUAL"]["AUTOMATION_ON"])
        self.assertFalse(blocks["CALIBRATION"].get("MASKED_AID_BANNER_ON", False))
        self.assertEqual([task.block_condition_label(n) for n in ("CALIBRATION", *task.MAIN_BLOCK_NAMES)],
                         ["CALIBRATION", "MANUAL", "HIGH", "LOW"])
        self.assertIs(task.get_postblock_slider_items("MANUAL"), task.SLIDER_ITEMS_MANUAL)
        self.assertIs(task.get_postblock_slider_items("AUTOMATION1"), task.SLIDER_ITEMS_AUTOMATION)
        self.assertIs(task.get_postblock_slider_items("AUTOMATION2"), task.SLIDER_ITEMS_AUTOMATION)
        for name in ("CONFIDENCE_CONDITIONS", "generate_confidence_schedule", "confidence_display_state"):
            self.assertFalse(hasattr(task, name), name)

    def test_post_block_slider_wording(self):
        """Same wording in all four Semester 1 2027 tasks; own accuracy after manual blocks only."""
        self.assertEqual(list(task.ACCURACY_SLIDER_ANCHORS), [
            (0, "All incorrect"), (50, "Half correct and half incorrect\n(guessing at random)"), (100, "All correct")])
        self.assertEqual([(i["key"], i["question"]) for i in task.SLIDER_ITEMS_MANUAL], [
            ("perc_self_correct",
             "For your responses, what percentage do you think were correct in the preceding block of trials?")])
        self.assertEqual([(i["key"], i["question"]) for i in task.SLIDER_ITEMS_AUTOMATION], [
            ("perc_auto_correct", "For the automation's recommendations, what percentage do you think were correct "
                                  "in the preceding block of trials?")])
        self.assertFalse(any("confidence" in f for f in task.ALL_RESULT_FIELDS))

    def test_post_block_slider_italics(self):
        """Same in all four tasks: "your" and "automation's" in italics on screen; saved text stays plain."""
        self.assertEqual([(i["key"], i["italic"]) for i in task.SLIDER_ITEMS_MANUAL + task.SLIDER_ITEMS_AUTOMATION],
                         [("perc_self_correct", ("your",)), ("perc_auto_correct", ("automation's",))])
        self.assertEqual(task.question_line_segments("For the automation's recommendations, what", ("automation's",)),
                         [("For the ", False), ("automation's", True), (" recommendations, what", False)])
        self.assertEqual(task.question_line_segments("For your, responses", ("your",)),
                         [("For ", False), ("your", True), (", responses", False)])
        self.assertEqual(task.question_line_segments("No match here", ("your",)), [("No match here", False)])


class CounterbalanceTests(unittest.TestCase):
    def test_twelve_rows_reproduce_original_allocation(self):
        rows = task.COUNTERBALANCE_TABLE
        self.assertEqual(len(rows), 12)
        self.assertEqual(set(task.CONDITION_ORDERS), set(itertools.permutations(task.MAIN_BLOCK_NAMES)))
        self.assertEqual(task.counterbalanced_block_ordering(1)[0], ("MANUAL", "AUTOMATION1", "AUTOMATION2"))
        for pid in range(1, 37):
            a = task.counterbalance_allocation_for_participant(pid)
            self.assertEqual(a["block_order"], task.CONDITION_ORDERS[(pid - 1) % 6])
            self.assertEqual(a["key_flip"], ((pid - 1) // 6) % 2 == 1)
            self.assertEqual(task.counterbalanced_key_mapping(pid)["swapped"], a["key_flip"])
            self.assertEqual(a, task.counterbalance_allocation_for_participant(pid + 12))
        orig = original_task()
        if orig is not None:
            for pid in range(1, 25):
                self.assertEqual(tuple(orig.counterbalanced_block_ordering(pid)[0]),
                                 tuple(task.counterbalanced_block_ordering(pid)[0]))


class PilotTests(unittest.TestCase):
    def test_pilot_scaling(self):
        app = task.ATCLabApp.__new__(task.ATCLabApp)
        app.pilot = True
        self.assertEqual([app._block_part_sizes(b) for b in task.BLOCKS], [[40], [20, 20], [20, 20], [20, 20]])
        self.assertEqual([app._block_n_trials(b) for b in task.BLOCKS], [40, 40, 40, 40])
        app.pilot = False
        self.assertEqual([app._block_part_sizes(b) for b in task.BLOCKS],
                         [[300], [200, 200], [200, 200], [200, 200]])
        self.assertEqual([app._block_n_trials(b) for b in task.BLOCKS], [300, 400, 400, 400])

    def test_part_constants_drive_the_blocks(self):
        # A different split is a one-line change: the blocks follow N_PARTS / PART_N_TRIALS.
        blocks = {b["name"]: b for b in task.BLOCKS}
        for name in task.MAIN_BLOCK_NAMES:
            self.assertEqual((blocks[name]["N_PARTS"], blocks[name]["PART_N_TRIALS"], blocks[name]["N_TRIALS"]),
                             (task.N_PARTS, task.PART_N_TRIALS, task.N_PARTS * task.PART_N_TRIALS))
        with patch.object(task, "N_PARTS", 3), patch.object(task, "PART_N_TRIALS", 150):
            b = task._main_block("MANUAL", automation_acc=None)
            self.assertEqual(task.block_part_sizes(b), [150, 150, 150])
        self.assertEqual(task.UNTRACKED_BLOCKS, ("CALIBRATION",))
        self.assertFalse(task.block_is_eye_tracked("CALIBRATION"))
        self.assertTrue(all(task.block_is_eye_tracked(n) for n in task.MAIN_BLOCK_NAMES))

    def test_break_text_matches_the_two_part_design(self):
        # "first half" / "second half" (and the slide's "the break in the middle of each block")
        # are only right for two parts: change the texts with N_PARTS.
        self.assertEqual(task.N_PARTS, 2)
        self.assertEqual(task.BREAK_TITLE, "BREAK")
        self.assertEqual(task.BREAK_BODY, "You have finished the first half of this block. Take a short break, "
                                          "then press any key to start the second half.")


class AOIGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()
        cls.layout = task.configure_aoi_layout(*task_fonts())

    def test_moving_overlap_matches_brute_force(self):
        rng = random.Random(4)
        for _ in range(3000):
            a = (rng.uniform(0, 100), rng.uniform(0, 100), rng.uniform(5, 40), rng.uniform(5, 40),
                 rng.uniform(-8, 8), rng.uniform(-8, 8))
            b = (rng.uniform(0, 100), rng.uniform(0, 100), rng.uniform(5, 40), rng.uniform(5, 40),
                 rng.choice([0.0, rng.uniform(-8, 8)]), rng.uniform(-8, 8))
            exact = task.moving_rects_overlap(a, b, 0.0, 10.0)
            brute = False
            for k in range(2001):
                t = k * 10.0 / 2000
                ax, ay, bx, by = a[0] + a[4] * t, a[1] + a[5] * t, b[0] + b[4] * t, b[1] + b[5] * t
                if ax < bx + b[2] and bx < ax + a[2] and ay < by + b[3] and by < ay + a[3]:
                    brute = True
                    break
            if brute:
                self.assertTrue(exact)

    def test_trials_have_separated_padded_aois(self):
        random.seed(8)
        task.apply_block_settings(next(b for b in task.BLOCKS if b["name"] == "AUTOMATION2"))
        rej = []
        for _ in range(150):
            tr = task.build_atc_trial(x_dim=task.SCREEN_WIDTH, aspect_ratio=task.SCREEN_HEIGHT / task.SCREEN_WIDTH,
                                      speed_range=(400, 650), ttms_range=(140, 210), mu_low_start=3,
                                      mu_high_start=7, doms_sd=.6)
            self.assertEqual(set(tr.aois), set(task.AOI_NAMES))
            self.assertTrue(task.aois_separated(tr.aois, tr.deadline))
            for name, (x, y, w, h, vx, vy) in tr.aois.items():
                self.assertGreater(w, 2 * self.layout.pad_px)
            rej.append(tr.aoi_rejections)
        self.assertLess(statistics.mean(rej), 10)

    def at_geometry(self, w, h, width_cm=53.0, distance_cm=90.0):
        """The task's AOI layout at another screen geometry; the 1280x720 default is restored afterwards."""
        def use(w, h, width_cm, distance_cm):
            task.configure_scaling_from_surface(pygame.Surface((w, h)))
            task.SCREEN_WIDTH_CM, task.VIEW_DISTANCE_CM = width_cm, distance_cm
            return task.configure_aoi_layout(*task_fonts())
        self.addCleanup(use, 1280, 720, task.SCREEN_WIDTH_CM_DEFAULT, task.VIEW_DISTANCE_CM_DEFAULT)
        return use(w, h, width_cm, distance_cm)

    def test_names(self):
        self.assertEqual(task.AOI_NAMES, ("AID", "AC1", "AC2", "TIMER", "PROGRESS", "GUIDE"))
        self.assertEqual(SIM_AOI_NAMES, task.AOI_NAMES)
        self.assertEqual(len(task.AOI_SEPARATED_PAIRS), 15)

    def test_progress_and_guide_cover_what_is_drawn(self):
        for w, h in ((1280, 720), (1920, 1080)):
            with self.subTest(resolution=f"{w}x{h}"):
                layout = self.at_geometry(w, h)
                progress = pygame.Rect(task.progress_aoi_rect(layout))
                for total in (task.PILOT_PART_N_TRIALS, task.PILOT_CALIBRATION_N_TRIALS, task.PART_N_TRIALS,
                              task.CALIBRATION_N_TRIALS):
                    for i in range(total):
                        _, counter = task.hud_rects(layout.hud_font, *task.hud_texts(i, total, 10.0))
                        self.assertTrue(progress.contains(counter), f"{i + 1}/{total}")
                # The guide cross where the task draws it: the only thing on the left of the disc.
                screen = pygame.Surface((w, h))
                task.draw_task_background(screen, None, routes=False)
                left = pygame.Rect(0, 0, (w - h) // 2 - 2, h)
                mask = pygame.mask.from_threshold(screen.subsurface(left), task.GUIDE_COLOR, (1, 1, 1, 255))
                ink = mask.get_bounding_rects()
                ink = ink[0].unionall(ink[1:])
                x, y, gw, gh = task.guide_aoi_rect()
                self.assertTrue(pygame.Rect(int(x), int(y), int(gw), int(gh)).inflate(2, 2).contains(ink))
                self.assertGreaterEqual(ink.w, gw - 1)      # and no bigger than the cross
                self.assertGreaterEqual(ink.h, gh - 1)

    def test_every_pair_is_apart_at_lab_geometries(self):
        random.seed(5)
        task.apply_block_settings(next(b for b in task.BLOCKS if b["name"] == "MANUAL"))
        for geometry in ((1280, 720), (1920, 1080), (1920, 1080, 53.0, 60.0), (1920, 1080, 48.0, 80.0),
                         (1920, 1200, 52.0, 90.0), (2560, 1440, 60.0, 90.0)):
            with self.subTest(geometry=geometry):
                layout = self.at_geometry(*geometry)
                for _ in range(40):
                    tr = task.build_atc_trial(
                        x_dim=task.SCREEN_WIDTH, aspect_ratio=task.SCREEN_HEIGHT / task.SCREEN_WIDTH,
                        speed_range=(400, 650), ttms_range=(140, 210), mu_low_start=3, mu_high_start=7, doms_sd=.6)
                    for a, b in itertools.combinations(task.AOI_NAMES, 2):
                        self.assertFalse(task.moving_rects_overlap(tr.aois[a], tr.aois[b], 0.0, tr.deadline), (a, b))
                for name, raw in (("PROGRESS", task.progress_aoi_rect(layout)), ("GUIDE", task.guide_aoi_rect())):
                    x, y, w, h, vx, vy = tr.aois[name]
                    self.assertEqual((vx, vy), (0.0, 0.0))
                    for got, want in zip((x, y, w, h), (raw[0] - layout.pad_px, raw[1] - layout.pad_px,
                                                        raw[2] + 2 * layout.pad_px, raw[3] + 2 * layout.pad_px)):
                        self.assertAlmostEqual(got, want)

    def test_calibration_targets_reach_fixed_aoi_centres_inside_the_edge_margin(self):
        """Per axis: the outer targets reach every fixed AOI centre, >= 1 deg inside the edge, and no wider."""
        for geometry in ((1280, 720), (1920, 1080), (1920, 1080, 53.0, 60.0), (1920, 1080, 48.0, 80.0),
                         (1920, 1200, 52.0, 90.0), (2560, 1440, 60.0, 60.0)):
            with self.subTest(geometry=geometry):
                layout = self.at_geometry(*geometry)
                area = task.calibration_area_proportion()
                centres = [(x + w / 2.0, y + h / 2.0) for x, y, w, h in task.static_aoi_rects(layout).values()]
                for axis, size in enumerate(geometry[:2]):
                    half, default = size / 2.0, task.CALIBRATION_AREA_DEFAULT[axis]
                    reaches = lambda p: all(abs(c[axis] - half) <= half * p + 1e-9 for c in centres)
                    inside = lambda p: half * (1 - p) >= task.CALIBRATION_EDGE_MARGIN_DEG * layout.px_per_deg - 1e-9
                    p = area[axis]
                    self.assertGreaterEqual(p, default)
                    self.assertTrue(inside(p) or p == default)
                    self.assertTrue(reaches(p) or not inside(round(p + .01, 2)))
                    less = round(p - .01, 2)
                    self.assertTrue(less < default or not reaches(less))
        layout = self.at_geometry(1920, 1080)            # 90 cm, placeholder screen width
        self.assertEqual(task.calibration_area_proportion(), (0.93, 0.89))
        # Every target is within the desktop mount's trackable range (32 x 25 deg).
        for half_px, p, limit in zip((960, 540), task.calibration_area_proportion(), (16.0, 12.5)):
            self.assertLess(math.degrees(math.atan(half_px * p * 53.0 / 1920 / 90.0)), limit)
        self.at_geometry(1920, 1080, 53.0, 60.0)
        self.assertEqual(task.calibration_area_proportion(), (0.93, 0.92))
        with patch.object(task, "AOI_LAYOUT", None):
            self.assertEqual(task.calibration_area_proportion(), (0.88, 0.83))

    def test_default_distance_is_the_study_distance(self):
        self.assertEqual((task.SCREEN_WIDTH_CM_DEFAULT, task.VIEW_DISTANCE_CM_DEFAULT), (53.0, 90.0))
        helpers = (Path(task.__file__).resolve().parents[1] / "0-helpers.R").read_text()
        self.assertIn("view_distance_cm = 90,", helpers)

    def test_aircraft_text_is_never_cut_off(self):
        """Every line of both data blocks (the speed is the lowest) and both aircraft are inside the screen
        from onset to the deadline; without the rule some trials put the speed below the screen."""
        task.apply_block_settings(next(b for b in task.BLOCKS if b["name"] == "MANUAL"))

        def cut_off(tr, font):
            offset = task.info_box_offset()
            screen = pygame.Rect(0, 0, task.SCREEN_WIDTH, task.SCREEN_HEIGHT)
            for x, y, vx, vy, callsign, speed in (
                (tr.pos1_start_x, tr.pos1_start_y, tr.vel1_x, tr.vel1_y, tr.callsign1, task.speed_labels(tr)[0]),
                (tr.pos2_start_x, tr.pos2_start_y, tr.vel2_x, tr.vel2_y, tr.callsign2, task.speed_labels(tr)[1]),
            ):
                for t in (0.0, 5.0, 10.0):
                    px, py = x + vx * t, y + vy * t
                    lines = task.info_box_lines(callsign, speed)
                    _, at = task.info_box_layout(font, lines, (px + offset, py - offset))
                    r = task.CIRCLE_RADIUS
                    rects = [pygame.Rect(pos, font.size(line)) for line, pos in zip(lines, at)]
                    rects.append(pygame.Rect(int(px - r), int(py - r), 2 * r, 2 * r))
                    if not all(screen.contains(rect) for rect in rects):
                        return True
            return False

        for w, h in ((1280, 720), (1920, 1080)):
            layout = self.at_geometry(w, h)
            for rule in (True, False):
                with self.subTest(resolution=f"{w}x{h}", rule=rule):
                    random.seed(17)
                    with patch.object(task, "aircraft_on_screen",
                                      task.aircraft_on_screen if rule else lambda *a: True):
                        trials = [task.build_atc_trial(
                            x_dim=w, aspect_ratio=h / w, speed_range=(400, 650), ttms_range=(140, 210),
                            mu_low_start=3, mu_high_start=7, doms_sd=.6) for _ in range(4000)]
                    n_cut = sum(cut_off(tr, layout.info_font) for tr in trials)
                    if rule:
                        self.assertEqual(n_cut, 0)
                    else:
                        self.assertGreater(n_cut, 0)     # the check above can fail

    def test_aircraft_reaching_the_counter_or_guide_cross_is_redrawn(self):
        random.seed(6)
        tr = task.build_atc_trial(x_dim=task.SCREEN_WIDTH, aspect_ratio=task.SCREEN_HEIGHT / task.SCREEN_WIDTH,
                                  speed_range=(400, 650), ttms_range=(140, 210), mu_low_start=3, mu_high_start=7,
                                  doms_sd=.6)
        for name in ("PROGRESS", "GUIDE", "TIMER"):
            x, y, w, h = tr.aois[name][:4]
            # 30 px below the region, rising 5 px/s: it arrives 6 s after onset.
            rising = dict(tr.aois, AC1=(x, y + h + 30, 100.0, 60.0, 0.0, -5.0))
            self.assertFalse(task.aois_separated(rising, 10.0), name)

    def test_constraint_keeps_doms_and_status_distribution(self):
        # DOMS / conflict status are drawn before the geometry: same RNG stream, same values.
        task.apply_block_settings(next(b for b in task.BLOCKS if b["name"] == "MANUAL"))
        out = {}
        for enforce in (True, False):
            random.seed(21)
            out[enforce] = [task.build_atc_trial(
                x_dim=task.SCREEN_WIDTH, aspect_ratio=task.SCREEN_HEIGHT / task.SCREEN_WIDTH,
                speed_range=(400, 650), ttms_range=(140, 210), mu_low_start=3, mu_high_start=7, doms_sd=.6,
                is_conflict_target=(i % 2 == 0), enforce_aoi_separation=enforce) for i in range(200)]
        a = [t.doms_nm for t in out[True]]
        b = [t.doms_nm for t in out[False]]
        self.assertEqual([t.conflict_status for t in out[True]], [t.conflict_status for t in out[False]])
        self.assertAlmostEqual(statistics.mean(a), statistics.mean(b), delta=.15)
        self.assertAlmostEqual(statistics.stdev(a), statistics.stdev(b), delta=.15)


class AutoResponder(FakeTiming):
    """FakeTiming that answers each trial ~150 ms after onset with a chosen policy."""

    def __init__(self, policy="truth", **kw):
        super().__init__(**kw)
        self.policy = policy
        self._answered = 0
        self._trial_count = 0

    def wait(self, s):
        self.t += float(s)

    def trial(self, keymap):
        self._trial_count += 1
        return super().trial(keymap)

    def draw(self, screen, font, info_font, trial, trial_idx, total_trials,
             elapsed, auto_delay, flash_on, aid_label_font, aid_font):
        super().draw(screen, font, info_font, trial, trial_idx, total_trials,
                     elapsed, auto_delay, flash_on, aid_label_font, aid_font)
        if self._answered < self._trial_count:
            self._answered = self._trial_count
            if self.policy == "aid" and trial.automation is not None:
                says_conflict = str(trial.automation).upper() == "CONFLICT"
            else:
                says_conflict = bool(trial.is_conflict)
            key = pygame.key.name(task.KEY_CONFLICT if says_conflict else task.KEY_NONCONFLICT).upper()
            self.events.append(rt.KeyEvent(key, True, self.t + .15, self.t + .2))
            self.events.append(rt.KeyEvent(key, False, self.t + .25, self.t + .3))


def harness_patches(stack, timing):
    def feedback(*a, **k):
        assert not timing.active
        onset = timing.t
        timing.t += .4
        return {"quit": False, "onset_s": onset}

    def fix(*a, **k):
        assert not timing.active
        onset = timing.t
        timing.t += .75
        return {"quit": False, "onset_s": onset}

    fake_time = types.SimpleNamespace(
        **{k: getattr(time, k) for k in dir(time) if not k.startswith("_")})
    fake_time.perf_counter = timing.now
    for name, value in (
        ("draw_response_frame", timing.draw), ("run_intertrial_screen", feedback),
        ("run_pretrial_fixation", fix),
        ("KEY_CONFLICT", pygame.K_d), ("KEY_NONCONFLICT", pygame.K_j),
        ("draw_blank_radar", lambda *a, **k: None),
        ("draw_aid_banner_top_center", lambda *a, **k: None),
        ("run_et_operator_screen", lambda *a, **k: "continue"),
        ("run_break_screen", lambda *a, **k: {"quit": False}),
        ("run_et_wait_screen", lambda *a, **k: {"quit": False}),
        ("time", fake_time),
    ):
        stack.enter_context(patch.object(task, name, value))
    stack.enter_context(patch.object(pygame.display, "flip", timing.flip))
    stack.enter_context(patch.object(pygame.event, "get", side_effect=lambda: []))
    stack.enter_context(patch.object(task, "PsychtoolboxKeyboard", return_value=timing))


def bare_app(timing, pid=5, pilot=True, tracker=None):
    app = task.ATCLabApp.__new__(task.ATCLabApp)
    app.timing = timing
    app.run_ts = "20270301_101500"
    app.has_pm_design = False
    app.args = argparse.Namespace(pm_prop=0.0, drt=False, trial_csv=None, pilot=pilot, block=None, part=None)
    app.drt_enabled = False
    app.pilot = pilot
    app.staircase = task.DomGapStaircase(on=False, target_acc=.8)
    app.doms_stats = {}
    app.calib_doms_params = {"mu_low_start": 3.0, "mu_high_start": 7.0,
                             "doms_sd_low": .5, "doms_sd_high": .5}
    app.participant_id = pid
    app.participant_tag = f"p{pid:03d}"
    app.counterbalance = None
    app.counterbalance = app._counterbalance_allocation()
    app.key_conflict_label, app.key_nonconf_label, app.key_pm_label = "D", "J", "9"
    app.screen = pygame.Surface((task.SCREEN_WIDTH, task.SCREEN_HEIGHT))
    app.clock = timing
    info, label, big, hud = task_fonts()
    app.font = hud
    app.info_font, app.aid_label_font, app.aid_font = info, label, big
    app.feedback_font = app.title_font = app.label_font = app.font_bold = hud
    task.configure_aoi_layout(info, label, big, hud)
    app.results, app.all_results = [], []
    app.postblock_slider_responses, app.all_postblock_slider_responses = [], []
    app.postblock_responses, app.all_postblock_responses = [], []
    app.block_schedule = []
    app.eyetracking_rows = []
    app._et_calibrated = False
    app._n_edfs = 0
    app.block_results = []
    app.used_callsigns = set()
    app.tracker = tracker or SimulatedTracker(timing.now, timing.wait, offset_ms=123456.0, seed=pid)
    return app


class BlockIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()

    def run_block(self, block_name, timing, pilot=True):
        """Part 1 of a block (block position 3)."""
        block = next(b for b in task.BLOCKS if b["name"] == block_name)
        app = bare_app(timing, pilot=pilot)
        with ExitStack() as stack:
            harness_patches(stack, timing)
            app._prepare_block(block, block_name)
            app.run_trials(n_trials=app._block_part_sizes(block)[0], block_name=block_name, block_idx=3, part=1)
        return app

    def test_pilot_blocks_rows_tracker_fields_and_csv(self):
        for block_name, n_correct in (("AUTOMATION1", 19), ("AUTOMATION2", 13), ("MANUAL", None)):
            timing = AutoResponder(policy="truth")
            app = self.run_block(block_name, timing)
            rows = app.results
            self.assertEqual(len(rows), 20)
            self.assertTrue(all(r["correct"] == 1 for r in rows))
            if n_correct is None:
                self.assertTrue(all("aid_correct" not in r and "aid_label" not in r for r in rows))
            else:
                self.assertEqual(sum(int(r["aid_correct"]) for r in rows), n_correct)
                self.assertTrue(all(r["followed_aid"] == r["aid_correct"] for r in rows))
                self.assertTrue(all(r["aid_accuracy_setting"] == task.AID_ACCURACY_BY_BLOCK[block_name]
                                    for r in rows))
            for i, r in enumerate(rows, 1):
                self.assertEqual(r["et_mode"], "simulated")
                self.assertEqual(r["et_trialid"], f"B3P1T{i}")
                self.assertEqual((r["block_idx"], r["part"], r["trial_idx"], r["block_trial_idx"]), (3, 1, i, i))
                self.assertEqual(r["et_n_msgs_in_window"], 1)
                self.assertGreaterEqual(r["et_msg_max_send_ms"], 0)
                self.assertAlmostEqual(r["et_onset_tracker_ms"],
                                       app.tracker.tracker_ms_at(r["stimulus_onset_s"]), delta=.1)  # drift since pair
                self.assertNotEqual(r["aoi_ac1_x"], "")
            self.assertEqual(app.tracker.window_violations, [])
            self.assertEqual(app.tracker.n_trials_recorded, 20)
            with tempfile.TemporaryDirectory() as td:
                with patch.object(task, "RESULTS_DIR", td):
                    app.base_with_participant = lambda: "p005_20270301_101500_PILOT"
                    path = app.save_results_csv(block_order=3, block_name=block_name, part=1)
                with open(path) as f:
                    restored = list(csv.DictReader(f))
                self.assertEqual(list(restored[0].keys()), task.ALL_RESULT_FIELDS)
                self.assertTrue(path.endswith(f"_b03_{block_name}_P1.csv"))

    def test_messages_and_trial_vars_per_trial(self):
        timing = AutoResponder(policy="aid")
        app = self.run_block("AUTOMATION2", timing)
        words = [line.split()[1] if line.split()[0].lstrip("-").isdigit() else line.split()[0]
                 for _, line in app.tracker.messages]
        self.assertEqual(words.count("TRIALID"), 20)
        for w in ("FIXATION_ONSET", "STIM_ONSET", "RESPONSE", "FEEDBACK_ONSET", "TRIAL_RESULT"):
            self.assertEqual(words.count(w), 20, w)
        tv = [line for _, line in app.tracker.messages if "TRIAL_VAR reliability" in line]
        self.assertTrue(all(line.endswith(" 0.65") for line in tv))
        ia = [line for _, line in app.tracker.messages if "IAREA RECTANGLE" in line]
        self.assertEqual(len(ia), 20 * len(task.AOI_NAMES))
        # STIM_ONSET is the only message between onset and the response
        for r in app.results:
            self.assertEqual(r["et_n_msgs_in_window"], 1)

    def test_full_size_aid_following_part(self):
        timing = AutoResponder(policy="aid")
        app = self.run_block("AUTOMATION1", timing, pilot=False)
        rows = app.results
        self.assertEqual(len(rows), 200)
        self.assertEqual(sum(int(r["aid_correct"]) for r in rows), 190)
        self.assertEqual(sum(r["correct"] for r in rows), 190)
        self.assertTrue(all(r["followed_aid"] == 1 for r in rows))
        for status in (0, 1):
            self.assertEqual(sum(1 for r in rows if r["is_conflict"] == status and r["aid_correct"] == 0), 5)

    def test_full_size_condition_has_exact_counts_in_every_part(self):
        """Both 200-trial parts of each condition, through _run_part (EDF, drift check, trials, CSV):
        exact counts within each part, so the 400-trial condition totals are exact too."""
        errors_per_status = {"MANUAL": None, "AUTOMATION1": 5, "AUTOMATION2": 35}
        for block_name, per_status in errors_per_status.items():
            block = next(b for b in task.BLOCKS if b["name"] == block_name)
            timing = AutoResponder(policy="truth")
            app = bare_app(timing, pilot=False)
            app._et_calibrated = True          # not the first recorded part: operator screen, then drift check
            with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
                harness_patches(stack, timing)
                stack.enter_context(patch.object(task, "RESULTS_DIR", td))
                app._prepare_block(block, block_name)
                sizes = app._block_part_sizes(block)
                for part in (1, 2):
                    app._run_part(block_name=block_name, block_order=2, part=part, sizes=sizes)
                names = sorted(p.name for p in Path(td).iterdir())
            rows = app.block_results
            self.assertEqual(len(rows), 400)
            self.assertEqual([r["block_trial_idx"] for r in rows], list(range(1, 401)))
            self.assertEqual([r["part"] for r in rows], [1] * 200 + [2] * 200)
            self.assertEqual([r["trial_idx"] for r in rows], list(range(1, 201)) * 2)
            for part in (1, 2):
                pr = [r for r in rows if r["part"] == part]
                self.assertEqual(sum(r["is_conflict"] for r in pr), 100, (block_name, part))
                if per_status is not None:
                    for status in (0, 1):
                        self.assertEqual(sum(1 for r in pr if r["is_conflict"] == status and r["aid_correct"] == 0),
                                         per_status, (block_name, part, status))
                self.assertEqual(len({r["edf_file"] for r in pr}), 1)
            self.assertNotEqual(rows[0]["edf_file"], rows[-1]["edf_file"])
            self.assertEqual(len({r["et_trialid"] for r in rows}), 400)
            self.assertEqual([(r["block"], r["part"]) for r in app.eyetracking_rows], [(block_name, 1), (block_name, 2)])
            self.assertEqual([r["drift_check_status"] for r in app.eyetracking_rows], ["ok", "ok"])
            for part in (1, 2):
                self.assertIn(f"results_p005_20270301_101500_b02_{block_name}_P{part}.csv", names)
                self.assertTrue(any(n.endswith(f"_b02_{block_name}_P{part}.asc") for n in names))

    def test_calibration_trials_are_not_eye_tracked(self):
        timing = AutoResponder(policy="truth")
        block = next(b for b in task.BLOCKS if b["name"] == "CALIBRATION")
        app = bare_app(timing, pilot=True)
        app.staircase = task.DomGapStaircase(on=True, target_acc=.8)
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            harness_patches(stack, timing)
            stack.enter_context(patch.object(task, "RESULTS_DIR", td))
            app._prepare_block(block, "CALIBRATION")
            app._run_part(block_name="CALIBRATION", block_order=1, part=1, sizes=app._block_part_sizes(block))
            names = sorted(p.name for p in Path(td).iterdir())
        self.assertEqual(len(app.block_results), 40)
        for r in app.block_results:
            self.assertEqual(r["et_mode"], "none")
            for k in ("edf_file", "et_trialid", "et_clock_getsecs_s", "et_clock_tracker_ms", "et_clock_gap_ms",
                      "et_onset_tracker_ms", "et_msg_max_send_ms", "et_n_msgs_in_window"):
                self.assertEqual(r[k], "", k)
            self.assertEqual((r["part"], r["block_trial_idx"]), (1, r["trial_idx"]))
        self.assertEqual(app.tracker.messages, [])          # nothing sent to the (simulated) tracker
        self.assertEqual(app.tracker.blocking_log, [])      # no EDF, set-up, drift check or recording
        self.assertEqual(app.eyetracking_rows, [])
        self.assertEqual(names, ["results_p005_20270301_101500_PILOT_b01_CALIBRATION.csv"])


class FlowTracker(SimulatedTracker):
    """Simulated tracker that also logs its set-up calls into the shared flow log (no ASC files)."""

    def __init__(self, log, timing):
        super().__init__(timing.now, timing.wait, offset_ms=1000.0, write_asc=False)
        self.log = log
        self.hosts = []

    def open_session(self, *a, **k):
        self.log.append(("connect",))
        return super().open_session(*a, **k)

    def open_block_file(self, host_name, local_path, preamble=""):
        self.hosts.append(host_name)
        self.log.append(("edf_open", re.search(r"_(b\d\d_[A-Z0-9_]+\.edf)$", Path(local_path).name).group(1)))
        return super().open_block_file(host_name, local_path, preamble)

    def calibrate(self):
        self.log.append(("calibrate",))
        return super().calibrate()

    def drift_check(self, x, y):
        self.log.append(("drift",))
        return super().drift_check(x, y)

    def close_and_transfer(self):
        self.log.append(("edf_close",))
        return super().close_and_transfer()


class SessionFlowTests(unittest.TestCase):
    """ATCLabApp.run() with every screen logged and trials faked (real schedules, real run_trials):
    the order of screens, parts and tracker set-up for every counterbalance row, and for
    single-block and single-part runs."""

    @classmethod
    def setUpClass(cls):
        pygame.init()

    def run_flow(self, pid, *, pilot, block=None, part=None, make_tracker=FlowTracker, wait_quit=False,
                 operator="continue"):
        log = []
        timing = AutoResponder(policy="truth")
        app = bare_app(timing, pid=pid, pilot=pilot)
        app.counterbalance = None
        app.participant_id = None
        app.args.block, app.args.part = block, part
        app.tracker = make_tracker(log, timing)

        def fake_build(**kw):
            aid = kw.get("aid_correct")
            conf = bool(kw["is_conflict_target"])
            return types.SimpleNamespace(is_conflict=conf, aoi_rejections=0, aid_correct=aid,
                                         automation=None if aid is None else task.automation_label_for(conf, aid))

        def fake_run_trial(**kw):
            tr, ctx, tracker = kw["trial"], kw["et_context"], kw["tracker"]
            log.append(("trial", ctx["block"], ctx["part"], kw["trial_idx"] + 1, kw["total_trials"], tracker.mode))
            tracker.message(f"TRIALID {ctx['trialid']}")
            return {"trial_idx": kw["trial_idx"] + 1, "correct": 1, "is_conflict": int(tr.is_conflict),
                    "aid_correct": "" if tr.aid_correct is None else int(tr.aid_correct), "et_mode": tracker.mode,
                    "edf_file": tracker.edf_file_for_rows(),
                    "et_trialid": ctx["trialid"] if tracker.mode != "none" else ""}

        def logger(event, ret=None, with_name=False):
            def f(*a, **k):
                name = k.get("block_name") if "block_name" in k else (a[3] if len(a) > 3 else None)
                log.append((event, name) if with_name else (event,))
                return ret() if callable(ret) else ret
            return f

        item = lambda: [{"slider_idx": 1, "slider_key": "k", "question": "q", "response": 50,
                         "scale_min": 0, "scale_max": 100}]
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            harness_patches(stack, timing)
            for name, value in (
                ("RESULTS_DIR", td),
                ("run_participant_number_screen", lambda *a, **k: {"participant": pid}),
                ("build_atc_trial", fake_build),
                ("run_trial", fake_run_trial),
                ("run_preblock_screen", logger("preblock", {"quit": False}, with_name=True)),
                ("run_break_screen", logger("break", {"quit": False})),
                ("run_et_operator_screen", logger("operator", operator)),
                ("run_et_wait_screen", logger("et_wait", {"quit": wait_quit})),
                ("show_block_feedback", logger("feedback", None, with_name=True)),
                ("run_postblock_slider_questions", logger("sliders", item, with_name=True)),
                ("run_questionnaire_intro_screen", logger("trust_intro", {"quit": False})),
                ("run_postblock_questionnaire", logger("trust", item)),
                ("run_endblock_screen", logger("endblock", {"quit": False}, with_name=True)),
                ("run_experiment_complete_screen", logger("end")),
            ):
                stack.enter_context(patch.object(task, name, value))
            stack.enter_context(patch.object(task.ATCLabApp, "show_instructions",
                                             lambda self: log.append(("reminder",))))
            stack.enter_context(patch.object(task.ATCLabApp, "show_block_instructions",
                                             lambda self, name: log.append(("block_instr", name)) or {"quit": False}))
            stack.enter_context(patch.object(pygame, "quit", lambda: None))
            app.run()
            files = sorted(p.name for p in Path(td).iterdir())
        # Collapse each run of trial events into ("trials", block, part, n, mode), checking the counter.
        flow = []
        for ev in log:
            if ev[0] != "trial":
                flow.append(ev)
                continue
            _, b, part_no, i, total, mode = ev
            if flow and flow[-1][0] == "trials" and flow[-1][1:3] == (b, part_no):
                flow[-1] = ("trials", b, part_no, flow[-1][3] + 1, mode)
            else:
                flow.append(("trials", b, part_no, 1, mode))
            self.assertEqual((i, total), (flow[-1][3], total))     # "Trial i/total" counts within the part
        return app, flow, files

    @staticmethod
    def block_events(name, k, sizes, parts, *, first_recorded):
        """Expected events for one block at position k; returns (events, first_recorded after it)."""
        ev = [("reminder",), ("block_instr", name), ("preblock", name)]
        tracked = task.block_is_eye_tracked(name)
        for j, part in enumerate(parts):
            if j > 0:
                ev.append(("break",))
            if tracked:
                tag = f"_P{part}" if len(sizes) > 1 else ""
                ev += [("et_wait",)] if first_recorded else []
                ev += [("edf_open", f"b{k:02d}_{name}{tag}.edf"),
                       ("calibrate",) if first_recorded else ("operator",), ("drift",)]
                first_recorded = False
            ev.append(("trials", name, part, sizes[part - 1], "simulated" if tracked else "none"))
            if tracked:
                ev.append(("edf_close",))
        if parts[-1] == len(sizes):
            ev += [("feedback", name), ("sliders", name)]
            if task.AID_ACCURACY_BY_BLOCK.get(name):
                ev += [("trust_intro",), ("trust",)]
        return ev, first_recorded

    def test_every_order_parts_back_to_back_and_first_setup_at_first_condition(self):
        blocks = {b["name"]: b for b in task.BLOCKS}
        for pilot in (False, True):
            for pid in range(1, 13):
                with self.subTest(pid=pid, pilot=pilot):
                    app, flow, files = self.run_flow(pid, pilot=pilot)
                    order = ["CALIBRATION", *task.counterbalance_allocation_for_participant(pid)["block_order"]]
                    expected, first = [("connect",)], True
                    for k, name in enumerate(order, 1):
                        sizes = task.block_part_sizes(blocks[name], pilot=pilot)
                        ev, first = self.block_events(name, k, sizes, list(range(1, len(sizes) + 1)),
                                                      first_recorded=first)
                        expected += ev
                    expected.append(("end",))
                    self.assertEqual(flow, expected)
                    # Nothing reaches the tracker before CALIBRATION is over; the first set-up is part 1
                    # of the first condition.
                    first_edf = flow.index(next(e for e in flow if e[0] == "edf_open"))
                    self.assertEqual(flow[first_edf], ("edf_open", f"b02_{order[1]}_P1.edf"))
                    self.assertEqual(flow[first_edf + 1], ("calibrate",))
                    self.assertEqual(flow.count(("calibrate",)), 1)
                    # The "wait for the experimenter" screen: once, after the pre-block screen and
                    # right before the first set-up (and its EDF).
                    self.assertEqual(flow.count(("et_wait",)), 1)
                    self.assertEqual(flow[first_edf - 2:first_edf], [("preblock", order[1]), ("et_wait",)])
                    self.assertLess(flow.index(("trials", "CALIBRATION", 1, 40 if pilot else 300, "none")), first_edf)
                    self.assertFalse(any(line.startswith("TRIALID B1") for _, line in app.tracker.messages))
                    self.assertEqual(len(app.tracker.hosts), 6)
                    self.assertEqual(len(set(app.tracker.hosts)), 6)
                    self.assertEqual([h[0] for h in app.tracker.hosts], list("ABCDEF"))
                    rows = app.all_results
                    self.assertEqual([(r["block"], r["part"]) for r in rows],
                                     [(b, p) for b in order for p, n in
                                      enumerate(task.block_part_sizes(blocks[b], pilot=pilot), 1) for _ in range(n)])
                    for b in order:
                        br = [r for r in rows if r["block"] == b]
                        self.assertEqual([r["block_trial_idx"] for r in br], list(range(1, len(br) + 1)))
                        for p in {r["part"] for r in br}:
                            pr = [r for r in br if r["part"] == p]
                            self.assertEqual(sum(r["is_conflict"] for r in pr), len(pr) // 2)
                            acc = task.AID_ACCURACY_BY_BLOCK.get(b)
                            if acc and not pilot:      # exact per part: 5 + 5 (95%) or 35 + 35 (65%) aid errors
                                for status in (0, 1):
                                    self.assertEqual(sum(1 for r in pr if r["is_conflict"] == status
                                                         and r["aid_correct"] == 0), {.95: 5, .65: 35}[acc])
                    self.assertTrue(any(f.endswith("_b00_ALL.csv") for f in files))
                    self.assertEqual(sum(f.endswith(("_P1.csv", "_P2.csv")) for f in files), 6)

    def test_single_block_and_single_part_runs(self):
        blocks = {b["name"]: b for b in task.BLOCKS}
        cases = (("AUTOMATION1", None, [1, 2]), ("AUTOMATION1", 2, [2]), ("MANUAL", 1, [1]),
                 ("CALIBRATION", None, [1]))
        for name, part, parts in cases:
            with self.subTest(block=name, part=part):
                app, flow, files = self.run_flow(3, pilot=True, block=name, part=part)
                sizes = task.block_part_sizes(blocks[name], pilot=True)
                ev, _ = self.block_events(name, 1, sizes, parts, first_recorded=True)
                expected = ([("connect",)] if task.block_is_eye_tracked(name) else []) + ev + [("end",)]
                self.assertEqual(flow, expected)
                self.assertFalse(any(f.endswith("_b00_ALL.csv") for f in files))
                rows = app.all_results
                offset = sum(sizes[:parts[0] - 1])
                self.assertEqual([r["block_trial_idx"] for r in rows],
                                 list(range(offset + 1, offset + sum(sizes[p - 1] for p in parts) + 1)))
                self.assertEqual({r["block_idx"] for r in rows}, {1})
                self.assertEqual(flow.count(("et_wait",)), int(task.block_is_eye_tracked(name)))

    def test_no_wait_screen_without_a_tracker(self):
        for block in (None, "MANUAL"):
            app, flow, files = self.run_flow(3, pilot=True, block=block,
                                             make_tracker=lambda log, timing: NullTracker(timing.now, timing.wait))
            self.assertNotIn(("et_wait",), flow)
            self.assertNotIn(("operator",), flow)
            self.assertEqual({r["et_mode"] for r in app.all_results}, {"none"})
            self.assertEqual(flow[-1], ("end",))

    def test_quitting_the_wait_screen_ends_the_session_without_an_edf(self):
        app, flow, files = self.run_flow(3, pilot=True, wait_quit=True)
        self.assertEqual(flow[-1], ("et_wait",))
        for event in ("calibrate", "edf_open", "end"):
            self.assertNotIn(event, [e[0] for e in flow])
        self.assertFalse(app.tracker.session_open)
        self.assertEqual({r["block"] for r in app.all_results}, {"CALIBRATION"})
        self.assertTrue(any(f.endswith("_b01_CALIBRATION.csv") for f in files))   # the staircase is kept

    def test_quitting_the_operator_screen_ends_the_session_and_keeps_finished_parts(self):
        choices = iter(["continue", "quit"])          # part 2 of the first condition, then the second condition
        app, flow, files = self.run_flow(3, pilot=True, operator=lambda: next(choices))
        first, second = task.counterbalance_allocation_for_participant(3)["block_order"][:2]
        self.assertEqual(flow[-1], ("operator",))
        self.assertEqual(flow.count(("drift",)), 2)   # none after the quit
        self.assertFalse(app.tracker.session_open)
        self.assertEqual({(r["block"], r["part"]) for r in app.all_results},
                         {("CALIBRATION", 1), (first, 1), (first, 2)})
        for part in (1, 2):
            self.assertTrue(any(f.endswith(f"_b02_{first}_P{part}.csv") for f in files))
        self.assertFalse(any(second in f for f in files))
        self.assertEqual([(r["block"], r["part"]) for r in app.eyetracking_rows], [(first, 1), (first, 2)])

    def test_invalid_part_requests_stop_before_anything_runs(self):
        for block, part in ((None, 1), ("CALIBRATION", 1), ("MANUAL", 3), ("MANUAL", 0)):
            with self.subTest(block=block, part=part):
                with self.assertRaises(SystemExit) as cm:
                    self.run_flow(3, pilot=True, block=block, part=part)
                self.assertIn("--part", str(cm.exception))


class WaitScreenTests(unittest.TestCase):
    """The real run_et_wait_screen on the real pygame event queue (dummy driver)."""

    def setUp(self):
        pygame.init()
        self.screen = pygame.display.set_mode((1280, 720))
        self.font = pygame.font.Font(FONT, 24)
        pygame.event.clear()

    def show(self, *frames, queued=()):
        """Run the screen; frames[k] = keys pressed during frame k. Returns (result, frames shown).
        Raises TimeoutError if it is still showing after the last frame."""
        def press(key):
            key, mod = key if isinstance(key, tuple) else (key, 0)
            pygame.event.post(pygame.event.Event(pygame.KEYDOWN, key=key, mod=mod, unicode=""))
        for key in queued:
            press(key)
        shown = []

        def tick(_fps):
            if len(shown) >= len(frames):
                raise TimeoutError
            for key in frames[len(shown)]:
                press(key)
            shown.append(1)
        return task.run_et_wait_screen(self.screen, types.SimpleNamespace(tick=tick), self.font), len(shown)

    def test_text(self):
        self.assertEqual(task.ET_WAIT_LINES, (
            "Eye tracking", "",
            "Please let the experimenter know you are ready to move to the chin rest.", "",
            "Experimenter: press ENTER to start the camera set-up."))

    def test_only_enter_continues(self):
        others = [pygame.K_d, pygame.K_j, pygame.K_SPACE, pygame.K_c, pygame.K_ESCAPE, pygame.K_q, pygame.K_9]
        for enter in (pygame.K_RETURN, pygame.K_KP_ENTER):
            result, n = self.show(*[[k] for k in others], [], [enter])
            self.assertEqual((result, n), ({"quit": False}, len(others) + 2))
        for key in others:
            with self.subTest(pygame.key.name(key)), self.assertRaises(TimeoutError):
                self.show([key], [key], [])

    def test_key_presses_from_the_previous_screen_are_dropped(self):
        with self.assertRaises(TimeoutError):
            self.show([], [], queued=[pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_d])
        result, n = self.show([], [pygame.K_RETURN], queued=[pygame.K_RETURN])
        self.assertEqual((result, n), ({"quit": False}, 2))

    def test_hard_quit(self):
        self.assertEqual(self.show([(pygame.K_q, pygame.KMOD_LALT)]), ({"quit": True}, 1))


class OperatorScreenTests(unittest.TestCase):
    """The real run_et_operator_screen on the real pygame event queue (dummy driver)."""

    def test_keys(self):
        pygame.init()
        screen = pygame.display.set_mode((1280, 720))
        font = pygame.font.Font(FONT, 24)

        def tick(_fps, calls=[]):
            calls.append(1)
            if len(calls) > 50:
                raise TimeoutError
        for key, mod, expected in ((pygame.K_q, pygame.KMOD_LALT, "quit"), (pygame.K_c, 0, "recalibrate"),
                                   (pygame.K_RETURN, 0, "continue"), (pygame.K_KP_ENTER, 0, "continue"),
                                   (pygame.K_SPACE, 0, "continue")):
            with self.subTest(expected, key=pygame.key.name(key)):
                pygame.event.clear()
                for k, m in ((pygame.K_q, 0), (pygame.K_d, 0), (key, mod)):      # plain Q and D do nothing
                    pygame.event.post(pygame.event.Event(pygame.KEYDOWN, key=k, mod=m, unicode=""))
                self.assertEqual(task.run_et_operator_screen(screen, types.SimpleNamespace(tick=tick), font,
                                                             "MANUAL"), expected)


@unittest.skipUnless(importlib.util.find_spec("pylink"), "SR Research pylink not installed in this Python")
class PylinkDummySessionTests(unittest.TestCase):
    """A whole pilot session through the real pylink in dummy mode (pylink.EyeLink(None); no Host PC):
    the calls that reach pylink, in order."""

    def test_pilot_session_call_order(self):
        import pylink
        import simulate_sessions as sim_mod
        calls = []

        class Recorder:
            """The real dummy EyeLink, logging every call."""
            def __init__(self, el):
                self._el = el

            def __getattr__(self, name):
                fn = getattr(self._el, name)

                def call(*a):
                    calls.append((name, *a))
                    return fn(*a)
                return call

        class Module:
            """pylink with EyeLink() recorded; everything else is the real module."""
            EyeLink = staticmethod(lambda *a: Recorder(pylink.EyeLink(*a)))

            def __getattr__(self, name):
                return getattr(pylink, name)

        with tempfile.TemporaryDirectory() as td:
            truth, rows, _, tracker = sim_mod.run_participant(
                6, td, pilot=True, seed=11, stub_draw=True, eyetracker="dummy",
                make_tracker=lambda sim: PylinkTracker("dummy", clock_fn=sim.now, wait_fn=sim.wait,
                                                       pylink_module=Module()))
            with next(Path(td).glob("*_EYETRACKING.csv")).open(newline="") as f:
                et = list(csv.DictReader(f))
            dest = Path(td) / "collated"
            if shutil.which("Rscript"):
                for script, args in (("collate_data.R", [td, str(dest), "--include-pilot"]),
                                     ("tests/validate_collated_data.R",
                                      [str(dest), "--allow-dummy-display", "--expect-pilot"])):
                    run = subprocess.run(["Rscript", str(ROOT / script), *args], cwd=str(ROOT),
                                         capture_output=True, text=True, timeout=300)
                    self.assertEqual(run.returncode, 0, run.stdout[-3000:] + run.stderr[-2000:])
        self.assertEqual(sim_mod.compare_rows(truth, rows)[0], [])
        order = list(task.counterbalance_allocation_for_participant(6)["block_order"])
        parts = [(b, p) for b in order for p in (1, 2)]

        # Task-level order: screens and tracker set-up around each part.
        flow = [e[:3] for e in tracker.flow if e[0] != "part_end"]
        expected = [("part", "CALIBRATION", 1)]
        for k, (b, p) in enumerate(parts):
            if p == 2:
                expected.append(("break", b, 1))
            expected += [("part", b, p), ("et_wait" if k == 0 else "operator", b, p)]
        self.assertEqual(flow, expected)
        per_part = ["open_block_file"] + ["start_recording", "stop_recording"] * 20 + ["close_and_transfer"]
        self.assertEqual([n for n, _, _ in tracker.blocking_log],
                         ["open_session", "open_block_file", "calibrate", *per_part[1:], *per_part * 5,
                          "close_session"])
        self.assertEqual(tracker.window_violations, [])

        # What reached pylink: nothing recorded or messaged before the first condition's EDF.
        names = [c[0] for c in calls]
        first_edf = names.index("openDataFile")
        before = [c for c in calls[:first_edf] if c[0] in ("sendMessage", "startRecording", "doTrackerSetup")]
        self.assertEqual([c[1].split()[0] for c in before], ["DISPLAY_COORDS"])      # the connection's set-up
        edf = [c for c in calls if c[0] in ("openDataFile", "closeDataFile", "receiveDataFile")]
        hosts = [r["edf_host_name"] for r in et]
        self.assertEqual([c[0] for c in edf], ["openDataFile", "closeDataFile", "receiveDataFile"] * 6)
        self.assertEqual([c[1] for c in edf if c[0] == "openDataFile"], hosts)
        self.assertEqual(len(set(hosts)), 6)
        starts = [c[1] for c in calls if c[0] == "sendMessage" and c[1].startswith("BLOCK_START")]
        self.assertEqual(starts, [f"BLOCK_START {b} {order.index(b) + 2} PART {p}" for b, p in parts])
        self.assertEqual((names.count("startRecording"), names.count("stopRecording")), (120, 120))
        self.assertEqual(names[-1], "close")

        # Files: six tracker rows in order, none for CALIBRATION; rows say dummy / none.
        self.assertEqual([(r["block"], int(r["part"])) for r in et], parts)
        self.assertEqual({(r["drift_check_status"], r["edf_transfer_status"]) for r in et},
                         {("dummy", "dummy_no_file")})
        self.assertEqual({(r["block"] == "CALIBRATION", r["et_mode"]) for r in rows},
                         {(True, "none"), (False, "dummy")})


class SessionIntegrationTests(unittest.TestCase):
    """Whole pilot session through ATCLabApp.run() with screens stubbed out."""

    @classmethod
    def setUpClass(cls):
        pygame.init()

    def run_session(self, td, pid=6):
        timing = AutoResponder(policy="truth")
        app = bare_app(timing, pid=pid, pilot=True)
        app.counterbalance = None
        app.participant_id = None
        app.staircase = task.DomGapStaircase(on=True, target_acc=.8)
        app.calib_doms_params = None
        slider = lambda *a, **k: [{"slider_idx": 1, "slider_key": "perc_self_correct",
                                   "question": "q", "response": 70, "scale_min": 0, "scale_max": 100}]
        likert = lambda *a, **k: [{"item_idx": 1, "question": "q", "response": 4}]
        with ExitStack() as stack:
            harness_patches(stack, timing)
            for name, value in (
                ("RESULTS_DIR", td),
                ("run_participant_number_screen", lambda *a, **k: {"participant": pid}),
                ("run_preblock_screen", lambda *a, **k: {"quit": False}),
                ("run_endblock_screen", lambda *a, **k: {"quit": False}),
                ("show_block_feedback", lambda *a, **k: None),
                ("run_postblock_slider_questions", slider),
                ("run_questionnaire_intro_screen", lambda *a, **k: {"quit": False}),
                ("run_postblock_questionnaire", likert),
                ("run_experiment_complete_screen", lambda *a, **k: None),
            ):
                stack.enter_context(patch.object(task, name, value))
            stack.enter_context(patch.object(task.ATCLabApp, "show_instructions", lambda self: None))
            stack.enter_context(patch.object(task.ATCLabApp, "show_block_instructions",
                                             lambda self, name: {"quit": False}))
            stack.enter_context(patch.object(pygame, "quit", lambda: None))
            app.run()
        return app

    def test_pilot_session_outputs_eyetracking_and_collation(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "output"
            out.mkdir()
            app = self.run_session(str(out), pid=6)
            alloc = task.counterbalance_allocation_for_participant(6)
            blocks = [r["block"] for r in app.all_results]
            expected_order = ["CALIBRATION"] + list(alloc["block_order"])
            self.assertEqual(list(dict.fromkeys(blocks)), expected_order)
            self.assertEqual(blocks.count("CALIBRATION"), 40)
            self.assertTrue(all(blocks.count(b) == 40 for b in task.MAIN_BLOCK_NAMES))
            parts = [(r["block"], r["part"]) for r in app.all_results]
            expected_parts = [("CALIBRATION", 1)] + [(b, p) for b in alloc["block_order"] for p in (1, 2)]
            self.assertEqual(list(dict.fromkeys(parts)), expected_parts)     # back to back, in order
            self.assertFalse(app.tracker.session_open)
            names = sorted(p.name for p in out.iterdir())
            self.assertTrue(all("_PILOT_" in n for n in names))
            self.assertTrue(any(n.endswith("_b01_CALIBRATION.csv") for n in names))
            self.assertFalse(any("CALIBRATION" in n and n.endswith((".asc", ".edf")) for n in names))
            for i, b in enumerate(expected_order[1:], 2):
                for part in (1, 2):
                    self.assertTrue(any(n.endswith(f"_b{i:02d}_{b}_P{part}.csv") for n in names), (b, part))
                    self.assertTrue(any(n.endswith(f"_b{i:02d}_{b}_P{part}.asc") for n in names), (b, part))
            self.assertFalse(any("CONFIDENCE" in n for n in names))
            with open(next(out.glob("*_EYETRACKING.csv"))) as f:
                et = list(csv.DictReader(f))
            self.assertEqual([(r["block"], int(r["part"])) for r in et], expected_parts[1:])
            self.assertEqual({r["edf_transfer_status"] for r in et}, {"simulated_asc"})
            self.assertEqual([r["calibration_done"] for r in et], ["1", "0", "0", "0", "0", "0"])
            self.assertEqual({r["drift_check_status"] for r in et}, {"ok"})
            self.assertEqual(len({r["edf_host_name"] for r in et}), 6)
            self.assertTrue(all(len(r["edf_host_name"]) == 8 for r in et))
            self.assertEqual({r["blocking_calls_in_window"] for r in et}, {"0"})
            with open(next(out.glob("*_b00_ALL.csv"))) as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 160)
            self.assertTrue(all(r["block_order"] == alloc["block_order_str"] for r in rows))
            tracked = [r for r in rows if r["block"] != "CALIBRATION"]
            self.assertEqual(len({r["et_trialid"] for r in tracked}), 120)
            self.assertTrue(all(r["et_mode"] == "none" and r["edf_file"] == r["et_trialid"] == ""
                                for r in rows if r["block"] == "CALIBRATION"))
            trialids = [line.split()[1] for _, line in app.tracker.messages if line.startswith("TRIALID")]
            self.assertEqual(trialids, [r["et_trialid"] for r in tracked])
            self.assertFalse(any(t.startswith("B1") for t in trialids))

            if not shutil.which("Rscript"):
                self.skipTest("Rscript required for collation")
            dest = Path(td) / "data_default"
            run = subprocess.run([shutil.which("Rscript"), str(ROOT / "collate_data.R"), str(out), str(dest)],
                                 cwd=td, capture_output=True, text=True, timeout=120)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("--include-pilot", run.stderr)
            self.assertFalse((dest / "data_eye_tracking.csv").exists())
            dest = Path(td) / "data_pilot"
            run = subprocess.run([shutil.which("Rscript"), str(ROOT / "collate_data.R"), str(out), str(dest),
                                  "--include-pilot"], cwd=td, capture_output=True, text=True, timeout=120)
            self.assertEqual(run.returncode, 0, run.stderr[-4000:])
            with (dest / "data_eye_tracking.csv").open() as f:
                coll = list(csv.DictReader(f))
            self.assertEqual(len(coll), 160)
            for col in ("part", "block_trial_idx", "et_mode", "edf_file", "et_onset_tracker_ms",
                        "et_msg_max_send_ms", "px_per_deg", "aoi_ac1_vx", "aoi_aid_w", "followed_aid",
                        "counterbalance_row"):
                self.assertIn(col, coll[0])
            self.assertEqual([int(r["global_trial"]) for r in coll], list(range(1, 161)))
            with (dest / "data_eye_tracking_tracker_blocks.csv").open() as f:
                self.assertEqual(len(list(csv.DictReader(f))), 6)
            with (dest / "data_eye_tracking_postblock_all.csv").open() as f:
                post = [r["block"] for r in csv.DictReader(f)]
            self.assertEqual(set(post), {"AUTOMATION1", "AUTOMATION2"})
            self.assertEqual(post.count("AUTOMATION1"), 1)       # once per block, after part 2 (stub: one item)


if __name__ == "__main__":
    unittest.main()
