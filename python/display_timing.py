"""Vsync-locked task display creation and flip-interval diagnostics.

The task window is created once with ``SCALED`` (plus ``FULLSCREEN``) and
``vsync=1``: on pygame 2.6 / SDL 2 that is the mode in which
``pygame.display.flip()`` blocks until the vertical blank (plain or
``DOUBLEBUF`` windows silently ignore the vsync request on macOS). The lock is
then *verified* by timing background flips with the Psychtoolbox clock (the
same clock as response timestamps). If it cannot be verified, the task stops
with :class:`DisplayTimingError` unless the developer override was requested.

Under ``SDL_VIDEODRIVER=dummy`` (tests, screenshots, simulations) an ordinary
off-screen surface is created and labelled ``dummy_driver``.

What is and is not measured: flips are locked to refresh, so a stimulus onset
timestamp taken immediately after the first response-eligible flip lies at (or
just after) the vertical blank that starts scan-out of that frame. Constant
display, compositor and panel latency between that vblank and photons is NOT
measured (no photodiode).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
import platform
import statistics
import sys
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import pygame


SYNC_VERIFIED = "vsync_verified"
SYNC_OVERRIDE = "unverified_override"
SYNC_DUMMY = "dummy_driver"

MEDIAN_RANGE_S = (0.004, 0.042)   # 24-250 Hz
LOCK_TOLERANCE = 0.20             # an interval is "locked" within +/-20% of the median
MIN_LOCKED_FRACTION = 0.90
MIN_INTERVAL_FRACTION = 0.5       # no interval shorter than half the median
LATE_FLIP_FACTOR = 1.5            # per-trial late flip: interval > 1.5 x frame period

DISPLAY_TRIAL_FIELDS = ("display_sync", "display_refresh_hz", "n_late_flips", "max_flip_interval_s")
DISPLAY_CHECK_FIELDS = (
    "participant_id", "run_timestamp", "pilot", "sync_mode", "refresh_hz", "median_interval_s",
    "sd_interval_s", "min_interval_s", "max_interval_s", "locked_fraction", "n_frames",
    "allow_no_vsync", "driver", "platform", "python", "pygame_version", "sdl_version",
    "desktop_size", "window_size", "flags", "message", "checked_utc",
)


class DisplayTimingError(RuntimeError):
    """The display cannot provide verified vsync-locked flips."""


@dataclass(frozen=True)
class DisplayInfo:
    sync_mode: str
    refresh_hz: Optional[float]
    median_interval_s: Optional[float]
    sd_interval_s: Optional[float]
    n_frames: int
    min_interval_s: Optional[float] = None
    max_interval_s: Optional[float] = None
    locked_fraction: Optional[float] = None
    driver: str = ""
    desktop_size: Tuple[int, int] = (0, 0)
    window_size: Tuple[int, int] = (0, 0)
    flags: str = ""
    allow_no_vsync: bool = False
    message: str = ""
    checked_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @property
    def flip_paced(self) -> bool:
        """True when flip() itself blocks to the refresh (no software frame cap needed)."""
        return self.sync_mode == SYNC_VERIFIED

    def frame_period_s(self, fallback_fps: float) -> float:
        """Expected interval between response-window flips.

        Vsync-verified loops are paced by flip, so the period is the refresh
        period; otherwise the loop is capped by the task's software frame rate.
        """
        if self.flip_paced and self.refresh_hz:
            return 1.0 / self.refresh_hz
        return 1.0 / float(fallback_fps)

    def trial_fields(self) -> Dict[str, object]:
        return {
            "display_sync": self.sync_mode,
            "display_refresh_hz": "" if self.refresh_hz is None else round(self.refresh_hz, 3),
        }


def _intervals(timestamps: Sequence[float]) -> List[float]:
    return [b - a for a, b in zip(timestamps, timestamps[1:])]


def assess_intervals(intervals: Sequence[float]) -> Tuple[bool, Dict[str, float], List[str]]:
    """Pure pass/fail rule for vsync lock on a sequence of flip intervals (seconds)."""
    intervals = [float(x) for x in intervals]
    if len(intervals) < 10 or not all(math.isfinite(x) for x in intervals):
        return False, {}, ["fewer than 10 finite flip intervals"]
    med = statistics.median(intervals)
    locked = sum(abs(x - med) <= LOCK_TOLERANCE * med for x in intervals) / len(intervals)
    summary = dict(
        median_interval_s=med,
        sd_interval_s=statistics.stdev(intervals),
        min_interval_s=min(intervals),
        max_interval_s=max(intervals),
        locked_fraction=locked,
        refresh_hz=(1.0 / med) if med > 0 else float("nan"),
        n_frames=len(intervals),
    )
    reasons = []
    if not (MEDIAN_RANGE_S[0] <= med <= MEDIAN_RANGE_S[1]):
        reasons.append(f"median flip interval {med*1000:.2f} ms outside "
                       f"[{MEDIAN_RANGE_S[0]*1000:.0f}, {MEDIAN_RANGE_S[1]*1000:.0f}] ms")
    if locked < MIN_LOCKED_FRACTION:
        reasons.append(f"only {locked:.0%} of intervals within +/-{LOCK_TOLERANCE:.0%} of the median "
                       f"(need {MIN_LOCKED_FRACTION:.0%})")
    if min(intervals) < MIN_INTERVAL_FRACTION * med:
        reasons.append(f"shortest interval {min(intervals)*1000:.2f} ms < "
                       f"{MIN_INTERVAL_FRACTION:g} x median (flip did not wait for vblank)")
    return not reasons, summary, reasons


def _ptb_clock() -> Callable[[], float]:
    from psychtoolbox import GetSecs  # lazy: importing this module must not need PTB
    return lambda: float(GetSecs())


def verify_vsync(screen, clock_fn: Optional[Callable[[], float]] = None, n_frames: int = 90,
                 discard: int = 10, *, allow_no_vsync: bool = False,
                 flip_fn: Optional[Callable[[], None]] = None,
                 background=(0, 0, 0), **context) -> DisplayInfo:
    """Flip ``discard + n_frames + 1`` background frames and test that flips lock to refresh."""
    clock_fn = clock_fn or _ptb_clock()
    flip_fn = flip_fn or pygame.display.flip
    stamps = []
    for i in range(discard + n_frames + 1):
        if screen is not None:
            screen.fill(background)
        flip_fn()
        if i >= discard:
            stamps.append(clock_fn())
    ok, summary, reasons = assess_intervals(_intervals(stamps))
    common = dict(n_frames=int(summary.get("n_frames", 0)),
                  median_interval_s=summary.get("median_interval_s"),
                  sd_interval_s=summary.get("sd_interval_s"),
                  min_interval_s=summary.get("min_interval_s"),
                  max_interval_s=summary.get("max_interval_s"),
                  locked_fraction=summary.get("locked_fraction"),
                  allow_no_vsync=bool(allow_no_vsync), **context)
    if ok:
        return DisplayInfo(SYNC_VERIFIED, refresh_hz=summary["refresh_hz"], **common)
    driver = context.get("driver", "?")
    detail = "; ".join(reasons)
    if summary:
        detail += (f" [median {summary['median_interval_s']*1000:.2f} ms, sd "
                   f"{summary['sd_interval_s']*1000:.2f} ms, min {summary['min_interval_s']*1000:.2f} ms, "
                   f"max {summary['max_interval_s']*1000:.2f} ms over {summary['n_frames']} intervals]")
    message = (f"Vsync could not be verified on video driver '{driver}': {detail}. "
               "Close other applications, run on the lab display at its native resolution with the "
               "graphics driver's vsync set to 'application controlled'/'on', then run "
               "python/check_display_timing.py. --allow-no-vsync exists for development only.")
    if not allow_no_vsync:
        raise DisplayTimingError(message)
    banner = "!" * 78
    print(f"\n{banner}\n[DISPLAY WARNING] {message}\n[DISPLAY WARNING] Continuing ONLY because "
          f"--allow-no-vsync was given; display_sync='{SYNC_OVERRIDE}' is written to every row.\n{banner}\n",
          file=sys.stderr, flush=True)
    return DisplayInfo(SYNC_OVERRIDE, refresh_hz=None, message=message, **common)


def _flag_names(flags: int) -> str:
    names = [n for n in ("FULLSCREEN", "SCALED") if flags & getattr(pygame, n)]
    return "|".join(names) or "0"


def create_task_display(fullscreen: bool = True, windowed_size: Optional[Tuple[int, int]] = None,
                        allow_no_vsync: bool = False, *,
                        clock_fn: Optional[Callable[[], float]] = None,
                        n_frames: int = 90, discard: int = 10):
    """Create the ONE task window and verify vsync. Returns ``(screen, DisplayInfo)``.

    Create it once per process: re-calling set_mode with SCALED after another
    window can fail on macOS ("failed to create renderer").
    """
    if not pygame.display.get_init():
        pygame.display.init()
    driver = pygame.display.get_driver()
    desktops = pygame.display.get_desktop_sizes() or [(0, 0)]
    desktop = tuple(int(v) for v in desktops[0])
    context = dict(driver=driver, desktop_size=desktop)
    if driver == "dummy":
        size = tuple(windowed_size) if windowed_size else desktop
        screen = pygame.display.set_mode(size)
        return screen, DisplayInfo(SYNC_DUMMY, None, None, None, 0, window_size=screen.get_size(),
                                   flags="dummy", allow_no_vsync=bool(allow_no_vsync), **context)
    if fullscreen:
        size, flags = desktop, pygame.FULLSCREEN | pygame.SCALED
    else:
        if not windowed_size:
            raise ValueError("windowed_size is required when fullscreen=False")
        size, flags = tuple(windowed_size), pygame.SCALED
    try:
        screen = pygame.display.set_mode(size, flags, vsync=1)
    except pygame.error as exc:
        message = (f"Could not create a vsync renderer ({_flag_names(flags)}, {size[0]}x{size[1]}) on "
                   f"video driver '{driver}': {exc}")
        if not allow_no_vsync:
            raise DisplayTimingError(message + ". --allow-no-vsync exists for development only.") from exc
        print(f"[DISPLAY WARNING] {message}; falling back to an unsynchronised window "
              "(--allow-no-vsync).", file=sys.stderr, flush=True)
        flags = pygame.FULLSCREEN if fullscreen else 0
        screen = pygame.display.set_mode(size if not fullscreen else (0, 0), flags)
    context.update(window_size=screen.get_size(), flags=_flag_names(flags))
    info = verify_vsync(screen, clock_fn, n_frames=n_frames, discard=discard,
                        allow_no_vsync=allow_no_vsync, **context)
    print(f"[DISPLAY] sync={info.sync_mode} refresh="
          f"{'NA' if info.refresh_hz is None else f'{info.refresh_hz:.2f} Hz'} "
          f"window={screen.get_size()[0]}x{screen.get_size()[1]} flags={context['flags']} driver={driver}",
          flush=True)
    return screen, info


class FlipStats:
    """GetSecs after every flip of one response window -> late-flip summary."""

    def __init__(self, period_s: float, late_factor: float = LATE_FLIP_FACTOR):
        if not (period_s > 0 and math.isfinite(period_s)):
            raise ValueError("period_s must be positive")
        self.period_s = float(period_s)
        self.late_factor = float(late_factor)
        self.stamps: List[float] = []

    def add(self, t: float):
        self.stamps.append(float(t))

    def intervals(self) -> List[float]:
        return _intervals(self.stamps)

    def result(self) -> Dict[str, object]:
        iv = self.intervals()
        limit = self.late_factor * self.period_s
        return {
            "n_late_flips": sum(x > limit for x in iv),
            "max_flip_interval_s": max(iv) if iv else "",
        }


def display_check_row(info: DisplayInfo, **identity) -> Dict[str, object]:
    """One row describing this launch's display verification (``*_DISPLAY_CHECK.csv``)."""
    def num(x):
        return "" if x is None else x
    row = dict(identity)
    row.update(
        sync_mode=info.sync_mode, refresh_hz=num(info.refresh_hz),
        median_interval_s=num(info.median_interval_s), sd_interval_s=num(info.sd_interval_s),
        min_interval_s=num(info.min_interval_s), max_interval_s=num(info.max_interval_s),
        locked_fraction=num(info.locked_fraction), n_frames=info.n_frames,
        allow_no_vsync=int(bool(info.allow_no_vsync)), driver=info.driver,
        platform=platform.platform(), python=platform.python_version(),
        pygame_version=pygame.version.ver, sdl_version=".".join(map(str, pygame.get_sdl_version())),
        desktop_size="x".join(map(str, info.desktop_size)), window_size="x".join(map(str, info.window_size)),
        flags=info.flags, message=info.message, checked_utc=info.checked_utc,
    )
    return {k: row.get(k, "") for k in DISPLAY_CHECK_FIELDS}
