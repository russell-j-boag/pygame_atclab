# Before real data collection: values to confirm

Confirm these lab values before running real participants. Until then the task uses
placeholders.

## Screen geometry (sets the visual-angle calculations)

These set the pixels-per-degree conversion. That conversion sizes the 1° padding around each
gaze region (aid banner, aircraft info boxes, timer) and the minimum spacing between regions.

| Value | Placeholder | Lab value |
|---|---|---|
| Physical width of the visible screen area (cm) | 53.0 | |
| Viewing distance, eye to screen (cm) | 60 | |

- Measure the visible image area, not the outer bezel.
- Measure the viewing distance with the chin rest in its data-collection position.

## EyeLink set-up

| Value | Lab value |
|---|---|
| EyeLink model (e.g. 1000 Plus, Portable Duo) | |
| Mount (desktop, tower, remote) | |
| Sample rate (Hz) | |
| Eye recorded (left, right or binocular) | |

## Where these go

- Pass the screen values to `run_atclab(screen_width_cm = ..., view_distance_cm = ...)`
  (`--screen-width-cm` / `--view-distance-cm`). Every trial row records the values used
  (`screen_width_cm`, `view_distance_cm`, `px_per_deg`).
- The tracker settings are constants in `python/eyetracker.py` (`SAMPLE_RATE_HZ` 1000,
  `CALIBRATION_TYPE` HV9, pupil area); the eye is chosen on the Host PC. Change them there once
  the model is known. Each block's values are recorded in the per-launch `_EYETRACKING.csv`.
