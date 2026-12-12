"""analysis/gaze_measures.py on ASC files with known answers: a hand-built trial
(moving AOI, blink, clipped fixation, offset messages), a binocular file, and
trials written by the simulated tracker compared with its true measures."""

import csv
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
sys.path.insert(0, str(ROOT / "analysis"))
import gaze_measures as gm
import eyetracker as et

AOIS = {"aid": (500, 20, 280, 120, 0, 0), "ac1": (100, 300, 200, 150, 10, 0),
        "ac2": (900, 400, 200, 150, 0, 0), "timer": (0, 0, 100, 60, 0, 0),
        "progress": (1100, 0, 180, 80, 0, 0), "guide": (0, 250, 90, 210, 0, 0)}


def aoi_row(**extra):
    row = {f"aoi_{n}_{p}": str(v) for n, vals in AOIS.items() for p, v in zip(("x", "y", "w", "h", "vx", "vy"), vals)}
    row.update(participant_id="1", et_trialid="T1", edf_file="x.edf", et_onset_tracker_ms="2000.3",
               et_clock_gap_ms="0.02")
    row.update(extra)
    return row


def hand_asc():
    lines = ["** CONVERTED FROM TEST", "MSG\t900 DISPLAY_COORDS 0 0 1279 719",
             "MSG\t1000 TRIALID T1", "START\t1000 \tRIGHT\tSAMPLES\tEVENTS",
             "MSG\t2000 0 STIM_ONSET T1", "MSG\t4005 5 RESPONSE conflict D"]
    for t in range(1800, 2000, 10):
        lines.append(f"{t}\t  640.0\t  360.0\t  900.0\t...")
    for t in range(2000, 4000, 10):
        p = 0.0 if 3000 <= t < 3100 else 1000.0
        lines.append(f"{t}\t  640.0\t  360.0\t  {p:.1f}\t...")
    fix = [(1500, 2099, 600, 640.0, 360.0), (2150, 2449, 300, 640.0, 80.0), (2500, 2899, 400, 200.0, 375.0),
           (2950, 2999, 50, 1000.0, 475.0), (3150, 3449, 300, 640.0, 80.0), (3500, 4199, 700, 50.0, 30.0)]
    for s, e, d, x, y in fix:
        lines.append(f"SFIX R   {s}")
        lines.append(f"EFIX R   {s}\t{e}\t{d}\t  {x:.1f}\t  {y:.1f}\t   950")
    lines += ["SBLINK R 3000", "EBLINK R 3000\t3099\t100", "END\t4300 \tSAMPLES\tEVENTS\tRES\t 38.00\t 36.00"]
    return "\n".join(lines) + "\n"


class HandBuiltTests(unittest.TestCase):
    def test_known_answers(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.asc"
            p.write_text(hand_asc())
            trials = gm.parse_asc(p)
        m = gm.trial_measures(trials["T1"], aoi_row())
        self.assertEqual((m["onset_ms"], m["end_ms"], m["window_ms"]), (2000.0, 4000.0, 2000.0))
        self.assertEqual(m["first_fix_latency_aid_ms"], 150.0)
        self.assertEqual((m["dwell_aid_ms"], m["dwell_ac1_ms"], m["dwell_ac2_ms"], m["dwell_timer_ms"]),
                         (600.0, 400.0, 50.0, 500.0))
        self.assertEqual(m["dwell_stim_ms"], 450.0)
        self.assertAlmostEqual(m["prop_aid"], .3)
        self.assertAlmostEqual(m["prop_stim"], .225)
        self.assertEqual(m["n_transitions_aid_stim"], 2)
        self.assertEqual(m["n_blinks"], 1)
        self.assertEqual(m["n_fixations"], 6)
        self.assertEqual((m["pupil_baseline"], m["pupil_mean"], m["pupil_bc"]), (900.0, 1000.0, 100.0))
        self.assertAlmostEqual(m["prop_missing_samples"], .05)
        self.assertAlmostEqual(m["onset_vs_clock_pair_ms"], -0.3)

    def test_counter_and_guide_cross(self):
        # The first aid fixation moved to the trial counter, the AC1 fixation to the guide cross.
        text = (hand_asc().replace("EFIX R   2150\t2449\t300\t  640.0\t  80.0", "EFIX R   2150\t2449\t300\t  1190.0\t  30.0")
                .replace("EFIX R   2500\t2899\t400\t  200.0", "EFIX R   2500\t2899\t400\t  50.0"))
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.asc"
            p.write_text(text)
            m = gm.trial_measures(gm.parse_asc(p)["T1"], aoi_row())
        self.assertEqual((m["dwell_progress_ms"], m["dwell_guide_ms"], m["dwell_aid_ms"], m["dwell_ac1_ms"]),
                         (300.0, 400.0, 300.0, 0.0))
        self.assertEqual((m["prop_progress"], m["prop_guide"], m["prop_timer"]), (.15, .2, .25))
        self.assertEqual(m["n_transitions_aid_stim"], 1)      # AC2 -> aid; counter and guide cross are skipped

    def test_moving_aoi_is_used(self):
        # At 10 px/s AC1 has moved ~7 px by the fixation midpoint (0.7 s after onset): x = 104 is
        # outside it then, but inside the AOI's onset position.
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.asc"
            p.write_text(hand_asc().replace("EFIX R   2500\t2899\t400\t  200.0", "EFIX R   2500\t2899\t400\t  104.0"))
            m = gm.trial_measures(gm.parse_asc(p)["T1"], aoi_row())
        self.assertEqual(m["dwell_ac1_ms"], 0.0)
        static = aoi_row(aoi_ac1_vx="0")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.asc"
            p.write_text(hand_asc().replace("EFIX R   2500\t2899\t400\t  200.0", "EFIX R   2500\t2899\t400\t  104.0"))
            m = gm.trial_measures(gm.parse_asc(p)["T1"], static)
        self.assertEqual(m["dwell_ac1_ms"], 400.0)

    def test_timeout_and_binocular(self):
        text = ("MSG\t1000 TRIALID T2\nSTART\t1000 \tLEFT\tRIGHT\tSAMPLES\tEVENTS\nMSG\t2000 0 STIM_ONSET T2\n"
                "MSG\t12003 3 TIMEOUT\n"
                "EFIX L   2100\t2399\t300\t  640.0\t  80.0\t 900\n"
                "EFIX R   2100\t2399\t300\t  200.0\t  375.0\t 900\n"
                "2100\t 640.0\t 80.0\t 800.0\t 200.0\t 375.0\t 1200.0\t.....\n")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "b.asc"
            p.write_text(text)
            right = gm.trial_measures(gm.parse_asc(p)["T2"], aoi_row(et_trialid="T2"))
            left = gm.trial_measures(gm.parse_asc(p, eye="L")["T2"], aoi_row(et_trialid="T2"))
        self.assertEqual(right["window_ms"], 10000.0)
        self.assertEqual((right["dwell_ac1_ms"], right["dwell_aid_ms"], right["pupil_mean"]), (300.0, 0.0, 1200.0))
        self.assertEqual((left["dwell_ac1_ms"], left["dwell_aid_ms"], left["pupil_mean"]), (0.0, 300.0, 800.0))


class SimulatedTrackerTests(unittest.TestCase):
    def test_measures_match_simulated_truth(self):
        class Clock:
            t = 3000.0
        c = Clock()

        def wait(s):
            c.t += s
        tr = et.SimulatedTracker(lambda: c.t, wait, seed=11, drift_ppm=40.0)
        tr.open_session((1280, 720), {"px_per_deg": 30.0})
        rng = random.Random(2)
        rows = []
        with tempfile.TemporaryDirectory() as td:
            tr.open_block_file("A0000001", str(Path(td) / "blk.edf"))
            for i in range(1, 41):
                tid = f"B1T{i}"
                row = aoi_row(et_trialid=tid, edf_file="blk.asc")
                tr.message(f"TRIALID {tid}")
                tr.start_recording()
                c.t += 0.75
                onset = c.t
                tr.message(f"STIM_ONSET {tid}", 0.0)
                rt = rng.choice([0.0, rng.uniform(0.3, 9.0), None])
                c.t += 10.0 if rt is None else rt
                if rt is None:
                    tr.message("TIMEOUT", c.t - (onset + 10.0))
                else:
                    tr.message("RESPONSE conflict D", 0.0)
                c.t += 0.4
                for k, v in row.items():
                    if k.startswith("aoi_"):
                        tr.trial_var(k, v)
                tr.stop_recording()
                rows.append(row)
            out = tr.close_and_transfer()
            trials = gm.parse_asc(out["edf_local_path"])
        truth = {t["et_trialid"]: t for t in tr.truth}
        for row in rows:
            m = gm.trial_measures(trials[row["et_trialid"]], row)
            t = truth[row["et_trialid"]]
            for k in gm.TRUTH_FIELDS:
                if t[k] is None:
                    self.assertEqual(m[k], "", (row["et_trialid"], k))
                else:
                    self.assertAlmostEqual(float(m[k]), float(t[k]), places=6, msg=(row["et_trialid"], k))


if __name__ == "__main__":
    unittest.main()
