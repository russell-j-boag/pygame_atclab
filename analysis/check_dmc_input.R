#!/usr/bin/env Rscript
# DMC2 input checks for an eye-tracking ATC snapshot written by analysis/prepare_dmc_trials.py.
#
# Usage: Rscript analysis/check_dmc_input.R <snapshot_dir>
#
# Replicates (copies, does not source) the input checks of the DMC pipeline in
# aid_reliance_2026_awrl_lba: current_trials()/read_trials() in R/inference.R
# (manifest + sha256 integrity, observation mask, unique contiguous trials) and
# vat_data() in R/virus_atc.R (ATC deadline/censoring/coding and per-subject
# block structure, reliability_x coding: 0 on MANUAL (Aid NONE), +/-.5 on the
# 95% / 65% aid blocks, one value per task block), plus this task's parts: each
# task block is its parts back to back (part 1, 2, ...; part_trial 1..n within each),
# as recorded in the manifest.

suppressPackageStartupMessages(library(jsonlite))

argv <- commandArgs(trailingOnly = TRUE)
if (length(argv) != 1L) stop("Usage: Rscript analysis/check_dmc_input.R <snapshot_dir>")
folder <- argv[[1L]]
sha_file <- function(path) {
  # As in the DMC pipeline (R/inference.R); digest is installed with the DMC dependencies.
  if (!requireNamespace("digest", quietly = TRUE)) stop("Package 'digest' is required for sha256 checks.")
  digest::digest(file = path, algo = "sha256")
}
response_levels <- c("BLACK", "WHITE")
fail <- character()
chk <- function(ok, msg) {
  ok <- isTRUE(all(ok))
  cat(if (ok) "  PASS  " else "  FAIL  ", msg, "\n", sep = "")
  if (!ok) fail <<- c(fail, msg)
}

# --- current_trials(): manifest integrity ----------------------------------
manifest_path <- file.path(folder, "manifest.json")
chk(file.exists(manifest_path), "manifest.json exists")
m <- fromJSON(manifest_path)
chk(m$schema_version == 1 && grepl("^[0-9a-f]{20}$", m$snapshot_id), "manifest schema_version 1 and snapshot id")
chk(basename(normalizePath(folder)) == m$snapshot_id, "folder name == snapshot_id")
for (f in names(m$files)) chk(basename(f) == f && sha_file(file.path(folder, f)) == m$files[[f]],
                              sprintf("sha256 of %s matches manifest", f))

# --- read_trials() ----------------------------------------------------------
d <- read.csv(file.path(folder, "trials.csv"), na.strings = c("NA", ""), stringsAsFactors = FALSE)
for (n in c("timeout", "observe", "feedback_available")) d[[n]] <- as.logical(d[[n]])
response_observed <- function(rt, timeout) timeout | (is.finite(rt) & rt >= 0.2)
chk(!anyNA(d$observe) && !any(d$observe & !response_observed(d$rt, d$timeout)),
    "observation mask admits no invalid or below-threshold RT")
chk(!anyDuplicated(paste(d$subjects, d$trials)) && all(d$deadline > 0), "unique subject x trial; deadline > 0")
d <- d[order(d$subjects, d$trials), ]
for (s in unique(d$subjects)) {
  chk(identical(as.integer(d$trials[d$subjects == s]), seq_len(sum(d$subjects == s))),
      sprintf("%s trials contiguous 1..N", s))
}

# --- vat_data() (ATC branch) --------------------------------------------------
req <- c("subjects", "trials", "task", "task_block", "block_trial", "part", "part_trial", "block", "phase",
         "reliability_x", "S", "Aid", "R", "rt", "deadline", "timeout", "observe", "strength", "time", "learn")
chk(all(req %in% names(d)), "required DMC columns present")
chk(!anyNA(d$subjects) && all(d$task == "atc") && all(d$deadline == m$observation_policy$deadline_s),
    "subjects present, task == atc, deadline == 10")
chk(all(is.na(d$learn)), "learn is NA (no advice-learning signal)")
chk(all(is.finite(d$strength)) && all(is.finite(d$time)) && all(d$time >= 0 & d$time <= 1),
    "strength finite; time in [0, 1]")
chk(all(d$S %in% response_levels) && all(d$Aid %in% c(response_levels, "NONE")), "S in {BLACK, WHITE}; Aid in {BLACK, WHITE, NONE}")
chk(all(d$timeout | d$R %in% response_levels), "R in {BLACK, WHITE} unless timeout")
chk(all(d$timeout | (is.finite(d$rt) & d$rt <= d$deadline)), "answered rt finite and <= deadline")
chk(all(d$observe == (d$timeout | d$rt >= 0.2)), "observe == timeout | rt >= 0.2")
chk(all(!d$timeout | (is.infinite(d$rt) & is.na(d$R))), "timeouts: rt == Inf and R missing (right-censored)")
chk(all(d$reliability_x[d$Aid == "NONE"] == 0), "reliability_x == 0 when Aid == NONE (MANUAL)")
chk(all(d$reliability_x[d$Aid != "NONE"] %in% c(-0.5, 0.5)), "aided reliability_x in {-0.5, 0.5}")
chk(all((d$phase == "manual") == (d$Aid == "NONE")) &&
      all(d$reliability_x[d$phase == "high"] == 0.5) && all(d$reliability_x[d$phase == "low"] == -0.5),
    "phase manual/high/low matches Aid NONE and reliability_x 0/+.5/-.5")
chk(all(is.na(d$objective_aid_correct[d$Aid == "NONE"])) &&
      all(d$objective_aid_correct[d$Aid != "NONE"] == as.integer(d$Aid == d$S)[d$Aid != "NONE"]),
    "objective_aid_correct NA on MANUAL, == (Aid == S) when aided")
chk(all(d$aid_error == 0), "aid_error == 0")
z <- m$scaling$atc$z_bounds
for (x in split(d, d$subjects)) {
  s <- x$subjects[1]
  chk(all(x$strength >= z[1] - 1e-12) && all(x$strength <= z[2] + 1e-12), sprintf("%s strength within z bounds", s))
  chk(identical(as.integer(x$task_block), as.integer(cumsum(c(TRUE, diff(x$task_block) != 0)))),
      sprintf("%s task_block contiguous", s))
  chk(setequal(unique(x$phase), c("manual", "high", "low")), sprintf("%s has manual, high and low blocks", s))
  for (zb in split(x, x$task_block)) {
    chk(identical(as.integer(zb$block_trial), seq_len(nrow(zb))) && length(unique(zb$reliability_x)) == 1,
        sprintf("%s block %d: block_trial 1..n, one reliability_x", s, zb$task_block[1]))
    n_parts <- m$parts$n_parts[[zb$block[1]]]
    part_ok <- identical(as.integer(rle(zb$part)$values), seq_len(n_parts)) &&
      all(vapply(split(zb$part_trial, zb$part), function(v) identical(as.integer(v), seq_along(v)), logical(1)))
    chk(part_ok, sprintf("%s block %d: parts 1..%d back to back, part_trial 1..n within each",
                         s, zb$task_block[1], n_parts))
  }
}

# --- counts vs manifest -----------------------------------------------------
chk(length(unique(d$subjects)) == m$participants && nrow(d) == m$trials &&
      sum(d$timeout) == m$timeouts && sum(!d$observe) == m$masked_observations,
    sprintf("counts match manifest (%d subjects, %d trials, %d timeouts, %d masked)",
            m$participants, m$trials, m$timeouts, m$masked_observations))

if (length(fail)) {
  cat(sprintf("DMC INPUT FAIL: %d check(s) failed.\n", length(fail)))
  quit(status = 1)
}
cat("DMC INPUT PASS\n")
