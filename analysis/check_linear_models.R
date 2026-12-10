#!/usr/bin/env Rscript
# Linear-model compatibility check for collated ATC eye-tracking data.
#
# Usage:
#   Rscript analysis/check_linear_models.R <data_dir> [--expect-pilot] [--assert-simulated-directions]
#
# Applies the analysis rules to data_eye_tracking.csv and fits base-R models
# with participant as a FIXED effect (a compatibility check only: the real
# analysis uses lme4/brms mixed models on the analysis machine; neither is
# installed here).
#   RT200: answered trials with rt_s < 0.200 s are excluded from every model
#          (rt_s == 0.200 kept); timeouts are kept.
#   Accuracy: timeouts count as incorrect. RT: timeouts excluded; log(rt_s).
#   Agreement: response == aid label, on aided non-timeout trials (checked
#          against the task's followed_aid column).
# Models: accuracy / log RT ~ condition (MANUAL, HIGH = 95% aid, LOW = 65% aid)
# over the three main blocks; accuracy / agreement / log RT ~ reliability +
# aid_correct over the two aided blocks.
# --assert-simulated-directions (tests/simulate_sessions.py data only) asserts the
# simulated effects are recovered: agreement higher with the 95% aid than the
# 65% aid, accuracy higher when the aid is correct, and accuracy HIGH > MANUAL > LOW
# (the simulated participant follows the 95% aid 85% and the 65% aid 55% of the time,
# and is ~80% correct alone).

suppressPackageStartupMessages({
  library(dplyr)
  library(readr)
})

argv <- commandArgs(trailingOnly = TRUE)
expect_pilot <- "--expect-pilot" %in% argv
assert_dirs <- "--assert-simulated-directions" %in% argv
pos <- setdiff(argv, c("--expect-pilot", "--assert-simulated-directions"))
if (length(pos) != 1L) stop("Usage: Rscript analysis/check_linear_models.R <data_dir> [--expect-pilot] [--assert-simulated-directions]")
d <- read_csv(file.path(pos[[1L]], "data_eye_tracking.csv"), show_col_types = FALSE,
              col_types = cols(.default = col_character()))
num <- function(x) suppressWarnings(as.numeric(x))
fail <- character()
chk <- function(ok, msg) {
  ok <- isTRUE(all(ok))
  cat(if (ok) "  PASS  " else "  FAIL  ", msg, "\n", sep = "")
  if (!ok) fail <<- c(fail, msg)
}
cat("NOTE: compatibility check with base-R glm/lm and participant as a fixed effect;\n",
    "      the real analysis fits lme4/brms mixed models on the analysis machine.\n\n", sep = "")

aid_map <- c("CONFLICT" = "conflict", "NON-CONF" = "nonconflict")
d <- d %>%
  mutate(participant = factor(participant_id), rt_s = num(rt_s), aid_correct = num(aid_correct),
         aid_accuracy_setting = num(aid_accuracy_setting), followed_aid = num(followed_aid),
         timeout = response == "TIMEOUT",
         acc = as.integer(!timeout & response == stimulus),
         aid_response = unname(aid_map[aid_label]),
         agree = ifelse(timeout | is.na(aid_response), NA_integer_, as.integer(response == aid_response)),
         rt200_excluded = !timeout & !is.na(rt_s) & rt_s < 0.200)
chk(all(is.na(d$agree) == is.na(d$followed_aid) & (is.na(d$agree) | d$agree == d$followed_aid)),
    "derived agreement matches the task's followed_aid column")
cat(sprintf("  INFO  RT200 rule: %d answered trial(s) < 0.200 s excluded; %d at exactly 0.200 s kept; %d timeout(s) kept\n",
            sum(d$rt200_excluded), sum(!d$timeout & !is.na(d$rt_s) & d$rt_s == 0.200), sum(d$timeout)))

a <- d %>% filter(block != "CALIBRATION", !rt200_excluded) %>%
  mutate(condition = factor(ifelse(block == "MANUAL", "MANUAL", ifelse(aid_accuracy_setting == 0.95, "HIGH", "LOW")),
                            levels = c("MANUAL", "HIGH", "LOW")))
multi <- nlevels(droplevels(a$participant)) > 1
pterm <- if (multi) " + participant" else ""
cells <- a %>% group_by(condition) %>%
  summarise(n = n(), accuracy = round(mean(acc), 3), agreement = round(mean(agree, na.rm = TRUE), 3),
            median_rt_s = round(median(rt_s, na.rm = TRUE), 3), aid_correct = round(mean(aid_correct), 3),
            timeouts = sum(timeout), .groups = "drop")
cat("\nCell summary (main blocks, after RT200):\n")
print(as.data.frame(cells), row.names = FALSE)

fit <- function(label, formula, data, family = NULL) {
  m <- tryCatch(if (is.null(family)) lm(formula, data = data) else glm(formula, family = family, data = data),
                error = function(e) e)
  if (inherits(m, "error")) {
    chk(FALSE, sprintf("%s fitted (%s)", label, conditionMessage(m)))
    return(NULL)
  }
  co <- summary(m)$coefficients
  co <- co[!grepl("^participant|^\\(Intercept\\)", rownames(co)), , drop = FALSE]
  cat(sprintf("\n%s  [n = %d]\n", label, nobs(m)))
  print(round(co, 4))
  chk(all(is.finite(coef(m)[rownames(co)])), sprintf("%s fitted with finite study coefficients", label))
  m
}
f <- function(lhs, rhs) as.formula(paste(lhs, "~", rhs, pterm))
m_acc_cond <- fit("Accuracy ~ condition (binomial; MANUAL reference)", f("acc", "condition"), a, binomial())
m_rt_cond <- fit("log RT ~ condition (lm)", f("log(rt_s)", "condition"), a %>% filter(!timeout, rt_s > 0))
aided <- a %>% filter(condition != "MANUAL") %>% mutate(reliability = factor(condition, levels = c("LOW", "HIGH")))
m_acc <- fit("Accuracy ~ reliability + aid_correct (aided blocks)", f("acc", "reliability + aid_correct"),
             aided, binomial())
m_agree <- fit("Agreement ~ reliability + aid_correct (aided blocks)", f("agree", "reliability + aid_correct"),
               aided %>% filter(!is.na(agree)), binomial())
m_rt <- fit("log RT ~ reliability + aid_correct (aided blocks)", f("log(rt_s)", "reliability + aid_correct"),
            aided %>% filter(!timeout, rt_s > 0))

if (assert_dirs) {
  cat("\nSimulated-effect recovery (direction and p < .05):\n")
  enough <- !expect_pilot && nrow(aided) >= 600
  if (!enough) {
    chk(FALSE, "enough simulated data for direction checks (needs full-length sessions)")
  } else {
    coef_p <- function(m, term) {
      co <- summary(m)$coefficients
      if (!term %in% rownames(co)) return(c(NA, NA))
      co[term, c(1, 4)]
    }
    x <- coef_p(m_agree, "reliabilityHIGH")
    chk(!is.na(x[1]) && x[1] > 0 && x[2] < .05,
        sprintf("agreement higher with the 95%% aid than the 65%% aid (b = %.3f, p = %.3g)", x[1], x[2]))
    x <- coef_p(m_acc, "aid_correct")
    chk(!is.na(x[1]) && x[1] > 0 && x[2] < .05, sprintf("accuracy higher when the aid is correct (b = %.3f, p = %.3g)", x[1], x[2]))
    hi <- coef_p(m_acc_cond, "conditionHIGH")
    lo <- coef_p(m_acc_cond, "conditionLOW")
    chk(!is.na(hi[1]) && hi[1] > 0 && hi[2] < .05,
        sprintf("accuracy higher with the 95%% aid than MANUAL (b = %.3f, p = %.3g)", hi[1], hi[2]))
    chk(!is.na(lo[1]) && lo[1] < 0 && lo[2] < .05,
        sprintf("accuracy lower with the 65%% aid than MANUAL (b = %.3f, p = %.3g)", lo[1], lo[2]))
  }
} else if (expect_pilot) {
  cat("\n  INFO  pilot data: models fitted for compatibility only; no effect directions asserted.\n")
}

if (length(fail)) {
  cat(sprintf("\nLINEAR MODEL CHECK FAIL: %d check(s) failed.\n", length(fail)))
  quit(status = 1)
}
cat("\nLINEAR MODEL CHECK PASS\n")
