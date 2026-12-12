# Project Notes

- Use the `r-pygame` conda environment for Pygame checks and task runs (`~/Library/r-miniconda-arm64/envs/r-pygame/bin/python` on the reference Mac). The default `python3` may not have `pygame` installed.
- Run the tests with `"$PYTHON_BIN" -m unittest discover -s tests -v`. Headless renders need `SDL_VIDEODRIVER=dummy`.

# Current Task Design

- The session runs one unaided `CALIBRATION` block (300 trials, staircase to 80% accuracy), then the original `pygame_atclab` main blocks with 400 trials each: `MANUAL` (masked aid banner), `AUTOMATION1` (95% aid) and `AUTOMATION2` (65% aid). Keep these block names and the `aid_accuracy_setting` column: the DMC preparer in `aid_reliance_2026_awrl_lba` keys on them. There is no aid-confidence display; do not reintroduce one.
- Each main block runs as `N_PARTS` (2) consecutive parts of `PART_N_TRIALS` (200), with a BREAK screen between them. Block instructions come once before part 1; the end-of-block screen, sliders and trust questionnaire once after the last part. Orders and key flips apply to blocks, never to parts. Changing the split is a one-line change, but the BREAK text and the second eye-tracking slide say "half" / "the middle", so they assume two parts. Columns: `part`, `trial_idx` (within the part; what the on-screen counter shows) and `block_trial_idx` (within the block, 1-400).
- Schedules are exact-count and built separately for every part (`build_block_schedule`): half the trials are conflicts and aid errors are exact within each conflict status (5 + 5 at 95%, 35 + 35 at 65%), then shuffled. Do not switch back to per-trial Bernoulli draws.
- The 12-row allocation cycle (`COUNTERBALANCE_TABLE`) reproduces the original allocation exactly: participant 1 gets MANUAL, AUTOMATION1, AUTOMATION2, cycling the 6 orders; keys flip every 6 participants. Use `counterbalance_allocation_for_participant` as the source of truth.
- Single-block runs (`--block`) run all the block's parts; `--part N` with a main block runs one part. Both reuse the participant's newest CALIBRATION DOMS summary from `output/`.
- Participant text calls the staircase the "Manual block", never "calibration".
- `--pilot` (`run_atclab(pilot = TRUE)`) runs 40 calibration trials and 20 per main-block part (19/1 and 13/7 aid-correct per part). Files carry a `_PILOT_` tag; `collate_data.R` skips them unless `--include-pilot` is given.

# Eye Tracking and Display

- `python/eyetracker.py` is the only place that talks to the tracker (`eyelink`, `dummy`, `simulated`, `none`). pylink is imported lazily; `simulated` needs no pylink and is what the tests and the Mac pilot use. `python/eyelink_pygame_display.py` draws calibration on the task window in the task greys.
- `CALIBRATION` is not eye-tracked (`UNTRACKED_BLOCKS`): no EDF and no set-up; its trials use a `NullTracker` (`et_mode` none, other eye-tracking columns blank). The connection opens at launch, but the first camera set-up, calibration and validation happen at part 1 of the first condition, after the participant has moved to the chin rest. Right before it, once per launch, `run_et_wait_screen` asks the participant to call the experimenter; only Enter continues (other keys and queued presses are dropped, on purpose stricter than `run_et_operator_screen`). Every later part gets the operator screen; every part gets a drift check and its own EDF.
- Timing rule: no blocking tracker call (start/stop recording, calibration, drift check, file open/close/transfer) between the onset timestamp and the response or deadline. `BaseTracker._blocking` raises inside a window; `STIM_ONSET` is the only in-window message and is sent only after `mark_onset`. Keep `simulate_sessions.py`'s message-timing (< 1 ms) and placement checks green.
- Display: greyscale palette (`BG_COLOR` 176, disc 188, routes 96, every element `ELEMENT_COLOR` 30; every clickable button goes through `draw_button`). Any new screen element must stay grey and keep every frame within ±2% of the trial-frame luminance (`tests/test_eye_tracking_display.py`). Info-box and aid-banner sizes are the `*_BASE` layout constants.
- AOIs: padded by `AOI_PAD_DEG` (1°) using px/deg from `--screen-width-cm` / `--view-distance-cm` and the real surface width. `build_atc_trial` re-draws only the geometry until the padded AC1 / AC2 / AID AOIs never overlap in [0, deadline]; DOMS and conflict status are drawn first. The validator re-checks this exactly from the CSV geometry columns.
- Real (non-pilot) data must have `et_mode == eyelink` on every main-block row and an EDF that transferred for every main-block part, and no EDF for CALIBRATION.

# Response Timing

- The native response-timing path (`python/response_timing.py`, `ptb_queue_flip_v1`) is inherited unchanged from `pygame_atclab`. Do not alter its semantics. Keep the timing tests in `tests/test_response_timing.py` green.
- The task window comes from `python/display_timing.create_task_display`: a single `SCALED` (+`FULLSCREEN`) window with `vsync=1`, verified at launch with the PTB clock. The task stops unless the vsync lock is verified (`--allow-no-vsync` is for development only). Do not go back to `DOUBLEBUF` windows: on macOS they ignore vsync. Under verified vsync the response loop is paced by `flip()`, not `clock.tick`. Rows record `display_sync`, `display_refresh_hz`, `n_late_flips` and `max_flip_interval_s`.
- Validation chain: `tests/simulate_sessions.py` (full simulated sessions with timing edge cases and the simulated tracker, checked against ground truth) -> `collate_data.R` -> `tests/validate_collated_data.R` -> `analysis/prepare_dmc_trials.py` + `analysis/check_dmc_input.R` -> `analysis/check_linear_models.R` -> `analysis/gaze_measures.py` (vs the simulated tracker's true gaze measures). The checklist for lab PCs is `TIMING_VALIDATION.md`. After changing any design constant, re-run `python analysis/export_design_tables.py`; a test fails while the exported tables are stale.

# Provenance

- This repository was branched from `pygame_aid_confidence` (`edb0b3d`), which was forked from `pygame_atclab@main` (`13a79529bb69`); that fork's first commit (`c1d451b`) is the original source, imported unchanged. Historical analyses, data, source archives and validation records belong to `pygame_atclab`. Do not recreate them here, and do not edit the original repository.
- Future source bundles must be built from this repository's current source, with a distinct release name and a manifest recording the source revision, any uncommitted changes and the timing convention.
