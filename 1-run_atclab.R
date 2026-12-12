# Clear workspace
rm(list = ls())

# Source helper functions
source("0-helpers.R")

# Run pre-task instructions
run_instructions()

# Run task (CALIBRATION without eye tracking, then MANUAL / 95% aid / 65% aid,
# counterbalanced, each as two 200-trial parts) with the EyeLink. The participant
# does the instructions and CALIBRATION without the chin rest and moves to it
# before the first condition, whose part 1 starts with the camera set-up.
# Set up the chin rest 90 cm from the screen. MEASURE the screen width and the
# distance in the lab and set them here:
run_atclab(eyetracker = "eyelink", screen_width_cm = 53, view_distance_cm = 90)

# # Short end-to-end pilot on a Mac without the tracker (files tagged _PILOT_):
# run_atclab(pilot = TRUE, eyetracker = "simulated", allow_no_vsync = TRUE)

# # You can also run one block at a time by selecting a specific block:
# run_atclab(block = "CALIBRATION")
# run_atclab(block = "MANUAL")               # both parts, with the break
# run_atclab(block = "AUTOMATION1")
# run_atclab(block = "AUTOMATION2")
# run_atclab(block = "AUTOMATION1", part = 2)  # one part only (e.g. resume after a crash)
