"""Vsync verification, flip statistics and display fields; dummy driver / fake clocks only."""

from contextlib import ExitStack, redirect_stderr
import csv
import io
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pygame
import display_timing as dt
import atclab as task
from test_response_timing import FakeTiming, event, trial_spec


def locked(hz, n=90, jitter_s=.0002, seed=1):
    rng = random.Random(seed)
    return [1.0 / hz + rng.uniform(-jitter_s, jitter_s) for _ in range(n)]


class FakeFlipper:
    """flip_fn/clock_fn pair replaying a sequence of flip intervals."""

    def __init__(self, intervals):
        self.intervals = list(intervals)
        self.t = 50.0
        self.i = 0

    def flip(self):
        if self.i:
            self.t += self.intervals[(self.i - 1) % len(self.intervals)]
        self.i += 1

    def clock(self):
        return self.t


class AssessIntervalTests(unittest.TestCase):
    def test_locked_refresh_rates_pass(self):
        for hz in (60, 120, 144):
            ok, summary, reasons = dt.assess_intervals(locked(hz))
            self.assertTrue(ok, (hz, reasons))
            self.assertAlmostEqual(summary["refresh_hz"], hz, delta=hz * .01)

    def test_jittery_unlocked_flips_fail(self):
        rng = random.Random(3)
        unlocked = [max(.0002, rng.gauss(.0042, .004)) for _ in range(90)]   # the measured macOS DOUBLEBUF case
        ok, _, reasons = dt.assess_intervals(unlocked)
        self.assertFalse(ok)
        self.assertTrue(reasons)

    def test_single_dropped_frame_still_passes(self):
        iv = locked(60)
        iv[40] = 2 / 60
        ok, summary, reasons = dt.assess_intervals(iv)
        self.assertTrue(ok, reasons)
        self.assertGreater(summary["max_interval_s"], .03)

    def test_early_flip_and_out_of_range_median_fail(self):
        iv = locked(60)
        iv[10] = .004                     # flip returned without waiting for vblank
        self.assertFalse(dt.assess_intervals(iv)[0])
        self.assertFalse(dt.assess_intervals(locked(300))[0])   # median < 4 ms
        self.assertFalse(dt.assess_intervals(locked(20))[0])    # median > 42 ms
        self.assertFalse(dt.assess_intervals([1 / 60] * 5)[0])  # too few intervals


class VerifyVsyncTests(unittest.TestCase):
    def test_verified_display_info(self):
        f = FakeFlipper(locked(120))
        info = dt.verify_vsync(None, f.clock, flip_fn=f.flip, driver="windows")
        self.assertEqual(info.sync_mode, dt.SYNC_VERIFIED)
        self.assertEqual(info.n_frames, 90)
        self.assertAlmostEqual(info.refresh_hz, 120, delta=1.5)
        self.assertTrue(info.flip_paced)
        self.assertAlmostEqual(info.frame_period_s(60), 1 / info.refresh_hz)
        self.assertEqual(f.i, 101)        # 10 discarded + 91 timestamped flips

    def test_failure_raises_with_advice(self):
        f = FakeFlipper([.001, .009, .002, .007] * 30)
        with self.assertRaises(dt.DisplayTimingError) as cm:
            dt.verify_vsync(None, f.clock, flip_fn=f.flip, driver="cocoa")
        msg = str(cm.exception)
        self.assertIn("cocoa", msg)
        self.assertIn("check_display_timing.py", msg)

    def test_override_continues_loudly(self):
        f = FakeFlipper([.001, .009, .002, .007] * 30)
        err = io.StringIO()
        with redirect_stderr(err):
            info = dt.verify_vsync(None, f.clock, flip_fn=f.flip, allow_no_vsync=True, driver="cocoa")
        self.assertEqual(info.sync_mode, dt.SYNC_OVERRIDE)
        self.assertIsNone(info.refresh_hz)
        self.assertFalse(info.flip_paced)
        self.assertIn("DISPLAY WARNING", err.getvalue())
        self.assertAlmostEqual(info.frame_period_s(60), 1 / 60)

    def test_dummy_driver_display(self):
        pygame.init()
        try:
            screen, info = dt.create_task_display(fullscreen=True, windowed_size=(800, 600))
            self.assertEqual(info.sync_mode, dt.SYNC_DUMMY)
            self.assertEqual(screen.get_size(), (800, 600))
            self.assertEqual(info.trial_fields(), {"display_sync": "dummy_driver", "display_refresh_hz": ""})
            row = dt.display_check_row(info, participant_id=3, run_timestamp="x", pilot=0)
            self.assertEqual(list(row), list(dt.DISPLAY_CHECK_FIELDS))
            self.assertEqual(row["sync_mode"], "dummy_driver")
            self.assertEqual(row["window_size"], "800x600")
        finally:
            pygame.quit()


class FlipStatsTests(unittest.TestCase):
    def test_late_flips_and_max_interval(self):
        fs = dt.FlipStats(1 / 60)
        for t in (0, 1 / 60, 2 / 60, 2 / 60 + .040, 3 / 60 + .040):
            fs.add(10 + t)
        res = fs.result()
        self.assertEqual(res["n_late_flips"], 1)
        self.assertAlmostEqual(res["max_flip_interval_s"], .040, places=9)

    def test_no_intervals(self):
        fs = dt.FlipStats(1 / 120)
        fs.add(3.0)
        self.assertEqual(fs.result(), {"n_late_flips": 0, "max_flip_interval_s": ""})
        with self.assertRaises(ValueError):
            dt.FlipStats(0)


class RunTrialDisplayFieldTests(unittest.TestCase):
    """run_trial: flip-paced loop under verified vsync; tick-paced otherwise."""

    @classmethod
    def setUpClass(cls):
        pygame.init()

    @classmethod
    def tearDownClass(cls):
        pygame.quit()

    def run_trial(self, timing, info, flip=None):
        task.apply_block_settings(task.BLOCKS[0])
        with ExitStack() as stack:
            for name, value in (("draw_response_frame", timing.draw), ("run_intertrial_screen", lambda *a, **k: {}),
                                ("FIXATION_ON", False), ("KEY_CONFLICT", pygame.K_d),
                                ("KEY_NONCONFLICT", pygame.K_j), ("DISPLAY_INFO", info)):
                stack.enter_context(patch.object(task, name, value))
            stack.enter_context(patch.object(pygame.display, "flip", flip or timing.flip))
            stack.enter_context(patch.object(pygame.event, "get", lambda *a, **k: []))
            return task.run_trial(None, timing, None, None, None, trial_spec(), 0, 1, False, False,
                                  intertrial_every=0, timing=timing)

    def vsync_info(self, hz=120.0):
        return dt.DisplayInfo(dt.SYNC_VERIFIED, hz, 1 / hz, .0001, 90)

    def test_vsync_loop_is_flip_paced_and_logged(self):
        t = FakeTiming([event("D", 1000.5)])
        ticks = []
        t.tick = lambda fps: ticks.append(fps)
        row = self.run_trial(t, self.vsync_info())
        self.assertEqual(ticks, [])                       # no software frame cap under verified vsync
        self.assertEqual(row["display_sync"], "vsync_verified")
        self.assertEqual(row["display_refresh_hz"], 120.0)
        self.assertEqual(row["n_late_flips"], 0)          # 7 ms frames < 1.5 x 8.33 ms
        self.assertAlmostEqual(row["max_flip_interval_s"], .007, places=9)
        self.assertAlmostEqual(row["rt_s"], 1000.5 - row["stimulus_onset_s"], places=12)

    def test_missed_refreshes_counted(self):
        t = FakeTiming([event("J", 1000.3)])
        t.tick = lambda fps: None
        n = {"flips": 0}

        def flip():
            n["flips"] += 1
            t.t += .003 + (.020 if n["flips"] % 5 == 0 else 0.0)

        row = self.run_trial(t, self.vsync_info(), flip=flip)
        self.assertGreater(row["n_late_flips"], 0)
        self.assertAlmostEqual(row["max_flip_interval_s"], .027, places=9)
        self.assertEqual(row["response"], "nonconflict")

    def test_unverified_display_keeps_tick_pacing_and_blank_fields(self):
        t = FakeTiming([event("D", 1000.2)])
        row = self.run_trial(t, None)
        self.assertEqual(row["display_sync"], "")
        self.assertEqual(row["display_refresh_hz"], "")
        self.assertEqual(row["n_late_flips"], 0)
        for field in dt.DISPLAY_TRIAL_FIELDS:
            self.assertIn(field, task.ALL_RESULT_FIELDS)


class DisplayCheckScriptTests(unittest.TestCase):
    def test_check_display_timing_fails_under_dummy_driver(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "display.json"
            env = dict(os.environ, SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy")
            run = subprocess.run([sys.executable, str(ROOT / "python" / "check_display_timing.py"),
                                  "--seconds", "0.3", "--output", str(out)],
                                 cwd=str(ROOT / "python"), env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
            self.assertIn("FAIL", run.stdout)
            report = json.loads(out.read_text())
            self.assertFalse(report["passed"])
            self.assertEqual(report["display"]["sync_mode"], "dummy_driver")
            self.assertFalse(report["physical_latency_validated"])
            self.assertGreater(report["n_frames"], 0)
            again = subprocess.run([sys.executable, str(ROOT / "python" / "check_display_timing.py"),
                                    "--seconds", "0.1", "--output", str(out)],
                                   cwd=str(ROOT / "python"), env=env, capture_output=True, text=True, timeout=60)
            self.assertNotEqual(again.returncode, 0)
            self.assertIn("already exists", again.stderr)


if __name__ == "__main__":
    unittest.main()
