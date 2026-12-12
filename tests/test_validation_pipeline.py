"""Whole validation chain on a pilot-size simulated session (subprocess; dummy driver only;
simulated eye tracker): task -> ground truth -> tracker-message timing and placement checks ->
collate_data.R -> validate_collated_data.R -> DMC preparer/check -> linear models -> gaze measures
on the simulated ASC files vs the tracker's true measures.
Also checks that the validators reject corrupted data and that exported design tables are current.
"""

import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "analysis"))
RSCRIPT = shutil.which("Rscript")


class DesignTablesTests(unittest.TestCase):
    def test_exported_design_tables_are_current(self):
        import export_design_tables as ex
        self.assertEqual(ex.TABLE_PATH.read_text(), ex.counterbalance_csv(),
                         "run python analysis/export_design_tables.py")
        self.assertEqual(ex.CONSTANTS_PATH.read_text(), ex.constants_json(),
                         "run python analysis/export_design_tables.py")


@unittest.skipUnless(RSCRIPT, "Rscript required for the collation/analysis chain")
class PilotChainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        cls.out = Path(cls.td.name) / "sim"
        env = dict(os.environ, SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy")
        cls.proc = subprocess.run(
            [sys.executable, str(ROOT / "tests" / "simulate_sessions.py"), "--pilot", "--participants", "6",
             "--seed", "11", "--stub-draw", "--outdir", str(cls.out)],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=900)
        cls.report = json.loads((cls.out / "simulation_report.json").read_text())

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def rscript(self, *args):
        return subprocess.run([RSCRIPT, *map(str, args)], cwd=str(ROOT), capture_output=True, text=True, timeout=300)

    def test_simulated_session_passes_whole_chain(self):
        self.assertEqual(self.proc.returncode, 0, self.proc.stdout[-4000:] + self.proc.stderr[-4000:])
        r = self.report
        self.assertTrue(r["passed"])
        self.assertEqual(r["n_trials"], 160)         # 40 + 3 conditions x 2 parts x 20
        self.assertEqual(r["row_mismatches"], 0)
        import simulate_sessions as sim
        self.assertEqual(set(r["edge_cases"]), set(sim.EDGE_CASE_RATES) | {"normal"})
        for label, s in r["edge_cases"].items():
            self.assertEqual(s["ok"], s["n"], label)
            self.assertLess(s["max_abs_rt_err_s"], 1e-9, label)
        self.assertEqual(r["edge_cases"]["deadline_minus_1us_late"]["retrieved_after_deadline"],
                         r["edge_cases"]["deadline_minus_1us_late"]["n"])
        for step in ("collate", "validate", "prepare_dmc", "check_dmc_input", "linear_models", "gaze_measures",
                     "collated_vs_truth"):
            self.assertEqual(r["chain"][step]["returncode"], 0, (step, r["chain"][step]["tail"][-3000:]))
        self.assertIn("VALIDATION PASS", r["chain"]["validate"]["tail"])
        self.assertIn("DMC INPUT PASS", r["chain"]["check_dmc_input"]["tail"])
        self.assertIn("[GAZE] PASS", r["chain"]["gaze_measures"]["tail"])
        self.assertIn("120 trials compared, 0 mismatches", r["chain"]["gaze_measures"]["tail"])

    def test_session_structure_parts_and_recordings(self):
        s = self.report["session_structure"]
        self.assertEqual(s["failures"], 0, s["first_failures"])
        st = s["by_participant"]["6"]
        self.assertEqual((len(st["parts"]), st["tracker_rows"], st["break_screens"]), (7, 6, 3))
        with (self.out / "data" / "data_eye_tracking_tracker_blocks.csv").open(newline="") as f:
            tb = list(csv.DictReader(f))
        with (self.out / "data" / "data_eye_tracking.csv").open(newline="") as f:
            rows = list(csv.DictReader(f))
        order = rows[0]["block_order"].split("|")
        self.assertEqual([(r["block"], r["part"]) for r in tb], [(b, p) for b in order for p in ("1", "2")])
        self.assertEqual([r["calibration_done"] for r in tb], ["1", "0", "0", "0", "0", "0"])
        self.assertEqual({r["et_mode"] for r in rows if r["block"] == "CALIBRATION"}, {"none"})
        self.assertEqual({r["et_mode"] for r in rows if r["block"] != "CALIBRATION"}, {"simulated"})

    def test_tracker_message_timing_and_placement(self):
        r = self.report
        tm = r["tracker_messages"]
        self.assertEqual(tm["failures"], 0, tm["first_failures"])
        for word in ("STIM_ONSET", "FIXATION_ONSET", "FEEDBACK_ONSET"):
            self.assertEqual(tm["by_event"][word]["n"], 120, word)     # main blocks only
            self.assertLess(tm["by_event"][word]["max_abs_err_ms"], 1.0 + 1e-3, word)
        self.assertEqual(tm["by_event"]["RESPONSE"]["n"] + tm["by_event"].get("TIMEOUT", {"n": 0})["n"], 120)
        self.assertLess(tm["by_event"]["et_onset_tracker_ms"]["max_abs_err_ms"], 0.1)
        p = r["placement"]["6"]
        self.assertEqual(p["violations"], 0)
        self.assertEqual(p["n_windows"], 160)
        self.assertGreater(p["min_clearance_ms"], 0)
        self.assertEqual(p["calls"]["start_recording"], 120)
        self.assertEqual(p["calls"]["stop_recording"], 120)

    def test_comparator_detects_a_2ns_rt_error(self):
        import simulate_sessions as sim
        truth = sim.load_ground_truth(self.out / "ground_truth.csv")
        path = next((self.out / "output").glob("results_p006_*_b00_ALL.csv"))
        with path.open(newline="") as f:
            rows = list(csv.DictReader(f))
        failures, _ = sim.compare_rows(truth, rows)
        self.assertEqual(failures, [])
        i = next(k for k, g in enumerate(truth) if g["expected_response"] != "TIMEOUT")
        rows[i] = dict(rows[i], rt_s=repr(float(rows[i]["rt_s"]) + 2e-9))
        failures, _ = sim.compare_rows(truth, rows)
        self.assertEqual(len(failures), 1)
        self.assertIn("rt error", failures[0])

    def corrupted(self, mutate, name="data_eye_tracking.csv"):
        dest = Path(self.td.name) / f"bad_{mutate.__name__}"
        shutil.copytree(self.out / "data", dest)
        path = dest / name
        with path.open(newline="") as f:
            rows = list(csv.DictReader(f))
        mutate(rows)
        with path.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        return dest

    def test_validator_requires_vsync_unless_dummy_allowed(self):
        run = self.rscript(ROOT / "tests" / "validate_collated_data.R", self.out / "data", "--expect-pilot")
        self.assertEqual(run.returncode, 1)
        self.assertIn("FAIL  display_sync in {vsync_verified}", run.stdout)

    def test_validator_rejects_corrupted_rows(self):
        def shift_rt(rows):
            r = next(r for r in rows if r["response"] != "TIMEOUT")
            r["rt_s"] = repr(float(r["rt_s"]) + 1e-6)

        def wrong_correct(rows):
            r = next(r for r in rows if r["response"] != "TIMEOUT")
            r["correct"] = str(1 - int(float(r["correct"])))

        def drop_trial(rows):
            del rows[50]

        def overlapping_aoi(rows):
            r = rows[60]
            r["aoi_ac2_x"], r["aoi_ac2_y"] = r["aoi_ac1_x"], r["aoi_ac1_y"]
            r["aoi_ac2_vx"], r["aoi_ac2_vy"] = r["aoi_ac1_vx"], r["aoi_ac1_vy"]

        def aircraft_over_counter(rows):
            r = rows[65]
            r["aoi_ac1_x"], r["aoi_ac1_y"] = r["aoi_progress_x"], r["aoi_progress_y"]

        def speed_below_the_screen(rows):
            r = rows[68]           # data block 5 px past the bottom edge (the AOI without its padding)
            r["aoi_ac2_y"] = str(float(r["screen_height_px"]) + 5 - float(r["aoi_ac2_h"]) + float(r["aoi_pad_px"]))

        def moved_guide(rows):
            rows[66]["aoi_guide_x"] = str(float(rows[66]["aoi_guide_x"]) + 1.0)

        def message_in_window(rows):
            rows[70]["et_n_msgs_in_window"] = "2"

        for mutate, expect in ((shift_rt, "rt_s == response_timestamp_s - stimulus_onset_s"),
                               (wrong_correct, "correct == (response == stimulus)"),
                               (drop_trial, "global_trial contiguous"),
                               (overlapping_aoi, "padded AC1 and AC2 never overlap"),
                               (aircraft_over_counter, "padded AC1 and PROGRESS never overlap"),
                               (speed_below_the_screen, "AC2 and its data block are wholly on the screen"),
                               (moved_guide, "GUIDE AOI identical on every trial of a session"),
                               (message_in_window, "one message (STIM_ONSET) inside each response window")):
            run = self.rscript(ROOT / "tests" / "validate_collated_data.R", self.corrupted(mutate),
                               "--allow-dummy-display", "--expect-pilot")
            self.assertEqual(run.returncode, 1, mutate.__name__)
            failed = [line for line in run.stdout.splitlines() if line.startswith("  FAIL")]
            self.assertTrue(any(expect in line for line in failed), (mutate.__name__, failed))

    def test_validator_rejects_wrong_parts_and_recordings(self):
        def swapped_parts(rows):
            for r in rows:
                if r["block"] == "MANUAL":
                    r["part"] = {"1": "2", "2": "1"}[r["part"]]

        def aid_error_moved_between_parts(rows):      # condition total still exact, parts not
            a2 = [r for r in rows if r["block"] == "AUTOMATION2"]
            next(r for r in a2 if r["part"] == "1" and float(r["aid_correct"]) == 1)["aid_correct"] = "0"
            next(r for r in a2 if r["part"] == "2" and float(r["aid_correct"]) == 0)["aid_correct"] = "1"

        def recorded_calibration(rows):
            r = next(r for r in rows if r["block"] == "CALIBRATION")
            r["et_mode"], r["edf_file"] = "simulated", "x_b01_CALIBRATION.asc"

        def one_edf_for_two_parts(rows):
            main = [r for r in rows if r["block"] == "MANUAL"]
            for r in main:
                r["edf_file"] = main[0]["edf_file"]

        def missing_part_edf(tb):
            del tb[3]

        def calibration_edf_row(tb):
            tb.append(dict(tb[0], block="CALIBRATION", block_idx="1", part="1"))

        def default_calibration_area(tb):
            for r in tb:
                r["calibration_area_proportion"] = r["validation_area_proportion"] = "0.88 0.83"

        def other_validation_area(tb):
            tb[0]["validation_area_proportion"] = "0.88 0.83"

        def late_first_setup(tb):
            tb[0]["calibration_done"], tb[1]["calibration_done"] = "0", "1"

        trials, tracker = "data_eye_tracking.csv", "data_eye_tracking_tracker_blocks.csv"
        for mutate, name, expect in (
                (swapped_parts, trials, "FAIL  participant 6 parts consecutive and in order"),
                (aid_error_moved_between_parts, trials, "FAIL  participant 6 AUTOMATION2 part 1: 12/20 aid-correct"),
                (recorded_calibration, trials, "FAIL  et_mode == none on CALIBRATION rows"),
                (one_edf_for_two_parts, trials, "FAIL  one EDF per main-block part"),
                (missing_part_edf, tracker, "FAIL  one tracker row (EDF) for every main-block part"),
                (calibration_edf_row, tracker, "FAIL  no tracker row (EDF) for CALIBRATION"),
                (default_calibration_area, tracker, "FAIL  calibration targets reach every fixed AOI centre"),
                (other_validation_area, tracker, "FAIL  validation area == calibration area"),
                (late_first_setup, tracker, "FAIL  first tracker set-up")):
            with self.subTest(mutate.__name__):
                dest = self.corrupted(mutate, name)
                run = self.rscript(ROOT / "tests" / "validate_collated_data.R", dest,
                                   "--allow-dummy-display", "--expect-pilot")
                self.assertEqual(run.returncode, 1)
                self.assertIn(expect, run.stdout)
                if mutate is aid_error_moved_between_parts:
                    self.assertIn("PASS  participant 6 AUTOMATION2 (all parts): 26/40 aid-correct", run.stdout)
        prep = subprocess.run([sys.executable, str(ROOT / "analysis" / "prepare_dmc_trials.py"), "--data",
                               str(Path(self.td.name) / "bad_swapped_parts"), "--out",
                               str(Path(self.td.name) / "dmc_swapped"), "--include-pilot"],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(prep.returncode, 1)
        self.assertIn("parts not in presented order", prep.stderr)

    def test_validator_requires_eyelink_on_real_data(self):
        dest = Path(self.td.name) / "as_real"
        shutil.copytree(self.out / "data", dest)
        for name in ("data_eye_tracking.csv", "data_eye_tracking_tracker_blocks.csv"):
            path = dest / name
            with path.open(newline="") as f:
                rows = list(csv.DictReader(f))
            for r in rows:
                r["pilot"] = "0"
            with path.open("w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
        run = self.rscript(ROOT / "tests" / "validate_collated_data.R", dest, "--allow-dummy-display")
        self.assertEqual(run.returncode, 1)
        self.assertIn("FAIL  et_mode == eyelink on every non-pilot main-block row", run.stdout)
        run = self.rscript(ROOT / "tests" / "validate_collated_data.R", dest, "--allow-dummy-display",
                           "--allow-no-eyetracker")
        self.assertNotIn("FAIL  et_mode == eyelink", run.stdout)

    def test_dmc_preparer_refuses_pilot_without_flag(self):
        run = subprocess.run([sys.executable, str(ROOT / "analysis" / "prepare_dmc_trials.py"), "--data",
                              str(self.out / "data"), "--out", str(Path(self.td.name) / "dmc_noflag")],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 1)
        self.assertIn("--include-pilot", run.stderr)

    def test_display_check_and_ground_truth_files(self):
        checks = list((self.out / "output").glob("results_p006_*_PILOT_DISPLAY_CHECK.csv"))
        self.assertEqual(len(checks), 1)
        with (self.out / "data" / "data_eye_tracking_display_checks.csv").open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["sync_mode"] for r in rows], ["dummy_driver"])
        with (self.out / "ground_truth.csv").open() as f:
            self.assertEqual(len(list(csv.DictReader(f))), 160)
        with (self.out / "gaze_truth.csv").open() as f:
            self.assertEqual(len(list(csv.DictReader(f))), 120)
        ascs = sorted(p.name for p in (self.out / "output").glob("results_p006_*_PILOT_b0*.asc"))
        self.assertEqual(len(ascs), 6)
        self.assertFalse(any("CALIBRATION" in n for n in ascs))


if __name__ == "__main__":
    unittest.main()
