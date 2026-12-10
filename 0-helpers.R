# Helper to activate conda env and return Python binary
get_python_bin <- function(conda_env = "r-pygame") {
  if (!requireNamespace("reticulate", quietly = TRUE)) {
    stop("Package 'reticulate' is required but not installed.")
  }
  
  reticulate::use_condaenv(conda_env, required = TRUE)
  py_bin <- reticulate::py_config()$python
  message("Using Python: ", py_bin)
  py_bin
}


# Helper to validate block names
validate_block <- function(block) {
  if (is.null(block)) {
    return(NULL)
  }
  
  stopifnot(is.character(block), length(block) == 1)
  
  b <- toupper(trimws(block))
  
  valid <- c("CALIBRATION", "MANUAL", "AUTOMATION1", "AUTOMATION2")
  
  if (!(b %in% valid)) {
    stop(
      "`block` must be one of: ", paste(valid, collapse = ", "),
      " (got: ", sQuote(block), ")"
    )
  }
  
  b
}


# Helper function to run pre-task instructions
run_instructions <- function(atclab_script = "python/instructions.py",
                             conda_env = "r-pygame") {
  stopifnot(file.exists(atclab_script))
  
  py_bin <- get_python_bin(conda_env)
  
  args <- c(atclab_script)
  
  message("Running command:\n  ", py_bin, " ", paste(args, collapse = " "))
  
  status <- system2(py_bin, args)
  invisible(status)
}


# Helper function to run task
#
# The full session (no `block`) runs CALIBRATION (300 trials) then MANUAL,
# AUTOMATION1 (95% aid) and AUTOMATION2 (65% aid), 200 trials each, in the
# participant's counterbalanced order; the participant number is typed on the
# first pygame screen. Block lengths and aid accuracies are defined in
# python/atclab.py, so `n_trials`, `automation_on` and `automation_acc` do not
# change the session (each block sets its own).
# `pilot = TRUE` runs a short session (40 calibration trials, 20 per main block)
# whose output files carry a _PILOT_ tag.
# The task window is vsync-locked and verified at launch; if verification fails
# the task stops with a [DISPLAY TIMING ERROR]. `allow_no_vsync = TRUE` is for
# development only (rows then record display_sync = "unverified_override").
#
# Eye tracking: `eyetracker = "eyelink"` (default; data collection) connects to
# the EyeLink Host PC at `eyelink_ip` and stops with an [EYE TRACKER ERROR] if it
# cannot. "simulated" runs without pylink or a tracker (Mac pilots; writes a
# synthetic .asc per block), "dummy" uses pylink's dummy mode, "none" records no
# gaze. `screen_width_cm` (visible image width) and `view_distance_cm` (eye to
# screen at the chin rest) set pixels per degree for the AOI padding: MEASURE
# them in the lab; the defaults (53 / 60 cm) are placeholders.
run_atclab <- function(n_trials         = 20,
                       seed             = NULL,
                       conda_env        = "r-pygame",
                       atclab_script    = "python/atclab.py",
                       drt              = FALSE,
                       pm_prop          = 0,
                       automation_on    = FALSE,
                       automation_acc   = 0.90,
                       automation_delay = NULL,
                       width            = NULL,
                       height           = NULL,
                       block            = NULL,
                       pilot            = FALSE,
                       allow_no_vsync   = FALSE,
                       eyetracker       = "eyelink",
                       eyelink_ip       = "100.1.1.1",
                       screen_width_cm  = 53,
                       view_distance_cm = 60,
                       extra_args       = NULL) {
  stopifnot(file.exists(atclab_script))
  stopifnot(is.numeric(n_trials), length(n_trials) == 1, n_trials > 0)
  stopifnot(is.numeric(pm_prop), length(pm_prop) == 1, pm_prop >= 0, pm_prop <= 1)
  stopifnot(is.logical(automation_on), length(automation_on) == 1)
  stopifnot(is.logical(pilot), length(pilot) == 1)
  stopifnot(is.logical(allow_no_vsync), length(allow_no_vsync) == 1)
  eyetracker <- match.arg(eyetracker, c("eyelink", "simulated", "dummy", "none"))
  stopifnot(is.character(eyelink_ip), length(eyelink_ip) == 1)
  stopifnot(is.numeric(screen_width_cm), length(screen_width_cm) == 1, screen_width_cm > 0)
  stopifnot(is.numeric(view_distance_cm), length(view_distance_cm) == 1, view_distance_cm > 0)
  stopifnot(is.numeric(automation_acc), length(automation_acc) == 1,
            automation_acc >= 0, automation_acc <= 1)
  
  if (!is.null(automation_delay)) {
    stopifnot(is.numeric(automation_delay), length(automation_delay) == 1)
  }
  
  block <- validate_block(block)
  py_bin <- get_python_bin(conda_env)
  
  args <- c(atclab_script, "--n-trials", as.character(n_trials))
  
  if (!is.null(block)) {
    args <- c(args, "--block", block)
  }

  if (isTRUE(pilot)) {
    args <- c(args, "--pilot")
  }

  if (isTRUE(allow_no_vsync)) {
    warning("allow_no_vsync = TRUE: display timing is NOT verified (development only).")
    args <- c(args, "--allow-no-vsync")
  }

  if (eyetracker != "eyelink") {
    warning("eyetracker = '", eyetracker, "': no EyeLink recording (pilot / development only).")
  }
  args <- c(args, "--eyetracker", eyetracker, "--eyelink-ip", eyelink_ip,
            "--screen-width-cm", as.character(screen_width_cm),
            "--view-distance-cm", as.character(view_distance_cm))
  
  if (!is.null(seed)) {
    args <- c(args, "--seed", as.character(seed))
  }
  
  if (isTRUE(drt)) {
    args <- c(args, "--drt")
  }
  
  if (pm_prop > 0) {
    args <- c(args, "--pm-prop", as.character(pm_prop))
  }
  
  args <- c(args, "--automation-on", if (isTRUE(automation_on)) "TRUE" else "FALSE")
  
  if (isTRUE(automation_on)) {
    args <- c(args, "--automation-acc", as.character(automation_acc))
    
    if (!is.null(automation_delay)) {
      args <- c(args, "--automation-delay", as.character(automation_delay))
    }
  }
  
  if (!is.null(width)) {
    args <- c(args, "--width", as.character(width))
  }
  
  if (!is.null(height)) {
    args <- c(args, "--height", as.character(height))
  }
  
  if (!is.null(extra_args)) {
    stopifnot(is.character(extra_args))
    args <- c(args, extra_args)
  }
  
  message("Running command:\n  ", py_bin, " ", paste(args, collapse = " "))
  
  status <- system2(py_bin, args)
  invisible(status)
}

# # You can run one block at a time by selecting a specific block
# # (main blocks reuse the participant's latest CALIBRATION DOMS summary):
# run_atclab(block = "CALIBRATION")
# run_atclab(block = "MANUAL")
# run_atclab(block = "AUTOMATION1")
# run_atclab(block = "AUTOMATION2")
#
# # Short pilot session (files tagged _PILOT_), e.g. on a Mac without the tracker:
# run_atclab(pilot = TRUE, eyetracker = "simulated", allow_no_vsync = TRUE)
