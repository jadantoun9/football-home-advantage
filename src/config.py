"""Paths used by every step of the pipeline.

The data folder can be moved with the environment variable HOME_ADVANTAGE_DATA_DIR
(the CI uses it to run the whole pipeline on small sample files).
"""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.getenv("HOME_ADVANTAGE_DATA_DIR", PROJECT_ROOT / "data"))

RAW_DIR = DATA_DIR / "raw"                         # untouched source files
STATE_PATH = DATA_DIR / "state" / "watermarks.json"  # incremental extraction state
WAREHOUSE_PATH = DATA_DIR / "warehouse.duckdb"     # staging + star schema + quarantine + run log
SEEDS_DIR = PROJECT_ROOT / "seeds"                 # small hand-made files, committed to git
LOG_DIR = PROJECT_ROOT / "logs"
