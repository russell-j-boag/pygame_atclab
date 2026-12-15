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
confidence_columns <- c(
  "counterbalance_row", "condition_order_idx", "block_order", "pilot",
  "confidence_condition", "aid_confidence", "aid_confidence_shown",
  "conf_target_mean", "aid_p_correct", "followed_aid"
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
  "rt_s", "rt_ms", "max_flip_interval_s", "flash_onsets", "flash_rts"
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
write_csv(dat, file.path(output_dir, "data_aid_confidence_all.csv"))

# To make the data more manageable, take a subset of relevant columns 
dat <- latest_per_participant %>%
  mutate(data = map(path, read_results)) %>%
  pull(data) %>%
  bind_rows() %>%
  select(
    participant_id,
    block,
    block_idx,
    trial_idx,
    stimulus,
    DOMS,
    aid_accuracy_setting,
    aid_label,
    aid_correct,
    response,
    rt_s,
    correct,
    feedback,
    any_of(confidence_columns),
    any_of(timing_audit_columns),
    any_of(analysis_columns)
  ) %>%
  # Contiguous per-participant trial index over the whole session, in presented order.
  arrange(participant_id, block_idx, trial_idx) %>%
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
write_csv(dat, file.path(output_dir, "data_aid_confidence.csv"))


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
write_csv(dat, file.path(output_dir, "data_aid_confidence_postblock_all.csv"))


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
write_csv(dat, file.path(output_dir, "data_aid_confidence_sliders_all.csv"))


# 4) Collate per-block confidence summaries --------------------------------
# Summaries are kept only for the runs selected in step 1 (same participant and
# run timestamp as the chosen b00_ALL file).

run_prefixes <- sub("_b00_ALL\\.csv$", "", basename(selected_trial_runs$path))
summary_files <- drop_pilot(list.files(
  input_dir,
  pattern = "^results_.*_CONFIDENCE_SUMMARY\\.csv$",
  full.names = TRUE
))
summary_files <- summary_files[
  vapply(basename(summary_files), function(f) any(startsWith(f, paste0(run_prefixes, "_b"))), logical(1))
]
print(summary_files)

conf_summary <- if (length(summary_files) > 0L) {
  bind_rows(lapply(summary_files, read_csv, show_col_types = FALSE))
} else {
  tibble()
}
write_csv(conf_summary, file.path(output_dir, "data_aid_confidence_summary.csv"))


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
write_csv(display_checks, file.path(output_dir, "data_aid_confidence_display_checks.csv"))


# 6) Collate propensity-to-trust answers ------------------------------------
# One *_PROPENSITY.csv per participant, saved before the task (its run timestamp
# usually differs from the session's). Kept for the participants selected in
# step 1; if someone answered more than once, the most recent file is used.

propensity_files <- drop_pilot(list.files(
  input_dir,
  pattern = "^results_.*_PROPENSITY\\.csv$",
  full.names = TRUE
))
propensity_tbl <- tibble(path = propensity_files) %>%
  mutate(
    participant_id = str_extract(basename(path), "(?<=results_)[^_]+"),
    mtime = file.info(path)$mtime
  ) %>%
  filter(participant_id %in% selected_trial_runs$participant_id) %>%
  group_by(participant_id) %>%
  slice_max(order_by = mtime, n = 1, with_ties = FALSE) %>%
  ungroup()
print(propensity_tbl)

propensity <- if (nrow(propensity_tbl) > 0L) {
  bind_rows(lapply(propensity_tbl$path, read_csv, show_col_types = FALSE,
                   col_types = cols(.default = col_character())))
} else {
  tibble()
}
write_csv(propensity, file.path(output_dir, "data_aid_confidence_propensity.csv"))
