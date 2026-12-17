"""Aid-confidence design: schedules, confidence statistics, counterbalancing,
pilot scaling, and block/session integration with a fake timing backend.

No native input and no study outputs are touched (all writes go to temp dirs).
"""

from contextlib import ExitStack
import argparse
import csv
import dataclasses
import itertools
import math
import os
from pathlib import Path
import random
import shutil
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
from test_response_timing import FakeTiming


CONDITIONS = ("aligned", "over")


def stats_for(schedule):
    return task.confidence_schedule_stats(
        [t["aid_confidence"] for t in schedule],
        [bool(t["aid_correct"]) for t in schedule],
    )


class ScheduleTests(unittest.TestCase):
    def test_exact_counts_full_and_pilot_blocks(self):
        rng = random.Random(11)
        for n, n_correct in ((400, 320), (20, 16)):
            for cond in ("none",) + CONDITIONS:
                for _ in range(25):
                    sched = task.build_block_schedule(
                        n, automation_on=True, aid_acc=.8, confidence_condition=cond, rng=rng)
                    self.assertEqual(len(sched), n)
                    self.assertEqual(sum(t["aid_correct"] for t in sched), n_correct)
                    n_conf = sum(t["is_conflict_target"] for t in sched)
                    self.assertIn(n_conf, (n // 2, n - n // 2))
                    # Aid errors split across conflict / non-conflict in proportion to class size.
                    inc_conf = sum(1 for t in sched if t["is_conflict_target"] and not t["aid_correct"])
                    inc_non = sum(1 for t in sched if not t["is_conflict_target"] and not t["aid_correct"])
                    self.assertEqual(inc_conf + inc_non, n - n_correct)
                    self.assertEqual(inc_conf, inc_non)      # 40/40 in a full block
                    if cond == "none":
                        self.assertTrue(all(t["aid_confidence"] is None for t in sched))
                    else:
                        self.assertTrue(all(isinstance(t["aid_confidence"], int) for t in sched))

    def test_unaided_schedule_balances_conflict_only(self):
        sched = task.build_block_schedule(300, automation_on=False, rng=random.Random(3))
        self.assertEqual(sum(t["is_conflict_target"] for t in sched), 150)
        self.assertTrue(all(t["aid_correct"] is None and t["aid_confidence"] is None
                            and t["aid_p_correct"] is None for t in sched))

    def test_schedule_order_is_shuffled(self):
        sched = task.build_block_schedule(400, automation_on=True, confidence_condition="aligned",
                                          rng=random.Random(5))
        first_errors = [i for i, t in enumerate(sched) if not t["aid_correct"]][:10]
        self.assertNotEqual(first_errors, list(range(320, 330)))


class ConfidenceTests(unittest.TestCase):
    def schedules(self, cond, n_blocks, n=400, seed=1):
        rng = random.Random(seed)
        return [t for _ in range(n_blocks)
                for t in task.build_block_schedule(n, automation_on=True, confidence_condition=cond, rng=rng)]

    def test_generating_distribution(self):
        a, b = task.confidence_beta_params()
        mean_u, var_u = a / (a + b), a * b / ((a + b) ** 2 * (a + b + 1))
        self.assertAlmostEqual(.5 + .5 * mean_u, task.AID_ACCURACY)
        self.assertAlmostEqual(.5 * var_u ** .5, task.CONFIDENCE_TRUE_SD)
        # Mean of .5 + .5 * u**gamma for u ~ Beta(a, b): the conditions' target means.
        for cond in CONDITIONS:
            g = task.CONFIDENCE_CONDITIONS[cond]["gamma"]
            m = math.exp(math.lgamma(a + g) + math.lgamma(a + b) - math.lgamma(a) - math.lgamma(a + b + g))
            self.assertAlmostEqual(100 * (.5 + .5 * m), task.CONFIDENCE_CONDITIONS[cond]["target_mean"], delta=.1)

    def test_aligned_confidence_is_honest_in_every_band(self):
        """Advice shown at x% is right about x% of the time, in every 10-point band."""
        trials = self.schedules("aligned", 300)
        for lo in range(50, 100, 10):
            band = [t for t in trials if lo <= t["aid_confidence"] < lo + 10]
            shown = sum(t["aid_confidence"] for t in band) / len(band)
            right = 100 * sum(t["aid_correct"] for t in band) / len(band)
            se = 100 * (.25 / len(band)) ** .5
            self.assertLess(abs(shown - right), 4 * se + .3, (lo, len(band), shown, right))
        for t in trials:
            self.assertEqual(t["aid_confidence"],
                             min(99, max(50, math.floor(100 * t["aid_p_correct"] + .5))))

    def test_overconfident_shows_the_same_chances_higher(self):
        trials = self.schedules("over", 60)
        # The true chances are as in the aligned condition ...
        self.assertAlmostEqual(sum(t["aid_p_correct"] for t in trials) / len(trials), task.AID_ACCURACY, delta=.01)
        # ... every trial is shown at or above its true chance (up to the 99% cap), in the same order ...
        ranked = sorted(trials, key=lambda t: t["aid_p_correct"])
        self.assertTrue(all(x["aid_confidence"] <= y["aid_confidence"] for x, y in zip(ranked, ranked[1:])))
        self.assertTrue(all(t["aid_confidence"] >= min(task.CONFIDENCE_MAX, 100 * t["aid_p_correct"] - .5)
                            for t in trials))
        # ... so advice is right less often than it says.
        band = [t for t in trials if 90 <= t["aid_confidence"] <= 99]
        self.assertLess(sum(t["aid_correct"] for t in band) / len(band), .86)

    def test_block_statistics_across_many_seeds(self):
        for cond in CONDITIONS:
            target = task.CONFIDENCE_CONDITIONS[cond]["target_mean"]
            for n in (400, 20):
                rng = random.Random(1000 + n)
                for _ in range(100):
                    sched = task.build_block_schedule(n, automation_on=True, confidence_condition=cond, rng=rng)
                    st = stats_for(sched)
                    self.assertLessEqual(abs(st["mean"] - target), task.CONFIDENCE_MEAN_TOLERANCE)
                    self.assertGreaterEqual(st["min"], 50)
                    self.assertLessEqual(st["max"], 99)
                    if n == 400:
                        self.assertGreater(st["mean_correct"], st["mean_incorrect"])
                        # Far below a correlation that would give errors away.
                        self.assertTrue(.10 < st["r"] < .50, st["r"])
                    self.assertTrue(all(isinstance(t["aid_confidence"], int) for t in sched))

    def test_confidence_cannot_replace_judgement(self):
        """No cutoff on the shown value beats simply following the aid by much."""
        for cond in CONDITIONS:
            trials = self.schedules(cond, 50)
            best = max(sum((t["aid_confidence"] >= cut) == t["aid_correct"] for t in trials) / len(trials)
                       for cut in range(50, 101))
            self.assertLess(best, .82)

    def test_confidence_requires_a_known_condition(self):
        with self.assertRaises(ValueError):
            task.generate_confidence_schedule([], "aligned")
        with self.assertRaises(ValueError):
            task.generate_confidence_schedule([True, False], "bogus")
        self.assertEqual(task.generate_confidence_schedule([True, False], "none"), [(None, None)] * 2)
        self.assertEqual(task.generate_confidence_schedule([True, False], None), [(None, None)] * 2)

    def test_display_state(self):
        t = types.SimpleNamespace(aid_confidence=87, confidence_condition="aligned")
        self.assertEqual(task.confidence_display_state(t), {"draw": True, "confidence": 87})
        # AID_NOCONF draws no confidence row at all (an empty bar would read as 50%).
        t = types.SimpleNamespace(aid_confidence=None, confidence_condition="none")
        self.assertEqual(task.confidence_display_state(t), {"draw": False, "confidence": None})
        t = types.SimpleNamespace(aid_confidence=None, confidence_condition=None)
        self.assertEqual(task.confidence_display_state(t), {"draw": False, "confidence": None})
        # A shown condition without a value is a schedule error, not an empty row.
        t = types.SimpleNamespace(aid_confidence=None, confidence_condition="over")
        with self.assertRaises(ValueError):
            task.confidence_display_state(t)


class ConfidenceRowFrameTests(unittest.TestCase):
    """Trial frames: a confidence row with its scale under the aid label in the two
    shown conditions, none at all in AID_NOCONF, and the masked string in MANUAL."""

    @classmethod
    def setUpClass(cls):
        pygame.init()
        font_path = str(ROOT / "python" / "fonts" / "Roboto-Light.ttf")
        cls.font = pygame.font.Font(font_path, max(14, task.ui(24)))
        cls.info_font = pygame.font.Font(font_path, max(10, task.ui(16)))
        cls.aid_label_font = pygame.font.Font(font_path, max(12, task.ui(20)))
        cls.aid_font = pygame.font.Font(font_path, max(18, task.ui(32)))
        cls.aid_font.set_bold(True)

    @classmethod
    def tearDownClass(cls):
        pygame.quit()

    def base_trial(self):
        """One aided-block trial whose aircraft keep clear of the banner, as in the task."""
        layout = task.BannerClearLayout(self.info_font, self.aid_label_font, self.aid_font,
                                        float(task.ui(task.BANNER_CLEAR_PAD_BASE)))
        state = random.getstate()
        random.seed(20270301)
        try:
            return task.build_atc_trial(
                x_dim=task.SCREEN_WIDTH, aspect_ratio=task.SCREEN_HEIGHT / task.SCREEN_WIDTH,
                speed_range=(400, 650), ttms_range=(140, 210), default_deadline=task.DEADLINE_SEC,
                is_conflict_target=True, aid_correct=True, banner_layout=layout)
        finally:
            random.setstate(state)

    def frames(self, trial, draw):
        """(frame with the aid banner, the same frame without it)."""
        shown, hidden = (pygame.Surface((task.SCREEN_WIDTH, task.SCREEN_HEIGHT)) for _ in range(2))
        draw(shown, trial, show_aid=True)
        draw(hidden, trial, show_aid=False)
        return shown, hidden

    def draw_live(self, surface, trial, show_aid):
        task.draw_response_frame(surface, self.font, self.info_font, trial, 41, 400, .5,
                                 0.0 if show_aid else float("inf"), False,
                                 self.aid_label_font, self.aid_font)

    def draw_screenshot(self, surface, trial, show_aid):
        task.draw_trial_frame_state(surface, self.font, self.info_font, trial, trial_idx=41,
                                    total_trials=400, elapsed=.5, aid_label_font=self.aid_label_font,
                                    aid_font=self.aid_font, show_automation=show_aid)

    def test_confidence_row_only_in_shown_conditions(self):
        label = "CONFLICT"
        _, label_rect = task.aid_banner_rects(self.aid_label_font, self.aid_font, label,
                                              task.ui(task.AID_BANNER_Y_BASE))
        below = pygame.Rect(0, label_rect.bottom, task.SCREEN_WIDTH, task.SCREEN_HEIGHT - label_rect.bottom)
        row = task.confidence_bar_layout(
            self.aid_label_font, center_x=task.SCREEN_WIDTH // 2,
            top=label_rect.bottom + task.ui(task.CONF_BAR_GAP_BASE), value_text="100%")
        row_parts = {"label": row["label"], "bar": row["bar"],
                     **{text: rect for placed in row["ends"] for text, rect in placed}}
        self.assertEqual(set(row_parts), {"label", "bar", "50%", "Guess", "100%", "Certain"})

        def pixels(surface, rect):
            return pygame.image.tobytes(surface.subsurface(rect), "RGB")

        with ExitStack() as stack:
            for name, value in (("AUTOMATION_ON", True), ("AUTOMATION_IN_INFOBOX", False),
                                ("MASKED_AID_BANNER_ON", False)):
                stack.enter_context(patch.object(task, name, value))
            base = self.base_trial()
            for block, cond in task.CONFIDENCE_CONDITION_BY_BLOCK.items():
                shown_cond = task.CONFIDENCE_CONDITIONS[cond]["shown"]
                trial = dataclasses.replace(base, automation=label, auto_delay=0.0,
                                            aid_confidence=87 if shown_cond else None,
                                            confidence_condition=cond)
                for draw in (self.draw_live, self.draw_screenshot):
                    with self.subTest(block=block, draw=draw.__name__):
                        with_aid, without_aid = self.frames(trial, draw)
                        # The aid label is drawn in every aided block.
                        self.assertNotEqual(pixels(with_aid, label_rect), pixels(without_aid, label_rect))
                        if shown_cond:
                            # 'CONFIDENCE', the bar and the end labels below the aid label.
                            for part, rect in row_parts.items():
                                self.assertNotEqual(pixels(with_aid, rect), pixels(without_aid, rect), part)
                        else:
                            # Nothing at all is drawn below the aid label.
                            self.assertEqual(pixels(with_aid, below), pixels(without_aid, below))


    def test_scale_has_a_tick_every_ten_percent_inside_the_clear_zone(self):
        row = task.confidence_bar_layout(self.aid_label_font, center_x=task.SCREEN_WIDTH // 2, top=100,
                                         value_text="87%")
        bar, ticks = row["bar"], row["ticks"]
        self.assertEqual(task.CONF_SCALE_TICKS, (50, 60, 70, 80, 90, 100))
        self.assertEqual((ticks[0], ticks[-1]), (bar.left, bar.right - 1))
        gaps = [b - a for a, b in zip(ticks, ticks[1:])]
        self.assertLessEqual(max(gaps) - min(gaps), 1)
        ends = [rect for placed in row["ends"] for _, rect in placed]
        self.assertTrue(all(row["bounds"].contains(r) for r in ends + [bar, row["label"], row["value"]]))
        self.assertTrue(all(not r.colliderect(row["label"]) and not r.colliderect(row["value"]) for r in ends))
        # Aircraft keep clear of the whole row, scale included.
        layout = task.BannerClearLayout(self.info_font, self.aid_label_font, self.aid_font, 0.0)
        _, label_rect = task.aid_banner_rects(self.aid_label_font, self.aid_font, "CONFLICT",
                                              task.ui(task.AID_BANNER_Y_BASE))
        drawn = pygame.Surface((task.SCREEN_WIDTH, task.SCREEN_HEIGHT))
        bounds = task.draw_confidence_bar(drawn, self.aid_label_font, center_x=task.SCREEN_WIDTH // 2,
                                          top=label_rect.bottom + task.ui(task.CONF_BAR_GAP_BASE), confidence=99)
        self.assertTrue(task.aid_banner_clear_rect(layout).contains(bounds))
        self.assertTrue(bounds.contains(drawn.get_bounding_rect()) or
                        bounds.inflate(4, 4).contains(pygame.mask.from_threshold(
                            drawn, (230, 230, 230), (40, 40, 40)).get_bounding_rects()[0]))

    def test_manual_block_shows_the_masked_string_only(self):
        block = next(b for b in task.BLOCKS if b["name"] == "MANUAL")
        self.assertTrue(block["MASKED_AID_BANNER_ON"])
        trial = dataclasses.replace(self.base_trial(), automation=None, aid_confidence=None,
                                    confidence_condition=None)
        banners = []
        with ExitStack() as stack:
            stack.enter_context(patch.object(task, "AUTOMATION_ON", False))
            stack.enter_context(patch.object(task, "MASKED_AID_BANNER_ON", True))
            real = task.draw_aid_banner_top_center
            stack.enter_context(patch.object(
                task, "draw_aid_banner_top_center",
                lambda *a, **k: banners.append((k["label"], k.get("confidence_state"))) or real(*a, **k)))
            self.draw_live(pygame.Surface((task.SCREEN_WIDTH, task.SCREEN_HEIGHT)), trial, True)
        self.assertEqual(banners, [("########", None)])


class CounterbalanceTests(unittest.TestCase):
    def test_full_factorial_48_rows(self):
        rows = task.COUNTERBALANCE_TABLE
        self.assertEqual(len(rows), 48)
        self.assertEqual(len(set(task.CONDITION_ORDERS)), 24)
        self.assertEqual(set(task.CONDITION_ORDERS), set(itertools.permutations(task.MAIN_BLOCK_NAMES)))
        cells = {(r["condition_order_idx"], r["key_flip"]) for r in rows}
        self.assertEqual(len(cells), 48)
        self.assertEqual(sum(r["key_flip"] for r in rows), 24)

    def test_position_balance_overall_and_every_four_rows(self):
        allocs = [task.counterbalance_allocation_for_participant(pid) for pid in range(1, 49)]
        for pos in range(4):
            counts = {name: 0 for name in task.MAIN_BLOCK_NAMES}
            for a in allocs:
                counts[a["block_order"][pos]] += 1
            self.assertEqual(set(counts.values()), {12})
        for start in range(0, 48, 4):
            square = [a["block_order"] for a in allocs[start:start + 4]]
            for pos in range(4):
                self.assertEqual(len({o[pos] for o in square}), 4)
            self.assertEqual(sum(a["key_flip"] for a in allocs[start:start + 4]), 2)

    def test_participant_cycle_and_key_mapping(self):
        a1 = task.counterbalance_allocation_for_participant(1)
        a49 = task.counterbalance_allocation_for_participant(49)
        self.assertEqual(a1, a49)
        self.assertEqual(a1["counterbalance_row"], 1)
        self.assertEqual(a1["block_order_str"], "|".join(a1["block_order"]))
        for pid in range(1, 49):
            a = task.counterbalance_allocation_for_participant(pid)
            m = task.counterbalanced_key_mapping(pid)
            self.assertEqual(m["swapped"], a["key_flip"])
            self.assertEqual(task.counterbalanced_block_ordering(pid),
                             (a["block_order"], a["condition_order_idx"]))


class PilotTests(unittest.TestCase):
    def make_app(self, pilot):
        app = task.ATCLabApp.__new__(task.ATCLabApp)
        app.pilot = pilot
        return app

    def test_pilot_scaling_and_summary_settings(self):
        app = self.make_app(True)
        self.assertEqual(app._block_n_trials(task.BLOCKS[0]), 40)
        self.assertTrue(all(app._block_n_trials(b) == 20 for b in task.BLOCKS[1:]))
        self.assertEqual(app._summary_last_n("CALIBRATION"), 20)
        with patch.object(task, "STAIRCASE_ON", True):
            self.assertEqual(app._summary_exclusion_trials("CALIBRATION"), 10)
        full = self.make_app(False)
        self.assertEqual([full._block_n_trials(b) for b in task.BLOCKS], [300, 400, 400, 400, 400])
        self.assertEqual(full._summary_last_n("CALIBRATION"), 150)

    def test_pilot_filename_tag_and_calibration_isolation(self):
        args = argparse.Namespace(trial_csv=None, pilot=True)
        self.assertEqual(task.make_base_name(args, "20270301_101500"), "20270301_101500_PILOT")
        args.pilot = False
        self.assertEqual(task.make_base_name(args, "20270301_101500"), "20270301_101500")
        with tempfile.TemporaryDirectory() as td:
            header = "participant_id,n_conflict,n_nonconflict,mean_absdiff,sd_absdiff\n"
            Path(td, "results_p007_20270301_101500_PILOT_b01_CALIBRATION_DOMS_SUMMARY.csv").write_text(
                header + "7,10,10,1.0,0.3\n")
            self.assertIsNone(task.load_latest_calibration_doms_params(td, participant_tag="p007"))
            pilot = task.load_latest_calibration_doms_params(td, participant_tag="p007", pilot=True)
            self.assertAlmostEqual(pilot["mu_low_start"], 4.0)
            Path(td, "results_p007_20270302_101500_b01_CALIBRATION_DOMS_SUMMARY.csv").write_text(
                header + "7,10,10,2.0,0.4\n")
            real = task.load_latest_calibration_doms_params(td, participant_tag="p007")
            self.assertAlmostEqual(real["mu_low_start"], 3.0)


class AutoResponder(FakeTiming):
    """FakeTiming that answers each trial ~150 ms after onset with a chosen policy."""

    def __init__(self, policy="truth", **kw):
        super().__init__(**kw)
        self.policy = policy
        self._answered = 0
        self._trial_count = 0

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
            # Follow the live (possibly counterbalance-flipped) key mapping.
            key = pygame.key.name(task.KEY_CONFLICT if says_conflict else task.KEY_NONCONFLICT).upper()
            self.events.append(rt.KeyEvent(key, True, self.t + .15, self.t + .2))
            self.events.append(rt.KeyEvent(key, False, self.t + .25, self.t + .3))


def harness_patches(stack, timing):
    def feedback(*a, **k):
        assert not timing.active
        return {"quit": False}

    def fix(*a, **k):
        assert not timing.active
        timing.t += .75
        return {"quit": False}

    fake_time = types.SimpleNamespace(
        **{k: getattr(time, k) for k in dir(time) if not k.startswith("_")})
    fake_time.perf_counter = timing.now
    for name, value in (
        ("draw_response_frame", timing.draw), ("run_intertrial_screen", feedback),
        ("run_pretrial_fixation", fix),
        ("KEY_CONFLICT", pygame.K_d), ("KEY_NONCONFLICT", pygame.K_j),
        ("draw_blank_radar", lambda *a, **k: None),
        ("draw_aid_banner_top_center", lambda *a, **k: None),
        ("time", fake_time),
    ):
        stack.enter_context(patch.object(task, name, value))
    stack.enter_context(patch.object(pygame.display, "flip", timing.flip))
    stack.enter_context(patch.object(pygame.event, "get", side_effect=lambda: []))
    stack.enter_context(patch.object(task, "PsychtoolboxKeyboard", return_value=timing))


def bare_app(timing, pid=5, pilot=True):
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
    app.screen = None
    app.clock = timing
    app.font = app.info_font = app.feedback_font = app.aid_label_font = app.aid_font = None
    app.title_font = app.label_font = app.font_bold = None
    app.results, app.all_results = [], []
    app.postblock_slider_responses, app.all_postblock_slider_responses = [], []
    app.postblock_responses, app.all_postblock_responses = [], []
    app.confidence_summaries, app.block_schedule = [], []
    app.used_callsigns = set()
    return app


class BlockIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()

    @classmethod
    def tearDownClass(cls):
        pygame.quit()

    def run_block(self, block_name, timing, pilot=True):
        block = next(b for b in task.BLOCKS if b["name"] == block_name)
        app = bare_app(timing, pilot=pilot)
        with ExitStack() as stack:
            harness_patches(stack, timing)
            app._prepare_block(block, block_name)
            app.run_trials(n_trials=app._block_n_trials(block), block_name=block_name, block_idx=3)
        return app

    def test_pilot_aided_blocks_rows_csv_and_summary(self):
        for block_name, cond in task.CONFIDENCE_CONDITION_BY_BLOCK.items():
            timing = AutoResponder(policy="truth")
            app = self.run_block(block_name, timing)
            rows = app.results
            self.assertEqual(len(rows), 20)
            self.assertEqual(sum(int(r["aid_correct"]) for r in rows), 16)
            self.assertTrue(all(r["correct"] == 1 for r in rows))
            # truth-following participant follows the aid exactly when the aid is correct
            self.assertTrue(all(r["followed_aid"] == r["aid_correct"] for r in rows))
            planned = app.block_schedule
            for r, p in zip(rows, planned):
                self.assertEqual(r["aid_correct"], int(p["aid_correct"]))
                self.assertEqual(r["is_conflict"], int(p["is_conflict_target"]))
                self.assertEqual(r["confidence_condition"], cond)
                self.assertEqual(r["block"], block_name)
                self.assertEqual(r["counterbalance_row"], app.counterbalance["counterbalance_row"])
                self.assertEqual(r["pilot"], 1)
            if cond == "none":
                self.assertTrue(all(r["aid_confidence_shown"] == 0 for r in rows))
                self.assertTrue(all("aid_confidence" not in r for r in rows))
            else:
                self.assertTrue(all(r["aid_confidence_shown"] == 1 for r in rows))
                confs = [r["aid_confidence"] for r in rows]
                self.assertEqual(confs, [p["aid_confidence"] for p in planned])
                st = task.confidence_schedule_stats(confs, [r["aid_correct"] == 1 for r in rows])
                target = task.CONFIDENCE_CONDITIONS[cond]["target_mean"]
                self.assertLessEqual(abs(st["mean"] - target), .5)
                self.assertEqual([r["aid_p_correct"] for r in rows], [p["aid_p_correct"] for p in planned])
            with tempfile.TemporaryDirectory() as td:
                with patch.object(task, "RESULTS_DIR", td):
                    app.base_with_participant = lambda: "p005_20270301_101500_PILOT"
                    path = app.save_results_csv(block_order=3, block_name=block_name)
                    spath = app.save_confidence_summary_csv(block_order=3, block_name=block_name)
                with open(path) as f:
                    restored = list(csv.DictReader(f))
                self.assertEqual(list(restored[0].keys()), task.ALL_RESULT_FIELDS)
                self.assertEqual(len(restored), 20)
                self.assertTrue(path.endswith(f"_b03_{block_name}.csv"))
                with open(spath) as f:
                    summ = list(csv.DictReader(f))[0]
                self.assertEqual(summ["confidence_condition"], cond)
                self.assertEqual(summ["n_trials_planned"], "20")
                self.assertEqual(float(summ["aid_correct_planned_prop"]), .8)
                self.assertEqual(float(summ["followed_aid_prop"]), .8)
                if cond != "none":
                    self.assertLessEqual(abs(float(summ["planned_mean"]) - float(summ["conf_target_mean"])), .5)
                    self.assertAlmostEqual(float(summ["realised_r"]), float(summ["planned_r"]), places=3)

    def test_manual_block_rows_have_no_aid_fields(self):
        app = self.run_block("MANUAL", AutoResponder(policy="truth"))
        self.assertEqual(len(app.results), 20)
        for r in app.results:
            self.assertFalse({"aid_label", "aid_correct", "followed_aid", "confidence_condition",
                              "aid_confidence", "aid_p_correct"} & set(r))
            self.assertEqual((r["doms_mu_low"], r["doms_mu_high"]), (3.0, 7.0))   # calibrated difficulty
        self.assertEqual(sum(r["is_conflict"] for r in app.results), 10)
        self.assertIsNone(app.compute_confidence_summary(block_name="MANUAL", block_order=2))
        self.assertEqual(task.get_postblock_slider_items("MANUAL"), task.SLIDER_ITEMS_MANUAL)
        for name in task.AIDED_BLOCK_NAMES:
            self.assertIs(task.get_postblock_slider_items(name), task.SLIDER_ITEMS_AUTOMATION)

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

    def test_post_block_slider_italics(self):
        """Same in all four tasks: "your" and "automation's" in italics on screen; saved text stays plain."""
        self.assertEqual([(i["key"], i["italic"]) for i in task.SLIDER_ITEMS_MANUAL + task.SLIDER_ITEMS_AUTOMATION],
                         [("perc_self_correct", ("your",)), ("perc_auto_correct", ("automation's",))])
        self.assertEqual(task.question_line_segments("For the automation's recommendations, what", ("automation's",)),
                         [("For the ", False), ("automation's", True), (" recommendations, what", False)])
        self.assertEqual(task.question_line_segments("For your, responses", ("your",)),
                         [("For ", False), ("your", True), (", responses", False)])
        self.assertEqual(task.question_line_segments("No match here", ("your",)), [("No match here", False)])

    def test_aid_following_policy_and_full_size_block(self):
        timing = AutoResponder(policy="aid")
        app = self.run_block("AID_OVER", timing, pilot=False)
        rows = app.results
        self.assertEqual(len(rows), 400)
        self.assertEqual(sum(int(r["aid_correct"]) for r in rows), 320)
        self.assertTrue(all(r["followed_aid"] == 1 for r in rows))
        self.assertEqual(sum(r["correct"] for r in rows), 320)
        st = task.confidence_schedule_stats([r["aid_confidence"] for r in rows],
                                            [r["aid_correct"] == 1 for r in rows])
        self.assertLessEqual(abs(st["mean"] - 95), .5)


class SessionIntegrationTests(unittest.TestCase):
    """Whole pilot session through ATCLabApp.run() with screens stubbed out."""

    @classmethod
    def setUpClass(cls):
        pygame.init()

    @classmethod
    def tearDownClass(cls):
        pygame.quit()

    def run_session(self, td, pid=6, likert_calls=None):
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
                ("run_likert_question", lambda *a, **k: (likert_calls if likert_calls is not None else []).append(
                    a[3]["key"]) or 4),
                ("run_experiment_complete_screen", lambda *a, **k: None),
            ):
                stack.enter_context(patch.object(task, name, value))
            stack.enter_context(patch.object(task.ATCLabApp, "show_instructions", lambda self: None))
            stack.enter_context(patch.object(task.ATCLabApp, "show_block_instructions",
                                             lambda self, name: {"quit": False}))
            stack.enter_context(patch.object(pygame, "quit", lambda: None))
            app.run()
        return app

    def test_pilot_session_outputs_and_collation(self):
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
            # aided blocks used the cached pilot calibration DOMS params
            self.assertIsNotNone(app.calib_doms_params)
            names = sorted(p.name for p in out.iterdir())
            self.assertTrue(all("_PILOT_" in n for n in names))
            for i, b in enumerate(expected_order, 1):
                self.assertTrue(any(n.endswith(f"_b{i:02d}_{b}.csv") for n in names), b)
            self.assertEqual(sum(n.endswith("_CONFIDENCE_SUMMARY.csv") for n in names), 3)
            self.assertTrue(any(n.endswith("_b00_ALL.csv") for n in names))
            self.assertTrue(any(n.endswith("_b00_POSTBLOCK_ALL.csv") for n in names))
            self.assertTrue(any(n.endswith("_b00_POSTBLOCK_SLIDERS_ALL.csv") for n in names))
            with open(next(out.glob("*_b00_POSTBLOCK_ALL.csv"))) as f:
                likert_blocks = {r["block"] for r in csv.DictReader(f)}
            self.assertEqual(likert_blocks, set(task.AIDED_BLOCK_NAMES))
            with open(next(out.glob("*_b00_ALL.csv"))) as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 120)
            self.assertTrue(all(r["block_order"] == alloc["block_order_str"] for r in rows))
            self.assertTrue(all(r["condition_order_idx"] == str(alloc["condition_order_idx"]) for r in rows))

            if not shutil.which("Rscript"):
                self.skipTest("Rscript required for collation")
            dest = Path(td) / "data_default"
            run = subprocess.run([shutil.which("Rscript"), str(ROOT / "collate_data.R"), str(out), str(dest)],
                                 cwd=td, capture_output=True, text=True, timeout=120)
            # pilot files are skipped by default, so only pilot data -> clear error, nothing written
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("--include-pilot", run.stderr)
            self.assertFalse((dest / "data_aid_confidence.csv").exists())
            dest = Path(td) / "data_pilot"
            run = subprocess.run([shutil.which("Rscript"), str(ROOT / "collate_data.R"), str(out), str(dest),
                                  "--include-pilot"], cwd=td, capture_output=True, text=True, timeout=120)
            self.assertEqual(run.returncode, 0, run.stderr[-4000:])
            with (dest / "data_aid_confidence.csv").open() as f:
                coll = list(csv.DictReader(f))
            self.assertEqual(len(coll), 120)
            for col in ("confidence_condition", "aid_confidence", "aid_confidence_shown",
                        "followed_aid", "counterbalance_row", "condition_order_idx"):
                self.assertIn(col, coll[0])
            shown = [r for r in coll if r["aid_confidence_shown"] == "1"]
            self.assertEqual(len(shown), 40)
            with (dest / "data_aid_confidence_summary.csv").open() as f:
                summ = list(csv.DictReader(f))
            self.assertEqual(sorted(r["block"] for r in summ), sorted(task.AIDED_BLOCK_NAMES))
            with (dest / "data_aid_confidence_postblock_all.csv").open() as f:
                self.assertEqual(len(list(csv.DictReader(f))), 3)
            with (dest / "data_aid_confidence_sliders_all.csv").open() as f:
                self.assertEqual(len(list(csv.DictReader(f))), 5)
            with (dest / "data_aid_confidence_propensity.csv").open() as f:
                prop = list(csv.DictReader(f))
            self.assertEqual([r["item_key"] for r in prop], [i["key"] for i in task.PROPENSITY_ITEMS])
            self.assertEqual({r["response"] for r in prop}, {"4"})
            self.assertEqual([r["response_scored"] for r in prop], ["4", "2", "4", "4", "4", "4"])

    def test_propensity_is_asked_once_per_participant(self):
        with tempfile.TemporaryDirectory() as td:
            first, again, real_file = [], [], []
            self.run_session(td, pid=7, likert_calls=first)
            self.assertEqual(first, [i["key"] for i in task.PROPENSITY_ITEMS])
            self.run_session(td, pid=7, likert_calls=again)
            self.assertEqual(again, [])
            # Answers from a non-pilot run do not count for a pilot session.
            for p in Path(td).glob("*_PROPENSITY.csv"):
                p.rename(Path(td) / "results_p007_20270301_101500_PROPENSITY.csv")
            self.run_session(td, pid=7, likert_calls=real_file)
            self.assertEqual(len(real_file), len(task.PROPENSITY_ITEMS))

    def test_propensity_only_mode(self):
        """--propensity saves the six answers and runs no trials."""
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            enter = stack.enter_context
            enter(patch.object(sys, "argv", ["atclab.py", "--propensity"]))
            enter(patch.object(task, "RESULTS_DIR", td))
            enter(patch.object(task, "run_participant_number_screen", lambda *a, **k: {"participant": 12}))
            intro = enter(patch.object(task, "run_questionnaire_intro_screen", return_value={"quit": False}))
            enter(patch.object(task, "run_likert_question", lambda *a, **k: 5))
            enter(patch.object(task, "PsychtoolboxKeyboard", side_effect=AssertionError("no response queue needed")))
            enter(patch.object(task.ATCLabApp, "run", side_effect=AssertionError("no session")))
            enter(patch.object(pygame, "quit", lambda: None))
            task.main()
            self.assertEqual(intro.call_args.kwargs["title"], "TRUST IN MACHINES")
            files = list(Path(td).iterdir())
            self.assertEqual(len(files), 1)
            self.assertRegex(files[0].name, r"^results_p012_\d{8}_\d{6}_PROPENSITY\.csv$")
            with files[0].open() as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r["response_scored"] for r in rows], ["5", "1", "5", "5", "5", "5"])
            self.assertEqual({(r["participant_id"], r["pilot"]) for r in rows}, {("12", "0")})


if __name__ == "__main__":
    unittest.main()
