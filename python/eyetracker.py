"""Eye-tracker interface for the ATC eye-tracking task (SR Research EyeLink).

One interface, four backends, selected with ``--eyetracker`` (R: ``eyetracker``):

  eyelink    real EyeLink via pylink (``--eyelink-ip``, default 100.1.1.1). Fails
             loudly (EyeTrackerError) if pylink is missing or the Host PC cannot
             be reached, just as the task refuses an unverified vsync display.
  dummy      pylink's dummy mode, ``pylink.EyeLink(None)`` (no tracker; pylink needed).
  simulated  pure Python, no pylink: a simulated tracker clock
             (GetSecs*1000 + offset + slow drift), every message logged with its
             tracker timestamp, synthetic gaze (fixations, saccades, blinks, pupil
             area) written as an EyeLink-style ASC file per recorded part, plus the true
             per-trial gaze measures for testing analysis/gaze_measures.py.
             Used for Mac pilots and tests/simulate_sessions.py.
  none       no tracker (rows say et_mode=none; the other eye-tracking columns are blank).
             The task also uses a NullTracker for the CALIBRATION block, which is
             never eye-tracked.

pylink is imported lazily, only by the eyelink/dummy backends.

Timing rule (enforced): no blocking tracker call (start/stop recording,
calibration, drift check, file open/close/transfer) inside a response window,
which runs from the stimulus-onset timestamp to the response or the deadline.
run_trial marks the window with begin_response_window()/end_response_window();
a blocking call inside it raises EyeTrackerError, and every blocking call is
logged with its GetSecs start/end (``blocking_log``) so the simulation can
check placement independently. ``message()`` is allowed in the window only
after the onset timestamp exists; its duration is measured (et_msg_max_send_ms).

Message offsets follow the EyeLink convention: ``"<offset_ms> TEXT"`` means the
event happened offset_ms before the message's own timestamp. The offset is
floored to whole ms, so with ms-resolution message timestamps the recovered
event time (message time - offset) is within 1 ms of the true time.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import random
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

ET_MODES = ("eyelink", "dummy", "simulated", "none")
DEFAULT_EYELINK_IP = "100.1.1.1"
SAMPLE_RATE_HZ = 1000
CALIBRATION_TYPE = "HV9"
PUPIL_MODE = "AREA"                 # EyeLink default (pupil_size_diameter = NO)
CALIBRATION_AREA_DEFAULT = (0.88, 0.83)   # EyeLink default calibration / validation area (x, y)
PREROLL_S = 0.100                   # recording starts this long before the fixation cross
POSTROLL_S = 0.100                  # and stops this long after the feedback screen ends
CLOCK_PAIR_REPEATS = 5              # GetSecs-trackerTime-GetSecs repeats; keep the tightest
RECOMMENDED_AVG_ERR_DEG = 0.5       # validation recommendation (logged, not enforced)
RECOMMENDED_MAX_ERR_DEG = 1.0
EDF_EPOCH = datetime(2026, 1, 1, tzinfo=timezone.utc)

# Per-trial columns written by atclab.run_trial.
ET_TRIAL_FIELDS = (
    "et_mode", "edf_file", "et_trialid",
    "et_clock_getsecs_s", "et_clock_tracker_ms", "et_clock_gap_ms", "et_onset_tracker_ms",
    "et_msg_max_send_ms", "et_n_msgs_in_window",
)

# One row per recorded part (main blocks only) in results_<participant>_<ts>[_PILOT]_EYETRACKING.csv.
ET_BLOCK_FIELDS = (
    "participant_id", "run_timestamp", "pilot", "block", "block_idx", "part", "et_mode",
    "edf_host_name", "edf_local_path", "edf_transfer_status", "edf_bytes",
    "calibration_done", "calibration_result", "validation_avg_err_deg", "validation_max_err_deg",
    "validation_eye", "validation_meets_recommendation", "validation_message",
    "drift_check_status", "drift_check_message",
    "sample_rate_hz", "eye_tracked", "pupil_mode", "calibration_type", "calibration_area_proportion",
    "validation_area_proportion", "screen_pixel_coords",
    "screen_width_cm", "view_distance_cm", "px_per_deg", "tracker_version", "eyelink_ip",
    "n_trials_recorded", "blocking_calls_in_window", "logged_utc",
)


class EyeTrackerError(RuntimeError):
    """The eye tracker is unavailable or was used against the timing rule."""


# ---------------------------------------------------------------- helpers

def pixels_per_degree(width_px: float, width_cm: float, distance_cm: float) -> float:
    """Pixels per degree of visual angle at the screen centre."""
    if not (width_px > 0 and width_cm > 0 and distance_cm > 0):
        raise ValueError("screen width (px, cm) and viewing distance must be positive")
    px_per_cm = float(width_px) / float(width_cm)
    return px_per_cm * 2.0 * float(distance_cm) * math.tan(math.radians(0.5))


def _base36(n: int, width: int) -> str:
    digits = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    out = ""
    n = int(n)
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out.rjust(width, "0")[-width:]


def edf_host_name(file_order: int, run_ts: str) -> str:
    """8-character Host PC EDF name (EyeLink's 8.3 limit), unique per launch (second) and EDF.

    Letter for the EDF's position in the launch (A = the first EDF opened, B = the
    second, ...; the task opens one per recorded part, so in a full session A is part 1
    of the first condition) followed by the launch time (run_ts, %Y%m%d_%H%M%S) in
    seconds since 2026-01-01 as 7 base-36 characters, so reruns never overwrite an
    earlier file on the Host PC. Unique for up to 26 EDFs per launch.
    """
    stamp = datetime.strptime(str(run_ts), "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc)
    seconds = max(0, int((stamp - EDF_EPOCH).total_seconds()))
    if not 1 <= int(file_order) <= 26:
        raise ValueError(f"EDF position {file_order} outside 1..26 (one letter per EDF in a launch)")
    letter = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[int(file_order) - 1]
    name = letter + _base36(seconds, 7)
    assert re.fullmatch(r"[A-Za-z0-9_]{1,8}", name)
    return name


def format_message(text: str, offset_s: Optional[float] = None) -> str:
    if offset_s is None:
        return str(text)
    offset_ms = int(math.floor(max(0.0, float(offset_s)) * 1000.0))
    return f"{offset_ms} {text}"


_VALIDATION_RE = re.compile(r"ERROR\s+([0-9.]+)\s+avg\.?\s+([0-9.]+)\s+max", re.IGNORECASE)
_RESULT_RE = re.compile(r"\b(GOOD|FAIR|POOR|FAILED)\b", re.IGNORECASE)
_EYE_RE = re.compile(r"\b(LEFT|RIGHT)\b", re.IGNORECASE)


def parse_validation_message(message: str) -> Dict[str, Any]:
    """avg/max error (deg), eye and result from an EyeLink validation message.

    Handles text like ``VALIDATION HV9 R RIGHT GOOD ERROR 0.32 avg. 0.71 max OFFSET ...``
    (getCalibrationMessage / the EDF's !CAL lines). Binocular validations give
    one line per eye; the worse eye is reported.
    """
    text = str(message or "")
    out: Dict[str, Any] = {"validation_avg_err_deg": "", "validation_max_err_deg": "",
                           "validation_eye": "", "calibration_result": "", "validation_message": text.strip()}
    best = None
    for line in text.splitlines() or [text]:
        m = _VALIDATION_RE.search(line)
        if not m:
            continue
        avg, mx = float(m.group(1)), float(m.group(2))
        eye = _EYE_RE.search(line)
        res = _RESULT_RE.search(line)
        if best is None or avg > best[0]:
            best = (avg, mx, eye.group(1).upper() if eye else "", res.group(1).upper() if res else "")
    if best is not None:
        out.update(validation_avg_err_deg=best[0], validation_max_err_deg=best[1],
                   validation_eye=best[2], calibration_result=best[3])
    elif _RESULT_RE.search(text):
        out["calibration_result"] = _RESULT_RE.search(text).group(1).upper()
    return out


def meets_recommendation(avg, mx) -> str:
    try:
        return str(int(float(avg) < RECOMMENDED_AVG_ERR_DEG and float(mx) < RECOMMENDED_MAX_ERR_DEG))
    except (TypeError, ValueError):
        return ""


def area_text(area) -> str:
    return f"{float(area[0]):.2f} {float(area[1]):.2f}"


def setup_commands(width: int, height: int, *, sample_rate: int = SAMPLE_RATE_HZ,
                   calibration_type: str = CALIBRATION_TYPE,
                   calibration_area=CALIBRATION_AREA_DEFAULT) -> List[str]:
    """Tracker configuration sent at connect (the SCALED surface is the pixel space).

    calibration_area: (x, y) fraction of the screen spanned by the calibration and
    validation targets, centred (the task widens it so the targets reach its fixed AOIs,
    at least 1 deg inside the screen edge: atclab.calibration_area_proportion).
    """
    return [
        f"screen_pixel_coords = 0 0 {int(width) - 1} {int(height) - 1}",
        f"calibration_type = {calibration_type}",
        f"calibration_area_proportion = {area_text(calibration_area)}",
        f"validation_area_proportion = {area_text(calibration_area)}",
        f"sample_rate {int(sample_rate)}",
        "pupil_size_diameter = NO",          # record pupil AREA (EyeLink default)
        "file_event_filter = LEFT,RIGHT,FIXATION,SACCADE,BLINK,MESSAGE,BUTTON,INPUT",
        "file_sample_data = LEFT,RIGHT,GAZE,GAZERES,HREF,RAW,AREA,PUPIL,STATUS,BUTTON,INPUT",
        "link_event_filter = LEFT,RIGHT,FIXATION,SACCADE,BLINK,BUTTON,FIXUPDATE,INPUT",
        "link_sample_data = LEFT,RIGHT,GAZE,GAZERES,AREA,PUPIL,STATUS,BUTTON,INPUT",
    ]


def display_coords_message(width: int, height: int) -> str:
    return f"DISPLAY_COORDS 0 0 {int(width) - 1} {int(height) - 1}"


# ---------------------------------------------------------------- base class

class BaseTracker:
    """Shared bookkeeping: placement audit, message timing, block rows."""

    mode = "none"

    def __init__(self, clock_fn: Optional[Callable[[], float]] = None,
                 wait_fn: Optional[Callable[[float], None]] = None):
        self.clock_fn = clock_fn or time.perf_counter
        self.wait_fn = wait_fn or time.sleep
        self.blocking_log: List[Tuple[str, float, float]] = []
        self.window_violations: List[str] = []
        self._window_onset: Optional[float] = None
        self._window_msg_ms: List[float] = []
        self.recording = False
        self.session_open = False
        self.edf_host_name = ""
        self.edf_local_path = ""
        self.screen_size = (0, 0)
        self.geometry: Dict[str, Any] = {}
        self.tracker_version = ""
        self.eye_tracked = ""
        self.ip = ""
        self.n_trials_recorded = 0

    # --- placement audit --------------------------------------------------
    def begin_response_window(self, onset_s: float):
        self._window_onset = float(onset_s)
        self._window_msg_ms = []

    def end_response_window(self) -> Dict[str, Any]:
        msgs = list(self._window_msg_ms)
        self._window_onset = None
        self._window_msg_ms = []
        return {"et_msg_max_send_ms": round(max(msgs), 4) if msgs else "",
                "et_n_msgs_in_window": len(msgs)}

    @property
    def in_response_window(self) -> bool:
        return self._window_onset is not None

    @contextmanager
    def _blocking(self, name: str):
        if self.in_response_window:
            self.window_violations.append(name)
            raise EyeTrackerError(f"blocking tracker call {name!r} inside a response window")
        t0 = self.clock_fn()
        try:
            yield
        finally:
            self.blocking_log.append((name, t0, self.clock_fn()))

    # --- messages -----------------------------------------------------------
    def message(self, text: str, offset_s: Optional[float] = None) -> float:
        """Send a message (optionally ``"<offset_ms> text"``); returns the send duration in ms."""
        line = format_message(text, offset_s)
        t0 = self.clock_fn()
        self._send(line)
        dur_ms = (self.clock_fn() - t0) * 1000.0
        if self.in_response_window:
            self._window_msg_ms.append(dur_ms)
        return dur_ms

    def trial_var(self, name: str, value: Any) -> float:
        return self.message(f"!V TRIAL_VAR {name} {value}")

    def _send(self, line: str):
        pass

    # --- clock ----------------------------------------------------------------
    def tracker_time(self) -> Optional[float]:
        return None

    def clock_pair(self, repeats: int = CLOCK_PAIR_REPEATS) -> Dict[str, Any]:
        """GetSecs-trackerTime-GetSecs, repeated; keep the pair with the smallest gap."""
        best = None
        for _ in range(max(1, int(repeats))):
            a = self.clock_fn()
            tr = self.tracker_time()
            b = self.clock_fn()
            if tr is None:
                return {"et_clock_getsecs_s": "", "et_clock_tracker_ms": "", "et_clock_gap_ms": ""}
            gap = b - a
            if best is None or gap < best[2]:
                best = ((a + b) / 2.0, float(tr), gap)
        return {"et_clock_getsecs_s": best[0], "et_clock_tracker_ms": best[1],
                "et_clock_gap_ms": round(best[2] * 1000.0, 6)}

    # --- interface (no-ops here) -------------------------------------------
    def open_session(self, screen_size: Tuple[int, int], geometry: Dict[str, Any], **kw):
        self.screen_size = tuple(int(v) for v in screen_size)
        self.geometry = dict(geometry)
        self.session_open = True

    def open_block_file(self, host_name: str, local_path: str, preamble: str = ""):
        self.edf_host_name = str(host_name)
        self.edf_local_path = str(local_path)
        self.n_trials_recorded = 0

    def calibrate(self) -> Dict[str, Any]:
        return {"calibration_done": 0}

    def drift_check(self, x: int, y: int) -> Dict[str, Any]:
        return {"drift_check_status": "skipped", "drift_check_message": ""}

    def start_recording(self):
        self.recording = True

    def stop_recording(self):
        self.recording = False
        self.n_trials_recorded += 1

    def close_and_transfer(self) -> Dict[str, Any]:
        return {"edf_transfer_status": "no_tracker", "edf_bytes": "", "edf_local_path": ""}

    def close_session(self):
        self.session_open = False

    def edf_file_for_rows(self) -> str:
        return os.path.basename(self.edf_local_path) if self.edf_local_path else ""

    def calibration_area(self) -> Tuple[float, float]:
        area = self.geometry.get("calibration_area_proportion")
        return tuple(float(v) for v in area) if area else CALIBRATION_AREA_DEFAULT

    def session_fields(self) -> Dict[str, Any]:
        w, h = self.screen_size
        return {
            "et_mode": self.mode, "sample_rate_hz": SAMPLE_RATE_HZ if self.mode != "none" else "",
            "eye_tracked": self.eye_tracked, "pupil_mode": PUPIL_MODE if self.mode != "none" else "",
            "calibration_type": CALIBRATION_TYPE if self.mode != "none" else "",
            "calibration_area_proportion": area_text(self.calibration_area()) if self.mode != "none" else "",
            "validation_area_proportion": area_text(self.calibration_area()) if self.mode != "none" else "",
            "screen_pixel_coords": f"0 0 {w - 1} {h - 1}" if w else "",
            "tracker_version": self.tracker_version, "eyelink_ip": self.ip,
            "screen_width_cm": self.geometry.get("screen_width_cm", ""),
            "view_distance_cm": self.geometry.get("view_distance_cm", ""),
            "px_per_deg": self.geometry.get("px_per_deg", ""),
        }


class NullTracker(BaseTracker):
    """--eyetracker none, and the CALIBRATION block (never eye-tracked).

    Nothing is sent, so the window message columns stay blank (not "1 message")."""

    mode = "none"

    def message(self, text: str, offset_s: Optional[float] = None) -> float:
        return 0.0

    def end_response_window(self) -> Dict[str, Any]:
        super().end_response_window()
        return {"et_msg_max_send_ms": "", "et_n_msgs_in_window": ""}


# ---------------------------------------------------------------- simulated

SIM_AOI_NAMES = ("AID", "AC1", "AC2", "TIMER", "PROGRESS", "GUIDE")   # = atclab.AOI_NAMES (a test checks it)
SIM_OTHER_AOI_WEIGHT = 0.02   # share of simulated fixations on each of TIMER, PROGRESS and GUIDE


class SimulatedTracker(BaseTracker):
    """Pure-Python tracker: simulated clock, message log, synthetic ASC per recorded part."""

    mode = "simulated"

    def __init__(self, clock_fn=None, wait_fn=None, *, offset_ms: float = 4_321_000.0,
                 drift_ppm: float = 35.0, seed: int = 1, sample_rate_hz: int = 250,
                 send_latency_s: float = 0.0, advance_fn: Optional[Callable[[float], None]] = None,
                 write_asc: bool = True):
        super().__init__(clock_fn, wait_fn)
        self.offset_ms = float(offset_ms)
        self.drift_ppm = float(drift_ppm)
        self.rng = random.Random(seed)
        self.sample_rate_hz = int(sample_rate_hz)
        self.send_latency_s = float(send_latency_s)
        self.advance_fn = advance_fn
        self.write_asc = bool(write_asc)
        self.t0 = None
        self.tracker_version = "SIMULATED"
        self.eye_tracked = "RIGHT"
        self.messages: List[Tuple[int, str]] = []        # whole session
        self._block_lines: List[Tuple[int, int, str]] = []   # (time, order, line) for the ASC
        self._trial_msgs: List[Tuple[int, str]] = []
        self._rec_start_ms: Optional[int] = None
        self.truth: List[Dict[str, Any]] = []             # true gaze measures per trial
        self.validation = "VALIDATION HV9 R RIGHT GOOD ERROR 0.32 avg. 0.71 max OFFSET 0.12 deg. 2.1,-3.0 pix."

    # tracker clock: GetSecs*1000 + offset + drift
    def tracker_ms_at(self, getsecs: float) -> float:
        if self.t0 is None:
            self.t0 = float(getsecs)
        return (float(getsecs) - self.t0) * 1000.0 * (1.0 + self.drift_ppm * 1e-6) + self.offset_ms + self.t0 * 1000.0

    def tracker_time(self) -> Optional[float]:
        return self.tracker_ms_at(self.clock_fn())

    def _stamp(self) -> int:
        return int(math.floor(self.tracker_ms_at(self.clock_fn())))

    def _send(self, line: str):
        stamp = self._stamp()
        self.messages.append((stamp, line))
        self._block_lines.append((stamp, 1, f"MSG\t{stamp} {line}"))
        if line.startswith("TRIALID"):
            self._trial_msgs = []
        self._trial_msgs.append((stamp, line))
        if self.send_latency_s and self.advance_fn is not None:
            self.advance_fn(self.send_latency_s)

    def open_session(self, screen_size, geometry, **kw):
        super().open_session(screen_size, geometry)
        with self._blocking("open_session"):
            self.tracker_ms_at(self.clock_fn())
            self.commands = setup_commands(*self.screen_size, calibration_area=self.calibration_area())

    def open_block_file(self, host_name, local_path, preamble=""):
        with self._blocking("open_block_file"):
            # No EDF exists in simulation: the block's synthetic ASC takes its place.
            super().open_block_file(host_name, str(Path(local_path).with_suffix(".asc")), preamble)
            self._block_lines = []
            self._send(display_coords_message(*self.screen_size))
            if preamble:
                self._send(f"PREAMBLE {preamble}")

    def calibrate(self):
        with self._blocking("calibrate"):
            self._send(f"!CAL {self.validation}")
            out = {"calibration_done": 1, **parse_validation_message(self.validation)}
        out["validation_meets_recommendation"] = meets_recommendation(
            out["validation_avg_err_deg"], out["validation_max_err_deg"])
        return out

    def drift_check(self, x, y):
        with self._blocking("drift_check"):
            msg = f"DRIFTCORRECT R RIGHT at {int(x)},{int(y)} OFFSET 0.21 deg. 5.3,-2.1 pix."
            self._send(msg)
        return {"drift_check_status": "ok", "drift_check_message": msg}

    def start_recording(self):
        with self._blocking("start_recording"):
            self._rec_start_ms = self._stamp()
            self.recording = True
            self.wait_fn(PREROLL_S)

    def stop_recording(self):
        with self._blocking("stop_recording"):
            self.wait_fn(POSTROLL_S)
            stop_ms = self._stamp()
            self.recording = False
            self._synthesise_trial(self._rec_start_ms, stop_ms, list(self._trial_msgs))
            self._rec_start_ms = None
            self._trial_msgs = []
            self.n_trials_recorded += 1

    def close_and_transfer(self):
        with self._blocking("close_and_transfer"):
            if not self.write_asc or not self.edf_local_path:
                return {"edf_transfer_status": "simulated_no_file", "edf_bytes": "", "edf_local_path": ""}
            path = Path(self.edf_local_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            self._write_asc(path)
            return {"edf_transfer_status": "simulated_asc", "edf_bytes": path.stat().st_size,
                    "edf_local_path": str(path)}

    # --- synthetic gaze -----------------------------------------------------
    @staticmethod
    def _event_time(msgs, keyword) -> Optional[float]:
        """Event time (message time - offset) of the first message whose event word is keyword."""
        for stamp, line in msgs:
            parts = line.split()
            if parts and parts[0] == keyword:
                return float(stamp)
            if len(parts) > 1 and parts[1] == keyword and re.fullmatch(r"-?\d+", parts[0]):
                return stamp - float(parts[0])
        return None

    @staticmethod
    def _trial_vars(msgs) -> Dict[str, str]:
        out = {}
        for _, line in msgs:
            m = re.search(r"!V TRIAL_VAR (\S+) (.*)$", line)
            if m:
                out[m.group(1)] = m.group(2).strip()
        return out

    @staticmethod
    def _iareas(msgs) -> Dict[str, Tuple[float, float, float, float]]:
        out = {}
        for _, line in msgs:
            m = re.search(r"!V IAREA RECTANGLE \d+ (-?\d+) (-?\d+) (-?\d+) (-?\d+) (\S+)", line)
            if m:
                out[m.group(5)] = tuple(float(m.group(k)) for k in range(1, 5))
        return out

    def _sample_grid(self, t: float) -> int:
        period = 1000.0 / self.sample_rate_hz
        return int(math.ceil(t / period) * period)

    def _synthesise_trial(self, start_ms, stop_ms, msgs):
        """Fixations / saccades / blinks / pupil for one recorded trial, plus its true measures.

        Targeted fixations land inside their (moving) AOI; "elsewhere" fixations
        are placed outside every AOI; the fixation-cross fixation is labelled by
        the AOI (if any) that contains the screen centre.
        """
        if start_ms is None:
            return
        period = int(round(1000.0 / self.sample_rate_hz))
        tvars = self._trial_vars(msgs)
        iareas = self._iareas(msgs)
        # AOIs known for this trial: exact ones from the TRIAL_VARs, else the IAREA rectangles.
        areas = {n: iareas.get(n) for n in SIM_AOI_NAMES
                 if n in iareas or f"aoi_{n.lower()}_x" in tvars}
        onset = self._event_time(msgs, "STIM_ONSET")
        end = self._event_time(msgs, "RESPONSE")
        if end is None:
            end = self._event_time(msgs, "TIMEOUT")
        trialid = next((line.split()[1] for _, line in msgs if line.startswith("TRIALID")), "")
        w, h = self.screen_size
        centre = (w / 2.0, h / 2.0)
        rng = self.rng
        baseline = round(rng.uniform(850.0, 950.0), 1)   # pupil values are whole 0.1 units (ASC precision)
        block = tvars.get("block", "")
        reliability = tvars.get("reliability", "NA")
        evoked = {"0.95": 40.0, "0.65": 70.0}.get(reliability, 55.0 if block == "MANUAL" else 50.0)
        p_aid = {"0.95": .30, "0.65": .25}.get(reliability, .08 if block == "MANUAL" else .03)
        last_ms = self._sample_grid(stop_ms) - period

        def vel(name):
            try:
                return (float(tvars.get(f"aoi_{name.lower()}_vx", 0.0)),
                        float(tvars.get(f"aoi_{name.lower()}_vy", 0.0)))
            except ValueError:
                return 0.0, 0.0

        def rect_at(name, t_ms):
            n = name.lower()
            try:   # exact padded AOI at onset from the TRIAL_VARs (as in the CSV), else IAREA
                l, t = float(tvars[f"aoi_{n}_x"]), float(tvars[f"aoi_{n}_y"])
                r, b = l + float(tvars[f"aoi_{n}_w"]), t + float(tvars[f"aoi_{n}_h"])
            except (KeyError, ValueError):
                l, t, r, b = iareas[name]
            vx, vy = vel(name)
            dt = 0.0 if onset is None else (t_ms - onset) / 1000.0
            return l + vx * dt, t + vy * dt, r + vx * dt, b + vy * dt

        def aoi_at(x, y, t_ms, margin=0.0):
            for name in SIM_AOI_NAMES:
                if name in areas:
                    l, t, r, b = rect_at(name, t_ms)
                    if l - margin <= x < r + margin and t - margin <= y < b + margin:
                        return name
            return None

        def target_xy(name, t_mid):
            # Positions are whole 0.1 px (as written to the ASC); "elsewhere" keeps 2 px clear of every AOI.
            if name is None:
                for _ in range(1000):
                    x = round(rng.uniform(.2 * w, .8 * w), 1)
                    y = round(rng.uniform(.25 * h, .9 * h), 1)
                    if aoi_at(x, y, t_mid, margin=2.0) is None:
                        return x, y
                return centre
            l, t, r, b = rect_at(name, t_mid)
            return (round((l + r) / 2.0 + rng.uniform(-.15, .15) * (r - l), 1),
                    round((t + b) / 2.0 + rng.uniform(-.15, .15) * (b - t), 1))

        # Plan entries: (kind, start, end, x, y, pupil, label); end = last sample time.
        plan = []
        t = self._sample_grid(start_ms)
        fix_end = min(self._sample_grid((onset if onset is not None else start_ms) + rng.uniform(150, 300)),
                      last_ms + period)
        plan.append(["FIX", t, fix_end - period, centre[0], centre[1], baseline, None])
        plan[-1][6] = aoi_at(centre[0], centre[1], (t + fix_end - period) / 2.0) if areas else None
        t = fix_end
        if onset is not None and end is not None:
            have_aid = "AID" in areas
            aircraft = [n for n in ("AC1", "AC2") if n in areas]
            others = [n for n in areas if n not in aircraft and n != "AID"]   # timer, counter, guide cross
            choices = aircraft + (["AID"] if have_aid else []) + others + [None]
            p_ac = (1.0 - (p_aid if have_aid else 0.0) - SIM_OTHER_AOI_WEIGHT * len(others) - .1) / max(1, len(aircraft))
            weights = ([p_ac] * len(aircraft) + ([p_aid] if have_aid else [])
                       + [SIM_OTHER_AOI_WEIGHT] * len(others) + [.1])
            last = None
            while t < end + 150 and t < last_ms - 300:
                kind = "BLINK" if rng.random() < .04 else "SACC"
                gap = self._sample_grid(rng.uniform(90, 140) if kind == "BLINK" else rng.uniform(20, 40))
                plan.append([kind, t, t + gap - period, None, None, None, None])
                t += gap
                label = rng.choices(choices, weights)[0]
                while label == last and label is not None:
                    label = rng.choices(choices, weights)[0]
                last = label
                dur = min(self._sample_grid(rng.uniform(180, 450)), last_ms + period - t)
                if dur < 2 * period:
                    break
                fx, fy = target_xy(label, t + (dur - period) / 2.0)
                plan.append(["FIX", t, t + dur - period, fx, fy, round(baseline + evoked + rng.uniform(-10, 10), 1),
                             label])
                t += dur
        if t <= last_ms - 40:
            plan.append(["SACC", t, t + 28 - period if period <= 28 else t, None, None, None, None])
            t = plan[-1][2] + period
            plan.append(["FIX", t, last_ms, centre[0], centre[1], round(baseline + evoked / 2, 1), None])
            plan[-1][6] = aoi_at(centre[0], centre[1], (t + last_ms) / 2.0) if areas else None

        lines = self._block_lines
        samples: List[Tuple[int, Optional[float]]] = []
        lines.append((start_ms, 0, f"START\t{start_ms} \tRIGHT\tSAMPLES\tEVENTS"))
        lines.append((start_ms, 0, "PRESCALER\t1"))
        lines.append((start_ms, 0, f"EVENTS\tGAZE\tRIGHT\tRATE\t{self.sample_rate_hz:.2f}\tTRACKING\tCR\tFILTER\t2"))
        lines.append((start_ms, 0, f"SAMPLES\tGAZE\tRIGHT\tRATE\t{self.sample_rate_hz:.2f}\tTRACKING\tCR\tFILTER\t2"))
        prev = (centre[0], centre[1], baseline)
        ppd = float(self.geometry.get("px_per_deg", 30.0) or 30.0)
        for i, (kind, s, e, x, y, pupil, label) in enumerate(plan):
            if e < s:
                continue
            dur = e - s + period
            if kind == "FIX":
                lines.append((s, 2, f"SFIX R   {s}"))
                lines.append((e, 3, f"EFIX R   {s}\t{e}\t{dur}\t  {x:.1f}\t  {y:.1f}\t   {int(round(pupil))}"))
                for ts in range(s, e + 1, period):
                    lines.append((ts, 4, f"{ts}\t  {x:.1f}\t  {y:.1f}\t  {pupil:.1f}\t..."))
                    samples.append((ts, pupil))
                prev = (x, y, pupil)
            elif kind == "SACC":
                nx = next((p for p in plan[i + 1:] if p[0] == "FIX"), None)
                x0, y0, p0 = prev
                x1, y1 = (nx[3], nx[4]) if nx else (x0, y0)
                amp = math.hypot(x1 - x0, y1 - y0) / ppd
                lines.append((s, 2, f"SSACC R  {s}"))
                lines.append((e, 3, f"ESACC R  {s}\t{e}\t{dur}\t  {x0:.1f}\t  {y0:.1f}\t  {x1:.1f}\t  {y1:.1f}\t {amp:.2f}\t   300"))
                n = (e - s) // period + 1
                for k, ts in enumerate(range(s, e + 1, period)):
                    f = (k + 1) / (n + 1)
                    lines.append((ts, 4, f"{ts}\t  {x0 + f * (x1 - x0):.1f}\t  {y0 + f * (y1 - y0):.1f}\t  {p0:.1f}\t..."))
                    samples.append((ts, p0))
            else:  # blink, reported inside a saccade as EyeLink does
                lines.append((s, 2, f"SSACC R  {s}"))
                lines.append((s, 2, f"SBLINK R {s}"))
                lines.append((e, 3, f"EBLINK R {s}\t{e}\t{dur}"))
                lines.append((e, 3, f"ESACC R  {s}\t{e}\t{dur}\t   .\t   .\t   .\t   .\t 0.00\t     0"))
                for ts in range(s, e + 1, period):
                    lines.append((ts, 4, f"{ts}\t   .\t   .\t    0.0\t..."))
                    samples.append((ts, None))
        lines.append((stop_ms, 9, f"END\t{stop_ms} \tSAMPLES\tEVENTS\tRES\t  38.00\t  36.00"))
        self.truth.append(self._true_measures(trialid, onset, end, plan, period, tvars, samples))

    @staticmethod
    def _true_measures(trialid, onset, end, plan, period, tvars, samples):
        out = {"et_trialid": trialid, "onset_ms": onset, "end_ms": end, "block": tvars.get("block", ""),
               "first_fix_latency_aid_ms": None, **{f"dwell_{n.lower()}_ms": 0 for n in SIM_AOI_NAMES},
               "n_transitions_aid_stim": 0, "n_blinks": 0,
               "pupil_baseline": None, "pupil_mean": None}
        if onset is None or end is None:
            return out
        seq = []
        for kind, s, e, x, y, pupil, label in plan:
            lo, hi = max(s, onset), min(e + period, end)
            if kind == "BLINK" and s < end and e + period > onset:
                out["n_blinks"] += 1
            if kind != "FIX" or hi <= lo or label is None:
                continue
            out[f"dwell_{label.lower()}_ms"] += hi - lo
            if label == "AID" and out["first_fix_latency_aid_ms"] is None:
                out["first_fix_latency_aid_ms"] = lo - onset
            if label in ("AID", "AC1", "AC2"):
                cat = "AID" if label == "AID" else "STIM"
                if seq and seq[-1] != cat:
                    out["n_transitions_aid_stim"] += 1
                seq.append(cat)
        base = [p for ts, p in samples if onset - 200 <= ts < onset and p is not None]
        win = [p for ts, p in samples if onset <= ts < end and p is not None]
        out["pupil_baseline"] = sum(base) / len(base) if base else None
        out["pupil_mean"] = sum(win) / len(win) if win else None
        return out

    def _write_asc(self, path: Path):
        w, h = self.screen_size
        header = [
            "** CONVERTED FROM SIMULATED TRACKER (python/eyetracker.py SimulatedTracker)",
            f"** DATE: {datetime.now(timezone.utc):%a %b %d %H:%M:%S %Y}",
            "** TYPE: EDF_FILE BINARY EVENT SAMPLE TAGGED",
            "** VERSION: SIMULATED",
            f"** SOURCE: {self.edf_host_name}.EDF",
            "**",
        ]
        body = [line for _, _, line in sorted(self._block_lines, key=lambda x: (x[0], x[1]))]
        path.write_text("\n".join(header + body) + "\n")


# ---------------------------------------------------------------- pylink

def import_pylink():
    try:
        import pylink  # noqa: F401
    except ImportError as exc:
        raise EyeTrackerError(
            "pylink is not installed in this Python. Install SR Research's pylink into the r-pygame env "
            "with 0-setup_pygame.R (pip install sr-research-pylink==2.2.596.0), or run with "
            "eyetracker='simulated' (Mac pilot) or 'none'."
        ) from exc
    return pylink


class PylinkTracker(BaseTracker):
    """--eyetracker eyelink (real Host PC) or dummy (pylink.EyeLink(None))."""

    def __init__(self, mode: str = "eyelink", ip: str = DEFAULT_EYELINK_IP, clock_fn=None, wait_fn=None,
                 pylink_module=None):
        super().__init__(clock_fn, wait_fn)
        if mode not in ("eyelink", "dummy"):
            raise ValueError(mode)
        self.mode = mode
        self.ip = ip if mode == "eyelink" else ""
        self.pylink = pylink_module
        self.el = None
        self.display = None
        self.last_calibration: Dict[str, Any] = {}

    def open_session(self, screen_size, geometry, *, screen=None, bg_color=(176, 176, 176),
                     fg_color=(30, 30, 30), font=None, **kw):
        super().open_session(screen_size, geometry)
        pl = self.pylink or import_pylink()
        self.pylink = pl
        with self._blocking("open_session"):
            if self.mode == "dummy":
                self.el = pl.EyeLink(None)
            else:
                try:
                    self.el = pl.EyeLink(self.ip)
                except RuntimeError as exc:
                    raise EyeTrackerError(
                        f"Could not connect to the EyeLink Host PC at {self.ip}: {exc}. Check the Ethernet "
                        "cable, that the Host PC is running the EyeLink Host software, and that this Display "
                        "PC's tracker network adapter is 100.1.1.2 / 255.255.255.0. For a pilot without the "
                        "tracker use eyetracker='simulated'."
                    ) from exc
                if not self.el.isConnected() or self.el.isConnected() == -1:
                    raise EyeTrackerError(f"EyeLink at {self.ip} is not connected (isConnected() = "
                                          f"{self.el.isConnected()}).")
            w, h = self.screen_size
            for cmd in setup_commands(w, h, calibration_area=self.calibration_area()):
                self.el.sendCommand(cmd)
            self.el.sendMessage(display_coords_message(w, h))
            try:
                version = self.el.getTrackerVersionString() or ""
                self.tracker_version = version or f"version {self.el.getTrackerVersion()}"
            except Exception:  # pragma: no cover - depends on the tracker
                self.tracker_version = ""
            if self.mode == "dummy":
                self.tracker_version = "DUMMY"
            if screen is not None:
                from eyelink_pygame_display import make_pygame_display
                self.display = make_pygame_display(pl, screen, bg_color=bg_color, fg_color=fg_color,
                                                   px_per_deg=float(self.geometry.get("px_per_deg", 30.0)),
                                                   font=font)
                pl.openGraphicsEx(self.display)

    def _send(self, line: str):
        self.el.sendMessage(line)

    def tracker_time(self) -> Optional[float]:
        if self.mode == "dummy":
            return None          # dummy mode has no tracker clock (trackerTime() is always 0)
        return float(self.el.trackerTime())

    def open_block_file(self, host_name, local_path, preamble=""):
        with self._blocking("open_block_file"):
            super().open_block_file(host_name, local_path, preamble)
            self.el.setOfflineMode()
            err = self.el.openDataFile(host_name)
            if err:
                raise EyeTrackerError(f"EyeLink could not open data file {host_name!r} (error {err}).")
            if preamble:
                self.el.sendCommand(f"add_file_preamble_text '{preamble}'")
            w, h = self.screen_size
            for cmd in setup_commands(w, h, calibration_area=self.calibration_area()):
                self.el.sendCommand(cmd)
            self.el.sendMessage(display_coords_message(w, h))

    def calibrate(self):
        with self._blocking("calibrate"):
            if self.mode == "dummy":
                msg = ""
            else:
                self.el.doTrackerSetup()
                msg = self.el.getCalibrationMessage() or ""
        out = {"calibration_done": int(self.mode != "dummy"), **parse_validation_message(msg)}
        out["validation_meets_recommendation"] = meets_recommendation(
            out["validation_avg_err_deg"], out["validation_max_err_deg"])
        self.last_calibration = out
        return out

    def drift_check(self, x, y):
        if self.mode == "dummy":
            return {"drift_check_status": "dummy", "drift_check_message": ""}
        with self._blocking("drift_check"):
            status = "ok"
            for _ in range(10):
                err = self.el.doDriftCorrect(int(x), int(y), 1, 1)
                if err != 27:          # 27 = ESC: operator went to camera setup; then retry
                    status = "ok" if err == 0 else f"error_{err}"
                    break
                self.el.doTrackerSetup()
            msg = self.el.getCalibrationMessage() or ""
        return {"drift_check_status": status, "drift_check_message": msg.strip()}

    def start_recording(self):
        with self._blocking("start_recording"):
            err = self.el.startRecording(1, 1, 1, 1)
            if err:
                raise EyeTrackerError(f"EyeLink startRecording failed (error {err}).")
            self.recording = True
            self.wait_fn(PREROLL_S)
            if not self.eye_tracked:
                self.eye_tracked = {0: "LEFT", 1: "RIGHT", 2: "BINOCULAR"}.get(self.el.eyeAvailable(), "")

    def stop_recording(self):
        with self._blocking("stop_recording"):
            self.wait_fn(POSTROLL_S)
            self.el.stopRecording()
            self.recording = False
            self.n_trials_recorded += 1

    def close_and_transfer(self):
        with self._blocking("close_and_transfer"):
            self.el.setOfflineMode()
            self.wait_fn(0.5)
            self.el.closeDataFile()
            Path(self.edf_local_path).parent.mkdir(parents=True, exist_ok=True)
            try:
                size = self.el.receiveDataFile(self.edf_host_name, self.edf_local_path)
            except RuntimeError as exc:
                return {"edf_transfer_status": f"failed: {exc}", "edf_bytes": "",
                        "edf_local_path": self.edf_local_path}
        exists = os.path.exists(self.edf_local_path)
        if self.mode == "dummy":
            status = "dummy_no_file"
        elif exists and os.path.getsize(self.edf_local_path) > 0 and (size is None or size > 0):
            status = "ok"
        else:
            status = f"failed (receiveDataFile returned {size})"
        return {"edf_transfer_status": status,
                "edf_bytes": os.path.getsize(self.edf_local_path) if exists else "",
                "edf_local_path": self.edf_local_path}

    def close_session(self):
        with self._blocking("close_session"):
            if self.el is not None:
                try:
                    self.el.close()
                finally:
                    self.el = None
            if self.display is not None and self.pylink is not None:
                self.pylink.closeGraphics()
                self.display = None
        self.session_open = False


def make_tracker(mode: str, *, ip: str = DEFAULT_EYELINK_IP, clock_fn=None, wait_fn=None, **kw) -> BaseTracker:
    mode = str(mode).strip().lower()
    if mode not in ET_MODES:
        raise EyeTrackerError(f"Unknown eye tracker {mode!r}; choose one of {', '.join(ET_MODES)}.")
    if mode == "none":
        return NullTracker(clock_fn, wait_fn)
    if mode == "simulated":
        return SimulatedTracker(clock_fn, wait_fn, **kw)
    return PylinkTracker(mode, ip=ip, clock_fn=clock_fn, wait_fn=wait_fn, **kw)
