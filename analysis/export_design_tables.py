#!/usr/bin/env python3
"""Export the eye-tracking ATC design (from python/atclab.py) for the R validators.

Writes analysis/counterbalance_table.csv and analysis/design_constants.json.
tests/test_validation_pipeline.py fails if these files are stale, so re-run
this script after changing the design constants in python/atclab.py.
"""
import csv
import io
import json
import os
from pathlib import Path
import sys

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
import atclab as task  # noqa: E402

TABLE_PATH = ROOT / "analysis" / "counterbalance_table.csv"
CONSTANTS_PATH = ROOT / "analysis" / "design_constants.json"
TABLE_FIELDS = ["counterbalance_row", "condition_order_idx", "key_flip", "block_order",
                "key_conflict", "key_nonconf"]


def counterbalance_csv() -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=TABLE_FIELDS, lineterminator="\n")
    w.writeheader()
    for row in task.COUNTERBALANCE_TABLE:
        keys = task.key_mapping_for_flip(bool(row["key_flip"]))
        w.writerow(dict(
            counterbalance_row=row["counterbalance_row"],
            condition_order_idx=row["condition_order_idx"],
            key_flip=int(bool(row["key_flip"])),
            block_order="|".join(task.CONDITION_ORDERS[row["condition_order_idx"] - 1]),
            key_conflict=keys["conflict_label"], key_nonconf=keys["nonconflict_label"],
        ))
    return buf.getvalue()


def design_constants() -> dict:
    blocks = {str(b["name"]).upper(): b for b in task.BLOCKS}
    return dict(
        source="python/atclab.py",
        cycle_n=task.COUNTERBALANCE_CYCLE_N,
        calibration_block="CALIBRATION",
        manual_block="MANUAL",
        main_blocks=list(task.MAIN_BLOCK_NAMES),
        n_trials={"full": {name: int(blocks[name]["N_TRIALS"]) for name in blocks},
                  "pilot": {"CALIBRATION": task.PILOT_CALIBRATION_N_TRIALS,
                            **{n: task.PILOT_MAIN_BLOCK_N_TRIALS for n in task.MAIN_BLOCK_NAMES}}},
        aid_accuracy_by_block={name: acc for name, acc in task.AID_ACCURACY_BY_BLOCK.items() if acc is not None},
        masked_banner_blocks=[name for name, b in blocks.items() if b.get("MASKED_AID_BANNER_ON")],
        deadline_s=task.DEADLINE_SEC,
        doms_threshold_nm=task.DOMS_THRESHOLD_NM,
        aid_labels={"CONFLICT": "conflict", "NON-CONF": "nonconflict"},
        responses=["conflict", "nonconflict"],
        aoi_names=list(task.AOI_NAMES),
        aoi_pad_deg=task.AOI_PAD_DEG,
        aoi_separated_pairs=[["AC1", "AC2"], ["AC1", "AID"], ["AC2", "AID"]],
        eyetracker_modes=list(task.ET_MODES),
        edf_transfer_ok={"eyelink": "ok", "simulated": "simulated_asc", "dummy": "dummy_no_file"},
    )


def constants_json() -> str:
    return json.dumps(design_constants(), indent=2, sort_keys=True) + "\n"


def main():
    TABLE_PATH.write_text(counterbalance_csv())
    CONSTANTS_PATH.write_text(constants_json())
    print(TABLE_PATH)
    print(CONSTANTS_PATH)


if __name__ == "__main__":
    main()
