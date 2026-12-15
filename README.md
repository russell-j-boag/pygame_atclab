# pygame_eye_tracking

ATC conflict-detection task (Pygame) with **EyeLink eye tracking** in the main
blocks. Participants judge whether two aircraft will lose separation (CONFLICT /
NON-CONF), alone or with an automated decision aid of 95% or 65% accuracy (the
original `pygame_atclab` design), in 400-trial blocks with a break halfway. The display is
adapted for gaze measurement: a larger aid banner and larger, more widely spaced
aircraft info blocks; trial geometry that keeps the padded gaze regions apart;
and a greyscale, constant-luminance palette so that pupil size can be used as a
measure of effort.

## Design

| Block | Trials | Aid | Eye tracking |
|---|---|---|---|
| `CALIBRATION` | 300 | none (staircase to 80% accuracy) | no |
| `MANUAL` | 400 (2 parts × 200) | none (aid banner masked `########`) | yes |
| `AUTOMATION1` | 400 (2 parts × 200) | 95% accurate | yes |
| `AUTOMATION2` | 400 (2 parts × 200) | 65% accurate | yes |

- `CALIBRATION` always comes first; its DOMS summary sets trial difficulty for
  the three main blocks. It is **not eye-tracked**: participants do the
  instructions and the staircase without the chin rest, then move to it for the
  first tracker set-up, at part 1 of the first condition.
- **Parts:** each condition runs as two consecutive 200-trial parts with a BREAK
  screen between them. The block instructions come once, before part 1; the
  end-of-block screen, sliders and trust questionnaire come once, after part 2.
  The on-screen counter counts within the part ("Trial 37/200"). Another split is a
  one-line change (`N_PARTS`, `PART_N_TRIALS` in `python/atclab.py`), followed by
  `python analysis/export_design_tables.py`; the wording of the BREAK screen and of
  the second eye-tracking slide assumes two parts.
- **Open issue, session length:** the estimate is about 98 min at the median before
  breaks, which does not fit a 90-minute slot (see `BEFORE_DATA_COLLECTION.md`).
- The main blocks follow the original allocation, as a 12-row
  `COUNTERBALANCE_TABLE`: participant 1 gets MANUAL, AUTOMATION1, AUTOMATION2,
  cycling through the 6 orders; the keys flip every 6 participants (7–12 use
  J = CONFLICT). Participant `p` uses row `((p - 1) % 12) + 1`. Orders and keys
  apply to conditions; a condition's parts always run back to back.
- **Exact-count schedules** (`build_block_schedule`), drawn separately for each
  part: 100 conflict and 100 non-conflict trials per part; aid errors exact within
  each conflict status (AUTOMATION1 5 + 5 wrong, AUTOMATION2 35 + 35), then
  shuffled. Counts are therefore exact per condition too.
- One post-block accuracy slider after every block (own accuracy after
  CALIBRATION and MANUAL, the aid's accuracy after the aid blocks); the trust
  questionnaire after each aid block.

## Gaze-friendly display

- Info blocks use 24 px text (base scale) with wider line spacing and padding;
  the aid banner is 28 px / 48 px bold. Fixation and feedback screens show the
  same radar disc and HUD as the trial screen.
- **Areas of interest** are the drawn elements padded by 1° of visual angle
  (pixels per degree from the screen width and viewing distance): `AID`, the two
  aircraft `AC1` and `AC2`, `TIMER` (top left), `PROGRESS` (the trial counter, top
  right) and `GUIDE` (the whole distance guide cross, left). The aircraft AOIs move
  with their aircraft. Trial geometry (OOP, speeds, TTMS, bearing) is re-drawn until
  no two padded AOIs overlap during the response window and both aircraft, with their
  data blocks, stay wholly on the screen, so the speeds can always be read; DOMS,
  conflict status and the aid label are drawn first and kept, so their distributions
  are unchanged. At the default geometry a trial takes about 3 re-draws on average,
  nearly all because of the two aircraft or the aid banner.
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
  tests; writes a synthetic `.asc` per part) or `none`.
- Session: connect at launch (so a connection problem shows before the staircase),
  then nothing until the staircase is over. Part 1 of the first condition starts
  with a screen asking the participant to call the experimenter (only Enter
  continues), then camera setup + calibration (HV9) + validation (target area widened
  from the EyeLink default 0.88 × 0.83 so the outer targets reach the centre of every
  fixed AOI while staying at least 1° inside the screen edge:
  `calibration_area_proportion` / `validation_area_proportion` 0.93 × 0.89 at 1920×1080,
  53 cm / 90 cm, logged per part). The wait screen
  appears once per launch, before the first set-up, also in single-block and
  single-part runs; never for `CALIBRATION` or with `--eyetracker none`. Every
  later part starts with an operator screen (C = recalibrate). Every part has a drift check before its
  first trial. `CALIBRATION` has no EDF and no tracker set-up; its rows have
  `et_mode = none` and the other eye-tracking columns blank.
- One EDF per part (Host PC name: a letter counting the EDFs of the launch + launch
  time in base 36, 8 characters), transferred at the end of the part to
  `output/results_..._bNN_<BLOCK>_P<part>.edf`.
- Per trial: `TRIALID`, recording starts before the fixation cross (100 ms
  pre-roll), `FIXATION_ONSET`, `STIM_ONSET` at the first response-eligible flip
  (`"<offset_ms> STIM_ONSET"`), `RESPONSE` / `TIMEOUT` with their own offsets,
  `FEEDBACK_ONSET`, `!V IAREA RECTANGLE` and `!V TRIAL_VAR` (block, part, condition,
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
run_atclab(screen_width_cm = 53, view_distance_cm = 90)   # full session with the EyeLink
run_atclab(pilot = TRUE, eyetracker = "simulated", allow_no_vsync = TRUE)  # Mac pilot
run_atclab(block = "AUTOMATION1")        # one condition, both parts (uses the latest saved calibration)
run_atclab(block = "AUTOMATION1", part = 2)  # only its second part, e.g. to resume after a crash
```

`part` (`--part`) needs a main block. A part run on its own starts with the block
instructions and its own tracker set-up; the end-of-block questions follow only if
it is the last part. `run_atclab(block = "CALIBRATION")` never touches the tracker.

Run `0-setup_pygame.R` once to create `r-pygame` (it also installs
`sr-research-pylink==2.2.596.0`). **Measure the screen width and viewing
distance** in the lab: the defaults are placeholders (see
`BEFORE_DATA_COLLECTION.md`).

## Outputs (`output/`)

Per part of a main block: `results_pXXX_<timestamp>_bNN_<BLOCK>_P<part>.csv`
(trials) and the EDF (or simulated `.asc`) of the same name. `bNN` is the block's
position, the same for both parts. Staircase: `..._b01_CALIBRATION.csv`, no EDF.
Per block: `..._DOMS_SUMMARY.csv` and the post-block files.
Per launch: `..._EYETRACKING.csv` (one row per recorded part: EDF names and transfer
status, calibration / validation and drift-check results, tracker settings,
`blocking_calls_in_window`) and `..._DISPLAY_CHECK.csv`. A full session also
writes the `_b00_ALL` files.

Trial position: `block_idx` (1 = CALIBRATION, 2–4 = conditions), `part` (1–2;
CALIBRATION 1), `trial_idx` (within the part, 1–200) and `block_trial_idx` (within
the condition, 1–400). `collate_data.R` adds `global_trial` (whole session).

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
Real data must have `et_mode == eyelink` on every main-block row and a transferred
EDF for every main-block part, and none for CALIBRATION (`--expect-pilot` / `--allow-no-eyetracker` relax this for pilots).

`gaze_measures.py` reads ASC files: convert each EDF on the lab PC with
`edf2asc -y <file>.edf` (EyeLink Developers Kit or Data Viewer). Measures: first
fixation latency to the aid, dwell on the aid vs the aircraft (ms and
proportions, moving AOIs), dwell on the timer, trial counter and guide cross,
aid ↔ aircraft transitions, blinks, and mean pupil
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

The tests cover schedules, parts, counterbalancing, AOI geometry, luminance, the
eye-tracker interface (including a pilot session through pylink's dummy mode,
skipped only where pylink is not installed), gaze measures on synthetic ASC files, and a simulated pilot session
through the whole chain. `python tests/simulate_sessions.py` runs three
full-length simulated participants (simulated tracker with clock offset and
drift) and checks every RT against ground truth, every tracker message's time
(within 1 ms), the no-blocking-call rule, and the whole analysis chain.

## Provenance

Branched from `pygame_aid_confidence` (`edb0b3d`), itself forked from
`pygame_atclab@main` (`13a79529bb69`). The aid-confidence features are removed;
the original atclab block design is restored with 400-trial blocks in two parts.

## Author
Russell J. Boag
