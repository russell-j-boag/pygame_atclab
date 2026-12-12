# Before real data collection: values to confirm

Confirm these lab values before running real participants. Until then the task uses
placeholders.

## Open issue: session length

The session does not fit a 90-minute slot as it stands. Estimate from the Semester 1 ATC
data (48 participants, 500-trial blocks; blocks ranged 23.6–27.6 min per 500 trials):

| Part of the session | Median | Slowest quarter |
|---|---|---|
| Instructions | 7 min | 7 min |
| `CALIBRATION` staircase, 300 trials | 22.0 min | 27.6 min |
| Eye-tracker set-up | 7 min | 7 min |
| Three conditions, 6 parts × 200 trials (10.3 / 12.3 min each) | 61.8 min | 73.8 min |
| **Total** | **about 98 min** | **about 115 min** |

The total leaves out the breaks, slider and trust questions, operator screens and drift
checks, so real sessions will be longer. The two 7-minute figures are approximate.

**To decide:** book a longer slot or shorten the parts. Part size is the lever:
`PART_N_TRIALS` in `python/atclab.py`, then `python analysis/export_design_tables.py`. Each 50
trials removed per part saves about 15 min at the median (6 parts).

## Screen geometry (sets the visual-angle calculations)

These set the pixels-per-degree conversion. That conversion sizes the 1° padding around each
gaze region (aid banner, aircraft info boxes, timer, trial counter, distance guide cross) and
the minimum spacing between regions.

| Value | Placeholder | Lab value |
|---|---|---|
| Physical width of the visible screen area (cm) | 53.0 | |
| Viewing distance, eye to screen (cm) | 60 | |

- Measure the visible image area, not the outer bezel.
- Measure the viewing distance with the chin rest in its data-collection position.

## EyeLink set-up

| Value | Lab value |
|---|---|
| EyeLink model | EyeLink 1000 (two units, one per testing station) |
| Mount (desktop, tower, remote) | |
| Sample rate (Hz) | |
| Eye recorded (left, right or binocular) | |

- The task's tracker commands are standard EyeLink 1000 commands (Host software 4.x), and
  pylink 2.2 supports the 1000, so no code change is needed for the model.
- On an EyeLink 1000, 1000 Hz is available for one eye. Binocular recording at 1000 Hz needs
  the 2000 Hz camera upgrade; without it binocular runs at up to 500 Hz. The remote option
  also runs at up to 500 Hz.
- Validation recommendation (logged, not enforced): average error < 0.5°, maximum < 1.0°.
- **Calibration area:** the task widens the target area so the outer targets reach the centre of
  every fixed gaze region (timer and distance guide cross at the left, trial counter at the top
  right, aid banner at the top), but keeps them at least 1° inside the screen edge:
  `calibration_area_proportion` and `validation_area_proportion` = 0.93 × 0.89 at 1920×1080 with
  a 53 cm wide screen at 90 cm (EyeLink default 0.88 × 0.83). **Check on each mount that the
  tracker holds the pupil and the corneal reflection at the corner targets.** If it cannot, tell
  the developer before data collection; the area is logged per part in `_EYETRACKING.csv`.
- **Viewing distance: 90 cm** (decided 2026-12-12; the task default). SR Research's EyeLink 1000
  Plus specifications list a trackable range of 32° × 25° for the desktop mount (±16° × ±12.5°
  from the centre; 60° × 40° for the tower mount). Check the figure for the EyeLink 1000 in its
  manual. On a 53 cm wide screen at 90 cm the outer targets are 15.3° to the left and right and
  8.4° up and down; at 60 cm they would be 22° to the sides. A wider screen needs a longer distance:
  above about 55 cm wide, the side targets pass 16° at 90 cm. Set up the chin rest at
  90 cm, measure the distance from the eye to the screen and pass the measured value to the task.
- **At 90 cm, also check:** that the aircraft text is easy to read (it looks a third smaller
  than at 60 cm), and that the camera is at a distance from the eye that its manual allows and does
  not cover the bottom of the screen.
- Instruction slide 2 (the first of the two EYE TRACKING slides) says the camera is "below the
  display". That is right for the desktop mount; change the wording if a station uses the tower
  mount.

## Moving to the chin rest

The instructions and the `CALIBRATION` staircase (the "Manual block" to participants) run without
the chin rest and without recording. When the staircase questions are done, the first condition's
instructions and its "press any key" screen appear, then a screen that says "Please let the
experimenter know you are ready to move to the chin rest." The experimenter seats the participant
and presses Enter to start the camera set-up. Only Enter continues, so response keys cannot skip
it. Participants therefore read the first condition's instructions before they move.

`CALIBRATION` rows still record `view_distance_cm` and `px_per_deg`, but these describe the
chin-rest position, not where the participant sat during the staircase.

## Two stations

Two participants are tested at the same time, one per station (each station has its own
Display PC, Host PC and EyeLink 1000). Both stations must run the same settings, or the station
becomes a confound.

| Value | Station A | Station B |
|---|---|---|
| Screen width, visible area (cm) | | |
| Viewing distance (cm) | | |
| Mount | | |
| Sample rate (Hz) | | |
| Eye recorded | | |
| Monitor brightness and contrast settings | | |
| Host PC address (default 100.1.1.1) | | |

- **Station log:** the task does not record the station (both trackers report the same
  address and version). The experimenter logs participant number and station for every
  session.
- **Participant numbers:** the experimenter keeps a master participant list and allocates
  participants to stations. The number sets the block order and keys (a 12-participant
  cycle), so avoid a fixed odd/even split between stations: odd numbers only ever get orders
  1, 3 and 5.
- **Host PC addresses:** each Display PC talks to its own Host PC at 100.1.1.1. That only works
  if each pair has its own direct cable. If both Host PCs share a network, give one another
  address and pass it with `run_atclab(eyelink_ip = ...)`.
- **Room lighting:** the experimenter keeps it the same at both stations and steady through
  each session (pupil size follows ambient light).
- **Timing and tracker pilots:** run `TIMING_VALIDATION.md` on both Display PCs, including the
  eye-tracker steps with each station's own tracker.

## Where these go

- Pass the screen values to `run_atclab(screen_width_cm = ..., view_distance_cm = ...)`
  (`--screen-width-cm` / `--view-distance-cm`). Every trial row records the values used
  (`screen_width_cm`, `view_distance_cm`, `px_per_deg`).
- The tracker settings are constants in `python/eyetracker.py` (`SAMPLE_RATE_HZ` 1000,
  `CALIBRATION_TYPE` HV9, pupil area); the eye is chosen on the Host PC. Change them there once
  the model is known. Each recorded part's values are recorded in the per-launch `_EYETRACKING.csv`.
