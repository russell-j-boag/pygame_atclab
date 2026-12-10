# setup.R
rm(list = ls())

# install.packages("reticulate")  # install reticulate
library("reticulate")

## 1) Make sure reticulate's miniconda exists (or create it)
mc_path <- miniconda_path()

if (!dir.exists(mc_path)) {
  message("No Miniconda found at: ", mc_path, "\nInstalling Miniconda via reticulate...")
  install_miniconda()
} else {
  message("Miniconda found at: ", mc_path)
}

## 2) Create a new env for pygame (if it doesn't already exist)
env_name <- "r-pygame"

envs <- conda_list()$name
if (!(env_name %in% envs)) {
  message("Creating conda env '", env_name, "' with python + pip...")
  conda_create(
    envname  = env_name,
    packages = c("python=3.11", "pip"),
    forge    = TRUE
  )
} else {
  message("Conda env '", env_name, "' already exists.")
}

## 3) Install Pygame into that env
message("Installing pygame into '", env_name, "'...")
conda_install(
  envname  = env_name,
  packages = "pygame",
  forge    = TRUE
)

## 4) Native timestamped keyboard input (validated API version)
conda_install(
  envname = env_name,
  packages = "psychtoolbox==3.0.22.2",
  pip = TRUE
)

## 5) SR Research pylink (EyeLink Python API) for the eye-tracking task.
##    The wheel is on PyPI as sr-research-pylink; this version was tested with the
##    task's dummy mode. The EyeLink Developers Kit (from SR Research's support
##    site) is still needed on the lab PC for edf2asc / Data Viewer; the Mac pilot
##    (eyetracker = "simulated") does not need pylink at all.
conda_install(
  envname = env_name,
  packages = "sr-research-pylink==2.2.596.0",
  pip = TRUE
)

## 6) Point reticulate at that env and show config
use_condaenv(env_name, required = TRUE)
py_config()
