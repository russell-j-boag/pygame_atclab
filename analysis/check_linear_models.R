#!/usr/bin/env Rscript
# Linear-model compatibility check for collated Exp 1 (ATC aid confidence) data.
#
# Usage:
#   Rscript analysis/check_linear_models.R <data_dir> [--expect-pilot] [--assert-simulated-directions]
#
# Applies the analysis rules to data_aid_confidence.csv and fits base-R models
# with participant as a FIXED effect (a compatibility check only: the real
# analysis uses lme4/brms mixed models on the analysis machine; neither is
# installed here).
#   RT200: answered trials with rt_s < 0.200 s are excluded from every model
#          (rt_s == 0.200 kept); timeouts are kept.
#   Accuracy: timeouts count as incorrect. RT: timeouts excluded; log(rt_s).
#   Agreement: response == aid label, on aided non-timeout trials (checked
#          against the task's followed_aid column).
# Models: accuracy and log RT ~ condition in all four main blocks (reference:
# manual); in the aided blocks accuracy / agreement / log RT ~ confidence_condition
# + aid_correct; in the two confidence blocks also ~ aid_confidence + aid_correct.
# All with participant when there is more than one.
# --assert-simulated-directions (tests/simulate_sessions.py data only) asserts the
# simulated effects are recovered: agreement rises with displayed confidence and is
# higher in ALIGNED than UNDER, log RT falls with displayed confidence, and accuracy is
# higher when the aid is correct.

suppressPackageStartupMessages({
  library(dplyr)
  library(readr)
})

argv <- commandArgs(trailingOnly = TRUE)
expect_pilot <- "--expect-pilot" %in% argv
assert_dirs <- "--assert-simulated-directions" %in% argv
pos <- setdiff(argv, c("--expect-pilot", "--assert-simulated-directions"))
if (length(pos) != 1L) stop("Usage: Rscript analysis/check_linear_models.R <data_dir> [--expect-pilot] [--assert-simulated-directions]")
d <- read_csv(file.path(pos[[1L]], "data_aid_confidence.csv"), show_col_types = FALSE,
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
         aid_confidence = num(aid_confidence), followed_aid = num(followed_aid),
         timeout = response == "TIMEOUT",
         acc = as.integer(!timeout & response == stimulus),
         aid_response = unname(aid_map[aid_label]),
         agree = ifelse(timeout | is.na(aid_response), NA_integer_, as.integer(response == aid_response)),
         rt200_excluded = !timeout & !is.na(rt_s) & rt_s < 0.200)
chk(all(is.na(d$agree) == is.na(d$followed_aid) & (is.na(d$agree) | d$agree == d$followed_aid)),
    "derived agreement matches the task's followed_aid column")
cat(sprintf("  INFO  RT200 rule: %d answered trial(s) < 0.200 s excluded; %d at exactly 0.200 s kept; %d timeout(s) kept\n",
            sum(d$rt200_excluded), sum(!d$timeout & !is.na(d$rt_s) & d$rt_s == 0.200), sum(d$timeout)))

main <- d %>% filter(block != "CALIBRATION", !rt200_excluded) %>%
  mutate(condition = factor(ifelse(block == "MANUAL", "manual", confidence_condition),
                            levels = c("manual", "none", "aligned", "under")))
chk(!anyNA(main$condition), "every main-block trial has a condition")
a <- main %>% filter(block != "MANUAL") %>%
  mutate(confidence_condition = factor(confidence_condition, levels = c("none", "aligned", "under")))
multi <- nlevels(droplevels(main$participant)) > 1
pterm <- if (multi) " + participant" else ""
cells <- main %>% group_by(condition) %>%
  summarise(n = n(), accuracy = round(mean(acc), 3), agreement = round(mean(agree, na.rm = TRUE), 3),
            median_rt_s = round(median(rt_s, na.rm = TRUE), 3), mean_confidence = round(mean(aid_confidence), 2),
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
fit("Accuracy ~ condition, manual as reference (binomial)", f("acc", "condition"), main, binomial())
fit("log RT ~ condition, manual as reference (lm)", f("log(rt_s)", "condition"),
    main %>% filter(!timeout, rt_s > 0))
m_acc <- fit("Accuracy (binomial)", f("acc", "confidence_condition + aid_correct"), a, binomial())
ag <- a %>% filter(!is.na(agree))
m_agree <- fit("Agreement (binomial)", f("agree", "confidence_condition + aid_correct"), ag, binomial())
rtd <- a %>% filter(!timeout)
m_rt <- fit("log RT (lm)", f("log(rt_s)", "confidence_condition + aid_correct"), rtd %>% filter(rt_s > 0))
shown <- a %>% filter(confidence_condition != "none")
m_acc_c <- fit("Accuracy ~ displayed confidence (shown conditions)", f("acc", "aid_confidence + aid_correct"),
               shown, binomial())
m_agree_c <- fit("Agreement ~ displayed confidence (shown conditions)", f("agree", "aid_confidence + aid_correct"),
                 shown %>% filter(!is.na(agree)), binomial())
m_rt_c <- fit("log RT ~ displayed confidence (shown conditions)", f("log(rt_s)", "aid_confidence + aid_correct"),
              shown %>% filter(!timeout, rt_s > 0))

if (assert_dirs) {
  cat("\nSimulated-effect recovery (direction and p < .05):\n")
  enough <- !expect_pilot && nrow(shown) >= 600
  if (!enough) {
    chk(FALSE, "enough simulated data for direction checks (needs full-length sessions)")
  } else {
    coef_p <- function(m, term) {
      co <- summary(m)$coefficients
      if (!term %in% rownames(co)) return(c(NA, NA))
      co[term, c(1, 4)]
    }
    x <- coef_p(m_agree_c, "aid_confidence")
    chk(!is.na(x[1]) && x[1] > 0 && x[2] < .05, sprintf("agreement rises with displayed confidence (b = %.4f, p = %.3g)", x[1], x[2]))
    aligned <- coef_p(m_agree, "confidence_conditionaligned")
    under <- coef_p(m_agree, "confidence_conditionunder")
    chk(!is.na(aligned[1]) && !is.na(under[1]) && aligned[1] > under[1],
        sprintf("agreement higher in ALIGNED than UNDER (b_aligned = %.3f, b_under = %.3f vs NOCONF)",
                aligned[1], under[1]))
    x <- coef_p(m_rt_c, "aid_confidence")
    chk(!is.na(x[1]) && x[1] < 0 && x[2] < .05, sprintf("log RT falls with displayed confidence (b = %.5f, p = %.3g)", x[1], x[2]))
    x <- coef_p(m_acc, "aid_correct")
    chk(!is.na(x[1]) && x[1] > 0 && x[2] < .05, sprintf("accuracy higher when the aid is correct (b = %.3f, p = %.3g)", x[1], x[2]))
  }
} else if (expect_pilot) {
  cat("\n  INFO  pilot data: models fitted for compatibility only; no effect directions asserted.\n")
}

if (length(fail)) {
  cat(sprintf("\nLINEAR MODEL CHECK FAIL: %d check(s) failed.\n", length(fail)))
  quit(status = 1)
}
cat("\nLINEAR MODEL CHECK PASS\n")
