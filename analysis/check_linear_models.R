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
# Models (all with participant when there is more than one):
#   1. Block contrasts: accuracy and log RT ~ condition in all four main blocks
#      (reference: manual); in the aided blocks accuracy / agreement / log RT ~
#      confidence_condition + aid_correct.
#   2. Discrimination: agreement ~ confidence_condition * aid_correct in the aided
#      blocks (does agreement separate right from wrong advice; NOCONF = no cue).
# The overconfident block is squeezed under the 99% cap (mean 95, SD ~4 against 80
# and ~12 aligned; ~19% of its trials show 99), so displayed confidence is not on a
# common scale across the two confidence blocks. In those blocks:
#   3. Within-block confidence: confidence standardised within each participant's
#      block (conf_z), a separate slope per block, and a flag for the 99 cap. A pooled
#      slope on raw displayed confidence would mix the 80 -> 95 jump between blocks
#      with variation within them.
#   4. True chance: ~ confidence_condition * chance10 + aid_correct, where chance10 is
#      aid_p_correct in 10-point steps from .80. The condition term is a level shift
#      at the same true chance; the interaction is how closely behaviour tracks it.
#   5. Matched display: agreement on trials shown at 90-99 in both blocks, ~
#      confidence_condition + aid_confidence + aid_correct. Taking the number at face
#      value predicts no condition effect; learning what it means predicts lower
#      agreement in OVER (advice shown at 90-94 is right ~92% aligned, ~70% over).
# --assert-simulated-directions (tests/simulate_sessions.py data only) asserts the
# simulated effects are recovered. The simulated participant takes the number at face
# value: agreement higher in OVER than ALIGNED, higher when the aid is correct, rising
# with confidence within each block and, at the same true chance, higher in OVER;
# log RT falls with confidence within the aligned block; accuracy higher when the aid
# is correct. The matched-display effect is reported, not asserted.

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
         aid_confidence = num(aid_confidence), aid_p_correct = num(aid_p_correct),
         followed_aid = num(followed_aid),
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
                            levels = c("manual", "none", "aligned", "over")))
chk(!anyNA(main$condition), "every main-block trial has a condition")
a <- main %>% filter(block != "MANUAL") %>%
  mutate(confidence_condition = factor(confidence_condition, levels = c("none", "aligned", "over")))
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
m_disc <- fit("Discrimination: agreement ~ condition x aid correct (binomial)",
              f("agree", "confidence_condition * aid_correct"), ag, binomial())

# The two confidence blocks. conf_z: displayed confidence standardised within each
# participant's block; at_cap: shown at the 99% cap; chance10: true chance in 10-point
# steps from the aid's accuracy (.80).
shown <- a %>% filter(confidence_condition != "none") %>%
  mutate(confidence_condition = droplevels(confidence_condition)) %>%
  group_by(participant, block) %>%
  mutate(conf_z = {
    s <- sd(aid_confidence)
    if (is.na(s) || s == 0) 0 * aid_confidence else (aid_confidence - mean(aid_confidence)) / s
  }) %>%
  ungroup() %>%
  mutate(at_cap = as.integer(aid_confidence >= 99), chance10 = (aid_p_correct - 0.80) * 10)
chk(!anyNA(shown$aid_p_correct) && !anyNA(shown$conf_z), "confidence blocks have aid_p_correct and conf_z on every trial")
spread <- shown %>% group_by(confidence_condition) %>%
  summarise(mean_shown = round(mean(aid_confidence), 2), sd_shown = round(sd(aid_confidence), 2),
            share_at_99 = round(mean(at_cap), 3), mean_true_chance = round(mean(aid_p_correct), 3),
            .groups = "drop")
cat("\nDisplayed confidence by block (the cap squeezes OVER):\n")
print(as.data.frame(spread), row.names = FALSE)

within <- "confidence_condition + confidence_condition:conf_z + at_cap + aid_correct"
m_acc_w <- fit("Accuracy ~ within-block confidence (binomial)", f("acc", within), shown, binomial())
m_agree_w <- fit("Agreement ~ within-block confidence (binomial)", f("agree", within),
                 shown %>% filter(!is.na(agree)), binomial())
m_rt_w <- fit("log RT ~ within-block confidence (lm)", f("log(rt_s)", within),
              shown %>% filter(!timeout, rt_s > 0))
m_agree_p <- fit("Agreement ~ true chance (binomial)", f("agree", "confidence_condition * chance10 + aid_correct"),
                 shown %>% filter(!is.na(agree)), binomial())
matched <- shown %>% filter(!is.na(agree), aid_confidence >= 90)
cat(sprintf("\n  INFO  matched display (shown 90-99): %s trials\n",
            paste(sprintf("%s %d", levels(matched$confidence_condition),
                          as.integer(table(matched$confidence_condition))), collapse = ", ")))
m_match <- fit("Matched display: agreement on trials shown 90-99 (binomial)",
               f("agree", "confidence_condition + aid_confidence + aid_correct"), matched, binomial())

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
    pos_sig <- function(x) !is.na(x[1]) && x[1] > 0 && x[2] < .05
    for (cond in c("aligned", "over")) {
      x <- coef_p(m_agree_w, sprintf("confidence_condition%s:conf_z", cond))
      chk(pos_sig(x), sprintf("agreement rises with confidence within %s (b per within-block SD = %.3f, p = %.3g)",
                              toupper(cond), x[1], x[2]))
    }
    x <- coef_p(m_agree_p, "confidence_conditionover")
    chk(pos_sig(x), sprintf("at the same true chance, agreement higher in OVER (b = %.3f, p = %.3g)", x[1], x[2]))
    x <- coef_p(m_disc, "aid_correct")
    chk(pos_sig(x), sprintf("agreement higher when the aid is correct (NOCONF: b = %.3f, p = %.3g)", x[1], x[2]))
    x <- coef_p(m_match, "confidence_conditionover")
    cat(sprintf("  INFO  matched display, OVER vs ALIGNED at the same shown value: b = %.3f, p = %.3g (face value predicts ~0)\n",
                x[1], x[2]))
    aligned <- coef_p(m_agree, "confidence_conditionaligned")
    over <- coef_p(m_agree, "confidence_conditionover")
    chk(!is.na(aligned[1]) && !is.na(over[1]) && over[1] > aligned[1],
        sprintf("agreement higher in OVER than ALIGNED (b_over = %.3f, b_aligned = %.3f vs NOCONF)",
                over[1], aligned[1]))
    x <- coef_p(m_rt_w, "confidence_conditionaligned:conf_z")
    chk(!is.na(x[1]) && x[1] < 0 && x[2] < .05,
        sprintf("log RT falls with confidence within ALIGNED (b per within-block SD = %.4f, p = %.3g)", x[1], x[2]))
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
