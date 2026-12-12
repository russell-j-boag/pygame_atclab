# Clear workspace
rm(list = ls())

# Optional positional directories allow tests without touching study outputs.
# Files from --pilot sessions (tagged _PILOT_) are skipped unless the flag
# --include-pilot is given.
args <- commandArgs(trailingOnly = TRUE)
include_pilot <- "--include-pilot" %in% args
args <- setdiff(args, "--include-pilot")
if (length(args) > 2L) stop("Usage: Rscript collate_data.R [input_dir] [output_dir] [--include-pilot]")
input_dir <- if (length(args) >= 1L) args[[1L]] else "output"
output_dir <- if (length(args) >= 2L) args[[2L]] else "data"
drop_pilot <- function(paths) {
  if (include_pilot) paths else paths[!grepl("_PILOT_", basename(paths), fixed = TRUE)]
}
design_columns <- c(
  "counterbalance_row", "condition_order_idx", "block_order", "pilot", "followed_aid"
)
# Eye tracking (python/eyetracker.py) and screen geometry / padded AOIs at onset
# (x, y, w, h px; vx, vy px/s): the moving aircraft AOIs are exact from these.
# CALIBRATION is not eye-tracked: its rows have et_mode "none" and the other
# eye-tracking columns blank. Main blocks have one EDF per part (edf_file).
et_columns <- c(
  "et_mode", "edf_file", "et_trialid", "et_clock_getsecs_s", "et_clock_tracker_ms",
  "et_clock_gap_ms", "et_onset_tracker_ms", "et_msg_max_send_ms", "et_n_msgs_in_window"
)
geometry_columns <- c(
  "screen_width_px", "screen_height_px", "screen_width_cm", "view_distance_cm",
  "px_per_deg", "aoi_pad_deg", "aoi_pad_px", "aoi_rejections"
)
dir.create(output_dir, recursive = TRUE, showWarnings = FALSE)
timing_audit_columns <- c(
  "rt_timing_version", "rt_backend_version", "stimulus_onset_s",
  "response_timestamp_s", "n_ignored_pre_onset_keydowns", "response_readout_delay_s",
  "display_sync", "display_refresh_hz", "n_late_flips", "max_flip_interval_s"
)
# Extra per-trial columns needed by tests/validate_collated_data.R and the
# analysis preparers (deadline, key mapping, run identity, RT in ms, outcome).
analysis_columns <- c(
  "run_timestamp", "key_conflict", "key_nonconf", "is_conflict", "rt_ms",
  "outcome", "deadline_s", "doms_thresh_nm"
)

# Load libraries
library("dplyr")
library("readr")
library("stringr")
library("purrr")

# Timing columns are copied verbatim (as text). readr's writer can drop the last
# significant digit of large PTB GetSecs timestamps (~1 ulp, up to ~1e-9 s after a
# few weeks of uptime), which would break the exact audit
# rt_s == response_timestamp_s - stimulus_onset_s. All other columns are parsed
# as read_csv would guess them.
verbatim_columns <- c(
  "stimulus_onset_s", "response_timestamp_s", "response_readout_delay_s",
  "rt_s", "rt_ms", "max_flip_interval_s", "flash_onsets", "flash_rts",
  "et_clock_getsecs_s", "et_clock_tracker_ms", "et_onset_tracker_ms"
)
read_results <- function(path) {
  raw <- read_csv(path, col_types = cols(.default = col_character()), na = c("", "NA"))
  mutate(raw, across(-any_of(verbatim_columns), ~ parse_guess(.x, na = c("", "NA"))))
}


# 1) First collate all choice-RT results files ----------------------------

# Find all complete results files
files <- drop_pilot(list.files(
  input_dir,
  pattern = "^results_.*_b00_ALL\\.csv$",
  full.names = TRUE
))
if (length(files) == 0L) {
  stop(
    "No results_*_b00_ALL.csv files found in ", sQuote(input_dir),
    if (include_pilot) "" else " (pilot files skipped; pass --include-pilot to collate them)"
  )
}

# Make a file table
file_tbl <- tibble(path = files) %>%
  mutate(
    file_name = basename(path),
    participant_id = str_extract(file_name, "(?<=results_)[^_]+"),
    mtime = file.info(path)$mtime
  )

# For each participant, keep only the most recent b00_ALL file
latest_per_participant <- file_tbl %>%
  group_by(participant_id) %>%
  slice_max(order_by = mtime, n = 1, with_ties = FALSE) %>%
  ungroup()
selected_trial_runs <- latest_per_participant

# Show which files were selected
print(latest_per_participant %>% select(participant_id, path, mtime))
nrow(latest_per_participant)

# Read and bind all selected files
dat <- latest_per_participant %>%
  mutate(data = map(path, read_results)) %>%
  pull(data) %>%
  bind_rows()

# Inspect combined data
head(dat)
tail(dat)
str(dat)
length(unique(dat$participant_id))

# Save master CSV
write_csv(dat, file.path(output_dir, "data_eye_tracking_all.csv"))

# To make the data more manageable, take a subset of relevant columns 
dat <- latest_per_participant %>%
  mutate(data = map(path, read_results)) %>%
  pull(data) %>%
  bind_rows() %>%
  select(
    participant_id,
    block,
    block_idx,
    any_of("part"),              # absent from files written before blocks had parts
    trial_idx,
    any_of("block_trial_idx"),
    stimulus,
    DOMS,
    aid_accuracy_setting,
    aid_label,
    aid_correct,
    response,
    rt_s,
    correct,
    feedback,
    any_of(design_columns),
    any_of(timing_audit_columns),
    any_of(analysis_columns),
    any_of(et_columns),
    any_of(geometry_columns),
    starts_with("aoi_")
  ) %>%
  # Contiguous per-participant trial index over the whole session, in presented order
  # (block, then part, then trial within the part).
  arrange(across(any_of(c("participant_id", "block_idx", "part", "trial_idx")))) %>%
  group_by(participant_id) %>%
  mutate(global_trial = row_number()) %>%
  ungroup() %>%
  relocate(global_trial, .after = trial_idx)

dat <- data.frame(dat)

# Inspect combined data
head(dat)
tail(dat)
str(dat)
# View(dat)

# Save master CSV
write_csv(dat, file.path(output_dir, "data_eye_tracking.csv"))


# 2) Collate post-block questionnaire files -------------------------------

# Find all complete post-block results files
files <- drop_pilot(list.files(
  input_dir,
  pattern = "^results_.*_b00_POSTBLOCK_ALL\\.csv$",
  full.names = TRUE
))

# Make a file table
file_tbl <- tibble(path = files) %>%
  mutate(
    file_name = basename(path),
    participant_id = str_extract(file_name, "(?<=results_)[^_]+"),
    mtime = file.info(path)$mtime
  )

# For each participant, keep only the most recent POSTBLOCK_ALL file
latest_per_participant <- file_tbl %>%
  group_by(participant_id) %>%
  slice_max(order_by = mtime, n = 1, with_ties = FALSE) %>%
  ungroup()

# Show which files were selected
print(latest_per_participant %>% select(participant_id, path, mtime))

# Read and bind all selected files
dat <- latest_per_participant %>%
  mutate(data = map(path, read_csv, show_col_types = FALSE)) %>%
  pull(data) %>%
  bind_rows()

# Inspect combined data
head(dat)
tail(dat)
str(dat)
# View(dat)

# Save master CSV
write_csv(dat, file.path(output_dir, "data_eye_tracking_postblock_all.csv"))


# 3) Collate post-block accuracy slider files -----------------------------

# Find all complete post-block results files
files <- drop_pilot(list.files(
  input_dir,
  pattern = "^results_.*_b00_POSTBLOCK_SLIDERS_ALL\\.csv$",
  full.names = TRUE
))

# Make a file table
file_tbl <- tibble(path = files) %>%
  mutate(
    file_name = basename(path),
    participant_id = str_extract(file_name, "(?<=results_)[^_]+"),
    mtime = file.info(path)$mtime
  )

# For each participant, keep only the most recent POSTBLOCK_SLIDERS_ALL file
latest_per_participant <- file_tbl %>%
  group_by(participant_id) %>%
  slice_max(order_by = mtime, n = 1, with_ties = FALSE) %>%
  ungroup()

# Show which files were selected
print(latest_per_participant %>% select(participant_id, path, mtime))

# Read and bind all selected files
dat <- latest_per_participant %>%
  mutate(data = map(path, read_csv, show_col_types = FALSE)) %>%
  pull(data) %>%
  bind_rows()

# Inspect combined data
head(dat)
tail(dat)
str(dat)
# View(dat)

# Save master CSV
write_csv(dat, file.path(output_dir, "data_eye_tracking_sliders_all.csv"))


# 4) Collate per-launch eye-tracker logs -------------------------------------
# One *_EYETRACKING.csv per task launch (one row per recorded part, i.e. per EDF;
# none for CALIBRATION: EDF host/local name, transfer status, calibration /
# validation and drift-check results, tracker settings); kept for the runs
# selected in step 1.

run_prefixes <- sub("_b00_ALL\\.csv$", "", basename(selected_trial_runs$path))
et_files <- drop_pilot(list.files(
  input_dir,
  pattern = "^results_.*_EYETRACKING\\.csv$",
  full.names = TRUE
))
et_files <- et_files[basename(et_files) %in% paste0(run_prefixes, "_EYETRACKING.csv")]
print(et_files)

et_blocks <- if (length(et_files) > 0L) {
  bind_rows(lapply(et_files, read_csv, show_col_types = FALSE,
                   col_types = cols(.default = col_character())))
} else {
  tibble()
}
write_csv(et_blocks, file.path(output_dir, "data_eye_tracking_tracker_blocks.csv"))


# 5) Collate per-launch display checks (vsync verification) ----------------
# One *_DISPLAY_CHECK.csv per task launch; kept for the runs selected in step 1.

display_files <- drop_pilot(list.files(
  input_dir,
  pattern = "^results_.*_DISPLAY_CHECK\\.csv$",
  full.names = TRUE
))
display_files <- display_files[
  basename(display_files) %in% paste0(run_prefixes, "_DISPLAY_CHECK.csv")
]
print(display_files)

display_checks <- if (length(display_files) > 0L) {
  bind_rows(lapply(display_files, read_csv, show_col_types = FALSE,
                   col_types = cols(.default = col_character())))
} else {
  tibble()
}
write_csv(display_checks, file.path(output_dir, "data_eye_tracking_display_checks.csv"))
