# Timing and data validation — Exp 1 (ATC aid confidence)

This is the checklist for validating response timing, display timing and the
analysis-ready data on each **Windows lab PC** before data collection (macOS
notes at the end). It takes about 20 minutes per PC. Send back the three items
listed in step 6.

What the task guarantees (contract `ptb_queue_flip_v1`, see
`CODEX_RT_TIMING_PORT_GUIDE.md`):

- RT = native Psychtoolbox key-down timestamp − stimulus onset, where onset is
  read from the same clock right after the first frame of the aircraft is flipped.
  Readout and rendering delays are logged but never added to RT.
- The task window is a single fullscreen window with vsync. At launch the task
  times 90 flips and **refuses to start** (`[DISPLAY TIMING ERROR] ...`) unless
  the flips lock to the refresh. Every trial row records `display_sync`
  (`vsync_verified`), `display_refresh_hz`, `n_late_flips` (missed refreshes during
  the response window) and `max_flip_interval_s`. Each launch also writes
  `output/results_p<id>_<timestamp>[_PILOT]_DISPLAY_CHECK.csv`.
- **Not validated:** the physical delay from the vertical blank to light on the
  screen (panel and compositor latency) and from finger to USB report. We have no
  photodiode, so this constant offset is not measured; it does not vary with the
  experimental conditions.

Automated checks run on the development machine (no window opens; all
pass):

```sh
python -m unittest discover -s tests -v          # includes a pilot-size simulated session
python tests/simulate_sessions.py                # 3 full-length simulated participants + whole data chain
```

`tests/simulate_sessions.py` runs complete sessions through the real task code
with a simulated keyboard. It injects presses before onset, keys held across onset,
double presses, 8/20/50 ms readout stalls, responses at onset, responses under 200 ms,
responses 1 µs before the deadline that are read after it, responses at or after the
deadline, and timeouts. It then checks every row against ground truth (|error| < 1e-9 s),
and runs collation, the validator, the DMC preparer and checks, and the linear-model
checks. The report is written to `<outdir>/simulation_report.json`.

---

## 1. Setup (once per PC)

- Run `0-setup_pygame.R` in R/RStudio (it creates the `r-pygame` environment
  with `psychtoolbox==3.0.22.2`).
- **Windows:** no special permissions are needed.
  - Use a **wired USB keyboard**, not Bluetooth or a wireless dongle.
  - Run the display at its native resolution.
  - Set the graphics driver's vertical sync to *"Use the 3D application setting"* or
    *"Application controlled"*, and turn variable refresh rate (G-Sync/FreeSync) off.
  - Close other programs.
- In R, from the repository folder:

```r
source("0-helpers.R")
py <- get_python_bin()                                  # path of the r-pygame Python
rscript <- file.path(R.home("bin"), "Rscript")
```

## 2. Keyboard timing check

```r
system2(py, c("python/check_response_timing.py", "--preflight"))
system2(py, "python/check_response_timing.py")
```

- **Preflight:** prints `"native_queue_preflight": "passed"`. This tests the
  keyboard queue and opens no window.
- **Interactive:** 8 screens appear, each with an added main-thread stall
  (0, 8, 20, 50 ms, twice). Press the key each screen asks for (D or J) and release
  it between screens. Esc cancels.
- **PASS:** the JSON saved in `analysis_outputs/response_timing/native_win32_<UTC>.json`
  shows `answered_trials: 8`, `all_stall_conditions_answered: true` and
  `all_configured_keys_observed: true`. Each trial's `response_readout_delay_s`
  grows with the stall, but `rt_s` never includes it.

## 3. Display timing check

```r
system2(py, "python/check_display_timing.py")      # fullscreen, 10 s, renders real trial frames
```

Expected console output (numbers vary by PC):

```
[DISPLAY] sync=vsync_verified refresh=60.00 Hz window=1920x1080 flags=FULLSCREEN|SCALED driver=windows
[DISPLAY CHECK] 600 frames: flip interval median 16.67 ms (sd 0.05, ...); late flips 0 (0.00%); draw median 1.2 ms ...
[DISPLAY CHECK] PASS
Saved analysis_outputs/display_timing/display_win32_<UTC>.json
```

**PASS is required.** It means all of the following hold:

- `sync=vsync_verified`.
- Late flips (intervals > 1.5 × the refresh period) occur on fewer than 1% of frames.
- The median draw time is under 50% of the refresh period.

Note the refresh rate. If the check FAILS, the reasons are printed. Check the
driver vsync setting, turn off variable refresh, close other programs, and re-run.
The task itself will not start on a PC that fails the vsync lock.
(`allow_no_vsync = TRUE` / `--allow-no-vsync` exist for development only. Rows
then say `unverified_override`, and the validator rejects them.)

## 4. Pilot session with deliberate behaviours

```r
run_propensity(pilot = TRUE)      # enter participant number 999; six questions
run_atclab(pilot = TRUE)          # enter participant number 999
```

The pilot has 40 CALIBRATION trials and then 20 trials in each of the 4 main
blocks (MANUAL and three aided). Follow this script, and note the block and trial number of each
behaviour (the trial counter is on screen):

| # | Do this | Expected in the data |
|---|---------|----------------------|
| a | On ≥ 3 trials, tap a key rapidly through the fixation cross into the aircraft onset. | Presses before the response window are discarded. A tap in the last frame before onset is counted in `n_ignored_pre_onset_keydowns` (often 0, because that window is one refresh). The first tap after onset is the response, with a short `rt_s`. |
| b | On 2 trials, hold D from the fixation cross until ~1 s after the aircraft appear, release it, then press J (or D again). | The held key is not a response. `response` is the press after release, and `rt_s` > 1 s. |
| c | On 2 trials, press both keys in quick succession. | `response` is the first key. The second is ignored. |
| d | On ≥ 3 trials, respond as fast as you can (anticipate the onset). | Some `rt_s` < 0.200 are kept in the raw data. The validator reports them under `answered_lt_200ms`, and the analyses exclude them (RT200 rule). |
| e | Let ≥ 3 trials time out (no key for 10 s). | `response = TIMEOUT`, `feedback = TOO SLOW`, and `rt_s`, `response_timestamp_s` and `correct` are blank. |
| f | In one aided block, after ~5 trials, press **Alt+Q** (Option+Q on a Mac). Esc is deliberately ignored by this task. | That block ends early: the trial in progress is discarded, and the session carries on with the post-block questions and the next block. The validator WARNs `truncated`, and the DMC preparer lists the block under `truncated_blocks`. |
| g | Finish the session. | All `b00_ALL` files are written. |

After the session, check the resume path for the block you cut short:

```r
run_atclab(pilot = TRUE, block = "AID_UNDER")    # use the block truncated in (f)
```

The console should print `Loaded CALIBRATION DOMS params from disk` and write
`results_p999_<new timestamp>_PILOT_b01_AID_UNDER.csv` (one 20-trial block).

**Known limitation:** `collate_data.R` collates the most recent `b00_ALL` file per
participant. A block re-run on its own writes per-block files only, and these must
be merged by hand.

## 5. Collate, validate and prepare for analysis

Write the pilot to a separate folder inside `data/`, so it never mixes with real data:

```r
system2(rscript, c("collate_data.R", "output", "data/pilot_check", "--include-pilot"))
system2(rscript, c("tests/validate_collated_data.R", "data/pilot_check", "--expect-pilot"))
system2(py, c("analysis/prepare_dmc_trials.py", "--data", "data/pilot_check",
              "--out", "data/pilot_check/dmc", "--include-pilot"))
system2(rscript, c("analysis/check_dmc_input.R", "data/pilot_check/dmc/<snapshot id printed above>"))
system2(rscript, c("analysis/check_linear_models.R", "data/pilot_check", "--expect-pilot"))
```

**PASS criteria:**

- The validator ends with `VALIDATION PASS`. The only allowed WARN is the block
  truncated in (f).
- The DMC preparer prints `[DMC PREP PASS] ...`, and the R check prints `DMC INPUT PASS`.
  The R check needs the `digest` package, which is part of the DMC pipeline's dependencies.
- The linear-model check prints `LINEAR MODEL CHECK PASS`. On the pilot it only checks
  that the models fit; no effects are asserted.

**The validator report must show:**

- `display_sync` is `vsync_verified` on every row, `display_refresh_hz` equals the
  refresh rate from step 3, and `late_flips` is near 0.
- Exactly one display check matches the session.
- The behaviours from step 4 were captured:
  - ≥ 3 timeouts;
  - fast RTs (`answered_lt_200ms` > 0) kept in the raw data;
  - `ignored_pre_onset` ≥ 0;
  - the truncated block flagged, with every other block complete.
- `rt_s == response_timestamp_s − stimulus_onset_s` to < 1e-9 s, timeouts are blank,
  and the counterbalance row matches the table for participant 999
  (row 39: J = conflict).

## 6. What to send back

1. `analysis_outputs/response_timing/native_*.json` (step 2) and
   `analysis_outputs/display_timing/display_*.json` (step 3).
2. The `output/results_p999_*` pilot files. These come from your own test
   session, not from a participant.
3. The console output of step 5, plus your notes on which trials carried
   behaviours a–f.

## macOS notes

- Grant **Input Monitoring** to the app that launches Python (RStudio or
  Terminal), then restart it. Otherwise the keyboard check fails in preflight.
- The window is created at the desktop size in points (for example 1512×982 on a
  14" MacBook Pro) and scaled to the panel. Plain or `DOUBLEBUF` pygame windows
  ignore vsync on macOS (flip intervals of 4 ± 4 ms). The `SCALED` vsync window the
  task now uses locked at 120 Hz in testing (8.37 ± 0.56 ms).
- If the display check fails on a ProMotion display, set a fixed refresh rate
  (System Settings → Displays → Refresh rate) and re-run.
- Python path: `~/Library/r-miniconda-arm64/envs/r-pygame/bin/python`.
