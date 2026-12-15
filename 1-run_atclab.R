# Clear workspace
rm(list = ls())

# Source helper functions
source("0-helpers.R")

# Ask how the participant feels about machines in general (propensity to trust)
run_propensity()

# Run pre-task instructions
run_instructions()

# Run task (CALIBRATION, then MANUAL and three aided blocks in counterbalanced order)
run_atclab()

# # Short end-to-end pilot (40 calibration trials, 20 per main block; files tagged _PILOT_):
# run_propensity(pilot = TRUE)
# run_atclab(pilot = TRUE)

# # You can also run one block at a time by selecting a specific block:
# run_atclab(block = "CALIBRATION")
# run_atclab(block = "MANUAL")
# run_atclab(block = "AID_NOCONF")
# run_atclab(block = "AID_ALIGNED")
# run_atclab(block = "AID_UNDER")
