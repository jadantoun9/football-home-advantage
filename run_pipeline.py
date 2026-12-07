"""Run the whole pipeline with one command.

    python run_pipeline.py                    # extract, transform, quality, load
    python run_pipeline.py --steps extract    # only some steps
    python run_pipeline.py --skip-extract     # rebuild everything from the raw files already saved
    python run_pipeline.py --full-refresh     # ignore watermarks and download everything again

Every run writes a log file in logs/ and one row in the etl_run_log table of the warehouse.
"""

import argparse
import logging
import sys
import time
from datetime import datetime

import duckdb

from src.config import LOG_DIR, WAREHOUSE_PATH
from src.extract import football_data_co_uk, football_data_org, wikipedia_stadiums
from src.load.warehouse import run_load, write_run_log
from src.quality.checks import run_quality
from src.transform.run import run_transform

STEPS = ["extract", "transform", "quality", "load"]
EXTRACTORS = [football_data_co_uk, football_data_org, wikipedia_stadiums]

log = logging.getLogger("pipeline")


def setup_logging():
    LOG_DIR.mkdir(exist_ok=True)
    log_file = LOG_DIR / f"pipeline_{datetime.now():%Y-%m-%d}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(log_file, encoding="utf-8")],
    )
    return log_file


def run_extract(full_refresh):
    """Run every extractor. One failing source is logged and does not stop the others."""
    results = []
    for extractor in EXTRACTORS:
        try:
            results.append(extractor.extract(full_refresh=full_refresh))
        except Exception:
            log.exception("extraction failed for %s", extractor.SOURCE)
            results.append({"source": extractor.SOURCE, "files": 0, "records": 0, "failed": True})

    log.info("extract summary:")
    for r in results:
        status = "FAILED" if r.get("failed") else "ok"
        log.info("  %-22s files=%-4d records=%-6d %s", r["source"], r["files"], r["records"], status)
    if any(r.get("failed") for r in results):
        raise RuntimeError("at least one source failed; see the log above")


def main():
    parser = argparse.ArgumentParser(description="Home advantage pipeline")
    parser.add_argument("--steps", nargs="+", choices=STEPS, default=STEPS)
    parser.add_argument("--skip-extract", action="store_true", help="use the raw files already saved")
    parser.add_argument("--full-refresh", action="store_true", help="ignore watermarks, download everything")
    args = parser.parse_args()

    log_file = setup_logging()
    steps = [s for s in STEPS if s in args.steps and not (args.skip_extract and s == "extract")]
    started = datetime.now()
    run_id = started.strftime("%Y%m%d-%H%M%S")
    log.info("pipeline %s started: steps=%s, log file=%s", run_id, steps, log_file.name)

    WAREHOUSE_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = None  # opened after extraction: DuckDB lets one process write, and the dashboard reads meanwhile
    stats, status, message = {}, "success", ""
    try:
        for step in steps:
            log.info("--- %s ---", step)
            t0 = time.time()
            if step != "extract" and con is None:
                con = duckdb.connect(str(WAREHOUSE_PATH))
            if step == "extract":
                run_extract(args.full_refresh)
            elif step == "transform":
                stats.update(run_transform(con))
            elif step == "quality":
                stats.update(run_quality(con, run_id))
            elif step == "load":
                stats.update(run_load(con))
            log.info("--- %s done in %.1fs ---", step, time.time() - t0)
    except Exception as exc:
        status, message = "failed", f"{type(exc).__name__}: {exc}"
        log.exception("pipeline FAILED")
    finally:
        ended = datetime.now()
        con = con or duckdb.connect(str(WAREHOUSE_PATH))
        write_run_log(con, {"run_id": run_id, "started_at": started, "ended_at": ended, "status": status,
                            "steps": ",".join(steps), "message": message, **stats})
        con.close()

    log.info("pipeline %s %s in %.1fs | extracted=%s staged=%s loaded=%s quarantined=%s", run_id, status.upper(),
             (ended - started).total_seconds(), stats.get("rows_extracted"), stats.get("rows_staged"),
             stats.get("rows_loaded"), stats.get("rows_quarantined"))
    sys.exit(0 if status == "success" else 1)


if __name__ == "__main__":
    main()
