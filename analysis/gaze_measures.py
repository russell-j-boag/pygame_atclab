#!/usr/bin/env python3
"""Per-trial gaze and pupil measures from EyeLink ASC files + the collated trial CSV.

Input
  * data_eye_tracking.csv (collate_data.R): one row per trial with et_trialid,
    edf_file and the padded AOIs at stimulus onset (aoi_<name>_{x,y,w,h,vx,vy},
    px and px/s; AC1/AC2 move with their aircraft, the others are static).
    CALIBRATION is not eye-tracked: its rows (et_mode none, no EDF) are skipped,
    as are rows from dummy / none sessions.
  * One ASC file per recorded part (each main block has N_PARTS parts, each with
    its own EDF). On the lab PC convert each EDF with SR Research's edf2asc
    (EyeLink Developers Kit, or File > Convert in Data Viewer):
        edf2asc -y results_p001_20270301_101500_b02_MANUAL_P1.edf
    which writes results_..._b02_MANUAL_P1.asc beside it (-y overwrites; keep the
    samples: do not pass -ns / -nmsg / -e). The simulated tracker
    (--eyetracker simulated) writes the same ASC layout directly.

Parsing: MSG lines with the "<offset_ms> EVENT" convention (event time =
message time - offset), EFIX / EBLINK events and samples (pupil) of the
recorded eye (the right eye when both were recorded).

Per trial (response window = [STIM_ONSET, RESPONSE or TIMEOUT), tracker ms):
  first_fix_latency_aid_ms  start of the first fixation on AID in the window - onset
                            (a fixation that began before onset counts from onset)
  dwell_<aoi>_ms            fixation time in the window on AID, AC1, AC2, TIMER,
                            PROGRESS (trial counter) and GUIDE (distance guide cross);
                            dwell_stim_ms = AC1 + AC2; prop_* = dwell / window length
  n_transitions_aid_stim    switches between AID and the aircraft (AC1/AC2) over the
                            window's fixation sequence (other fixations are skipped)
  n_blinks                  blinks overlapping the window
  pupil_baseline            mean pupil over the last 200 ms of the fixation cross
                            [onset - 200, onset); pupil_mean over the window;
                            pupil_bc = pupil_mean - pupil_baseline (pupil area units)
A fixation is assigned to the AOI containing its average position at its
midpoint ((start + end) / 2), with the aircraft AOIs moved to that time
(the padded AOIs never overlap). Fixation intervals are [start, start + duration).

Checks: the ASC onset (STIM_ONSET message - offset) must match the CSV's
et_onset_tracker_ms (per-trial clock pair) within 1 ms. --compare-truth compares
every measure with the simulated tracker's known answers (tests).

Usage:
  python analysis/gaze_measures.py --data data --asc-dir output --out analysis_outputs/gaze_measures.csv
      [--include-pilot] [--compare-truth gaze_truth.csv] [--allow-missing]
"""
from __future__ import annotations

import argparse
import csv
import math
from pathlib import Path
import re
import sys
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
AOI_ORDER = ("AID", "AC1", "AC2", "TIMER", "PROGRESS", "GUIDE")
BASELINE_MS = 200.0
ONSET_TOL_MS = 1.0   # + half the clock-pair gap + 0.1 ms drift allowance, per trial
OUT_FIELDS = (
    "participant_id", "run_timestamp", "block", "block_idx", "part", "trial_idx", "block_trial_idx",
    "et_trialid", "edf_file",
    "onset_ms", "end_ms", "window_ms", "onset_vs_clock_pair_ms",
    "first_fix_latency_aid_ms", "dwell_aid_ms", "dwell_ac1_ms", "dwell_ac2_ms", "dwell_stim_ms", "dwell_timer_ms",
    "dwell_progress_ms", "dwell_guide_ms", "prop_aid", "prop_stim", "prop_timer", "prop_progress", "prop_guide",
    "n_fixations", "n_transitions_aid_stim", "n_blinks",
    "pupil_baseline", "pupil_mean", "pupil_bc", "prop_missing_samples",
)
TRUTH_FIELDS = ("first_fix_latency_aid_ms", "dwell_aid_ms", "dwell_ac1_ms", "dwell_ac2_ms", "dwell_timer_ms",
                "dwell_progress_ms", "dwell_guide_ms", "n_transitions_aid_stim", "n_blinks", "pupil_baseline", "pupil_mean")

_MSG = re.compile(r"^MSG\s+(\d+)\s+(.*)$")
_OFFSET = re.compile(r"^(-?\d+)\s+(\S+)(.*)$")


class Trial:
    __slots__ = ("trialid", "messages", "fixations", "blinks", "samples")

    def __init__(self, trialid: str):
        self.trialid = trialid
        self.messages: List[Tuple[int, str]] = []
        self.fixations: List[Tuple[int, int, int, float, float]] = []   # start, end, dur, x, y
        self.blinks: List[Tuple[int, int, int]] = []
        self.samples: List[Tuple[int, Optional[float]]] = []

    def event_time(self, word: str) -> Optional[float]:
        """Time of the first message whose event word is `word` (message time - offset)."""
        for stamp, text in self.messages:
            m = _OFFSET.match(text)
            if m and m.group(2) == word:
                return float(stamp - int(m.group(1)))
            if text.split(" ", 1)[0] == word:
                return float(stamp)
        return None


def _num(x: str) -> Optional[float]:
    try:
        v = float(x)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def parse_asc(path, eye: Optional[str] = None) -> Dict[str, Trial]:
    """{trialid: Trial} from an ASC file (monocular or binocular recordings)."""
    trials: Dict[str, Trial] = {}
    cur: Optional[Trial] = None
    eyes: Tuple[str, ...] = ("R",)
    use = None
    with Path(path).open(errors="replace") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            if not line:
                continue
            c = line[0]
            if c.isdigit():
                if cur is None:
                    continue
                parts = line.split()
                if len(eyes) == 2:     # time xl yl pl xr yr pr ...
                    p = _num(parts[3] if use == "L" else parts[6]) if len(parts) >= 7 else None
                else:
                    p = _num(parts[3]) if len(parts) >= 4 else None
                cur.samples.append((int(parts[0]), p if p and p > 0 else None))
                continue
            if line.startswith("MSG"):
                m = _MSG.match(line)
                if not m:
                    continue
                stamp, text = int(m.group(1)), m.group(2).strip()
                if text.startswith("TRIALID "):
                    cur = Trial(text.split()[1])
                    trials[cur.trialid] = cur
                if cur is not None:
                    cur.messages.append((stamp, text))
                continue
            if line.startswith("START"):
                tokens = line.split()
                eyes = tuple(e[0] for e in tokens if e in ("LEFT", "RIGHT")) or ("R",)
                use = (eye or ("R" if "R" in eyes else eyes[0]))[0].upper()
                continue
            if cur is None:
                continue
            if line.startswith("EFIX"):
                parts = line.split()
                if use and parts[1] != use:
                    continue
                s, e, dur = int(parts[2]), int(parts[3]), int(parts[4])
                x, y = _num(parts[5]), _num(parts[6])
                if x is not None and y is not None:
                    cur.fixations.append((s, e, dur, x, y))
            elif line.startswith("EBLINK"):
                parts = line.split()
                if use and parts[1] != use:
                    continue
                cur.blinks.append((int(parts[2]), int(parts[3]), int(parts[4])))
    return trials


def _aoi_rects(row: Dict[str, str]) -> Dict[str, Tuple[float, ...]]:
    out = {}
    for name in AOI_ORDER:
        vals = [_num(row.get(f"aoi_{name.lower()}_{p}", "") or "") for p in ("x", "y", "w", "h", "vx", "vy")]
        if all(v is not None for v in vals):
            out[name] = tuple(vals)
    return out


def aoi_at(rects, x, y, t_ms, onset_ms) -> Optional[str]:
    dt = (t_ms - onset_ms) / 1000.0
    for name in AOI_ORDER:
        if name in rects:
            ax, ay, w, h, vx, vy = rects[name]
            l, t = ax + vx * dt, ay + vy * dt
            if l <= x < l + w and t <= y < t + h:
                return name
    return None


def trial_measures(tr: Trial, row: Dict[str, str]) -> Dict[str, object]:
    onset = tr.event_time("STIM_ONSET")
    end = tr.event_time("RESPONSE")
    if end is None:
        end = tr.event_time("TIMEOUT")
    out: Dict[str, object] = {k: "" for k in OUT_FIELDS}
    out.update(onset_ms=onset if onset is not None else "", end_ms=end if end is not None else "")
    if onset is None or end is None or end < onset:
        return out
    win = end - onset          # 0 for a key stamped at the onset flip: dwell 0, proportions blank
    rects = _aoi_rects(row)
    dwell = {n: 0.0 for n in AOI_ORDER}
    first_aid, seq, n_fix = None, [], 0
    for s, e, dur, x, y in tr.fixations:
        lo, hi = max(float(s), onset), min(float(s + dur), end)
        if hi <= lo:
            continue
        n_fix += 1
        label = aoi_at(rects, x, y, (s + e) / 2.0, onset)
        if label is None:
            continue
        dwell[label] += hi - lo
        if label == "AID" and first_aid is None:
            first_aid = lo - onset
        if label in ("AID", "AC1", "AC2"):
            cat = "AID" if label == "AID" else "STIM"
            if not seq or seq[-1] != cat:
                seq.append(cat)
    n_blinks = sum(1 for s, e, dur in tr.blinks if s < end and s + dur > onset)
    base = [p for t, p in tr.samples if onset - BASELINE_MS <= t < onset and p is not None]
    in_win = [p for t, p in tr.samples if onset <= t < end]
    valid = [p for p in in_win if p is not None]
    pb = sum(base) / len(base) if base else None
    pm = sum(valid) / len(valid) if valid else None
    stim = dwell["AC1"] + dwell["AC2"]
    clock = _num(row.get("et_onset_tracker_ms", "") or "")
    gap = _num(row.get("et_clock_gap_ms", "") or "") or 0.0
    out["_onset_tol_ms"] = ONSET_TOL_MS + gap / 2.0 + 0.1
    out.update(
        window_ms=win, onset_vs_clock_pair_ms="" if clock is None else round(onset - clock, 4),
        first_fix_latency_aid_ms="" if first_aid is None else first_aid,
        dwell_aid_ms=dwell["AID"], dwell_ac1_ms=dwell["AC1"], dwell_ac2_ms=dwell["AC2"], dwell_stim_ms=stim,
        dwell_timer_ms=dwell["TIMER"], dwell_progress_ms=dwell["PROGRESS"], dwell_guide_ms=dwell["GUIDE"],
        prop_stim=round(stim / win, 6) if win else "",
        **{f"prop_{n.lower()}": round(dwell[n] / win, 6) if win else ""
           for n in ("AID", "TIMER", "PROGRESS", "GUIDE")},
        n_fixations=n_fix, n_transitions_aid_stim=max(0, len(seq) - 1), n_blinks=n_blinks,
        pupil_baseline="" if pb is None else pb, pupil_mean="" if pm is None else pm,
        pupil_bc="" if (pb is None or pm is None) else pm - pb,
        prop_missing_samples=round(1 - len(valid) / len(in_win), 6) if in_win else "",
    )
    return out


def _find_asc(asc_dir: Path, edf_file: str) -> Optional[Path]:
    name = Path(edf_file).stem + ".asc"
    hits = sorted(asc_dir.rglob(name))
    return hits[0] if hits else None


def compute(data_dir, asc_dir, *, include_pilot=False, eye=None):
    with (Path(data_dir) / "data_eye_tracking.csv").open(newline="") as fh:
        rows = [r for r in csv.DictReader(fh) if r.get("et_mode", "none") not in ("none", "", "dummy")]
    if not include_pilot:
        rows = [r for r in rows if r.get("pilot", "0") in ("0", "0.0")]
    out, missing, cache = [], [], {}
    for r in rows:
        edf = r["edf_file"]
        if edf not in cache:
            path = _find_asc(Path(asc_dir), edf)
            cache[edf] = parse_asc(path, eye) if path else None
            if path is None:
                missing.append(edf)
        trials = cache[edf]
        tr = trials.get(r["et_trialid"]) if trials else None
        m = trial_measures(tr, r) if tr else {k: "" for k in OUT_FIELDS}
        m.update({k: r.get(k, "") for k in ("participant_id", "run_timestamp", "block", "block_idx", "part",
                                            "trial_idx", "block_trial_idx", "et_trialid", "edf_file")})
        if tr is None and trials is not None:
            missing.append(f"{edf}:{r['et_trialid']}")
        out.append(m)
    return out, missing


def compare_truth(measures, truth_path) -> Tuple[List[str], Dict[str, float]]:
    with Path(truth_path).open(newline="") as fh:
        truth = {(t["participant_id"], t["et_trialid"]): t for t in csv.DictReader(fh)}
    bad, worst = [], {k: 0.0 for k in TRUTH_FIELDS}
    for m in measures:
        t = truth.get((str(m["participant_id"]), m["et_trialid"]))
        if t is None:
            bad.append(f"p{m['participant_id']} {m['et_trialid']}: no truth row")
            continue
        for k in TRUTH_FIELDS:
            a, b = m[k], t[k]
            if a in ("", None) or b in ("", None):
                if (a in ("", None)) != (b in ("", None)):
                    bad.append(f"p{m['participant_id']} {m['et_trialid']} {k}: {a!r} vs truth {b!r}")
                continue
            d = abs(float(a) - float(b))
            worst[k] = max(worst[k], d)
            if d > 1e-6:
                bad.append(f"p{m['participant_id']} {m['et_trialid']} {k}: {a} vs truth {b}")
    return bad, worst


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, default=ROOT / "data", help="collate_data.R output directory")
    ap.add_argument("--asc-dir", type=Path, default=ROOT / "output", help="folder searched for <edf stem>.asc")
    ap.add_argument("--out", type=Path, default=ROOT / "analysis_outputs" / "gaze_measures.csv")
    ap.add_argument("--eye", choices=("L", "R"), default=None, help="eye for binocular files (default R)")
    ap.add_argument("--include-pilot", action="store_true")
    ap.add_argument("--allow-missing", action="store_true", help="do not fail on missing ASC files / trials")
    ap.add_argument("--compare-truth", type=Path, default=None, help="simulated tracker answers (tests)")
    a = ap.parse_args(argv)
    measures, missing = compute(a.data, a.asc_dir, include_pilot=a.include_pilot, eye=a.eye)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(OUT_FIELDS), extrasaction="ignore")
        w.writeheader()
        w.writerows(measures)
    ok = True
    print(f"[GAZE] {len(measures)} trials -> {a.out}")
    if missing:
        print(f"[GAZE] missing ASC files / trials: {len(missing)} (first: {missing[:5]})")
        ok = ok and a.allow_missing
    offs = [(abs(float(m["onset_vs_clock_pair_ms"])), m["_onset_tol_ms"]) for m in measures
            if m["onset_vs_clock_pair_ms"] != ""]
    if offs:
        n_bad = sum(1 for d, tol in offs if d >= tol)
        print(f"[GAZE] ASC onset vs CSV et_onset_tracker_ms: max |diff| {max(d for d, _ in offs):.4f} ms over "
              f"{len(offs)} trials; {n_bad} beyond 1 ms + half the clock-pair gap + 0.1 ms")
        ok = ok and n_bad == 0
    done = [m for m in measures if m["window_ms"] != ""]
    if done:
        mean = lambda k: sum(float(m[k]) for m in done if m[k] != "") / max(1, sum(1 for m in done if m[k] != ""))
        print(f"[GAZE] mean prop_aid {mean('prop_aid'):.3f}, prop_stim {mean('prop_stim'):.3f}, "
              f"transitions {mean('n_transitions_aid_stim'):.2f}, pupil_bc {mean('pupil_bc'):.1f}")
    if a.compare_truth:
        bad, worst = compare_truth(measures, a.compare_truth)
        print("[GAZE] vs simulated truth: max |diff| " + ", ".join(f"{k} {v:.3g}" for k, v in worst.items()))
        print(f"[GAZE] {len(measures)} trials compared, {len(bad)} mismatches" + (f": {bad[:5]}" if bad else ""))
        ok = ok and not bad
    print("[GAZE] PASS" if ok else "[GAZE] FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
