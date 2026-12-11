# pygame_eye_tracking

ATC conflict-detection task (Pygame) with **EyeLink eye tracking** throughout.
Participants judge whether two aircraft will lose separation (CONFLICT /
NON-CONF), alone or with an automated decision aid of 95% or 65% accuracy (the
original `pygame_atclab` design), in shorter 200-trial blocks. The display is
adapted for gaze measurement: a larger aid banner and larger, more widely spaced
aircraft info blocks; trial geometry that keeps the padded gaze regions apart;
and a greyscale, constant-luminance palette so that pupil size can be used as a
measure of effort.

## Design

| Block | Trials | Aid |
|---|---|---|
| `CALIBRATION` | 300 | none (staircase to 80% accuracy) |
| `MANUAL` | 200 | none (aid banner masked `########`) |
| `AUTOMATION1` | 200 | 95% accurate |
| `AUTOMATION2` | 200 | 65% accurate |

- `CALIBRATION` always comes first; its DOMS summary sets trial difficulty for
  the three main blocks.
- The main blocks follow the original allocation, as a 12-row
  `COUNTERBALANCE_TABLE`: participant 1 gets MANUAL, AUTOMATION1, AUTOMATION2,
  cycling through the 6 orders; the keys flip every 6 participants (7–12 use
  J = CONFLICT). Participant `p` uses row `((p - 1) % 12) + 1`.
- **Exact-count schedules** (`build_block_schedule`): 100 conflict and 100
  non-conflict trials per block; aid errors exact within each conflict status
  (AUTOMATION1 5 + 5 wrong, AUTOMATION2 35 + 35), then shuffled.
- Post-block sliders after every block (manual items after CALIBRATION and
  MANUAL, aid items after the aid blocks); the trust questionnaire after each
  aid block.

## Gaze-friendly display

- Info blocks use 24 px text (base scale) with wider line spacing and padding;
  the aid banner is 28 px / 48 px bold. Fixation and feedback screens show the
  same radar disc and HUD as the trial screen.
- **Areas of interest** (`AID`, `AC1`, `AC2`, `TIMER`) are the drawn elements
  padded by 1° of visual angle (pixels per degree from the screen width and
  viewing distance). The aircraft AOIs move with their aircraft. Trial geometry
  (OOP, speeds, TTMS, bearing) is re-drawn until the padded AC1, AC2 and AID
  AOIs never overlap during the response window; DOMS, conflict status and the
  aid label are drawn first and kept, so their distributions are unchanged.
  Every trial row logs the AOIs at onset (`aoi_<name>_{x,y,w,h,vx,vy}`) and the
  number of re-draws (`aoi_rejections`). `--show-aois` outlines them
  (development only).
- **Pupil-ready palette**: greyscale only, dark grey elements on light grey (about
  8:1 contrast; route lines about 3:1); every task frame (fixation, trial in every
  condition, feedback) is within ±1.1% of the trial-screen mean luminance
  (`tests/test_eye_tracking_display.py`, ±2% limit).
  EyeLink calibration and drift checks use the same background.

## Eye tracking (`python/eyetracker.py`)

- `--eyetracker eyelink` (default; fails loudly if the Host PC cannot be
  reached), `dummy` (pylink's dummy mode), `simulated` (no pylink; Mac pilots and
  tests; writes a synthetic `.asc` per block) or `none`.
- Session: connect, camera setup + calibration (HV9) + validation before the
  first block, then an operator screen (C = recalibrate) and a drift check before
  each later block. One EDF per block (Host PC name: block letter + launch time
  in base 36), transferred at the end of the block to
  `output/results_..._bNN_<BLOCK>.edf`.
- Per trial: `TRIALID`, recording starts before the fixation cross (100 ms
  pre-roll), `FIXATION_ONSET`, `STIM_ONSET` at the first response-eligible flip
  (`"<offset_ms> STIM_ONSET"`), `RESPONSE` / `TIMEOUT` with their own offsets,
  `FEEDBACK_ONSET`, `!V IAREA RECTANGLE` and `!V TRIAL_VAR` (block, condition,
  reliability, aid label, aid correct, response, RT, exact AOIs), `TRIAL_RESULT`,
  recording stops after feedback. A GetSecs ↔ tracker-time pair per trial gives
  `et_onset_tracker_ms`.
- **No blocking tracker call inside a response window** (enforced: it raises);
  `STIM_ONSET` is the only message sent between onset and response, and its send
  time is logged (`et_msg_max_send_ms`). RT is unchanged (native key timestamp −
  onset).

## Running

```r
source("0-helpers.R")
run_instructions()                       # instruction slides (incl. eye-tracking slides)
run_atclab(screen_width_cm = 53, view_distance_cm = 60)   # full session with the EyeLink
run_atclab(pilot = TRUE, eyetracker = "simulated", allow_no_vsync = TRUE)  # Mac pilot
run_atclab(block = "AUTOMATION1")        # single block (uses the latest saved calibration)
```

Run `0-setup_pygame.R` once to create `r-pygame` (it also installs
`sr-research-pylink==2.2.596.0`). **Measure the screen width and viewing
distance** in the lab: the defaults are placeholders (see
`BEFORE_DATA_COLLECTION.md`).

## Outputs (`output/`)

Per block: `results_pXXX_<timestamp>_bNN_<BLOCK>.csv` (trials), the EDF (or
simulated `.asc`), `..._CALIBRATION_DOMS_SUMMARY.csv` and the post-block files.
Per launch: `..._EYETRACKING.csv` (one row per block: EDF names and transfer
status, calibration / validation and drift-check results, tracker settings,
`blocking_calls_in_window`) and `..._DISPLAY_CHECK.csv`. A full session also
writes the `_b00_ALL` files.

Trial columns added for eye tracking: `et_mode`, `edf_file`, `et_trialid`,
`et_clock_getsecs_s`, `et_clock_tracker_ms`, `et_clock_gap_ms`,
`et_onset_tracker_ms`, `et_msg_max_send_ms`, `et_n_msgs_in_window`, the screen
geometry (`screen_width_px/cm`, `view_distance_cm`, `px_per_deg`,
`aoi_pad_deg/px`, `aoi_rejections`) and the AOI columns.

```sh
Rscript collate_data.R [input_dir] [output_dir] [--include-pilot]
Rscript tests/validate_collated_data.R data            # data contract (exit 1 on failure)
python analysis/prepare_dmc_trials.py --data data      # frozen DMC2 snapshot
Rscript analysis/check_dmc_input.R <snapshot dir>      # DMC-side input checks
Rscript analysis/check_linear_models.R data            # RT200/timeout rules + base-R model fit check
python analysis/gaze_measures.py --data data --asc-dir output   # per-trial gaze and pupil measures
```

`collate_data.R` writes `data_eye_tracking_all.csv`, `data_eye_tracking.csv`,
`data_eye_tracking_tracker_blocks.csv`, `data_eye_tracking_postblock_all.csv`,
`data_eye_tracking_sliders_all.csv` and `data_eye_tracking_display_checks.csv`.
Real data must have `et_mode == eyelink` on every row and a transferred EDF for
every block (`--expect-pilot` / `--allow-no-eyetracker` relax this for pilots).

`gaze_measures.py` reads ASC files: convert each EDF on the lab PC with
`edf2asc -y <file>.edf` (EyeLink Developers Kit or Data Viewer). Measures: first
fixation latency to the aid, dwell on the aid vs the aircraft (ms and
proportions, moving AOIs), aid ↔ aircraft transitions, blinks, and mean pupil
area baseline-corrected to the last 200 ms of the fixation cross.

Screenshots: `python python/capture_atclab_stimulus_screenshots.py --overwrite --show-aois`.
Instruction slides: `ATC_EXPORT_INSTRUCTION_SLIDES=1 python python/instructions.py`.

## Response timing

**Validation checklist for each collection PC (display, keyboard, eye tracker):
[TIMING_VALIDATION.md](TIMING_VALIDATION.md).**

The display is a single vsync-locked fullscreen (`SCALED`) window, verified at
launch on the PTB clock (`--allow-no-vsync` is for development only). The
response timing contract is unchanged from `pygame_atclab`:
`rt_timing_version = ptb_queue_flip_v1` (`psychtoolbox==3.0.22.2`). RT is the
native key-down timestamp minus the post-flip onset timestamp.

```sh
PYTHON_BIN=~/Library/r-miniconda-arm64/envs/r-pygame/bin/python
SDL_VIDEODRIVER=dummy "$PYTHON_BIN" -m unittest discover -s tests -v
"$PYTHON_BIN" python/check_display_timing.py
"$PYTHON_BIN" python/check_response_timing.py
```

The tests cover schedules, counterbalancing, AOI geometry, luminance, the
eye-tracker interface (pylink dummy-mode tests run only where pylink is
installed), gaze measures on synthetic ASC files, and a simulated pilot session
through the whole chain. `python tests/simulate_sessions.py` runs three
full-length simulated participants (simulated tracker with clock offset and
drift) and checks every RT against ground truth, every tracker message's time
(within 1 ms), the no-blocking-call rule, and the whole analysis chain.

## Provenance

Branched from `pygame_aid_confidence` (`edb0b3d`), itself forked from
`pygame_atclab@main` (`13a79529bb69`). The aid-confidence features are removed;
the original atclab block design is restored with 200-trial blocks.

## Author
Russell J. Boag
