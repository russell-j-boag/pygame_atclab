"""Whole validation chain on a pilot-size simulated session (subprocess; dummy driver only):
task -> ground truth -> collate_data.R -> validate_collated_data.R -> DMC preparer/check -> linear models.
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
        self.assertEqual(r["n_trials"], 120)
        self.assertEqual(r["row_mismatches"], 0)
        import simulate_sessions as sim
        self.assertEqual(set(r["edge_cases"]), set(sim.EDGE_CASE_RATES) | {"normal"})
        for label, s in r["edge_cases"].items():
            self.assertEqual(s["ok"], s["n"], label)
            self.assertLess(s["max_abs_rt_err_s"], 1e-9, label)
        self.assertEqual(r["edge_cases"]["deadline_minus_1us_late"]["retrieved_after_deadline"],
                         r["edge_cases"]["deadline_minus_1us_late"]["n"])
        for step in ("collate", "validate", "prepare_dmc", "check_dmc_input", "linear_models", "collated_vs_truth"):
            self.assertEqual(r["chain"][step]["returncode"], 0, (step, r["chain"][step]["tail"][-3000:]))
        self.assertIn("VALIDATION PASS", r["chain"]["validate"]["tail"])
        self.assertIn("DMC INPUT PASS", r["chain"]["check_dmc_input"]["tail"])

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

    def corrupted(self, mutate):
        dest = Path(self.td.name) / f"bad_{mutate.__name__}"
        shutil.copytree(self.out / "data", dest)
        path = dest / "data_aid_confidence.csv"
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

        for mutate, expect in ((shift_rt, "rt_s == response_timestamp_s - stimulus_onset_s"),
                               (wrong_correct, "correct == (response == stimulus)"),
                               (drop_trial, "global_trial contiguous")):
            run = self.rscript(ROOT / "tests" / "validate_collated_data.R", self.corrupted(mutate),
                               "--allow-dummy-display", "--expect-pilot")
            self.assertEqual(run.returncode, 1, mutate.__name__)
            self.assertIn(expect, run.stdout, mutate.__name__)

    def test_dmc_preparer_refuses_pilot_without_flag(self):
        run = subprocess.run([sys.executable, str(ROOT / "analysis" / "prepare_dmc_trials.py"), "--data",
                              str(self.out / "data"), "--out", str(Path(self.td.name) / "dmc_noflag")],
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 1)
        self.assertIn("--include-pilot", run.stderr)

    def test_display_check_and_ground_truth_files(self):
        checks = list((self.out / "output").glob("results_p006_*_PILOT_DISPLAY_CHECK.csv"))
        self.assertEqual(len(checks), 1)
        with (self.out / "data" / "data_aid_confidence_display_checks.csv").open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["sync_mode"] for r in rows], ["dummy_driver"])
        with (self.out / "ground_truth.csv").open() as f:
            self.assertEqual(len(list(csv.DictReader(f))), 120)


if __name__ == "__main__":
    unittest.main()
