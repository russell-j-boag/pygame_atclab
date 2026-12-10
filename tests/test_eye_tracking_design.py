"""Eye-tracking ATC design: exact schedules, counterbalancing (original allocation),
pilot scaling, AOI-constrained trial geometry, and block/session integration with
a fake timing backend and the simulated eye tracker.

No native input, no real windows (SDL dummy driver) and no study outputs are
touched (all writes go to temp dirs).
"""

from contextlib import ExitStack
import argparse
import csv
import importlib.util
import itertools
import os
from pathlib import Path
import random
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
from eyetracker import SimulatedTracker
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
        self.assertFalse(any("confidence" in f for f in task.ALL_RESULT_FIELDS))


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
        self.assertEqual([app._block_n_trials(b) for b in task.BLOCKS], [40, 20, 20, 20])
        app.pilot = False
        self.assertEqual([app._block_n_trials(b) for b in task.BLOCKS], [300, 200, 200, 200])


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
    app.args = argparse.Namespace(pm_prop=0.0, drt=False, trial_csv=None, pilot=pilot, block=None)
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
    app.used_callsigns = set()
    app.tracker = tracker or SimulatedTracker(timing.now, timing.wait, offset_ms=123456.0, seed=pid)
    return app


class BlockIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()

    def run_block(self, block_name, timing, pilot=True):
        block = next(b for b in task.BLOCKS if b["name"] == block_name)
        app = bare_app(timing, pilot=pilot)
        with ExitStack() as stack:
            harness_patches(stack, timing)
            app._prepare_block(block, block_name)
            app.run_trials(n_trials=app._block_n_trials(block), block_name=block_name, block_idx=3)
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
                self.assertEqual(r["et_trialid"], f"B3T{i}")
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
                    path = app.save_results_csv(block_order=3, block_name=block_name)
                with open(path) as f:
                    restored = list(csv.DictReader(f))
                self.assertEqual(list(restored[0].keys()), task.ALL_RESULT_FIELDS)
                self.assertTrue(path.endswith(f"_b03_{block_name}.csv"))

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

    def test_full_size_aid_following_block(self):
        timing = AutoResponder(policy="aid")
        app = self.run_block("AUTOMATION1", timing, pilot=False)
        rows = app.results
        self.assertEqual(len(rows), 200)
        self.assertEqual(sum(int(r["aid_correct"]) for r in rows), 190)
        self.assertEqual(sum(r["correct"] for r in rows), 190)
        self.assertTrue(all(r["followed_aid"] == 1 for r in rows))
        for status in (0, 1):
            self.assertEqual(sum(1 for r in rows if r["is_conflict"] == status and r["aid_correct"] == 0), 5)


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
            self.assertTrue(all(blocks.count(b) == 20 for b in task.MAIN_BLOCK_NAMES))
            self.assertFalse(app.tracker.session_open)
            names = sorted(p.name for p in out.iterdir())
            self.assertTrue(all("_PILOT_" in n for n in names))
            for i, b in enumerate(expected_order, 1):
                self.assertTrue(any(n.endswith(f"_b{i:02d}_{b}.csv") for n in names), b)
                self.assertTrue(any(n.endswith(f"_b{i:02d}_{b}.asc") for n in names), b)
            self.assertFalse(any("CONFIDENCE" in n for n in names))
            with open(next(out.glob("*_EYETRACKING.csv"))) as f:
                et = list(csv.DictReader(f))
            self.assertEqual([r["block"] for r in et], expected_order)
            self.assertEqual({r["edf_transfer_status"] for r in et}, {"simulated_asc"})
            self.assertEqual([r["calibration_done"] for r in et], ["1", "0", "0", "0"])
            self.assertEqual(len({r["edf_host_name"] for r in et}), 4)
            self.assertTrue(all(len(r["edf_host_name"]) <= 8 for r in et))
            self.assertEqual({r["blocking_calls_in_window"] for r in et}, {"0"})
            with open(next(out.glob("*_b00_ALL.csv"))) as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 100)
            self.assertTrue(all(r["block_order"] == alloc["block_order_str"] for r in rows))
            self.assertEqual(len({r["et_trialid"] for r in rows}), 100)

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
            self.assertEqual(len(coll), 100)
            for col in ("et_mode", "edf_file", "et_onset_tracker_ms", "et_msg_max_send_ms", "px_per_deg",
                        "aoi_ac1_vx", "aoi_aid_w", "followed_aid", "counterbalance_row"):
                self.assertIn(col, coll[0])
            with (dest / "data_eye_tracking_tracker_blocks.csv").open() as f:
                self.assertEqual(len(list(csv.DictReader(f))), 4)
            with (dest / "data_eye_tracking_postblock_all.csv").open() as f:
                self.assertEqual({r["block"] for r in csv.DictReader(f)}, {"AUTOMATION1", "AUTOMATION2"})


if __name__ == "__main__":
    unittest.main()
