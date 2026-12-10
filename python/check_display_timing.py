"""Display timing check for the ATC aid-confidence task (run on every collection PC).

Creates the task window exactly as the task does (display_timing.create_task_display:
one SCALED fullscreen window with vsync, verified with the PTB clock), then renders
real response frames (moving aircraft, aid banner, confidence bar; cycling through
the four confidence conditions) with the task's own response-loop pacing for
--seconds, timestamping every flip with PTB GetSecs.

PASS requires all of:
  * display sync verified (sync_mode == vsync_verified),
  * late flips (interval > 1.5 x refresh period) on < 1% of frames,
  * median frame draw time < 50% of the refresh period.
Writes a JSON report (never overwrites) and exits 1 on FAIL.

This measures flip pacing on the PTB clock, not photons: constant display /
compositor latency is NOT validated (no photodiode).

  python python/check_display_timing.py               # fullscreen (use this on lab PCs)
  python python/check_display_timing.py --windowed    # development only
Esc or Option/Alt+Q aborts (no report).
"""

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import statistics
import sys

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame  # noqa: E402

import atclab as task  # noqa: E402
from display_timing import SYNC_VERIFIED, create_task_display  # noqa: E402

LATE_LIMIT_FRACTION = 0.01
DRAW_LIMIT_FRACTION = 0.5
TRIAL_SECONDS = 3.0
CONDITIONS = ("aligned", "over", "under", "none")


def _ptb_clock():
    from psychtoolbox import GetSecs
    return lambda: float(GetSecs())


def _fonts():
    font_path = Path(task.__file__).resolve().parent / "fonts" / "Roboto-Light.ttf"
    font = pygame.font.Font(str(font_path), max(14, task.ui(24)))
    info_font = pygame.font.Font(str(font_path), max(10, task.ui(16)))
    aid_label_font = pygame.font.Font(str(font_path), max(12, task.ui(20)))
    aid_font = pygame.font.Font(str(font_path), max(18, task.ui(32)))
    aid_font.set_bold(True)
    return font, info_font, aid_label_font, aid_font


def example_trial(index):
    """A real aided trial (as run_trials builds it), cycling condition and conflict status."""
    cond = CONDITIONS[index % len(CONDITIONS)]
    block = next(name for name, c in task.CONFIDENCE_CONDITION_BY_BLOCK.items() if c == cond)
    task.apply_block_settings(next(b for b in task.BLOCKS if b["name"] == block))
    # Use a pilot-sized block: the confidence generator needs enough trials to hit its
    # block-level mean/r tolerances (a 4-trial block cannot, e.g. in the 'over' condition).
    n = task.PILOT_AIDED_BLOCK_N_TRIALS
    sched = task.build_block_schedule(n, automation_on=True, aid_acc=task.AID_ACCURACY,
                                      confidence_condition=cond)[index % n]
    return task.build_atc_trial(
        x_dim=task.SCREEN_WIDTH, aspect_ratio=task.SCREEN_HEIGHT / task.SCREEN_WIDTH, angle_deg=90.0,
        speed_range=(400, 650), mu_low_start=2.5, mu_high_start=7.5, doms_sd=0.5,
        doms_sd_low=None, doms_sd_high=None,
        doms_low_bounds=(0.0, task.DOMS_THRESHOLD_NM - task.DOMS_EPS_NM),
        doms_high_bounds=(task.DOMS_THRESHOLD_NM + task.DOMS_EPS_NM, 10.0), ttms_range=(140, 210),
        flight_level=370, default_deadline=task.DEADLINE_SEC, callsigns=None,
        enforce_unique_callsigns=False, used_callsigns=None, pm_prop=0.0, staircase=None,
        is_conflict_target=sched["is_conflict_target"], aid_correct=sched["aid_correct"],
        aid_confidence=sched["aid_confidence"], confidence_condition=cond,
    )


def _summary(values):
    if not values:
        return {}
    v = sorted(values)
    return dict(n=len(v), median_ms=1000 * statistics.median(v), mean_ms=1000 * statistics.fmean(v),
                sd_ms=1000 * (statistics.stdev(v) if len(v) > 1 else 0.0), min_ms=1000 * v[0],
                p95_ms=1000 * v[min(len(v) - 1, int(0.95 * len(v)))], max_ms=1000 * v[-1])


def run_check(seconds=10.0, windowed=False, size=(1280, 720), clock_fn=None):
    clock_fn = clock_fn or _ptb_clock()
    pygame.init()
    pygame.display.set_caption("ATC Lab - display timing check")
    task.configure_display_and_scaling(fullscreen=False, requested_w=size[0], requested_h=size[1])
    # Measure even when vsync is not verified, so the report says why it fails.
    screen, info = create_task_display(fullscreen=not windowed, windowed_size=size, allow_no_vsync=True,
                                       clock_fn=clock_fn)
    task.configure_scaling_from_surface(screen)
    task.DISPLAY_INFO = info
    period = info.frame_period_s(task.FPS)
    fonts = _fonts()
    clock = pygame.time.Clock()
    pygame.mouse.set_visible(False)
    flips, draws, trial_index = [], [], 0
    trial = example_trial(trial_index)
    start = trial_start = clock_fn()
    flips.append(start)
    while clock_fn() - start < seconds:
        for event in pygame.event.get():
            if event.type == pygame.KEYDOWN and (event.key == pygame.K_ESCAPE or task.is_hard_quit_event(event)):
                raise KeyboardInterrupt("display check aborted")
        if not info.flip_paced:
            clock.tick(task.FPS)              # exactly the task's response-loop pacing
        now = clock_fn()
        if now - trial_start >= TRIAL_SECONDS:
            trial_index += 1
            trial = example_trial(trial_index)
            trial_start = now
        t0 = clock_fn()
        task.draw_response_frame(screen, fonts[0], fonts[1], trial, trial_index, 0, now - trial_start, 0.0,
                                 False, fonts[2], fonts[3])
        draws.append(clock_fn() - t0)
        pygame.display.flip()
        flips.append(clock_fn())
    intervals = [b - a for a, b in zip(flips, flips[1:])]
    late = sum(x > 1.5 * period for x in intervals)
    late_fraction = late / len(intervals) if intervals else 1.0
    draw_median = statistics.median(draws) if draws else float("inf")
    reasons = []
    if info.sync_mode != SYNC_VERIFIED:
        reasons.append(f"display sync is '{info.sync_mode}', not '{SYNC_VERIFIED}'")
    if late_fraction >= LATE_LIMIT_FRACTION:
        reasons.append(f"late flips on {late_fraction:.2%} of frames (limit < {LATE_LIMIT_FRACTION:.0%})")
    if draw_median >= DRAW_LIMIT_FRACTION * period:
        reasons.append(f"median draw time {1000 * draw_median:.2f} ms >= 50% of the {1000 * period:.2f} ms period")
    report = dict(
        check="atc_display_timing", timestamp_utc=datetime.now(timezone.utc).isoformat(),
        platform=platform.platform(), python=sys.version.split()[0], pygame=pygame.version.ver,
        sdl=".".join(map(str, pygame.get_sdl_version())), fullscreen=not windowed,
        window_size=list(screen.get_size()), task_fps_cap=task.FPS, seconds=seconds,
        display=asdict(info), refresh_hz=info.refresh_hz, frame_period_ms=1000 * period,
        response_loop_pacing="flip (vsync)" if info.flip_paced else f"clock.tick({task.FPS})",
        n_frames=len(intervals), flip_intervals=_summary(intervals), late_flips=late,
        late_flip_fraction=late_fraction, draw_time=_summary(draws), trials_rendered=trial_index + 1,
        passed=not reasons, fail_reasons=reasons, physical_latency_validated=False,
        note="Flip pacing on the PTB clock; constant display/compositor latency is not measured (no photodiode).",
    )
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--windowed", action="store_true", help="Windowed (development only; PASS needs fullscreen).")
    ap.add_argument("--size", default="1280x720", help="Window size for --windowed (WxH).")
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--output", type=Path, help="New JSON report path; existing files are never overwritten.")
    a = ap.parse_args(argv)
    if a.output and a.output.exists():
        ap.error(f"Output already exists: {a.output}")
    size = tuple(int(v) for v in a.size.lower().split("x"))
    try:
        report = run_check(seconds=a.seconds, windowed=a.windowed, size=size)
    except KeyboardInterrupt as exc:
        print(f"[DISPLAY CHECK] {exc}; no report written.", file=sys.stderr)
        return 1
    finally:
        pygame.quit()
    if a.output is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        a.output = Path("analysis_outputs/display_timing") / f"display_{sys.platform}_{stamp}.json"
    a.output.parent.mkdir(parents=True, exist_ok=True)
    with a.output.open("x") as handle:
        json.dump(report, handle, indent=2)
        handle.write("\n")
    fl, dr = report["flip_intervals"], report["draw_time"]
    hz = "NA" if report["refresh_hz"] is None else f"{report['refresh_hz']:.2f} Hz"
    print(f"[DISPLAY CHECK] sync={report['display']['sync_mode']} refresh={hz} "
          f"window={report['window_size'][0]}x{report['window_size'][1]} pacing={report['response_loop_pacing']}")
    if fl:
        print(f"[DISPLAY CHECK] {report['n_frames']} frames: flip interval median {fl['median_ms']:.2f} ms "
              f"(sd {fl['sd_ms']:.2f}, max {fl['max_ms']:.2f}); late flips {report['late_flips']} "
              f"({report['late_flip_fraction']:.2%}); draw median {dr['median_ms']:.2f} ms (p95 {dr['p95_ms']:.2f})")
    print(f"[DISPLAY CHECK] {'PASS' if report['passed'] else 'FAIL: ' + '; '.join(report['fail_reasons'])}")
    print(f"Saved {a.output}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
