#!/usr/bin/env python3
"""Simulated participants through the real ATC eye-tracking task code.

Every session runs ``ATCLabApp.run()`` end to end (CALIBRATION, not eye-tracked,
then MANUAL, AUTOMATION1 (95% aid) and AUTOMATION2 (65% aid) in the participant's
counterbalanced order, each as N_PARTS consecutive parts with a break between
them; real trial generation with the AOI geometry constraint, per-part
schedules, staircase, response windows, CSV writers) under the SDL *dummy*
video driver with a deterministic fake PTB clock/queue (``tests/fake_timing.py``)
and the ``simulated`` eye tracker (python/eyetracker.py) running on its own
clock: GetSecs*1000 + an offset + 35 ppm drift. Only the participant-facing
screens are auto-answered and the fixation/feedback waits advance the fake
clock instead of sleeping. No window is opened.

The simulated participant follows the aid more often when it is more reliable
(AUTOMATION1 .85, AUTOMATION2 .55), otherwise answers from their own judgement
(accuracy rises with |DOMS - 5 NM|, ~.8 overall); RT is shifted lognormal
(shift .25 s, median ~3 s), faster when following the aid. Edge cases
(pre-onset presses, held keys, double presses, readout stalls, responses at
onset / < 200 ms / at the deadline, timeouts, sub-millisecond RTs) are injected
at fixed rates and logged in ground_truth.csv.

Checks:
  * every output row vs ground truth (|diff| < 1e-9 s after the CSV round trip);
  * tracker messages: for STIM_ONSET, RESPONSE, FIXATION_ONSET and FEEDBACK_ONSET,
    message tracker time - offset recovers the true event time on the tracker
    clock within 1 ms; et_onset_tracker_ms (per-trial clock pair) within 0.1 ms;
  * placement: no blocking tracker call (start/stop recording, calibration,
    drift check, file open/close/transfer) overlaps any response window
    [onset, response or deadline], from the tracker's GetSecs log;
  * session structure: blocks and parts in the allocated order with parts back to
    back; per-part sizes; CALIBRATION rows untracked (et_mode none, blank tracker
    columns, no TRIALID, no EDF/ASC, no tracker row) and no tracker call during it;
    one EDF / tracker row / drift check per main-block part; the first tracker
    set-up (calibration) at part 1 of the first condition, the operator screen
    before every later part; one BREAK screen between consecutive parts;
  * then the whole chain: collate_data.R -> tests/validate_collated_data.R ->
    analysis/prepare_dmc_trials.py -> analysis/check_dmc_input.R ->
    analysis/check_linear_models.R -> analysis/gaze_measures.py on the simulated
    ASC files vs the tracker's true gaze measures.

Usage:
  python tests/simulate_sessions.py                       # 3 full-length participants (300 + 6 x 200 trials)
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
from eyetracker import SimulatedTracker  # noqa: E402

DEFAULT_PARTICIPANTS = (1, 9, 12)   # rows 1, 9, 12: D/J and J/D mappings, three different orders
TRACKER_OFFSET_MS = 7_654_321.0     # simulated tracker clock = GetSecs*1000 + offset + drift
TRACKER_DRIFT_PPM = 35.0
TRACKER_SEND_LATENCY_S = 0.0002     # each message costs 0.2 ms of (fake) time
MSG_TOL_MS = 1.0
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
RT_FOLLOW_SHIFT = -.15                          # log-RT change when following the aid
P_FOLLOW = {0.95: .85, 0.65: .55}               # p(follow the aid) by aid reliability
FIXATION_S, INTERTRIAL_S = .75, .40

GT_FIELDS = [
    "participant_id", "seq", "block", "part", "trial_idx", "edge_case", "stall_s", "stimulus", "aid_label",
    "reliability", "followed_aid_planned", "planned_key", "planned_response",
    "planned_offset_s", "planned_key_s", "expected_onset_s", "expected_rt_s", "expected_response",
    "expected_correct", "expected_outcome", "expected_n_ignored", "fixation_onset_s", "feedback_onset_s",
]


def p_follow(reliability):
    return 0.0 if reliability is None else P_FOLLOW[round(float(reliability), 2)]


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
        self.part = None
        self.label = None
        self.held_key = None
        self.scheduled = False
        self.truth = []
        self.fixation_onsets = []

    def show_fixation(self, *a, **k):
        assert not self.active, "fixation shown while the response queue is running"
        onset = self.t
        self.fixation_onsets.append(onset)
        self.wait(FIXATION_S)
        return {"quit": False, "onset_s": onset}

    def show_feedback(self, *a, **k):
        assert not self.active, "feedback shown while the response queue is running"
        onset = self.t
        self.truth[-1]["feedback_onset_s"] = onset
        self.wait(INTERTRIAL_S)
        return {"quit": False, "onset_s": onset}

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
        reliability = task.AUTOMATION_ACC if aided else None
        truth_conflict = bool(trial.is_conflict)
        aid_conflict = aided and str(trial.automation).upper() == "CONFLICT"
        follow = aided and self.rng.random() < p_follow(reliability)
        if follow:
            says_conflict = aid_conflict
        else:
            own_ok = self.rng.random() < p_own_correct(trial.doms_nm)
            says_conflict = truth_conflict if own_ok else not truth_conflict
        mu = math.log(RT_SCALE) + (RT_FOLLOW_SHIFT if follow else 0.0)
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
            participant_id=self.pid, seq=self.seq + 1, block=self.block, part=self.part, trial_idx=trial_idx + 1,
            edge_case=label, stall_s=self.stall, stimulus=trial.conflict_status,
            aid_label=trial.automation or "", reliability="" if reliability is None else reliability,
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
            fixation_onset_s=self.fixation_onsets[-1] if self.fixation_onsets else "",
            feedback_onset_s="",
        ))


def _f(x):
    return None if x in ("", None, "NA") else float(x)


def load_ground_truth(path):
    """Read ground_truth.csv back with the types compare_rows expects."""
    out = []
    with Path(path).open(newline="") as f:
        for r in csv.DictReader(f):
            g = dict(r)
            for k in ("participant_id", "seq", "part", "trial_idx", "expected_n_ignored"):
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

        check(r["block"] == g["block"] and int(r["part"]) == int(g["part"]) and int(r["trial_idx"]) == g["trial_idx"],
              "block/part/trial order")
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
            failures.append(f"p{g['participant_id']} seq {g['seq']} {g['block']} P{g['part']}#{g['trial_idx']} "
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
    return dict(cmd="compare collated data_eye_tracking.csv with ground truth", returncode=int(bool(bad)),
                seconds=0, tail=f"{len(truth)} trials compared; max |diff| {worst:.3g} s; {len(bad)} mismatches "
                                 + "; ".join(bad[:10]))


def _session_args(pilot, eyetracker="simulated"):
    argv = ["atclab.py", "--eyetracker", eyetracker] + (["--pilot"] if pilot else [])
    with patch.object(sys, "argv", argv):
        return task.parse_args()


def run_participant(pid, output_dir, *, pilot=False, seed=2027, stub_draw=False, make_tracker=None,
                    eyetracker="simulated"):
    """Run one whole session; returns (ground-truth rows, output rows, wall seconds, tracker).

    make_tracker(sim) replaces the simulated tracker (tests drive pylink's dummy mode with it);
    eyetracker is the --eyetracker mode the task is launched with."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    random.seed(seed * 1000 + int(pid))               # the task's own RNG (trials, schedules)
    rng = random.Random(seed * 7919 + int(pid))       # the simulated participant
    pygame.init()
    task.configure_display_and_scaling(fullscreen=False, requested_w=1920, requested_h=1080)
    args = _session_args(pilot, eyetracker)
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
        # Distinct launch second per participant (sessions here start < 1 s apart; the Host PC
        # EDF names are derived from it and must be unique, as they are in the lab).
        app.run_ts = time.strftime("%Y%m%d_%H%M%S", time.localtime(time.time() + 3600 * int(pid)))
        # Tracker on its own clock (offset + drift); each message costs send latency on the fake clock.
        tracker = make_tracker(sim) if make_tracker is not None else \
            SimulatedTracker(sim.now, sim.wait, offset_ms=TRACKER_OFFSET_MS + 1000.0 * int(pid),
                             drift_ppm=TRACKER_DRIFT_PPM, seed=seed * 31 + int(pid),
                             send_latency_s=TRACKER_SEND_LATENCY_S, advance_fn=sim.wait)
        app.tracker = tracker
        n_total = sum(app._block_n_trials(b) for b in task.BLOCKS)
        sim.labels = assign_edge_cases(n_total, rng)
        flow = []                                         # screens and tracker set-up, in order

        def wait(seconds):
            def _wait(*a, **k):
                assert not sim.active, "screen shown while the response queue is running"
                sim.wait(seconds)
                return {"quit": False}
            return _wait

        orig_prepare = task.ATCLabApp._prepare_block
        orig_run_part = task.ATCLabApp._run_part

        def prepare(self, block, block_name):
            sim.block = block_name
            return orig_prepare(self, block, block_name)

        def run_part(self, **kw):
            sim.part = int(kw["part"])
            flow.append(("part", kw["block_name"], int(kw["part"]), sim.t))
            out = orig_run_part(self, **kw)
            flow.append(("part_end", kw["block_name"], int(kw["part"]), sim.t))
            return out

        def break_screen(*a, **k):
            assert not sim.active, "BREAK screen shown while the response queue is running"
            flow.append(("break", sim.block, sim.part, sim.t))
            sim.wait(30.0)
            return {"quit": False}

        def operator_screen(*a, **k):
            flow.append(("operator", sim.block, sim.part, sim.t))
            return "continue"

        orig_et_wait = task.run_et_wait_screen

        def et_wait_screen(*a, **k):
            """The real screen: stray D / J / Space presses are ignored, then Enter is pressed."""
            assert not sim.active, "wait screen shown while the response queue is running"
            t0 = sim.t
            flow.append(("et_wait", sim.block, sim.part, sim.t))
            presses = [pygame.K_d, pygame.K_j, pygame.K_SPACE, pygame.K_RETURN]

            def get(*_a, **_k):
                sim.wait(5.0)
                return [pygame.event.Event(pygame.KEYDOWN, key=presses.pop(0), mod=0, unicode="")]

            with patch.object(pygame.event, "get", get):
                out = orig_et_wait(*a, **k)
            assert not presses and sim.t - t0 >= 20.0, f"wait screen left before Enter ({presses})"
            return out

        fake_time = types.SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if not k.startswith("_")})
        fake_time.perf_counter = sim.now
        for name, value in (
            ("draw_response_frame", sim.draw),
            ("run_pretrial_fixation", sim.show_fixation),
            ("run_intertrial_screen", sim.show_feedback),
            ("run_et_operator_screen", operator_screen),
            ("run_et_wait_screen", et_wait_screen),
            ("run_break_screen", break_screen),
            ("time", fake_time),
            ("PsychtoolboxKeyboard", lambda *a, **k: sim),
            ("run_participant_number_screen", lambda *a, **k: {"participant": int(pid)}),
            ("run_preblock_screen", wait(1.0)),
            ("run_endblock_screen", wait(1.0)),
            ("show_block_feedback", lambda *a, **k: None),
            ("run_slider_question", lambda *a, **k: rng.randint(40, 90)),
            ("run_likert_question", lambda *a, **k: rng.randint(1, 7)),
            ("run_questionnaire_intro_screen", wait(1.0)),
            ("run_experiment_complete_screen", lambda *a, **k: None),
        ):
            enter(patch.object(task, name, value))
        enter(patch.object(task.ATCLabApp, "show_instructions", lambda self: None))
        enter(patch.object(task.ATCLabApp, "show_block_instructions", lambda self, name: {"quit": False}))
        enter(patch.object(task.ATCLabApp, "_prepare_block", prepare))
        enter(patch.object(task.ATCLabApp, "_run_part", run_part))
        enter(patch.object(pygame.display, "flip", sim.flip))
        enter(patch.object(pygame.event, "get", lambda *a, **k: []))
        app.run()
    wall = time.perf_counter() - t_wall
    matches = sorted(output_dir.glob(f"results_p{int(pid):03d}_*_b00_ALL.csv"))
    if not matches:
        raise RuntimeError(f"no b00_ALL file written for participant {pid}")
    with matches[-1].open(newline="") as f:
        rows = list(csv.DictReader(f))
    tracker.flow = flow
    return sim.truth, rows, wall, tracker


EVENT_MESSAGES = (("STIM_ONSET", "expected_onset_s"), ("RESPONSE", "planned_key_s"),
                  ("FIXATION_ONSET", "fixation_onset_s"), ("FEEDBACK_ONSET", "feedback_onset_s"))


def _trial_messages(tracker):
    """{trialid: [(stamp_ms, line), ...]} from the tracker's session message log."""
    out, cur = {}, None
    for stamp, line in tracker.messages:
        if line.startswith("TRIALID "):
            cur = line.split()[1]
            out[cur] = []
        if cur is not None:
            out[cur].append((stamp, line))
    return out


UNTRACKED_BLANK = ("edf_file", "et_trialid", "et_clock_getsecs_s", "et_clock_tracker_ms", "et_clock_gap_ms",
                   "et_onset_tracker_ms", "et_msg_max_send_ms", "et_n_msgs_in_window")


def check_tracker_messages(truth, rows, tracker):
    """Message time - offset vs the true event time on the tracker clock (< 1 ms);
    et_onset_tracker_ms (clock pair) vs truth (< 0.1 ms); exactly one message per window.
    Untracked rows (CALIBRATION) must say et_mode none with every other tracker column blank,
    and the tracker must have no TRIALID for them."""
    msgs = _trial_messages(tracker)
    failures, worst, n = [], defaultdict(float), Counter()
    n_tracked = 0
    for g, r in zip(truth, rows):
        if task.block_is_eye_tracked(r["block"]) != (r["et_mode"] != "none"):
            failures.append(f"{r['block']} P{r['part']}#{r['trial_idx']}: et_mode {r['et_mode']}")
            continue
        if r["et_mode"] == "none":
            filled = [k for k in UNTRACKED_BLANK if r[k] != ""]
            if filled:
                failures.append(f"{r['block']} P{r['part']}#{r['trial_idx']}: tracker columns not blank: {filled}")
            continue
        n_tracked += 1
        tid = r["et_trialid"]
        lines = msgs.get(tid)
        if lines is None:
            failures.append(f"{tid}: no TRIALID")
            continue
        events = dict(STIM_ONSET=g["expected_onset_s"], FIXATION_ONSET=g["fixation_onset_s"],
                      FEEDBACK_ONSET=g["feedback_onset_s"])
        if g["expected_response"] == "TIMEOUT":
            events["TIMEOUT"] = g["expected_onset_s"] + float(r["deadline_s"])
        else:
            events["RESPONSE"] = g["planned_key_s"]
        for word, true_s in events.items():
            if true_s in ("", None):
                failures.append(f"{tid} {word}: no true time")
                continue
            hits = [(st, ln) for st, ln in lines if (ln.split() + ["", ""])[1] == word]
            if len(hits) != 1:
                failures.append(f"{tid} {word}: {len(hits)} messages")
                continue
            stamp, line = hits[0]
            offset_ms = int(line.split()[0])
            err = (stamp - offset_ms) - tracker.tracker_ms_at(float(true_s))
            worst[word] = max(worst[word], abs(err))
            n[word] += 1
            # Both the stamp and the offset are whole ms (floored): |err| < 1 ms, plus the
            # tracker's drift over the offset itself (35 ppm x <= 1 s = 0.035 ms).
            if abs(err) >= MSG_TOL_MS + abs(offset_ms) * TRACKER_DRIFT_PPM * 1e-6:
                failures.append(f"{tid} {word}: {err:+.3f} ms")
        onset_ms = _f(r["et_onset_tracker_ms"])
        err = None if onset_ms is None else onset_ms - tracker.tracker_ms_at(g["expected_onset_s"])
        worst["et_onset_tracker_ms"] = max(worst["et_onset_tracker_ms"], abs(err) if err is not None else 1e9)
        n["et_onset_tracker_ms"] += 1
        if err is None or abs(err) >= 0.1:
            failures.append(f"{tid} et_onset_tracker_ms error {err}")
        if r["et_n_msgs_in_window"] != "1":
            failures.append(f"{tid}: {r['et_n_msgs_in_window']} messages in the response window")
    if len(msgs) != n_tracked:
        failures.append(f"{len(msgs)} TRIALIDs sent for {n_tracked} eye-tracked trials")
    return failures, {k: dict(n=n[k], max_abs_err_ms=round(worst[k], 6)) for k in sorted(n)}


def check_session_structure(pid, rows, tracker, output_dir, *, pilot):
    """Blocks and parts in the allocated order, back to back; per-part sizes; no tracker activity
    and no EDF during CALIBRATION; one EDF, tracker row and drift check per main-block part;
    the first set-up at part 1 of the first condition, right after the one "wait for the
    experimenter" screen; BREAK screens between parts."""
    fails = []
    alloc = task.counterbalance_allocation_for_participant(pid)
    blocks = {str(b["name"]).upper(): b for b in task.BLOCKS}
    order = ["CALIBRATION", *alloc["block_order"]]
    expected = [(b, p + 1, n) for b in order for p, n in enumerate(task.block_part_sizes(blocks[b], pilot=pilot))]
    seen = []
    for r in rows:
        key = (r["block"], int(r["part"]))
        if not seen or tuple(seen[-1][:2]) != key:
            seen.append([*key, 0])
        seen[-1][2] += 1
    if [tuple(x) for x in seen] != expected:
        fails.append(f"block/part sequence {seen} != {expected}")
    for k, (b, part, n) in enumerate(expected, 1):
        sub = [r for r in rows if r["block"] == b and int(r["part"]) == part]
        offset = sum(m for bb, pp, m in expected if bb == b and pp < part)
        if [int(r["trial_idx"]) for r in sub] != list(range(1, n + 1)) or \
                [int(r["block_trial_idx"]) for r in sub] != list(range(offset + 1, offset + n + 1)):
            fails.append(f"{b} part {part}: trial_idx / block_trial_idx not 1..{n} / {offset + 1}..{offset + n}")
        if len({r["block_idx"] for r in sub}) != 1 or sub and int(sub[0]["block_idx"]) != order.index(b) + 1:
            fails.append(f"{b} part {part}: block_idx is not the block's position {order.index(b) + 1}")
    tracked = [(b, p) for b, p, _ in expected if task.block_is_eye_tracked(b)]
    # Per-launch tracker CSV: one row per recorded part, in order; set-up only at the first.
    et_csv = sorted(Path(output_dir).glob(f"results_p{int(pid):03d}_*_EYETRACKING.csv"))
    with et_csv[-1].open(newline="") as f:
        et_rows = list(csv.DictReader(f))
    if [(r["block"], int(r["part"])) for r in et_rows] != tracked:
        fails.append(f"tracker rows {[(r['block'], r['part']) for r in et_rows]} != {tracked}")
    if [r["calibration_done"] for r in et_rows] != ["1"] + ["0"] * (len(tracked) - 1):
        fails.append(f"calibration_done {[r['calibration_done'] for r in et_rows]}: set-up not only at the first part")
    if any(r["drift_check_status"] != "ok" for r in et_rows):
        fails.append("a recorded part has no drift check")
    hosts = [r["edf_host_name"] for r in et_rows]
    if len(set(hosts)) != len(hosts) or not all(len(h) <= 8 for h in hosts):
        fails.append(f"EDF host names not unique / <= 8 characters: {hosts}")
    edfs = {r["edf_file"] for r in rows if r["et_mode"] != "none"}
    if len(edfs) != len(tracked) or any(f"_{u}" in e for e in edfs for u in task.UNTRACKED_BLOCKS):
        fails.append(f"{len(edfs)} EDF names on trial rows for {len(tracked)} recorded parts: {sorted(edfs)}")
    for u in task.UNTRACKED_BLOCKS:
        if list(Path(output_dir).glob(f"results_p{int(pid):03d}_*_{u}*.asc")) or \
                list(Path(output_dir).glob(f"results_p{int(pid):03d}_*_{u}*.edf")):
            fails.append(f"an EDF / ASC file exists for {u}")
    # Tracker calls: none (apart from connecting) until CALIBRATION is over.
    flow = tracker.flow
    calib_end = max(t for kind, b, p, t in flow if kind == "part_end" and not task.block_is_eye_tracked(b))
    early = [name for name, t0, _ in tracker.blocking_log if t0 < calib_end and name != "open_session"]
    if early:
        fails.append(f"tracker calls during CALIBRATION: {Counter(early)}")
    calls = [name for name, _, _ in tracker.blocking_log if name in ("open_block_file", "calibrate", "drift_check")]
    exp_calls = ["open_block_file", "calibrate", "drift_check"] + ["open_block_file", "drift_check"] * (len(tracked) - 1)
    if calls != exp_calls:
        fails.append(f"set-up calls {calls[:8]}... != open, calibrate, drift, then open, drift per part")
    first_cal = next(t0 for name, t0, _ in tracker.blocking_log if name == "calibrate")
    first_part = next(t for kind, b, p, t in flow if kind == "part" and (b, p) == tracked[0])
    next_part = [t for kind, b, p, t in flow if kind == "part" and (b, p) == tracked[1]] if len(tracked) > 1 else []
    if not (first_part <= first_cal and (not next_part or first_cal < next_part[0])):
        fails.append("the first calibration is not at part 1 of the first condition")
    breaks = [(b, p) for kind, b, p, t in flow if kind == "break"]
    exp_breaks = [(b, p) for b, p, _ in expected if p < len(task.block_part_sizes(blocks[b], pilot=pilot))]
    if breaks != exp_breaks:
        fails.append(f"BREAK screens after {breaks} != {exp_breaks}")
    operator = [(b, p) for kind, b, p, t in flow if kind == "operator"]
    if len(operator) != len(tracked) - 1:
        fails.append(f"{len(operator)} operator screens for {len(tracked) - 1} later recorded parts")
    waits = [(b, p, t) for kind, b, p, t in flow if kind == "et_wait"]
    first_edf = next(t0 for name, t0, _ in tracker.blocking_log if name == "open_block_file")
    if [(b, p) for b, p, _ in waits] != [tracked[0]] or not waits[0][2] < first_edf <= first_cal:
        fails.append(f"wait screens {waits}: not exactly one, at {tracked[0]} before its EDF and set-up")
    return fails, dict(parts=[f"{b}:{p}:{n}" for b, p, n in expected], tracker_rows=len(et_rows),
                       edf_host_names=hosts, break_screens=len(breaks), operator_screens=len(operator),
                       wait_screens=len(waits))


def check_placement(truth, rows, tracker):
    """No blocking tracker call may overlap a response window [onset, response or deadline]."""
    windows = []
    for g, r in zip(truth, rows):
        start = g["expected_onset_s"]
        end = g["planned_key_s"] if g["expected_response"] != "TIMEOUT" else start + float(r["deadline_s"])
        windows.append((start, float(end), r["et_trialid"]))
    windows.sort()
    calls = sorted(tracker.blocking_log, key=lambda c: c[1])
    bad, j = [], 0
    for name, t0, t1 in calls:
        for start, end, tid in windows:
            if t0 < end and t1 > start:
                bad.append(f"{name} [{t0:.4f}, {t1:.4f}] overlaps {tid} [{start:.4f}, {end:.4f}]")
    gaps = []
    for start, end, tid in windows:
        before = [t1 for _, _, t1 in calls if t1 <= start]
        after = [t0 for _, t0, _ in calls if t0 >= end]
        if before and after:
            gaps.append(min(start - max(before), min(after) - end))
    return bad, dict(n_blocking_calls=len(calls), n_windows=len(windows),
                     violations=len(bad) + len(tracker.window_violations),
                     min_clearance_ms=round(1000 * min(gaps), 3) if gaps else None,
                     calls=dict(Counter(c[0] for c in calls)))


GAZE_TRUTH_FIELDS = ("participant_id", "et_trialid", "block", "onset_ms", "end_ms", "first_fix_latency_aid_ms",
                     "dwell_aid_ms", "dwell_ac1_ms", "dwell_ac2_ms", "dwell_timer_ms", "dwell_progress_ms",
                     "dwell_guide_ms", "n_transitions_aid_stim", "n_blinks", "pupil_baseline", "pupil_mean")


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
                              "--allow-dummy-display", "--allow-no-eyetracker",  # simulated tracker
                              *(["--expect-pilot"] if pilot else []),
                              "--expect-participants", str(n_participants)])
    dmc = outdir / "dmc"
    steps["prepare_dmc"] = _run([sys.executable, ROOT / "analysis" / "prepare_dmc_trials.py",
                                 "--data", data, "--out", dmc, *pilot_flag])
    if steps["prepare_dmc"]["returncode"] == 0:
        snapshot = steps["prepare_dmc"]["tail"].strip().splitlines()[-1].strip()
        steps["check_dmc_input"] = _run([rscript, ROOT / "analysis" / "check_dmc_input.R", snapshot])
    steps["linear_models"] = _run([rscript, ROOT / "analysis" / "check_linear_models.R", data,
                                   *(["--expect-pilot"] if pilot else ["--assert-simulated-directions"])])
    steps["gaze_measures"] = _run([sys.executable, ROOT / "analysis" / "gaze_measures.py",
                                   "--data", data, "--asc-dir", outdir / "output",
                                   "--out", outdir / "gaze" / "gaze_measures.csv",
                                   "--compare-truth", outdir / "gaze_truth.csv", *pilot_flag])
    return steps


def simulate(participants=DEFAULT_PARTICIPANTS, outdir=None, *, pilot=False, seed=2027,
             stub_draw=False, chain=True, verbose=True):
    outdir = Path(outdir or tempfile.mkdtemp(prefix="atc_sim_"))
    if (outdir / "output").exists() and any((outdir / "output").iterdir()):
        raise SystemExit(f"{outdir}/output already has files; use a new --outdir")
    outdir.mkdir(parents=True, exist_ok=True)
    all_truth, failures, per_label, walls, n_rows = [], [], defaultdict(Counter), {}, 0
    max_err = defaultdict(float)
    msg_failures, msg_stats, placement, gaze_truth = [], {}, {}, []
    structure_failures, structure = [], {}
    for pid in participants:
        truth, rows, wall, tracker = run_participant(pid, outdir / "output", pilot=pilot, seed=seed,
                                                     stub_draw=stub_draw)
        walls[int(pid)] = round(wall, 2)
        n_rows += len(rows)
        all_truth += truth
        f, stats = compare_rows(truth, rows)
        failures += f
        mf, ms = check_tracker_messages(truth, rows, tracker)
        msg_failures += [f"p{pid} {x}" for x in mf]
        for k, v in ms.items():
            cur = msg_stats.setdefault(k, dict(n=0, max_abs_err_ms=0.0))
            cur["n"] += v["n"]
            cur["max_abs_err_ms"] = max(cur["max_abs_err_ms"], v["max_abs_err_ms"])
        sf, sstats = check_session_structure(pid, rows, tracker, outdir / "output", pilot=pilot)
        structure_failures += [f"p{pid} {x}" for x in sf]
        structure[int(pid)] = sstats
        pb, pstats = check_placement(truth, rows, tracker)
        failures += [f"p{pid} placement: {x}" for x in pb[:20]]
        placement[int(pid)] = pstats
        gaze_truth += [dict({k: ("" if v is None else v) for k, v in t.items() if k in GAZE_TRUTH_FIELDS},
                            participant_id=int(pid)) for t in tracker.truth]
        for lab, s in stats.items():
            per_label[lab].update(n=s["n"], ok=s["ok"], retrieved_after_deadline=s["retrieved_after_deadline"])
            max_err[lab] = max(max_err[lab], s["max_abs_rt_err_s"])
        if verbose:
            print(f"[SIM] participant {pid}: {len(rows)} trials in {wall:.1f} s wall "
                  f"({1000 * wall / max(1, len(rows)):.1f} ms/trial); {len(f)} row mismatches; "
                  f"{len(mf)} message-timing failures; {len(sf)} structure failures; "
                  f"placement {pstats['violations']} violations", flush=True)
    with (outdir / "ground_truth.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=GT_FIELDS)
        w.writeheader()
        w.writerows(all_truth)
    with (outdir / "gaze_truth.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=GAZE_TRUTH_FIELDS)
        w.writeheader()
        w.writerows(gaze_truth)
    steps = run_chain(outdir, pilot=pilot, n_participants=len(participants)) if chain else {"skipped": "chain disabled"}
    collated = outdir / "data" / "data_eye_tracking.csv"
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
        tracker_messages=dict(failures=len(msg_failures), first_failures=msg_failures[:20],
                              tolerance_ms=MSG_TOL_MS, by_event=msg_stats),
        placement=placement,
        session_structure=dict(failures=len(structure_failures), first_failures=structure_failures[:20],
                               by_participant=structure),
        chain={k: ({kk: vv for kk, vv in v.items()} if isinstance(v, dict) else v) for k, v in steps.items()},
        passed=(not failures and not msg_failures and not structure_failures and chain_ok and "skipped" not in steps
                and all(p["violations"] == 0 for p in placement.values())),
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
        print("\n[TRACKER] message time - offset vs true event time (tracker clock):")
        for k, v in msg_stats.items():
            print(f"  {k:<22} n={v['n']:<6} max |err| {v['max_abs_err_ms']:.4f} ms")
        for pid, p in placement.items():
            print(f"[PLACEMENT] p{pid}: {p['n_blocking_calls']} blocking calls, {p['n_windows']} windows, "
                  f"{p['violations']} violations, min clearance {p['min_clearance_ms']} ms")
        for pid, st in structure.items():
            print(f"[STRUCTURE] p{pid}: {len(st['parts'])} parts, {st['tracker_rows']} recorded "
                  f"(EDFs {', '.join(st['edf_host_names'])}), {st['break_screens']} BREAK screens, "
                  f"{st['wait_screens']} wait screen, "
                  f"{st['operator_screens']} operator screens")
        for line in failures[:20] + msg_failures[:20] + structure_failures[:20]:
            print("[MISMATCH]", line)
        print(f"\n[SIM] {'PASS' if report['passed'] else 'FAIL'}: {n_rows} trials, {len(failures)} mismatches; "
              f"report: {outdir / 'simulation_report.json'}")
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--participants", type=int, nargs="+", default=list(DEFAULT_PARTICIPANTS))
    ap.add_argument("--outdir", type=Path, default=None, help="New output directory (default: a temp dir).")
    ap.add_argument("--pilot", action="store_true", help="Pilot-length sessions (40 + 3 x 2 x 20 trials).")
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
