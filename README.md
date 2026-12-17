# pygame_aid_confidence

ATC conflict-detection task (Pygame) for studying how displayed automation
**confidence** affects reliance on an imperfect decision aid. Participants judge
whether two aircraft will lose separation (CONFLICT / NON-CONF) while an 80%
accurate aid gives a recommendation, plus a confidence display in some blocks.

## Design

| Block | Trials | Aid | Confidence display |
|---|---|---|---|
| `CALIBRATION` | 300 | none | none (staircase to 80% accuracy) |
| `MANUAL` | 400 | none | none (a masked `########` string in the banner, to be ignored) |
| `AID_NOCONF` | 400 | 80% | none (the aid label only, no confidence row) |
| `AID_ALIGNED` | 400 | 80% | bar + number, honest: advice shown at x% is right x% of the time (mean 80%) |
| `AID_OVER` | 400 | 80% | bar + number, the same confidence shown higher (mean 95%, overconfident) |

- 1,900 trials in total. `CALIBRATION` always comes first. The participant's
  calibration DOMS summary sets trial difficulty for all four main blocks.
  Participants see calibration titled "Manual block" so that they don't try to
  game the staircase.
- The four main blocks follow a counterbalanced order. `COUNTERBALANCE_TABLE`
  in `python/atclab.py` crosses all 24 orders with 2 key mappings
  (D/J = CONFLICT/NON-CONF or flipped), giving 48 rows. Participant `p` uses row
  `((p - 1) % 48) + 1`. Each block appears equally often in each position
  across the 48 rows. Every consecutive 4 rows form a Latin square with 2
  standard and 2 flipped mappings.
- **Exact-count schedules** (`build_block_schedule`): in each block, half the
  trials are conflicts (with one random extra when the count is odd). Exactly
  80% of aided trials are aid-correct (320 of 400), with the aid errors split
  evenly across conflict and non-conflict trials (40 each). The trial order is then shuffled.
- **Confidence** (`generate_confidence_schedule`): each trial gets a true chance
  that its advice is right, p = .5 + .5u with u from a Beta distribution (mean p
  .80, SD .12). p is drawn given the trial's scheduled correctness, so the exact
  counts stay and advice with chance p is right p of the time. `AID_ALIGNED`
  shows p; `AID_OVER` shows .5 + .5u^0.175, which keeps the order of trials but
  raises the values (90% of trials show 90-99%, where the advice is right about
  82% of the time; about a fifth show the 99% cap). Shown values are whole percentages from 50 to 99, and whole
  blocks are redrawn until the shown mean is within ±0.5 of the target. The
  correlation between shown confidence and aid correctness is about .30. (Earlier
  versions fixed it at .90, which gave errors away: a simple cutoff on the shown
  value was right 99.6% of the time.)
- **Confidence row**: the bar fills from 50% (empty) to 100% (full), with the
  exact number to the right. A scale under it has a tick every 10% and labels at
  the ends only (50% Guess, 100% Certain).
- **Aid banner kept clear** (`build_atc_trial`): the trial geometry (OOP,
  speeds, TTMS, bearing) is re-drawn until neither aircraft (symbol, leader line
  and info block, plus a margin) overlaps the aid banner region (AID JUDGES:,
  the widest label and the confidence row with its scale) at any time in the
  response window.
  DOMS, conflict status, aid correctness and confidence are drawn first and
  kept, so the schedules and the staircase are unchanged. The region is the same
  in every block, calibration included. At 1920 × 1080 about 4 in 10 trials need
  a re-draw; the console logs the count per block (it is not a CSV column).
- Participants are told, before each confidence block, that the aid's accuracy is
  the same in every block where it gives advice but that how confident it says it
  is can differ between blocks. They are never told which block is overconfident.
- **Propensity to trust** (Merritt et al., 2013; six items, 1-5 agreement) is asked
  once, before the instruction slides (`run_propensity()`). A session that starts
  without saved answers asks the items before its first block. The items, their
  order and the 1-5 scale (strongly disagree to strongly agree) match the paper's
  appendix word for word; `ptt_distrust` is reverse scored.
- Post-block questions: one accuracy slider after every block (the aid's
  accuracy after aided blocks, own accuracy after `CALIBRATION` and `MANUAL`); a trust Likert
  questionnaire after each aided block.

## Running

```r
source("0-helpers.R")
run_propensity()              # propensity-to-trust items (participant number, six questions)
run_instructions()            # instruction slides
run_atclab()                  # full session; enter participant number on screen
run_atclab(pilot = TRUE)      # short pilot: 40 calibration + 20 per main block
run_atclab(block = "AID_OVER")   # single block (uses the latest saved calibration)
```

Or run `1-run_atclab.R`. Run `0-setup_pygame.R` once to create the `r-pygame`
environment.

`--pilot` sessions still use exact counts (e.g., 16/20 aid-correct). Their
files are tagged `_PILOT_`, and pilot and real calibrations are never mixed.

## Outputs (`output/`)

Per block: `results_pXXX_<timestamp>_bNN_<BLOCK>.csv` (trials),
`..._CALIBRATION_DOMS_SUMMARY.csv`, `..._<BLOCK>_CONFIDENCE_SUMMARY.csv` (planned
vs realised confidence mean, r, class means, range and proportion of trials
following the aid), and post-block slider and Likert files. A full session also
writes `_b00_ALL`, `_b00_POSTBLOCK_ALL` and `_b00_POSTBLOCK_SLIDERS_ALL` files.
Per participant: `results_pXXX_<timestamp>_PROPENSITY.csv` (raw and scored
answers; the reverse-scored item is recoded in `response_scored`).

New trial columns: `counterbalance_row`, `condition_order_idx`, `block_order`,
`pilot`, `confidence_condition`, `aid_confidence` (shown value; blank when not
shown), `aid_confidence_shown`, `conf_target_mean`, `aid_p_correct` (the trial's true
chance that the advice is right; blank when confidence is not shown),
`followed_aid` (1/0 on aided trials with a conflict/non-conflict response),
and display timing: `display_sync`, `display_refresh_hz`, `n_late_flips`,
`max_flip_interval_s`. Each launch also writes `..._DISPLAY_CHECK.csv` (the
vsync verification result).

Collate with:

```sh
Rscript collate_data.R [input_dir] [output_dir] [--include-pilot]
```

This writes `data_aid_confidence_all.csv`, `data_aid_confidence.csv` (reduced,
with a contiguous per-participant `global_trial`),
`data_aid_confidence_postblock_all.csv`, `data_aid_confidence_sliders_all.csv`,
`data_aid_confidence_summary.csv`, `data_aid_confidence_display_checks.csv` and
`data_aid_confidence_propensity.csv` (the latest set of answers per participant).
Timing columns are copied verbatim, so nothing is lost to rounding. Pilot files are
skipped unless `--include-pilot` is given.

Check and prepare the collated data for analysis:

```sh
Rscript tests/validate_collated_data.R data            # data contract (exit 1 on failure)
python analysis/prepare_dmc_trials.py --data data      # frozen DMC2 snapshot (trials/participants/manifest)
Rscript analysis/check_dmc_input.R <snapshot dir>      # DMC-side input checks
Rscript analysis/check_linear_models.R data            # RT200/timeout rules + base-R model fit check
```

Example stimulus frames for each condition:
`python python/capture_atclab_stimulus_screenshots.py --overwrite`.

## Response timing

**Validation checklist for each collection PC: [TIMING_VALIDATION.md](TIMING_VALIDATION.md).**

The display is a single vsync-locked fullscreen (`SCALED`) window. At launch,
90 flips are timed on the PTB clock, and the task stops with
`[DISPLAY TIMING ERROR]` unless they lock to the refresh (`--allow-no-vsync` /
`allow_no_vsync = TRUE` is for development only). Under verified vsync, the
response loop is paced by the flip itself, not by `clock.tick`.
`python python/check_display_timing.py` renders real trial frames for 10 s and
reports PASS/FAIL.

The response timing contract is unchanged from `pygame_atclab`: `rt_timing_version = ptb_queue_flip_v1`, which
requires `psychtoolbox==3.0.22.2` in `r-pygame`. RT is the native key-down
timestamp minus the post-flip onset timestamp. Pre-onset presses are ignored,
and the first valid response is kept. Timing-audit columns (`rt_timing_version`,
`rt_backend_version`, `stimulus_onset_s`, `response_timestamp_s`,
`n_ignored_pre_onset_keydowns`, `response_readout_delay_s`) are retained through
collation. See `CODEX_RT_TIMING_PORT_GUIDE.md`.

```sh
PYTHON_BIN=~/Library/r-miniconda-arm64/envs/r-pygame/bin/python
"$PYTHON_BIN" -m unittest discover -s tests -v
"$PYTHON_BIN" python/check_response_timing.py --preflight
"$PYTHON_BIN" python/check_response_timing.py
```

The tests cover:

- schedules, confidence statistics, counterbalancing and pilot mode;
- vsync verification and flip statistics;
- a full simulated pilot session followed by R collation;
- the validator, DMC and linear-model chain (`tests/test_validation_pipeline.py`).

All of them run in temporary directories with the SDL dummy driver.
`python tests/simulate_sessions.py` runs three full-length simulated
participants with injected timing edge cases through the whole chain. Run the native timing check on every collection computer. On
macOS, grant Input Monitoring access to Terminal or R/RStudio first.

## Provenance

Forked from `pygame_atclab@main` (commit `13a79529bb69`), which was imported
unchanged as this repository's first commit (`c1d451b`). Analysis scripts, the
Semester 1 2026 source archive and the timing validation JSON belong to the
original study and were removed here; they remain in `pygame_atclab`.

## Author
Russell J. Boag
