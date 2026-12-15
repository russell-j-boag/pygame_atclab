#!/usr/bin/env python3
"""Freeze collated Exp 1 (ATC aid confidence) trials as a DMC2 input snapshot.

Mirrors the conventions of the DMC preparers in aid_reliance_2026_awrl_lba
(scripts/prepare_virus_atc.py, ATC branch; prepare_time_pressure.py): source
files are read-only, rows are asserted against the task contract, and the
snapshot is written atomically to <out>/<snapshot_id>/ with trials.csv,
participants.csv, observation_audit.csv and manifest.json (sha256 of inputs and
outputs, row counts, strength scaling).

Modelled trials are the four main blocks: MANUAL and the three aided blocks
(CALIBRATION is excluded). Coding:
  subjects  s%03d (source participant id)       trials  1..N per subject (presented order)
  S / R     CONFLICT -> BLACK, NONCONFLICT/NON-CONF -> WHITE (as prepare_virus_atc.py)
  Aid       aid label mapped the same way; NONE in the MANUAL block
  rt        seconds; Inf on timeout (right-censored at deadline 10 s); raw_rt is the source rt_s
  observe   timeout OR rt >= 0.2 (exactly 0.2 kept)
  strength  z-scored |DOMS - 5 NM| over all modelled trials (strength_raw keeps NM)
  time      (t - 1) / (N - 1); learn NA
plus study factors confidence_condition ("manual" in the MANUAL block),
confidence_shown, aid_confidence and aid_p_correct (NA when not shown), task_block
(position 1-4 of the block in the participant's order).

Usage:
  python analysis/prepare_dmc_trials.py --data data [--out analysis_outputs/dmc] [--include-pilot]
The snapshot directory is printed on the last line.
"""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import sys
import tempfile
import traceback
from collections import Counter, defaultdict

ROOT = Path(__file__).resolve().parents[1]
DESIGN = json.loads((ROOT / "analysis" / "design_constants.json").read_text())
LABELS = {"CONFLICT": "BLACK", "NONCONFLICT": "WHITE", "NON-CONF": "WHITE", "NOCONFLICT": "WHITE"}
DEADLINE_S = float(DESIGN["deadline_s"])
THRESHOLD_NM = float(DESIGN["doms_threshold_nm"])
RT_MIN_S = 0.2


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def read(p):
    with Path(p).open(newline="") as f:
        return list(csv.DictReader(f))


def write(p, rows, fieldnames=None):
    with Path(p).open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames or list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def blank(x):
    return x is None or x in ("", "NA")


def prepare(data_dir, output, include_pilot=False):
    source = Path(data_dir) / "data_aid_confidence.csv"
    identity = {"data_aid_confidence.csv": sha(source), "preprocessor": sha(__file__),
                "design_constants.json": sha(ROOT / "analysis" / "design_constants.json")}
    raw = read(source)
    assert raw, "no collated trials"
    pilots = {r["pilot"] for r in raw}
    if not include_pilot:
        assert pilots == {"0"}, "pilot rows present; pass --include-pilot to prepare a pilot snapshot"
    size = "pilot" if pilots == {"1"} else "full"
    assert pilots in ({"0"}, {"1"}), "mixed pilot and real sessions"
    n_block = DESIGN["n_trials"][size]
    main_blocks = DESIGN["main_blocks"]
    cond_by_block = DESIGN["confidence_condition_by_block"]
    experimental = [r for r in raw if r["block"] != DESIGN["calibration_block"]]
    assert {r["block"] for r in experimental} <= set(main_blocks)

    def strength(r):
        return abs(float(r["DOMS"]) - THRESHOLD_NM)

    values = [strength(r) for r in experimental]
    assert len(values) >= 2 and all(math.isfinite(x) for x in values)
    mean, sd = statistics.mean(values), statistics.stdev(values)
    assert sd > 0
    scaling = dict(mean=mean, sd=sd, raw_bounds=[min(values), max(values)],
                   z_bounds=[(min(values) - mean) / sd, (max(values) - mean) / sd], units="NM", n=len(values))

    groups = defaultdict(list)
    for r in experimental:
        groups[r["participant_id"]].append(r)
    rows, ledger, truncated = [], [], []
    for pid, rr in sorted(groups.items(), key=lambda x: int(x[0])):
        rr.sort(key=lambda r: (int(r["block_idx"]), int(r["trial_idx"])))
        assert len({r["run_timestamp"] for r in rr}) == 1, f"participant {pid}: more than one session"
        subject = f"s{int(pid):03d}"
        order = list(dict.fromkeys(r["block"] for r in rr))
        assert sorted(order) == sorted(main_blocks), f"participant {pid}: main blocks {order}"
        assert "|".join(order) == rr[0]["block_order"], f"participant {pid}: block order differs from allocation"
        n_sub = len(rr)
        position = {b: i + 1 for i, b in enumerate(order)}
        seen = Counter()
        for t, r in enumerate(rr, 1):
            block = r["block"]
            seen[block] += 1
            bt = seen[block]
            assert int(r["trial_idx"]) == bt, f"participant {pid} {block}: trial_idx not contiguous"
            aided = block in DESIGN["aided_blocks"]
            if aided:
                cond = r["confidence_condition"]
                assert cond == cond_by_block[block]
                shown = bool(DESIGN["confidence_conditions"][cond]["shown"])
                assert r["aid_confidence_shown"] == str(int(shown))
            else:
                cond, shown = "manual", False
                assert all(blank(r[k]) for k in ("confidence_condition", "aid_label", "aid_correct"))
            assert blank(r["aid_confidence"]) == blank(r["aid_p_correct"]) == (not shown)
            stimulus = LABELS[r["stimulus"].upper()]
            assert float(r["deadline_s"]) == DEADLINE_S and float(r["doms_thresh_nm"]) == THRESHOLD_NM
            assert (float(r["DOMS"]) < THRESHOLD_NM) == (stimulus == "BLACK")
            timeout = r["response"].upper() == "TIMEOUT"
            rt = math.nan if blank(r["rt_s"]) else float(r["rt_s"])
            response = "" if timeout else LABELS[r["response"].upper()]
            if timeout:
                assert r["feedback"] == "TOO SLOW" and blank(r["rt_s"])
            else:
                assert math.isfinite(rt) and 0 <= rt < DEADLINE_S
                assert r["feedback"] == ("CORRECT" if response == stimulus else "INCORRECT")
            aid = LABELS[r["aid_label"].upper()] if aided else "NONE"
            assert not aided or (r["aid_correct"] in ("1", "1.0", "TRUE")) == (aid == stimulus)
            observe = timeout or rt >= RT_MIN_S
            physical = strength(r)
            rows.append(dict(
                subjects=subject, source_participant_id=pid, run_timestamp=r["run_timestamp"], task="atc",
                trials=t, task_block=position[block], block_trial=bt, block=block,
                confidence_condition=cond, confidence_shown=int(shown),
                aid_confidence="NA" if not shown else float(r["aid_confidence"]),
                aid_p_correct="NA" if not shown else float(r["aid_p_correct"]),
                S=stimulus, Aid=aid, R=response, rt="Inf" if timeout else rt, raw_rt=r["rt_s"],
                source_stimulus=r["stimulus"], source_response=r["response"], source_aid=r["aid_label"] if aided else "NONE",
                key_response1=r["key_conflict"], key_response2=r["key_nonconf"],
                deadline=DEADLINE_S, timeout=int(timeout), observe=int(observe),
                mask_reason="" if observe else ("nonpositive_rt" if rt <= 0 else "anticipatory_rt"),
                strength_raw=physical, strength=(physical - mean) / sd,
                time=(t - 1) / (n_sub - 1) if n_sub > 1 else 0.0, learn="NA",
                feedback_available=int(not timeout), objective_aid_correct=int(aid == stimulus) if aided else "NA",
                personal_error=int(not timeout and response != stimulus),
                stimulus_onset_s=r["stimulus_onset_s"], rt_timing_version=r["rt_timing_version"],
                display_sync=r["display_sync"],
            ))
        for b in order:
            if seen[b] != n_block[b]:
                assert size == "pilot" and seen[b] < n_block[b], f"participant {pid} {b}: {seen[b]} trials"
                truncated.append(f"{subject}:{b}:{seen[b]}/{n_block[b]}")
        sub_rows = rows[-n_sub:]
        ledger.append(dict(subjects=subject, task="atc", source_participant_id=pid,
                           run_timestamp=rr[0]["run_timestamp"], included=True, block_order="|".join(order),
                           counterbalance_row=rr[0]["counterbalance_row"], key_conflict=rr[0]["key_conflict"],
                           trials=n_sub, timeouts=sum(r["timeout"] for r in sub_rows),
                           masked_observations=sum(not r["observe"] for r in sub_rows)))
    if size == "full":
        per = sum(n_block[b] for b in main_blocks)
        assert all(l["trials"] == per for l in ledger) and len(rows) == per * len(ledger)
    n_timeouts = sum(r["timeout"] for r in rows)
    n_masked = sum(not r["observe"] for r in rows)
    assert sha(source) == identity["data_aid_confidence.csv"], "source changed while reading"
    sid = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    dest = output / sid
    manifest = dict(
        schema_version=1, snapshot_id=sid, study="aid_confidence_atc", identity=identity,
        source_files={"data_aid_confidence.csv": str(source.resolve())}, session_size=size,
        pilot_included=size == "pilot", participants=len(ledger), trials=len(rows), timeouts=n_timeouts,
        masked_observations=n_masked, truncated_blocks=truncated, scaling={"atc": scaling},
        modelled_blocks=main_blocks, excluded_blocks=[DESIGN["calibration_block"]],
        response_labels={"BLACK": "CONFLICT", "WHITE": "NONCONFLICT"},
        observation_policy=dict(deadline_s=DEADLINE_S, rt_min_s=RT_MIN_S, slow_tail_censoring=False,
                                advice_learning=False, timeouts="right_censored_rt_inf",
                                calibration_in_likelihood=False),
    )
    if dest.exists():
        old = json.loads((dest / "manifest.json").read_text())
        assert old["identity"] == identity
        assert all(sha(dest / f) == h for f, h in old["files"].items())
    else:
        with tempfile.TemporaryDirectory(dir=output, prefix=".atc-") as tmp:
            p = Path(tmp) / "snapshot"
            p.mkdir()
            write(p / "trials.csv", rows)
            write(p / "participants.csv", ledger)
            audit = [r for r in rows if r["timeout"] or not r["observe"]]
            write(p / "observation_audit.csv", audit, fieldnames=list(rows[0]))
            manifest["files"] = {f.name: sha(f) for f in p.iterdir()}
            (p / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
            os.rename(p, dest)
    return dest, manifest


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, default=ROOT / "data", help="collate_data.R output directory")
    ap.add_argument("--out", type=Path, default=ROOT / "analysis_outputs" / "dmc")
    ap.add_argument("--include-pilot", action="store_true")
    a = ap.parse_args(argv)
    try:
        dest, manifest = prepare(a.data, a.out, include_pilot=a.include_pilot)
    except AssertionError as exc:
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        print(f"[DMC PREP FAIL] line {frame.lineno}: {frame.line} {exc}", file=sys.stderr)
        return 1
    print(f"[DMC PREP PASS] {manifest['participants']} participant(s), {manifest['trials']} modelled trials, "
          f"{manifest['timeouts']} timeouts, {manifest['masked_observations']} masked (rt < 0.2 s)"
          + (f"; truncated blocks: {', '.join(manifest['truncated_blocks'])}" if manifest["truncated_blocks"] else ""))
    print(dest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
