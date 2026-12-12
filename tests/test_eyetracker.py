"""python/eyetracker.py: helpers, timing-rule guard, simulated tracker (clock, messages,
synthetic ASC) and, when SR Research's pylink is installed, pylink's dummy mode
(pylink.EyeLink(None)) plus the pygame calibration display. The dummy-mode tests are
skipped in a Python without pylink (0-setup_pygame.R installs it in r-pygame).
"""

import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import re
import unittest
from unittest.mock import patch

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
import pygame
import eyetracker as et

HAVE_PYLINK = importlib.util.find_spec("pylink") is not None


class Clock:
    def __init__(self, t=5000.0):
        self.t = t

    def now(self):
        return self.t

    def wait(self, s):
        self.t += s


class HelperTests(unittest.TestCase):
    def test_pixels_per_degree(self):
        ppd = et.pixels_per_degree(1920, 53.0, 60.0)
        self.assertAlmostEqual(ppd, 1920 / 53.0 * 2 * 60 * 0.00872686779, places=4)
        with self.assertRaises(ValueError):
            et.pixels_per_degree(1920, 0, 60)

    def test_edf_host_names(self):
        a = et.edf_host_name(1, "20270301_101500")
        b = et.edf_host_name(2, "20270301_101500")
        c = et.edf_host_name(1, "20270301_101501")
        self.assertEqual(len(a), 8)
        self.assertRegex(a, r"^A[0-9A-Z]{7}$")
        self.assertEqual(b[0], "B")
        self.assertEqual(a[1:], b[1:])
        self.assertNotEqual(a, c)
        # One letter per EDF in a launch (one EDF per recorded part): 26 distinct 8-character names.
        names = [et.edf_host_name(k, "20270301_101500") for k in range(1, 27)]
        self.assertEqual(len(set(names)), 26)
        self.assertTrue(all(re.fullmatch(r"[A-Z][0-9A-Z]{7}", n) for n in names))
        for bad in (0, 27):
            with self.assertRaises(ValueError):
                et.edf_host_name(bad, "20270301_101500")

    def test_message_offsets_are_floored_whole_ms(self):
        self.assertEqual(et.format_message("STIM_ONSET B1T1", 0.0129), "12 STIM_ONSET B1T1")
        self.assertEqual(et.format_message("X", 0.0), "0 X")
        self.assertEqual(et.format_message("X", -0.001), "0 X")
        self.assertEqual(et.format_message("TRIALID B1T1"), "TRIALID B1T1")

    def test_validation_parsing_and_recommendation(self):
        msg = ("VALIDATION HV9 L LEFT  GOOD ERROR 0.41 avg. 0.88 max OFFSET 0.2 deg.\n"
               "VALIDATION HV9 R RIGHT FAIR ERROR 0.62 avg. 1.31 max OFFSET 0.3 deg.")
        out = et.parse_validation_message(msg)
        self.assertEqual((out["validation_avg_err_deg"], out["validation_max_err_deg"]), (0.62, 1.31))
        self.assertEqual((out["validation_eye"], out["calibration_result"]), ("RIGHT", "FAIR"))
        self.assertEqual(et.meets_recommendation(0.32, 0.71), "1")
        self.assertEqual(et.meets_recommendation(0.62, 1.31), "0")
        self.assertEqual(et.meets_recommendation("", ""), "")
        self.assertEqual(et.parse_validation_message("")["validation_avg_err_deg"], "")

    def test_setup_commands_use_surface_pixels(self):
        cmds = et.setup_commands(1920, 1080)
        self.assertIn("screen_pixel_coords = 0 0 1919 1079", cmds)
        self.assertIn("sample_rate 1000", cmds)
        self.assertIn("calibration_type = HV9", cmds)
        self.assertTrue(any(c.startswith("file_sample_data") and "AREA" in c for c in cmds))
        # EyeLink's default target area unless the task widens it; logged in the part rows.
        self.assertIn("calibration_area_proportion = 0.88 0.83", cmds)
        self.assertIn("validation_area_proportion = 0.88 0.83", cmds)
        tr = et.make_tracker("simulated", write_asc=False)
        tr.open_session((1920, 1080), {"px_per_deg": 37.9, "calibration_area_proportion": (0.93, 0.92)})
        self.assertIn("calibration_area_proportion = 0.93 0.92", tr.commands)
        self.assertIn("validation_area_proportion = 0.93 0.92", tr.commands)
        fields = tr.session_fields()
        self.assertEqual((fields["calibration_area_proportion"], fields["validation_area_proportion"]),
                         ("0.93 0.92", "0.93 0.92"))
        self.assertLessEqual({"calibration_area_proportion", "validation_area_proportion"}, set(et.ET_BLOCK_FIELDS))
        self.assertEqual(et.NullTracker().session_fields()["calibration_area_proportion"], "")

    def test_make_tracker_modes(self):
        self.assertIsInstance(et.make_tracker("none"), et.NullTracker)
        self.assertIsInstance(et.make_tracker("simulated"), et.SimulatedTracker)
        self.assertEqual(et.make_tracker("dummy").mode, "dummy")
        with self.assertRaises(et.EyeTrackerError):
            et.make_tracker("tobii")

    def test_eyelink_without_pylink_fails_loudly(self):
        # sys.modules["pylink"] = None makes "import pylink" raise ImportError, installed or not.
        for mode in ("eyelink", "dummy"):
            tr = et.make_tracker(mode)
            with patch.dict(sys.modules, {"pylink": None}):
                with self.assertRaises(et.EyeTrackerError) as cm:
                    tr.open_session((1280, 720), {})
            self.assertIsInstance(cm.exception.__cause__, ImportError)
            self.assertIn("sr-research-pylink", str(cm.exception))


class TimingRuleTests(unittest.TestCase):
    def test_blocking_call_inside_window_raises_and_is_logged(self):
        c = Clock()
        tr = et.SimulatedTracker(c.now, c.wait)
        tr.open_session((1280, 720), {"px_per_deg": 30})
        tr.begin_response_window(c.now())
        with self.assertRaises(et.EyeTrackerError):
            tr.start_recording()
        self.assertEqual(tr.window_violations, ["start_recording"])
        dur = tr.message("STIM_ONSET T1", 0.0)
        stats = tr.end_response_window()
        self.assertEqual(stats["et_n_msgs_in_window"], 1)
        self.assertEqual(stats["et_msg_max_send_ms"], round(dur, 4))
        tr.start_recording()          # fine outside the window
        self.assertTrue(tr.recording)
        names = [n for n, _, _ in tr.blocking_log]
        self.assertIn("start_recording", names)

    def test_null_tracker_is_inert(self):
        tr = et.NullTracker()
        tr.open_session((800, 600), {})
        tr.message("x")
        self.assertEqual(tr.clock_pair()["et_clock_tracker_ms"], "")
        self.assertEqual(tr.close_and_transfer()["edf_transfer_status"], "no_tracker")
        # Nothing is sent, so a response window reports no message (blank, not "1 message").
        tr.begin_response_window(1.0)
        tr.message("STIM_ONSET B1P1T1", 0.0)
        self.assertEqual(tr.end_response_window(), {"et_msg_max_send_ms": "", "et_n_msgs_in_window": ""})
        self.assertEqual(tr.edf_file_for_rows(), "")


class SimulatedTrackerTests(unittest.TestCase):
    def test_clock_offset_drift_and_message_stamps(self):
        c = Clock(1000.0)
        tr = et.SimulatedTracker(c.now, c.wait, offset_ms=4_000_000.0, drift_ppm=50.0)
        t0 = tr.tracker_ms_at(1000.0)
        self.assertAlmostEqual(tr.tracker_ms_at(1010.0) - t0, 10_000.0 * 1.00005)
        c.t = 1001.2345
        tr.message("STIM_ONSET T1", 0.0025)
        stamp, line = tr.messages[-1]
        self.assertEqual(line, "2 STIM_ONSET T1")
        self.assertEqual(stamp, int(tr.tracker_ms_at(1001.2345) // 1))
        pair = tr.clock_pair()
        self.assertAlmostEqual(pair["et_clock_tracker_ms"], tr.tracker_ms_at(pair["et_clock_getsecs_s"]))

    def test_trial_writes_asc_with_events_and_truth(self):
        c = Clock(2000.0)
        tr = et.SimulatedTracker(c.now, c.wait, seed=3)
        tr.open_session((1280, 720), {"px_per_deg": 30.0})
        with tempfile.TemporaryDirectory() as td:
            tr.open_block_file("A0000001", str(Path(td) / "b01.edf"))
            tr.calibrate()
            tr.message("TRIALID B1T1")
            tr.start_recording()
            c.wait(0.75)
            onset = c.now()
            tr.message("STIM_ONSET B1T1", 0.0)
            c.wait(2.5)
            tr.message("RESPONSE conflict D", 0.0)
            tr.message("!V IAREA RECTANGLE 1 500 20 780 140 AID", c.now() - onset)
            for k, v in (("aoi_aid_x", 500), ("aoi_aid_y", 20), ("aoi_aid_w", 280), ("aoi_aid_h", 120),
                         ("aoi_aid_vx", 0), ("aoi_aid_vy", 0)):
                tr.trial_var(k, v)
            tr.message("TRIAL_RESULT 1")
            tr.stop_recording()
            out = tr.close_and_transfer()
            self.assertEqual(out["edf_transfer_status"], "simulated_asc")
            text = Path(out["edf_local_path"]).read_text()
            self.assertTrue(out["edf_local_path"].endswith(".asc"))
        for token in ("START\t", "SFIX R", "EFIX R", "ESACC R", "MSG\t", "END\t", "TRIALID B1T1"):
            self.assertIn(token, text)
        truth = tr.truth[-1]
        self.assertEqual(truth["et_trialid"], "B1T1")
        self.assertAlmostEqual(truth["end_ms"] - truth["onset_ms"], 2500.0, delta=1.0)
        self.assertIsNotNone(truth["pupil_baseline"])


@unittest.skipUnless(HAVE_PYLINK, "SR Research pylink not installed in this Python")
class PylinkDummyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()

    def test_dummy_session_block_trial_and_transfer(self):
        c = Clock()
        tr = et.make_tracker("dummy", clock_fn=c.now, wait_fn=c.wait)
        screen = pygame.display.set_mode((1280, 720))
        tr.open_session((1280, 720), {"px_per_deg": 30.0}, screen=screen)
        self.assertEqual(tr.tracker_version, "DUMMY")
        with tempfile.TemporaryDirectory() as td:
            tr.open_block_file(et.edf_host_name(1, "20270301_101500"), str(Path(td) / "x.edf"), preamble="test")
            cal = tr.calibrate()
            self.assertEqual(cal["calibration_done"], 0)
            self.assertEqual(tr.drift_check(640, 360)["drift_check_status"], "dummy")
            tr.message("TRIALID T1")
            tr.start_recording()
            self.assertIsNone(tr.tracker_time())
            self.assertEqual(tr.clock_pair()["et_clock_tracker_ms"], "")
            tr.begin_response_window(c.now())
            tr.message("STIM_ONSET T1", 0.0)
            self.assertEqual(tr.end_response_window()["et_n_msgs_in_window"], 1)
            tr.stop_recording()
            out = tr.close_and_transfer()
            self.assertEqual(out["edf_transfer_status"], "dummy_no_file")
        tr.close_session()
        self.assertFalse(tr.session_open)
        self.assertEqual(tr.window_violations, [])

    def test_real_custom_display_subclass(self):
        import pylink
        import eyelink_pygame_display as eld
        screen = pygame.display.set_mode((800, 600))
        disp = eld.make_pygame_display(pylink, screen, bg_color=(128, 128, 128), fg_color=(30, 30, 30),
                                       flip=lambda: None, event_source=lambda: [])
        self.assertIsInstance(disp, pylink.EyeLinkCustomDisplay)
        disp.setup_cal_display()
        disp.draw_cal_target(400, 300)
        self.assertEqual(disp.targets_drawn, [(400, 300)])
        disp.setup_image_display(192, 160)
        disp.set_image_palette([0, 255], [0, 255], [0, 255])
        for row in range(1, 161):
            disp.draw_image_line(192, row, 160, bytes([row % 2] * 192))
        disp.exit_image_display()
        self.assertEqual(eld.pylink_key_code(pylink, pygame.K_RETURN, "\r"), pylink.ENTER_KEY)
        self.assertEqual(eld.pylink_key_code(pylink, pygame.K_ESCAPE, "\x1b"), pylink.ESC_KEY)


if __name__ == "__main__":
    unittest.main()
