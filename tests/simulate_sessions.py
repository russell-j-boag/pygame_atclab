#!/usr/bin/env python3
"""Simulated participants through the real ATC aid-confidence task code.

Every session runs ``ATCLabApp.run()`` end to end (propensity items,
CALIBRATION, then MANUAL and the three aided blocks in the participant's counterbalanced order, real trial generation,
schedules, staircase, response windows, CSV writers) under the SDL *dummy*
video driver with a deterministic fake PTB clock/queue (``tests/fake_timing.py``).
Only the participant-facing screens are auto-answered and the fixation/feedback
waits advance the fake clock instead of sleeping. No window is opened.

The simulated participant follows the aid with a probability that rises with the
displayed confidence (flat in AID_NOCONF), otherwise answers from their own
judgement (accuracy rises with |DOMS - 5 NM|, ~.8 overall); RT is shifted
lognormal (shift .25 s, median ~3 s), slightly faster when following a
high-confidence aid. Edge cases (pre-onset presses, held keys, double presses,
readout stalls, responses at onset / < 200 ms / at the deadline, timeouts,
sub-millisecond RTs) are injected at fixed rates and logged in ground_truth.csv.

Then the whole downstream chain is run and checked:
output rows vs ground truth (|diff| < 1e-9 s after the CSV round trip) ->
collate_data.R -> tests/validate_collated_data.R -> analysis/prepare_dmc_trials.py
-> analysis/check_dmc_input.R -> analysis/check_linear_models.R.

Usage:
  python tests/simulate_sessions.py                       # 3 full-length participants
  python tests/simulate_sessions.py --pilot --participants 999
  python tests/simulate_sessions.py --outdir /tmp/sim --seed 7 --stub-draw
"""

from __future__ import annotations

import os

# Never open a real window, whatever the caller's environment says.
os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import time
import types
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "python", ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import pygame  # noqa: E402
import atclab as task  # noqa: E402
import response_timing as rt  # noqa: E402
from fake_timing import SimTiming  # noqa: E402

DEFAULT_PARTICIPANTS = (1, 2, 27)   # rows 1, 2, 27: D/J and J/D mappings, different orders
TOL_S = 1e-9

# Fraction of session trials per edge case (each occurs at least once per session).
EDGE_CASE_RATES = {
    "pre_onset_press": .03,          # press+release between queue start and onset -> ignored, counted
    "held_across_onset": .02,        # pressed before onset, released after, re-pressed -> counted once
    "held_from_before_window": .01,  # key already down at queue start (snapshot), released, re-pressed
    "double_press": .02,             # second (other) key 0.5 ms after the first -> ignored
    "stall_8ms": .02,                # 8/20/50 ms extra per frame: readout later, RT unchanged
    "stall_20ms": .02,
    "stall_50ms": .01,
    "at_onset": .005,                # key stamped exactly at onset -> rt 0.0, retained
    "fast_lt200": .02,               # 20-190 ms -> retained in raw data
    "deadline_minus_1us_late": .005,  # stamped 1 us before the deadline, read after expiry -> counted
    "at_deadline": .005,             # stamped exactly at the deadline -> TIMEOUT
    "after_deadline": .005,          # 0.5 ms after the deadline -> TIMEOUT
    "timeout": .01,                  # no key at all -> TIMEOUT
    "subms_rt": .05,                 # RT ending in .0005 s
}
STALL_S = {"stall_8ms": .008, "stall_20ms": .020, "stall_50ms": .050, "deadline_minus_1us_late": .050}

RT_SHIFT, RT_SCALE, RT_SIGMA = .25, 2.75, .45   # median .25 + 2.75 = 3.0 s
RT_CONF_SLOPE = -.012                           # log-RT change per confidence point (following a shown aid)
FOLLOW_NOCONF = .70                             # p(follow) when confidence is not shown
FOLLOW_INTERCEPT, FOLLOW_SLOPE = .85, .09       # logit p(follow) = a + b * (confidence - 80)
FIXATION_S, INTERTRIAL_S = .75, .40

GT_FIELDS = [
    "participant_id", "seq", "block", "trial_idx", "edge_case", "stall_s", "stimulus", "aid_label",
    "confidence_condition", "aid_confidence", "followed_aid_planned", "planned_key", "planned_response",
    "planned_offset_s", "planned_key_s", "expected_onset_s", "expected_rt_s", "expected_response",
    "expected_correct", "expected_outcome", "expected_n_ignored",
]


def p_follow(condition, confidence):
    if condition is None:
        return 0.0
    if condition == "none" or confidence is None:
        return FOLLOW_NOCONF
    return 1.0 / (1.0 + math.exp(-(FOLLOW_INTERCEPT + FOLLOW_SLOPE * (float(confidence) - 80.0))))


def p_own_correct(doms_nm):
    return .5 + .48 * (1.0 - math.exp(-abs(float(doms_nm) - task.DOMS_THRESHOLD_NM) / .9))


def assign_edge_cases(n_trials, rng):
    labels = []
    for label, rate in EDGE_CASE_RATES.items():
        labels += [label] * max(1, int(round(rate * n_trials)))
    if len(labels) > n_trials:
        raise ValueError(f"{len(labels)} edge cases do not fit in {n_trials} trials")
    labels += ["normal"] * (n_trials - len(labels))
    rng.shuffle(labels)
    return labels


class SimParticipant(SimTiming):
    """Fake PTB queue + generative participant; logs ground truth for every trial."""

    def __init__(self, pid, labels, rng, **kw):
        super().__init__(**kw)
        self.pid = int(pid)
        self.labels = labels
        self.rng = rng
        self.seq = 0
        self.block = None
        self.label = None
        self.held_key = None
        self.scheduled = False
        self.truth = []

    @staticmethod
    def key_for(says_conflict):
        return pygame.key.name(task.KEY_CONFLICT if says_conflict else task.KEY_NONCONFLICT).upper()

    def on_trial_start(self, start_s):
        leaked = [e for e in self.physical if e[0] > start_s]
        if leaked:   # a key planned for an earlier trial would land in this one: ground truth invalid
            raise AssertionError(f"key events from an earlier trial spill into trial {self.seq + 1}: {leaked}")
        self.label = self.labels[self.seq] if self.seq < len(self.labels) else "normal"
        self.stall = STALL_S.get(self.label, 0.0)
        self.scheduled = False
        self.held_key = None
        if self.label == "held_from_before_window":
            self.held_key = self.rng.choice([self.key_for(True), self.key_for(False)])
            self.key_event(self.held_key, True, start_s - .05)

    def on_trial_end(self):
        self.stall = 0.0
        self.seq += 1

    def on_draw(self, trial, trial_idx, elapsed):
        if self.scheduled:
            return
        self.scheduled = True
        start = self.window_start_s
        assert self.t == start and elapsed == 0.0, "first response frame must follow queue start"
        # Same float operations as draw (+draw_delay) then flip (+flip_delay): exact onset.
        onset = (self.t + self.draw_delay) + self.flip_delay
        aided = trial.automation is not None
        cond = getattr(trial, "confidence_condition", None) if aided else None
        conf = trial.aid_confidence if (aided and cond not in (None, "none")) else None
        truth_conflict = bool(trial.is_conflict)
        aid_conflict = aided and str(trial.automation).upper() == "CONFLICT"
        follow = aided and self.rng.random() < p_follow(cond, conf)
        if follow:
            says_conflict = aid_conflict
        else:
            own_ok = self.rng.random() < p_own_correct(trial.doms_nm)
            says_conflict = truth_conflict if own_ok else not truth_conflict
        mu = math.log(RT_SCALE) + (RT_CONF_SLOPE * (conf - 80.0) if (follow and conf is not None) else 0.0)
        rt_sample = RT_SHIFT + math.exp(mu + RT_SIGMA * self.rng.gauss(0.0, 1.0))
        key, other = self.key_for(says_conflict), self.key_for(not says_conflict)
        deadline = float(trial.deadline)
        label = self.label
        natural = round(rt_sample, 6)
        if natural >= deadline - .05:
            # Too slow: the simulated participant gives up, so no late key can spill
            # into the next trial's window (that would invalidate the ground truth).
            natural = None
        offset = natural
        n_ignored = 0
        if label == "pre_onset_press":
            self.press(self.rng.choice([key, other]), start + .002, hold_s=.002)
            n_ignored = 1
        elif label == "held_across_onset":
            offset = None if natural is None else max(natural, .30)
            self.key_event(key, True, start + .003)
            self.key_event(key, False, onset + .15)
            n_ignored = 1
        elif label == "held_from_before_window":
            offset = None if natural is None else max(natural, .25)
            self.key_event(self.held_key, False, onset + .12)
        elif label == "at_onset":
            offset = 0.0
        elif label == "fast_lt200":
            offset = round(self.rng.uniform(.02, .19), 6)
        elif label == "deadline_minus_1us_late":
            offset = deadline - 1e-6
        elif label == "at_deadline":
            offset = deadline
        elif label == "after_deadline":
            offset = deadline + .0005
        elif label == "timeout":
            offset = None
        elif label == "subms_rt" and natural is not None:
            offset = round(rt_sample, 3) + .0005
        key_s = None
        counted = False
        if offset is not None:
            key_s = onset + offset
            self.press(key, key_s, hold_s=.1)
            if label == "double_press":
                self.press(other, key_s + .0005, hold_s=.1)
            counted = offset < deadline
            if counted != (key_s < onset + deadline):
                raise AssertionError(f"float deadline ambiguity for offset {offset!r}")
        response = ("conflict" if says_conflict else "nonconflict") if counted else "TIMEOUT"
        correct = int(says_conflict == truth_conflict) if counted else None
        self.truth.append(dict(
            participant_id=self.pid, seq=self.seq + 1, block=self.block, trial_idx=trial_idx + 1,
            edge_case=label, stall_s=self.stall, stimulus=trial.conflict_status,
            aid_label=trial.automation or "", confidence_condition=cond or "",
            aid_confidence="" if conf is None else int(conf),
            followed_aid_planned=int(follow) if aided else "",
            planned_key=key if offset is not None else "",
            planned_response="conflict" if says_conflict else "nonconflict",
            planned_offset_s="" if offset is None else offset,
            planned_key_s="" if key_s is None else key_s,
            expected_onset_s=onset,
            expected_rt_s=(key_s - onset) if counted else "",
            expected_response=response,
            expected_correct="" if correct is None else correct,
            expected_outcome="too_slow" if not counted else ("correct" if correct else "incorrect"),
            expected_n_ignored=n_ignored,
        ))


def _f(x):
    return None if x in ("", None, "NA") else float(x)


def load_ground_truth(path):
    """Read ground_truth.csv back with the types compare_rows expects."""
    out = []
    with Path(path).open(newline="") as f:
        for r in csv.DictReader(f):
            g = dict(r)
            for k in ("participant_id", "seq", "trial_idx", "expected_n_ignored"):
                g[k] = int(g[k])
            for k in ("stall_s", "expected_onset_s"):
                g[k] = float(g[k])
            for k in ("planned_offset_s", "planned_key_s", "expected_rt_s"):
                g[k] = _f(g[k]) if g[k] != "" else ""
            out.append(g)
    return out


def compare_rows(truth, rows):
    """Check every output row against ground truth; returns (failures, per-label stats)."""
    failures = []
    stats = defaultdict(lambda: dict(n=0, ok=0, max_abs_rt_err_s=0.0, retrieved_after_deadline=0))
    if len(truth) != len(rows):
        failures.append(f"row count {len(rows)} != ground truth {len(truth)}")
    for g, r in zip(truth, rows):
        problems = []
        lab = g["edge_case"]
        s = stats[lab]
        s["n"] += 1

        def check(cond, msg):
            if not cond:
                problems.append(msg)

        check(r["block"] == g["block"] and int(r["trial_idx"]) == g["trial_idx"], "block/trial order")
        check(r["participant_id"] == str(g["participant_id"]), "participant_id")
        check(r["rt_timing_version"] == rt.TIMING_VERSION, "rt_timing_version")
        check(r["display_sync"] == "dummy_driver", "display_sync")
        onset = _f(r["stimulus_onset_s"])
        check(onset is not None and abs(onset - g["expected_onset_s"]) < TOL_S, "stimulus_onset_s")
        check(r["response"] == g["expected_response"], f"response {r['response']} != {g['expected_response']}")
        check(int(r["n_ignored_pre_onset_keydowns"]) == g["expected_n_ignored"], "n_ignored_pre_onset_keydowns")
        check(r["outcome"] == g["expected_outcome"], "outcome")
        if g["expected_response"] == "TIMEOUT":
            check(r["rt_s"] == "" and r["rt_ms"] == "" and r["response_timestamp_s"] == ""
                  and r["response_readout_delay_s"] == "" and r["correct"] == "", "timeout fields not blank")
        else:
            rt_s, ts = _f(r["rt_s"]), _f(r["response_timestamp_s"])
            delay = _f(r["response_readout_delay_s"])
            if None in (rt_s, ts, delay, onset):
                problems.append("missing RT fields")
            else:
                err = max(abs(rt_s - (ts - onset)), abs(rt_s - g["expected_rt_s"]),
                          abs(rt_s - g["planned_offset_s"]), abs(ts - g["planned_key_s"]))
                s["max_abs_rt_err_s"] = max(s["max_abs_rt_err_s"], err)
                check(err < TOL_S, f"rt error {err:.3g} s")
                check(abs(_f(r["rt_ms"]) - 1000.0 * rt_s) < 1e-6, "rt_ms != 1000*rt_s")
                check(delay >= 0, "negative readout delay")
                check(0 <= rt_s < float(r["deadline_s"]), "rt outside [0, deadline)")
                if lab == "deadline_minus_1us_late" and delay >= 1e-6:
                    s["retrieved_after_deadline"] += 1
            check(r["correct"] == str(g["expected_correct"]), "correct")
        late = int(r["n_late_flips"])
        if lab.startswith("stall_") and g["expected_response"] != "TIMEOUT" and g["expected_rt_s"] > .1:
            check(late >= 1 and _f(r["max_flip_interval_s"]) > 1.5 / task.FPS, "stall not seen as late flips")
        elif g["stall_s"] == 0:
            check(late == 0, "unexpected late flips")
        if problems:
            failures.append(f"p{g['participant_id']} seq {g['seq']} {g['block']}#{g['trial_idx']} "
                            f"[{lab}]: " + "; ".join(problems))
        else:
            s["ok"] += 1
    return failures, dict(stats)


def compare_collated(truth, path):
    """Timing fields after collate_data.R must still equal ground truth (|diff| < 1e-9 s)."""
    with Path(path).open(newline="") as f:
        rows = {(r["participant_id"], int(float(r["global_trial"]))): r for r in csv.DictReader(f)}
    bad, worst = [], 0.0
    for g in truth:
        r = rows.get((str(g["participant_id"]), g["seq"]))
        if r is None:
            bad.append(f"p{g['participant_id']} seq {g['seq']} missing")
            continue
        onset = _f(r["stimulus_onset_s"])
        errs = [abs(onset - g["expected_onset_s"])]
        if g["expected_response"] == "TIMEOUT":
            ok = _f(r["rt_s"]) is None and _f(r["response_timestamp_s"]) is None
        else:
            rt_s, ts = _f(r["rt_s"]), _f(r["response_timestamp_s"])
            errs += [abs(rt_s - g["expected_rt_s"]), abs(ts - g["planned_key_s"]), abs(rt_s - (ts - onset))]
            ok = r["response"] == g["expected_response"]
        worst = max(worst, max(errs))
        if not ok or max(errs) >= TOL_S:
            bad.append(f"p{g['participant_id']} seq {g['seq']} ({g['edge_case']})")
    return dict(cmd="compare collated data_aid_confidence.csv with ground truth", returncode=int(bool(bad)),
                seconds=0, tail=f"{len(truth)} trials compared; max |diff| {worst:.3g} s; {len(bad)} mismatches "
                                 + "; ".join(bad[:10]))


def _session_args(pilot):
    argv = ["atclab.py"] + (["--pilot"] if pilot else [])
    with patch.object(sys, "argv", argv):
        return task.parse_args()


def run_participant(pid, output_dir, *, pilot=False, seed=2027, stub_draw=False):
    """Run one whole session; returns (ground-truth rows, output rows, wall seconds)."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    random.seed(seed * 1000 + int(pid))               # the task's own RNG (trials, schedules)
    rng = random.Random(seed * 7919 + int(pid))       # the simulated participant
    pygame.init()
    task.configure_display_and_scaling(fullscreen=False, requested_w=1920, requested_h=1080)
    args = _session_args(pilot)
    real_flip = pygame.display.flip
    sim = SimParticipant(pid, [], rng, t0=259200.125 + 3600.0 * int(pid),
                         real_draw=None if stub_draw else task.draw_response_frame, real_flip=real_flip)
    t_wall = time.perf_counter()
    with ExitStack() as stack:
        enter = stack.enter_context
        enter(patch.object(task, "RESULTS_DIR", str(output_dir)))
        enter(patch.object(pygame, "quit", lambda: None))
        app = task.ATCLabApp(False, args, drt_enabled=bool(args.drt), fullscreen=True, timing=sim)
        app.clock = sim                                   # fake frame pacing (dummy display is not flip-paced)
        blocks = {str(b["name"]).upper(): b for b in task.BLOCKS}
        n_total = app._block_n_trials(blocks["CALIBRATION"]) + sum(
            app._block_n_trials(blocks[name]) for name in task.MAIN_BLOCK_NAMES)
        sim.labels = assign_edge_cases(n_total, rng)

        def wait(seconds):
            def _wait(*a, **k):
                assert not sim.active, "screen shown while the response queue is running"
                sim.wait(seconds)
                return {"quit": False}
            return _wait

        orig_prepare = task.ATCLabApp._prepare_block

        def prepare(self, block, block_name):
            sim.block = block_name
            return orig_prepare(self, block, block_name)

        fake_time = types.SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if not k.startswith("_")})
        fake_time.perf_counter = sim.now
        for name, value in (
            ("draw_response_frame", sim.draw),
            ("run_pretrial_fixation", wait(FIXATION_S)),
            ("run_intertrial_screen", wait(INTERTRIAL_S)),
            ("time", fake_time),
            ("PsychtoolboxKeyboard", lambda *a, **k: sim),
            ("run_participant_number_screen", lambda *a, **k: {"participant": int(pid)}),
            ("run_preblock_screen", wait(1.0)),
            ("run_endblock_screen", wait(1.0)),
            ("show_block_feedback", lambda *a, **k: None),
            ("run_slider_question", lambda *a, **k: rng.randint(40, 90)),
            ("run_likert_question", lambda *a, **k: rng.randint(task.QUESTION_SCALE_MIN, task.QUESTION_SCALE_MAX)),
            ("run_questionnaire_intro_screen", wait(1.0)),
            ("run_experiment_complete_screen", lambda *a, **k: None),
        ):
            enter(patch.object(task, name, value))
        enter(patch.object(task.ATCLabApp, "show_instructions", lambda self: None))
        enter(patch.object(task.ATCLabApp, "show_block_instructions", lambda self, name: {"quit": False}))
        enter(patch.object(task.ATCLabApp, "_prepare_block", prepare))
        enter(patch.object(pygame.display, "flip", sim.flip))
        enter(patch.object(pygame.event, "get", lambda *a, **k: []))
        app.run()
    wall = time.perf_counter() - t_wall
    matches = sorted(output_dir.glob(f"results_p{int(pid):03d}_*_b00_ALL.csv"))
    if not matches:
        raise RuntimeError(f"no b00_ALL file written for participant {pid}")
    with matches[-1].open(newline="") as f:
        rows = list(csv.DictReader(f))
    return sim.truth, rows, wall


def _run(cmd, cwd=ROOT, timeout=1800):
    t = time.perf_counter()
    proc = subprocess.run([str(c) for c in cmd], cwd=str(cwd), capture_output=True, text=True, timeout=timeout)
    out = (proc.stdout or "") + (proc.stderr or "")
    return dict(cmd=" ".join(str(c) for c in cmd), returncode=proc.returncode,
                seconds=round(time.perf_counter() - t, 2), tail=out[-6000:])


def run_chain(outdir, *, pilot, n_participants):
    """collate -> validate -> DMC preparer + R input check -> linear-model checks."""
    outdir = Path(outdir)
    steps = {}
    rscript = shutil.which("Rscript")
    if not rscript:
        return {"skipped": "Rscript not found"}
    data = outdir / "data"
    pilot_flag = ["--include-pilot"] if pilot else []
    steps["collate"] = _run([rscript, ROOT / "collate_data.R", outdir / "output", data, *pilot_flag])
    if steps["collate"]["returncode"] != 0:
        return steps
    steps["validate"] = _run([rscript, ROOT / "tests" / "validate_collated_data.R", data,
                              "--allow-dummy-display", *(["--expect-pilot"] if pilot else []),
                              "--expect-participants", str(n_participants)])
    dmc = outdir / "dmc"
    steps["prepare_dmc"] = _run([sys.executable, ROOT / "analysis" / "prepare_dmc_trials.py",
                                 "--data", data, "--out", dmc, *pilot_flag])
    if steps["prepare_dmc"]["returncode"] == 0:
        snapshot = steps["prepare_dmc"]["tail"].strip().splitlines()[-1].strip()
        steps["check_dmc_input"] = _run([rscript, ROOT / "analysis" / "check_dmc_input.R", snapshot])
    steps["linear_models"] = _run([rscript, ROOT / "analysis" / "check_linear_models.R", data,
                                   *(["--expect-pilot"] if pilot else ["--assert-simulated-directions"])])
    return steps


def simulate(participants=DEFAULT_PARTICIPANTS, outdir=None, *, pilot=False, seed=2027,
             stub_draw=False, chain=True, verbose=True):
    outdir = Path(outdir or tempfile.mkdtemp(prefix="atc_sim_"))
    if (outdir / "output").exists() and any((outdir / "output").iterdir()):
        raise SystemExit(f"{outdir}/output already has files; use a new --outdir")
    outdir.mkdir(parents=True, exist_ok=True)
    all_truth, failures, per_label, walls, n_rows = [], [], defaultdict(Counter), {}, 0
    max_err = defaultdict(float)
    for pid in participants:
        truth, rows, wall = run_participant(pid, outdir / "output", pilot=pilot, seed=seed, stub_draw=stub_draw)
        walls[int(pid)] = round(wall, 2)
        n_rows += len(rows)
        all_truth += truth
        f, stats = compare_rows(truth, rows)
        failures += f
        for lab, s in stats.items():
            per_label[lab].update(n=s["n"], ok=s["ok"], retrieved_after_deadline=s["retrieved_after_deadline"])
            max_err[lab] = max(max_err[lab], s["max_abs_rt_err_s"])
        if verbose:
            print(f"[SIM] participant {pid}: {len(rows)} trials in {wall:.1f} s wall "
                  f"({1000 * wall / max(1, len(rows)):.1f} ms/trial); {len(f)} row mismatches", flush=True)
    with (outdir / "ground_truth.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=GT_FIELDS)
        w.writeheader()
        w.writerows(all_truth)
    steps = run_chain(outdir, pilot=pilot, n_participants=len(participants)) if chain else {"skipped": "chain disabled"}
    collated = outdir / "data" / "data_aid_confidence.csv"
    if chain and collated.exists():
        steps["collated_vs_truth"] = compare_collated(all_truth, collated)
    chain_ok = all(v.get("returncode", 1) == 0 for v in steps.values() if isinstance(v, dict))
    labels = {lab: dict(per_label[lab], max_abs_rt_err_s=max_err[lab]) for lab in sorted(per_label)}
    report = dict(
        created_utc=datetime.now(timezone.utc).isoformat(), participants=list(map(int, participants)),
        pilot=bool(pilot), seed=int(seed), stub_draw=bool(stub_draw), n_trials=n_rows,
        wall_seconds_per_participant=walls,
        ms_per_trial=round(1000 * sum(walls.values()) / max(1, n_rows), 2),
        row_mismatches=len(failures), first_mismatches=failures[:50], edge_cases=labels,
        chain={k: ({kk: vv for kk, vv in v.items()} if isinstance(v, dict) else v) for k, v in steps.items()},
        passed=not failures and chain_ok and "skipped" not in steps,
    )
    (outdir / "simulation_report.json").write_text(json.dumps(report, indent=2) + "\n")
    if verbose:
        print(f"\n{'edge case':<26}{'n':>6}{'ok':>6}{'max|rt err| s':>16}")
        for lab, s in labels.items():
            print(f"{lab:<26}{s['n']:>6}{s['ok']:>6}{s['max_abs_rt_err_s']:>16.2e}")
        for name, step in steps.items():
            if isinstance(step, dict):
                print(f"[CHAIN] {name:<16} exit={step['returncode']} ({step['seconds']} s)")
                if step["returncode"] != 0:
                    print(step["tail"][-3000:])
            else:
                print(f"[CHAIN] {name}: {step}")
        for line in failures[:20]:
            print("[MISMATCH]", line)
        print(f"\n[SIM] {'PASS' if report['passed'] else 'FAIL'}: {n_rows} trials, {len(failures)} mismatches; "
              f"report: {outdir / 'simulation_report.json'}")
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--participants", type=int, nargs="+", default=list(DEFAULT_PARTICIPANTS))
    ap.add_argument("--outdir", type=Path, default=None, help="New output directory (default: a temp dir).")
    ap.add_argument("--pilot", action="store_true", help="Pilot-length sessions (40 + 4 x 20 trials).")
    ap.add_argument("--seed", type=int, default=2027)
    ap.add_argument("--stub-draw", action="store_true",
                    help="Skip real frame drawing (timing logic unchanged; ~faster).")
    ap.add_argument("--no-chain", action="store_true", help="Skip collation/validation/analysis checks.")
    a = ap.parse_args(argv)
    report = simulate(a.participants, a.outdir, pilot=a.pilot, seed=a.seed, stub_draw=a.stub_draw,
                      chain=not a.no_chain)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
