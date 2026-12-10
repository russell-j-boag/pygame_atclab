#!/usr/bin/env Rscript
# Collated-data contract for the ATC eye-tracking experiment (MANUAL / 95% aid /
# 65% aid, 200-trial blocks, EyeLink).
#
# Usage:
#   Rscript tests/validate_collated_data.R <data_dir> [--allow-dummy-display] [--expect-pilot]
#                                          [--allow-no-eyetracker] [--expect-participants N]
#
# <data_dir> is the output directory of collate_data.R (data_eye_tracking.csv,
# data_eye_tracking_tracker_blocks.csv, data_eye_tracking_display_checks.csv).
# Design constants and the counterbalance table come from analysis/ (exported
# from python/atclab.py by analysis/export_design_tables.py).
# Prints a report; exits with status 1 if any check fails.
#
# Real (non-pilot) data must have et_mode == eyelink on every row and an EDF
# that transferred for every block; --expect-pilot or --allow-no-eyetracker
# accept the simulated / dummy / none modes (Mac pilots, simulations).
#
# Adaptations to this task's coding: `correct` is 1/0 and blank (NA) on
# timeouts; `aid_correct` is 1/0; aid labels are CONFLICT / NON-CONF; the
# hard-quit shortcut (Option/Alt+Q) ends a block early and the session goes on,
# so a truncated block is a warning with --expect-pilot and a failure otherwise.

suppressPackageStartupMessages({
  library(dplyr)
  library(readr)
  library(jsonlite)
})

argv <- commandArgs(trailingOnly = TRUE)
flag <- function(name) name %in% argv
opt_value <- function(name) {
  i <- match(name, argv)
  if (is.na(i) || i == length(argv)) return(NULL)
  argv[[i + 1L]]
}
allow_dummy <- flag("--allow-dummy-display")
expect_pilot <- flag("--expect-pilot")
allow_no_et <- flag("--allow-no-eyetracker")
expect_n <- opt_value("--expect-participants")
positional <- setdiff(argv, c("--allow-dummy-display", "--expect-pilot", "--allow-no-eyetracker",
                              "--expect-participants", expect_n))
if (length(positional) != 1L) {
  stop("Usage: Rscript tests/validate_collated_data.R <data_dir> [--allow-dummy-display] ",
       "[--expect-pilot] [--allow-no-eyetracker] [--expect-participants N]")
}
data_dir <- positional[[1L]]

file_arg <- grep("^--file=", commandArgs(trailingOnly = FALSE), value = TRUE)
script_dir <- if (length(file_arg)) dirname(normalizePath(sub("^--file=", "", file_arg[[1L]]))) else "tests"
root <- normalizePath(file.path(script_dir, ".."))
design <- fromJSON(file.path(root, "analysis", "design_constants.json"))
cb_table <- read_csv(file.path(root, "analysis", "counterbalance_table.csv"),
                     col_types = cols(.default = col_character()))

failures <- character()
warns <- character()
section <- function(title) cat("\n== ", title, " ==\n", sep = "")
check <- function(ok, msg, detail = NULL) {
  ok <- isTRUE(all(ok))
  cat(if (ok) "  PASS  " else "  FAIL  ", msg, "\n", sep = "")
  if (!ok) {
    if (!is.null(detail) && length(detail)) cat("        ", paste(head(detail, 8), collapse = "\n         "), "\n")
    failures <<- c(failures, msg)
  }
  invisible(ok)
}
check_rows <- function(ok, msg, d = NULL) {
  bad <- which(is.na(ok) | !ok)
  detail <- NULL
  if (length(bad) && !is.null(d)) {
    detail <- sprintf("participant %s %s trial %s", d$participant_id[bad], d$block[bad], d$trial_idx[bad])
  }
  check(length(bad) == 0L, sprintf("%s (%d bad rows)", msg, length(bad)), detail)
}
warn <- function(msg) {
  cat("  WARN  ", msg, "\n", sep = "")
  warns <<- c(warns, msg)
}
info <- function(...) cat("  INFO  ", sprintf(...), "\n", sep = "")
num <- function(x) suppressWarnings(as.numeric(x))
same <- function(a, b) (is.na(a) & is.na(b)) | (!is.na(a) & !is.na(b) & a == b)

# ---------------------------------------------------------------------------
section("Files and columns")
trials_path <- file.path(data_dir, "data_eye_tracking.csv")
check(file.exists(trials_path), "data_eye_tracking.csv exists")
if (!file.exists(trials_path)) quit(status = 1)
d <- read_csv(trials_path, col_types = cols(.default = col_character()), na = c("", "NA"))

audit_cols <- c("rt_timing_version", "rt_backend_version", "stimulus_onset_s", "response_timestamp_s",
                "n_ignored_pre_onset_keydowns", "response_readout_delay_s")
display_cols <- c("display_sync", "display_refresh_hz", "n_late_flips", "max_flip_interval_s")
aoi_parts <- c("x", "y", "w", "h", "vx", "vy")
aoi_cols <- as.vector(outer(paste0("aoi_", tolower(design$aoi_names), "_"), aoi_parts, paste0))
et_cols <- c("et_mode", "edf_file", "et_trialid", "et_onset_tracker_ms", "et_msg_max_send_ms",
             "et_n_msgs_in_window", "et_clock_getsecs_s", "et_clock_tracker_ms", "et_clock_gap_ms")
geom_cols <- c("screen_width_px", "screen_height_px", "screen_width_cm", "view_distance_cm", "px_per_deg",
               "aoi_pad_deg", "aoi_pad_px", "aoi_rejections")
required <- c(
  "participant_id", "run_timestamp", "block", "block_idx", "trial_idx", "global_trial",
  "stimulus", "is_conflict", "DOMS", "deadline_s", "response", "rt_s", "rt_ms", "correct",
  "outcome", "feedback", "aid_label", "aid_correct", "aid_accuracy_setting", "followed_aid",
  "counterbalance_row", "condition_order_idx", "block_order", "pilot", "key_conflict", "key_nonconf",
  audit_cols, display_cols, et_cols, geom_cols, aoi_cols
)
missing <- setdiff(required, names(d))
check(length(missing) == 0L, "all required columns present", missing)
if (length(missing)) quit(status = 1)
check(nrow(d) > 0L, sprintf("%d trial rows", nrow(d)))

for (col in c("block_idx", "trial_idx", "global_trial", "is_conflict", "DOMS", "deadline_s", "rt_s",
              "rt_ms", "correct", "aid_correct", "aid_accuracy_setting", "followed_aid",
              "counterbalance_row", "condition_order_idx",
              "pilot", "stimulus_onset_s", "response_timestamp_s", "n_ignored_pre_onset_keydowns",
              "response_readout_delay_s", "display_refresh_hz", "n_late_flips", "max_flip_interval_s",
              "et_onset_tracker_ms", "et_msg_max_send_ms", "et_n_msgs_in_window", "et_clock_getsecs_s",
              "et_clock_tracker_ms", "et_clock_gap_ms", geom_cols, aoi_cols)) {
  d[[col]] <- num(d[[col]])
}
d$participant_id <- as.integer(d$participant_id)
d <- d %>% arrange(participant_id, block_idx, trial_idx)

responses <- design$responses
aid_map <- unlist(design$aid_labels)
acc_by_block <- unlist(design$aid_accuracy_by_block)
timeout <- d$response == "TIMEOUT"
aided <- d$block %in% names(acc_by_block)
answered <- !timeout

# ---------------------------------------------------------------------------
section("Codings")
check_rows(d$response %in% c(responses, "TIMEOUT"), "response in {conflict, nonconflict, TIMEOUT}", d)
check_rows(d$stimulus %in% responses, "stimulus in {conflict, nonconflict}", d)
check_rows(d$is_conflict == as.integer(d$stimulus == "conflict"), "is_conflict matches stimulus", d)
check_rows((d$DOMS < design$doms_threshold_nm) == (d$stimulus == "conflict"),
           "stimulus is conflict iff DOMS < threshold", d)
check_rows(is.na(d$correct) == timeout, "correct is NA iff TIMEOUT", d)
check_rows(timeout | same(d$correct, as.numeric(d$response == d$stimulus)),
           "correct == (response == stimulus) on answered trials", d)
exp_outcome <- ifelse(timeout, "too_slow", ifelse(d$response == d$stimulus, "correct", "incorrect"))
check_rows(d$outcome == exp_outcome, "outcome matches response/stimulus/timeout", d)
if (any(!is.na(d$feedback))) {
  exp_fb <- c(too_slow = "TOO SLOW", correct = "CORRECT", incorrect = "INCORRECT")[exp_outcome]
  check_rows(same(d$feedback, unname(exp_fb)), "feedback text matches outcome", d)
}
check_rows(!aided | d$aid_label %in% names(aid_map), "aid_label in {CONFLICT, NON-CONF} on aided trials", d)
aid_resp <- unname(aid_map[d$aid_label])
check_rows(!aided | same(d$aid_correct, as.numeric(aid_resp == d$stimulus)),
           "aid_correct == (aid_label == stimulus) on aided trials", d)
check_rows(!aided | same(d$aid_accuracy_setting, unname(acc_by_block[d$block])),
           "aid_accuracy_setting == 0.95 (AUTOMATION1) / 0.65 (AUTOMATION2)", d)
check_rows(aided | (is.na(d$aid_label) & is.na(d$aid_correct) & is.na(d$followed_aid) &
                      is.na(d$aid_accuracy_setting)),
           "aid fields empty on CALIBRATION and MANUAL trials", d)
check_rows(!aided | timeout | same(d$followed_aid, as.numeric(d$response == aid_resp)),
           "followed_aid == (response == aid label) on aided answered trials", d)
check_rows(!(aided & timeout) | is.na(d$followed_aid), "followed_aid empty on timeouts", d)

# ---------------------------------------------------------------------------
section("RT and timeout coding (ptb_queue_flip_v1)")
check_rows(is.na(d$rt_s) == timeout, "rt_s NA iff TIMEOUT", d)
check_rows(is.na(d$rt_ms) == timeout, "rt_ms NA iff TIMEOUT", d)
check_rows(is.na(d$response_timestamp_s) == timeout, "response_timestamp_s NA iff TIMEOUT", d)
check_rows(is.na(d$response_readout_delay_s) == timeout, "response_readout_delay_s NA iff TIMEOUT", d)
check_rows(is.finite(d$stimulus_onset_s), "stimulus_onset_s finite on every trial", d)
check_rows(timeout | abs(d$rt_s - (d$response_timestamp_s - d$stimulus_onset_s)) < 1e-9,
           "rt_s == response_timestamp_s - stimulus_onset_s (|diff| < 1e-9 s)", d)
check_rows(timeout | (d$rt_s >= 0 & d$rt_s < d$deadline_s), "0 <= rt_s < deadline_s", d)
check_rows(timeout | abs(d$rt_ms - 1000 * d$rt_s) < 1e-6, "rt_ms == 1000 * rt_s", d)
check_rows(d$deadline_s == design$deadline_s, sprintf("deadline_s == %g", design$deadline_s), d)
check_rows(d$rt_timing_version == "ptb_queue_flip_v1", "rt_timing_version == ptb_queue_flip_v1", d)
check_rows(d$rt_backend_version == "3.0.22.2", "rt_backend_version == 3.0.22.2", d)
check_rows(!is.na(d$n_ignored_pre_onset_keydowns) & d$n_ignored_pre_onset_keydowns >= 0 &
             d$n_ignored_pre_onset_keydowns == round(d$n_ignored_pre_onset_keydowns),
           "n_ignored_pre_onset_keydowns is a non-negative integer", d)
check_rows(timeout | d$response_readout_delay_s >= 0, "response_readout_delay_s >= 0", d)
onset_increasing <- d %>% group_by(participant_id) %>%
  summarise(ok = all(diff(stimulus_onset_s) > 0), .groups = "drop")
check(all(onset_increasing$ok), "stimulus onsets strictly increase within each session")

# ---------------------------------------------------------------------------
section("Display sync")
allowed_sync <- c("vsync_verified", if (allow_dummy) "dummy_driver")
check_rows(d$display_sync %in% allowed_sync,
           sprintf("display_sync in {%s}", paste(allowed_sync, collapse = ", ")), d)
vs <- d$display_sync == "vsync_verified"
check_rows(!vs | (is.finite(d$display_refresh_hz) & d$display_refresh_hz >= 24 & d$display_refresh_hz <= 250),
           "display_refresh_hz in [24, 250] Hz on vsync_verified trials", d)
check_rows(!is.na(d$n_late_flips) & d$n_late_flips >= 0, "n_late_flips is a non-negative count", d)
check_rows(is.na(d$max_flip_interval_s) | d$max_flip_interval_s > 0, "max_flip_interval_s > 0 when present", d)
late <- d %>% group_by(participant_id) %>%
  summarise(sync = paste(unique(display_sync), collapse = "/"),
            refresh_hz = round(median(display_refresh_hz, na.rm = TRUE), 2),
            trials_with_late_flips = sum(n_late_flips > 0), late_flips = sum(n_late_flips),
            max_flip_interval_ms = round(1000 * suppressWarnings(max(max_flip_interval_s, na.rm = TRUE)), 2),
            .groups = "drop")
print(as.data.frame(late), row.names = FALSE)
dc_path <- file.path(data_dir, "data_eye_tracking_display_checks.csv")
if (check(file.exists(dc_path), "data_eye_tracking_display_checks.csv exists")) {
  dc <- read_csv(dc_path, col_types = cols(.default = col_character()))
  if (nrow(dc)) {
    dc$participant_id <- as.integer(dc$participant_id)
    per_p <- d %>% distinct(participant_id, run_timestamp, display_sync)
    joined <- per_p %>% left_join(dc %>% select(participant_id, run_timestamp, sync_mode),
                                  by = c("participant_id", "run_timestamp"))
    check(all(!is.na(joined$sync_mode) & joined$sync_mode == joined$display_sync),
          "one display check per session, sync_mode matches trial rows",
          sprintf("participant %s", joined$participant_id[is.na(joined$sync_mode) |
                                                             joined$sync_mode != joined$display_sync]))
  } else {
    check(FALSE, "display check rows present")
  }
}

# ---------------------------------------------------------------------------
section("Session structure and counterbalancing")
size <- if (expect_pilot) "pilot" else "full"
n_design <- unlist(design$n_trials[[size]])
participants <- sort(unique(d$participant_id))
info("%d participant(s): %s; expected session size: %s", length(participants),
     paste(participants, collapse = ", "), size)
if (!is.null(expect_n)) {
  check(length(participants) == as.integer(expect_n), sprintf("expected %s participants", expect_n))
}
check_rows(d$pilot == as.numeric(expect_pilot), sprintf("pilot == %d on every row", as.integer(expect_pilot)), d)
complete_block <- list()
for (pid in participants) {
  x <- d[d$participant_id == pid, ]
  tag <- sprintf("participant %d", pid)
  check(length(unique(x$run_timestamp)) == 1L, paste(tag, "one session (single run_timestamp)"))
  check(identical(as.integer(x$global_trial), seq_len(nrow(x))), paste(tag, "global_trial contiguous 1..N"))
  row <- cb_table[cb_table$counterbalance_row == as.character(((pid - 1L) %% design$cycle_n) + 1L), ]
  order <- c(design$calibration_block, strsplit(row$block_order, "|", fixed = TRUE)[[1]])
  blocks_seen <- x %>% group_by(block_idx) %>% summarise(block = first(block), nb = n_distinct(block),
                                                         n = n(), .groups = "drop")
  check(all(blocks_seen$nb == 1L) && identical(blocks_seen$block, order) &&
          identical(as.integer(blocks_seen$block_idx), seq_along(order)),
        paste(tag, "block sequence", paste(order, collapse = " > ")),
        paste("seen:", paste(blocks_seen$block, collapse = " > ")))
  check(all(x$counterbalance_row == as.numeric(row$counterbalance_row)) &&
          all(x$condition_order_idx == as.numeric(row$condition_order_idx)) &&
          all(x$block_order == row$block_order) &&
          all(x$key_conflict == row$key_conflict) && all(x$key_nonconf == row$key_nonconf),
        sprintf("%s counterbalance row %s (order %s, %s=conflict) matches the table", tag,
                row$counterbalance_row, row$condition_order_idx, row$key_conflict))
  for (b in unique(x$block)) {
    xb <- x[x$block == b, ]
    n_exp <- n_design[[b]]
    contiguous <- identical(as.integer(xb$trial_idx), seq_len(nrow(xb)))
    check(contiguous, sprintf("%s %s trial_idx contiguous", tag, b))
    if (nrow(xb) == n_exp) {
      complete_block[[paste(pid, b)]] <- TRUE
      check(TRUE, sprintf("%s %s has %d trials", tag, b, n_exp))
    } else if (nrow(xb) < n_exp && expect_pilot) {
      warn(sprintf("%s %s truncated: %d of %d trials (block ended early with Option/Alt+Q?)",
                   tag, b, nrow(xb), n_exp))
    } else {
      check(FALSE, sprintf("%s %s has %d trials (expected %d)", tag, b, nrow(xb), n_exp))
    }
  }
}

# ---------------------------------------------------------------------------
section("Design cells per block (complete blocks; recomputed from trial rows)")
round_half_up <- function(x) floor(x + 0.5)
cells <- d %>%
  group_by(participant_id, block) %>%
  summarise(n = n(), n_conflict = sum(stimulus == "conflict"), n_aid_correct = sum(aid_correct == 1),
            n_aid_err_conflict = sum(aid_correct == 0 & stimulus == "conflict"),
            n_aid_err_nonconflict = sum(aid_correct == 0 & stimulus == "nonconflict"),
            .groups = "drop")
for (i in seq_len(nrow(cells))) {
  cl <- cells[i, ]
  if (is.null(complete_block[[paste(cl$participant_id, cl$block)]])) next
  tag <- sprintf("participant %d %s", cl$participant_id, cl$block)
  n <- cl$n
  check(cl$n_conflict %in% c(floor(n / 2), ceiling(n / 2)), sprintf("%s: %d/%d conflict", tag, cl$n_conflict, n))
  if (cl$block %in% names(acc_by_block)) {
    acc <- acc_by_block[[cl$block]]
    n_err <- n - round_half_up(n * acc)
    check(cl$n_aid_correct == n - n_err, sprintf("%s: %d/%d aid-correct (%.2f)", tag, cl$n_aid_correct, n, acc))
    prop <- n_err * cl$n_conflict / n
    check(abs(cl$n_aid_err_conflict - prop) <= 0.5 + 1e-9,
          sprintf("%s: aid errors %d conflict / %d non-conflict (exact per conflict status: %.1f)",
                  tag, cl$n_aid_err_conflict, cl$n_aid_err_nonconflict, prop))
  }
}

# ---------------------------------------------------------------------------
section("Eye tracking")
modes <- sort(unique(d$et_mode))
info("et_mode: %s", paste(sprintf("%s (%d rows)", modes, as.integer(table(d$et_mode)[modes])), collapse = ", "))
check_rows(d$et_mode %in% design$eyetracker_modes, "et_mode is a known mode", d)
if (expect_pilot || allow_no_et) {
  info("et_mode other than eyelink accepted (%s)", if (expect_pilot) "--expect-pilot" else "--allow-no-eyetracker")
} else {
  check_rows(d$et_mode == "eyelink", "et_mode == eyelink on every non-pilot row", d)
}
per_session_mode <- d %>% group_by(participant_id) %>% summarise(n = n_distinct(et_mode), .groups = "drop")
check(all(per_session_mode$n == 1L), "one eye-tracker mode per session")
tracked <- d$et_mode != "none"
check_rows(!tracked | (!is.na(d$edf_file) & nzchar(d$edf_file)), "edf_file recorded on tracked rows", d)
check_rows(!tracked | !is.na(d$et_trialid), "et_trialid recorded on tracked rows", d)
dup_id <- d %>% filter(tracked) %>% count(participant_id, et_trialid) %>% filter(n > 1)
check(nrow(dup_id) == 0L, "et_trialid unique within each session",
      sprintf("participant %s %s", dup_id$participant_id, dup_id$et_trialid))
check_rows(!tracked | (d$et_n_msgs_in_window == 1 & is.finite(d$et_msg_max_send_ms) & d$et_msg_max_send_ms >= 0),
           "one message (STIM_ONSET) inside each response window, send time logged", d)
clocked <- d$et_mode %in% c("eyelink", "simulated")
check_rows(!clocked | (is.finite(d$et_onset_tracker_ms) & is.finite(d$et_clock_gap_ms) & d$et_clock_gap_ms >= 0),
           "tracker-clock onset and clock-pair gap on eyelink/simulated rows", d)
if (any(clocked)) {
  inc <- d %>% filter(clocked) %>% group_by(participant_id) %>%
    summarise(ok = all(diff(et_onset_tracker_ms) > 0), .groups = "drop")
  check(all(inc$ok), "et_onset_tracker_ms strictly increases within each session")
  slope <- d %>% filter(clocked) %>% group_by(participant_id) %>%
    summarise(ms_per_s = if (n() > 1) unname(coef(lm(et_onset_tracker_ms ~ stimulus_onset_s))[2]) else NA_real_,
              max_gap_ms = round(max(et_clock_gap_ms), 4), max_msg_ms = round(max(et_msg_max_send_ms), 4),
              .groups = "drop")
  check(all(is.na(slope$ms_per_s) | abs(slope$ms_per_s - 1000) < 1), "tracker clock runs at 1000 ms per GetSecs s (+/- 0.1%)")
  print(as.data.frame(slope), row.names = FALSE)
}
tb_path <- file.path(data_dir, "data_eye_tracking_tracker_blocks.csv")
if (check(file.exists(tb_path), "data_eye_tracking_tracker_blocks.csv exists")) {
  tb <- read_csv(tb_path, col_types = cols(.default = col_character()))
  sessions <- d %>% group_by(participant_id, run_timestamp, block_idx, block) %>%
    summarise(n_rows = n(), mode = first(et_mode), edf = first(edf_file), .groups = "drop")
  if (nrow(tb)) {
    tb$participant_id <- as.integer(tb$participant_id)
    tb$block_idx <- as.integer(tb$block_idx)
    j <- sessions %>% left_join(tb, by = c("participant_id", "run_timestamp", "block_idx"), suffix = c("", ".tb"))
    tag <- sprintf("participant %s block %s %s", j$participant_id, j$block_idx, j$block)
    check(all(!is.na(j$block.tb)) && all(j$block.tb == j$block, na.rm = TRUE),
          "one tracker-block row per block (same block name)", tag[is.na(j$block.tb) | j$block.tb != j$block])
    dup <- tb %>% count(participant_id, run_timestamp, block_idx) %>% filter(n > 1)
    check(nrow(dup) == 0L, "no duplicate tracker-block rows")
    ok_status <- unlist(design$edf_transfer_ok)
    exp_status <- unname(ok_status[j$mode])
    tracked_blocks <- j$mode != "none"
    check(all(!tracked_blocks | (!is.na(j$edf_transfer_status) & j$edf_transfer_status == exp_status)),
          "EDF transfer OK for every tracked block (eyelink: ok)",
          paste(tag, j$edf_transfer_status)[tracked_blocks & (is.na(j$edf_transfer_status) | j$edf_transfer_status != exp_status)])
    has_file <- j$mode %in% c("eyelink", "simulated")
    check(all(!has_file | (num(j$edf_bytes) > 0)), "EDF (or simulated ASC) file has bytes",
          tag[has_file & !(num(j$edf_bytes) > 0)])
    check(all(!tracked_blocks | (!is.na(j$edf_local_path) & basename(j$edf_local_path) == j$edf)),
          "trial rows name the block's EDF file", tag[tracked_blocks & (is.na(j$edf_local_path) | basename(j$edf_local_path) != j$edf)])
    check(all(!tracked_blocks | grepl("^[A-Za-z0-9_]{1,8}$", j$edf_host_name)), "Host PC EDF names <= 8 characters [A-Za-z0-9_]")
    hosts <- tb %>% filter(edf_host_name != "" & !is.na(edf_host_name))
    check(!anyDuplicated(hosts$edf_host_name), "Host PC EDF names unique (reruns never overwrite)")
    check(all(num(tb$blocking_calls_in_window) == 0), "no blocking tracker call inside a response window")
    check(all(!tracked_blocks | num(j$n_trials_recorded) == j$n_rows), "trials recorded == trial rows per block",
          tag[tracked_blocks & num(j$n_trials_recorded) != j$n_rows])
    first_block <- j$block_idx == 1L & tracked_blocks
    check(all(j$calibration_done[first_block] == "1" | j$mode[first_block] == "dummy"),
          "calibration + validation at session start (block 1)")
    val <- tb %>% filter(validation_avg_err_deg != "" & !is.na(validation_avg_err_deg)) %>%
      transmute(participant_id, block_idx, block, eye = validation_eye, avg = num(validation_avg_err_deg),
                max = num(validation_max_err_deg), drift = drift_check_status)
    if (nrow(val)) {
      print(as.data.frame(val), row.names = FALSE)
      bad <- val %>% filter(!(avg < 0.5 & max < 1.0))
      if (nrow(bad)) warn(sprintf("%d validation(s) above the recommended avg < 0.5 / max < 1.0 deg (not enforced)", nrow(bad)))
    }
  } else {
    check(all(sessions$mode == "none"), "tracker-block rows present")
  }
}

# ---------------------------------------------------------------------------
section("Screen geometry and AOIs (padded; AC1 / AC2 / AID never overlap during the response window)")
ppd <- d$screen_width_px / d$screen_width_cm * 2 * d$view_distance_cm * tan(pi / 360)
check_rows(abs(d$px_per_deg - ppd) < 1e-3, "px_per_deg == width_px / width_cm * 2 * distance * tan(0.5 deg)", d)
check_rows(d$aoi_pad_deg == design$aoi_pad_deg & abs(d$aoi_pad_px - d$aoi_pad_deg * d$px_per_deg) < 1e-3,
           sprintf("AOIs padded by %g deg", design$aoi_pad_deg), d)
geom <- d %>% group_by(participant_id) %>%
  summarise(screen = paste(unique(paste0(screen_width_px, "x", screen_height_px)), collapse = "/"),
            width_cm = paste(unique(screen_width_cm), collapse = "/"),
            distance_cm = paste(unique(view_distance_cm), collapse = "/"),
            px_per_deg = round(first(px_per_deg), 2), mean_rejections = round(mean(aoi_rejections), 2),
            .groups = "drop")
print(as.data.frame(geom), row.names = FALSE)
check(all(!grepl("/", geom$screen) & !grepl("/", geom$width_cm) & !grepl("/", geom$distance_cm)),
      "one screen geometry per session")
check_rows(is.finite(d$aoi_rejections) & d$aoi_rejections >= 0 & d$aoi_rejections == round(d$aoi_rejections),
           "aoi_rejections is a non-negative count", d)
aoi <- function(name) {
  p <- paste0("aoi_", tolower(name), "_")
  list(x = d[[paste0(p, "x")]], y = d[[paste0(p, "y")]], w = d[[paste0(p, "w")]], h = d[[paste0(p, "h")]],
       vx = d[[paste0(p, "vx")]], vy = d[[paste0(p, "vy")]])
}
all_aoi <- lapply(setNames(design$aoi_names, design$aoi_names), aoi)
check_rows(Reduce(`&`, lapply(all_aoi, function(a) is.finite(a$x) & is.finite(a$y) & a$w > 0 & a$h > 0 &
                                     is.finite(a$vx) & is.finite(a$vy))),
           "every AOI has a finite rect and velocity", d)
check_rows(all_aoi$AID$vx == 0 & all_aoi$AID$vy == 0 & all_aoi$TIMER$vx == 0 & all_aoi$TIMER$vy == 0,
           "AID and TIMER AOIs are static", d)
aid_const <- d %>% group_by(participant_id) %>%
  summarise(n = n_distinct(paste(aoi_aid_x, aoi_aid_y, aoi_aid_w, aoi_aid_h)), .groups = "drop")
check(all(aid_const$n == 1L), "AID AOI identical on every trial of a session")
check_rows((all_aoi$AC1$vx^2 + all_aoi$AC1$vy^2) > 0 & (all_aoi$AC2$vx^2 + all_aoi$AC2$vy^2) > 0,
           "aircraft AOIs move", d)
# Exact test for two linearly moving rects over [0, deadline]; CSV values are
# rounded to 1e-4 px, so the rects are shrunk by eps before testing.
eps <- 0.01
axis_interval <- function(d0, dv, lo, hi) {
  inside <- lo < d0 & d0 < hi
  a <- (lo - d0) / dv
  b <- (hi - d0) / dv
  list(lo = ifelse(dv == 0, ifelse(inside, -Inf, NA), pmin(a, b)),
       hi = ifelse(dv == 0, ifelse(inside, Inf, NA), pmax(a, b)))
}
moving_overlap <- function(a, b, t1) {
  ix <- axis_interval(b$x - a$x, b$vx - a$vx, -(b$w - 2 * eps), a$w - 2 * eps)
  iy <- axis_interval(b$y - a$y, b$vy - a$vy, -(b$h - 2 * eps), a$h - 2 * eps)
  lo <- pmax(ix$lo, iy$lo, 0)
  hi <- pmin(ix$hi, iy$hi, t1)
  !is.na(lo) & !is.na(hi) & lo < hi
}
pairs <- design$aoi_separated_pairs
pairs <- if (is.matrix(pairs)) lapply(seq_len(nrow(pairs)), function(i) pairs[i, ]) else pairs
for (pair in pairs) {
  ov <- moving_overlap(all_aoi[[pair[1]]], all_aoi[[pair[2]]], d$deadline_s)
  check_rows(!ov, sprintf("padded %s and %s never overlap in [0, deadline]", pair[1], pair[2]), d)
}

# ---------------------------------------------------------------------------
section("Report only: RT200 rule, timeouts, ignored presses, readout delay")
rep <- d %>% group_by(participant_id, block_idx, block) %>%
  summarise(n = n(), timeouts = sum(response == "TIMEOUT"),
            answered_lt_200ms = sum(!is.na(rt_s) & rt_s < 0.200),
            answered_eq_200ms_kept = sum(!is.na(rt_s) & rt_s == 0.200),
            ignored_pre_onset = sum(n_ignored_pre_onset_keydowns),
            median_rt_s = round(median(rt_s, na.rm = TRUE), 3),
            max_readout_ms = round(1000 * suppressWarnings(max(response_readout_delay_s, na.rm = TRUE)), 2),
            .groups = "drop")
print(as.data.frame(rep), row.names = FALSE)
info("RT200 rule (analysis): exclude answered trials with rt_s < 0.200 (n = %d); rt_s == 0.200 kept; timeouts kept (n = %d)",
     sum(rep$answered_lt_200ms), sum(rep$timeouts))

cat("\n")
if (length(warns)) cat(sprintf("%d warning(s).\n", length(warns)))
if (length(failures)) {
  cat(sprintf("VALIDATION FAIL: %d check(s) failed.\n", length(failures)))
  quit(status = 1)
}
cat("VALIDATION PASS\n")
