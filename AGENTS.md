# Project Notes

- Use the `r-pygame` conda environment for Pygame checks and task runs (`~/Library/r-miniconda-arm64/envs/r-pygame/bin/python` on the reference Mac). The default `python3` may not have `pygame` installed.
- Run the tests with `"$PYTHON_BIN" -m unittest discover -s tests -v`. Headless renders need `SDL_VIDEODRIVER=dummy`.

# Current Task Design

- The session runs one unaided `CALIBRATION` block (300 trials, staircase to 80% accuracy), then four 375-trial aided blocks: `AID_NOCONF`, `AID_ALIGNED`, `AID_OVER`, `AID_UNDER`. There is no MANUAL block. Do not reintroduce one.
- The aid is 80% accurate in every aided block. The blocks differ only in the confidence display: none in `AID_NOCONF` (the banner shows only AID JUDGES: and the label, with no confidence row, because an empty bar would read as 50%), or bar + number with block mean 80 / 95 / 65. Do not bring back a masked or empty bar.
- Confidence values are integers from 50 to 99, with point-biserial r = .90 with aid correctness in every condition. Only the mean and spread differ (class SDs: aligned 4.5, over 1.3, under 2.4). `generate_confidence_schedule` rejection-samples until the block mean is within ±0.5 of target and r is in [.88, .92]. Keep these targets unless the user changes the design.
- Schedules are exact-count (`build_block_schedule`): half the trials are conflicts, `round(n x .80)` are aid-correct, errors are split across conflict and non-conflict trials, then shuffled. Do not switch back to per-trial Bernoulli draws.
- `build_atc_trial` re-draws only the geometry (OOP, speeds, TTMS, bearing) until both aircraft (symbol + leader line + info block, plus `BANNER_CLEAR_PAD_BASE`) stay clear of `aid_banner_clear_rect` throughout [0, deadline], with at most `BANNER_CLEAR_MAX_ATTEMPTS` draws per trial. DOMS, conflict status, aid correctness and confidence are drawn first. The region is the same in every block. `ATCLabApp` sets the layout (`configure_banner_clearance`); bare test apps without it get no constraint. If the banner or info-block layout changes, keep `aid_banner_rects`, `confidence_bar_layout` and `info_box_size` in step with the drawing.
- The participant-facing wording stays neutral: never tell participants that confidence may be miscalibrated, or which block is over- or underconfident.
- The 48-row allocation cycle (`COUNTERBALANCE_TABLE`) crosses all 24 orders of the four aided blocks with 2 key mappings. Participant 1 is row 1, and participant `p` uses row `((p - 1) % 48) + 1`. Each 4-row run is a Latin square of block positions with 2 standard and 2 flipped key mappings. Keep it deterministic and unshuffled. Use `counterbalance_allocation_for_participant` as the source of truth.
- Single-block aided runs reuse the participant's newest CALIBRATION DOMS summary from `output/`.
- `--pilot` (`run_atclab(pilot = TRUE)`) runs 40 calibration trials and 20 per aided block, still exact-count. Files carry a `_PILOT_` tag. Pilot and real calibrations are never mixed, and `collate_data.R` skips pilot files unless `--include-pilot` is given.

# Response Timing

- The native response-timing path (`python/response_timing.py`, `ptb_queue_flip_v1`) is inherited unchanged from `pygame_atclab`. Do not alter its semantics. Keep the timing tests in `tests/test_response_timing.py` green.
- The task window comes from `python/display_timing.create_task_display`: a single `SCALED` (+`FULLSCREEN`) window with `vsync=1`, verified at launch with the PTB clock. The task stops unless the vsync lock is verified (`--allow-no-vsync` is for development only). Do not go back to `DOUBLEBUF` windows: on macOS they ignore vsync. Under verified vsync the response loop is paced by `flip()`, not `clock.tick`. Rows record `display_sync`, `display_refresh_hz`, `n_late_flips` and `max_flip_interval_s`.
- Validation chain: `tests/simulate_sessions.py` (full simulated sessions with timing edge cases checked against ground truth) -> `collate_data.R` -> `tests/validate_collated_data.R` -> `analysis/prepare_dmc_trials.py` + `analysis/check_dmc_input.R` -> `analysis/check_linear_models.R`. The checklist for lab PCs is `TIMING_VALIDATION.md`. After changing any design constant, re-run `python analysis/export_design_tables.py`; a test fails while the exported tables are stale.

# Provenance

- This repository was forked from `pygame_atclab@main` (`13a79529bb69`). The first commit (`c1d451b`) is that source, imported unchanged. Historical analyses, data, source archives and validation records belong to `pygame_atclab`. Do not recreate them here, and do not edit the original repository.
- Future source bundles must be built from this repository's current source, with a distinct release name and a manifest recording the source revision, any uncommitted changes and the timing convention.
