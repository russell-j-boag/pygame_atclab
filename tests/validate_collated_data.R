#!/usr/bin/env Rscript
# Collated-data contract for Exp 1 (ATC aid confidence).
#
# Usage:
#   Rscript tests/validate_collated_data.R <data_dir> [--allow-dummy-display] [--expect-pilot]
#                                          [--expect-participants N]
#
# <data_dir> is the output directory of collate_data.R (data_aid_confidence.csv,
# data_aid_confidence_summary.csv, data_aid_confidence_display_checks.csv,
# data_aid_confidence_propensity.csv).
# Design constants and the counterbalance table come from analysis/ (exported
# from python/atclab.py by analysis/export_design_tables.py).
# Prints a report; exits with status 1 if any check fails.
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
expect_n <- opt_value("--expect-participants")
positional <- setdiff(argv, c("--allow-dummy-display", "--expect-pilot", "--expect-participants", expect_n))
if (length(positional) != 1L) {
  stop("Usage: Rscript tests/validate_collated_data.R <data_dir> [--allow-dummy-display] ",
       "[--expect-pilot] [--expect-participants N]")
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
trials_path <- file.path(data_dir, "data_aid_confidence.csv")
check(file.exists(trials_path), "data_aid_confidence.csv exists")
if (!file.exists(trials_path)) quit(status = 1)
d <- read_csv(trials_path, col_types = cols(.default = col_character()), na = c("", "NA"))

audit_cols <- c("rt_timing_version", "rt_backend_version", "stimulus_onset_s", "response_timestamp_s",
                "n_ignored_pre_onset_keydowns", "response_readout_delay_s")
display_cols <- c("display_sync", "display_refresh_hz", "n_late_flips", "max_flip_interval_s")
required <- c(
  "participant_id", "run_timestamp", "block", "block_idx", "trial_idx", "global_trial",
  "stimulus", "is_conflict", "DOMS", "deadline_s", "response", "rt_s", "rt_ms", "correct",
  "outcome", "feedback", "aid_label", "aid_correct", "aid_accuracy_setting", "followed_aid",
  "confidence_condition", "aid_confidence", "aid_confidence_shown", "conf_target_mean",
  "aid_p_correct",
  "counterbalance_row", "condition_order_idx", "block_order", "pilot", "key_conflict", "key_nonconf",
  audit_cols, display_cols
)
missing <- setdiff(required, names(d))
check(length(missing) == 0L, "all required columns present", missing)
if (length(missing)) quit(status = 1)
check(nrow(d) > 0L, sprintf("%d trial rows", nrow(d)))

for (col in c("block_idx", "trial_idx", "global_trial", "is_conflict", "DOMS", "deadline_s", "rt_s",
              "rt_ms", "correct", "aid_correct", "aid_accuracy_setting", "followed_aid", "aid_confidence",
              "aid_confidence_shown", "conf_target_mean", "aid_p_correct", "counterbalance_row", "condition_order_idx",
              "pilot", "stimulus_onset_s", "response_timestamp_s", "n_ignored_pre_onset_keydowns",
              "response_readout_delay_s", "display_refresh_hz", "n_late_flips", "max_flip_interval_s")) {
  d[[col]] <- num(d[[col]])
}
d$participant_id <- as.integer(d$participant_id)
d <- d %>% arrange(participant_id, block_idx, trial_idx)

responses <- design$responses
aid_map <- unlist(design$aid_labels)
cond_by_block <- unlist(design$confidence_condition_by_block)
cond_spec <- design$confidence_conditions
timeout <- d$response == "TIMEOUT"
aided <- d$block %in% design$aided_blocks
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
check_rows(!aided | same(d$aid_accuracy_setting, design$aid_accuracy), "aid_accuracy_setting on aided trials", d)
check_rows(aided | (is.na(d$aid_label) & is.na(d$aid_correct) & is.na(d$followed_aid) &
                      is.na(d$confidence_condition) & is.na(d$aid_confidence) & is.na(d$aid_p_correct)),
           "aid fields empty on CALIBRATION and MANUAL trials", d)
check_rows(!aided | timeout | same(d$followed_aid, as.numeric(d$response == aid_resp)),
           "followed_aid == (response == aid label) on aided answered trials", d)
check_rows(!(aided & timeout) | is.na(d$followed_aid), "followed_aid empty on timeouts", d)
check_rows(!aided | same(d$confidence_condition, unname(cond_by_block[d$block])),
           "confidence_condition matches block", d)
shown <- vapply(d$confidence_condition, function(c) !is.na(c) && isTRUE(cond_spec[[c]]$shown), logical(1))
check_rows(!aided | same(d$aid_confidence_shown, as.numeric(shown)), "aid_confidence_shown matches condition", d)
check_rows(!aided | (is.na(d$aid_confidence) == !shown), "aid_confidence present iff shown", d)
rng <- design$confidence_range
check_rows(!shown | (d$aid_confidence >= rng[1] & d$aid_confidence <= rng[2] &
                       d$aid_confidence == round(d$aid_confidence)),
           sprintf("aid_confidence integer in [%d, %d]", rng[1], rng[2]), d)
target_mean <- vapply(d$confidence_condition, function(c) {
  if (is.na(c) || is.null(cond_spec[[c]]$target_mean)) NA_real_ else as.numeric(cond_spec[[c]]$target_mean)
}, numeric(1))
check_rows(!shown | same(d$conf_target_mean, target_mean), "conf_target_mean matches condition", d)
gamma <- vapply(d$confidence_condition, function(c) {
  if (is.na(c) || is.null(cond_spec[[c]]$gamma)) NA_real_ else as.numeric(cond_spec[[c]]$gamma)
}, numeric(1))
check_rows(is.na(d$aid_p_correct) == !shown, "aid_p_correct present iff confidence is shown", d)
check_rows(!shown | (d$aid_p_correct >= 0.5 & d$aid_p_correct <= 1), "aid_p_correct in [.5, 1]", d)
exact_conf <- pmin(pmax(100 * (0.5 + 0.5 * pmax(2 * d$aid_p_correct - 1, 0)^gamma), rng[1]), rng[2])
check_rows(!shown | abs(d$aid_confidence - exact_conf) <= 0.5 + 1e-6,
           "aid_confidence is aid_p_correct through the condition's scale (aligned: the same value)", d)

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
dc_path <- file.path(data_dir, "data_aid_confidence_display_checks.csv")
if (check(file.exists(dc_path), "data_aid_confidence_display_checks.csv exists")) {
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
section("Design cells per main block (complete blocks; recomputed from trial rows)")
round_half_up <- function(x) floor(x + 0.5)
cells <- d %>% filter(aided) %>%
  group_by(participant_id, block, confidence_condition) %>%
  summarise(n = n(), n_conflict = sum(stimulus == "conflict"), n_aid_correct = sum(aid_correct == 1),
            n_aid_err_conflict = sum(aid_correct == 0 & stimulus == "conflict"),
            mean_conf = if (all(is.na(aid_confidence))) NA_real_ else mean(aid_confidence),
            .groups = "drop")
for (i in seq_len(nrow(cells))) {
  cl <- cells[i, ]
  if (is.null(complete_block[[paste(cl$participant_id, cl$block)]])) next
  tag <- sprintf("participant %d %s", cl$participant_id, cl$block)
  n <- cl$n
  n_err <- n - round_half_up(n * design$aid_accuracy)
  check(cl$n_aid_correct == round_half_up(n * design$aid_accuracy),
        sprintf("%s: %d/%d aid-correct", tag, cl$n_aid_correct, n))
  check(cl$n_conflict %in% c(floor(n / 2), ceiling(n / 2)), sprintf("%s: %d/%d conflict", tag, cl$n_conflict, n))
  prop <- n_err * cl$n_conflict / n
  check(abs(cl$n_aid_err_conflict - prop) <= 1, sprintf("%s: aid errors split by class (%d conflict of %d)",
                                                        tag, cl$n_aid_err_conflict, n_err))
  spec <- cond_spec[[cl$confidence_condition]]
  if (isTRUE(spec$shown)) {
    check(abs(cl$mean_conf - spec$target_mean) <= design$confidence_mean_tolerance,
          sprintf("%s: mean confidence %.2f (target %g +/- %g)", tag, cl$mean_conf, spec$target_mean,
                  design$confidence_mean_tolerance))
  }
}
manual <- d %>% filter(block == "MANUAL") %>% group_by(participant_id) %>%
  summarise(n = n(), n_conflict = sum(stimulus == "conflict"), .groups = "drop")
for (i in seq_len(nrow(manual))) {
  ml <- manual[i, ]
  if (is.null(complete_block[[paste(ml$participant_id, "MANUAL")]])) next
  check(ml$n_conflict %in% c(floor(ml$n / 2), ceiling(ml$n / 2)),
        sprintf("participant %d MANUAL: %d/%d conflict", ml$participant_id, ml$n_conflict, ml$n))
}
bands <- d %>% filter(shown) %>%
  mutate(band = cut(aid_confidence, c(49, 59, 69, 79, 89, 99), labels = c("50-59", "60-69", "70-79", "80-89", "90-99"))) %>%
  group_by(confidence_condition, band) %>%
  summarise(n = n(), mean_shown = round(mean(aid_confidence), 1),
            pct_aid_correct = round(100 * mean(aid_correct), 1), .groups = "drop")
info("shown confidence against how often the advice was right, all participants pooled (report only):")
print(as.data.frame(bands), row.names = FALSE)
summary_path <- file.path(data_dir, "data_aid_confidence_summary.csv")
if (check(file.exists(summary_path), "data_aid_confidence_summary.csv exists")) {
  s <- read_csv(summary_path, col_types = cols(.default = col_character()))
  check(nrow(s) == length(participants) * length(design$aided_blocks),
        sprintf("confidence summary: %d rows (participants x aided blocks)", nrow(s)))
  check(all(s$confidence_condition == unname(cond_by_block[s$block])), "confidence summary conditions match blocks")
  s_shown <- s[s$confidence_shown == "1", ]
  check(all(abs(num(s_shown$planned_mean) - num(s_shown$conf_target_mean)) <= design$confidence_mean_tolerance + 1e-4),
        "confidence summary planned_mean within target")
}

# ---------------------------------------------------------------------------
section("Propensity to trust")
prop_path <- file.path(data_dir, "data_aid_confidence_propensity.csv")
if (check(file.exists(prop_path), "data_aid_confidence_propensity.csv exists")) {
  p <- read_csv(prop_path, col_types = cols(.default = col_character()))
  items <- design$propensity_items
  scale <- design$response_scale
  if (check(nrow(p) == length(participants) * nrow(items),
            sprintf("%d rows (participants x %d items)", nrow(p), nrow(items)))) {
    p$participant_id <- as.integer(p$participant_id)
    complete_set <- vapply(participants, function(pid) {
      identical(p$item_key[p$participant_id == pid][order(num(p$item_idx[p$participant_id == pid]))], items$key)
    }, logical(1))
    check(all(complete_set), "one complete set of items per participant",
          sprintf("participant %s", participants[!complete_set]))
    response <- num(p$response)
    reverse <- items$reverse[match(p$item_key, items$key)]
    check(all(response %in% seq(scale[1], scale[2])), sprintf("responses are whole numbers %d-%d", scale[1], scale[2]))
    check(all(num(p$reverse_scored) == as.numeric(reverse)) &&
            all(num(p$response_scored) == ifelse(reverse, sum(scale) - response, response)),
          "reverse-scored items recoded")
    check(all(p$pilot == as.character(as.integer(expect_pilot))), "pilot flag matches the session")
  }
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
