"""Cloud archive of the raw layer: every version of every raw file, in Cloudflare R2.

data/raw/ keeps only the latest copy of each file (a re-run overwrites it), so the server stays small.
Every version a source sends is also uploaded to R2 under a dated key that is never overwritten:

    raw/<source>/<UTC time of the download>/<file name>
    raw/wikipedia_stadiums/2026-11-23T060012Z/England.html

- A file is uploaded only when its content changed since its last upload (its sha256 is kept in
  data/state/archive.json), so the files that do not change cost nothing.
- The archive is a backup: if R2 cannot be reached, the run logs a warning and goes on, and the next
  run uploads the file again.
- It is switched on only when the four R2_* settings are present (.env locally, repository secrets on
  GitHub). Without them (tests, CI, a fresh clone) nothing is uploaded.

R2 speaks the S3 API, so the upload uses boto3 with R2's endpoint.

The same bucket also carries the result of the daily GitHub run, for the dashboard (python dashboard/app.py
--remote): after each run the workflow publishes the warehouse (one copy, replaced each time, at
warehouse/warehouse.duckdb) and that run's log file (logs/<GitHub run id>__pipeline_<day>.log).

Commands:
    python -m src.extract.archive publish
        uploads data/warehouse.duckdb and logs/*.log (the daily workflow runs it; does nothing without R2)
    python -m src.extract.archive fetch --to data/remote
        downloads the published warehouse and logs (the dashboard's --remote mode does it by itself)
    python -m src.extract.archive upload-existing
        uploads the raw files already on disk (once, after setting up the bucket)
    python -m src.extract.archive restore --date 2026-11-20 --to /tmp/snapshot
        rebuilds data/raw as it was at the end of that day (UTC) in a separate folder; then
        HOME_ADVANTAGE_DATA_DIR=/tmp/snapshot python run_pipeline.py --skip-extract
        rebuilds the warehouse of that day there, without touching the live data
"""

import argparse
import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from ..config import DATA_DIR, LOG_DIR, PROJECT_ROOT, RAW_DIR, WAREHOUSE_PATH

STATE_PATH = DATA_DIR / "state" / "archive.json"  # last archived version of each file
SETTINGS = ["R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"]
PREFIX = "raw/"
STAMP_FORMAT = "%Y-%m-%dT%H%M%SZ"  # sorts in time order as text
WAREHOUSE_KEY = "warehouse/warehouse.duckdb"  # the latest published warehouse (replaced by every run)
LOGS_PREFIX = "logs/"

log = logging.getLogger(__name__)
_client = None


def settings():
    """The R2 settings, or None when any of them is missing (then archiving is off)."""
    values = {name: os.getenv(name, "").strip() for name in SETTINGS}
    return values if all(values.values()) else None


def get_client(cfg):
    """One boto3 S3 client pointed at R2 (imported only when archiving is on)."""
    global _client
    if _client is None:
        import boto3
        _client = boto3.client(
            "s3",
            endpoint_url=f"https://{cfg['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
            aws_access_key_id=cfg["R2_ACCESS_KEY_ID"],
            aws_secret_access_key=cfg["R2_SECRET_ACCESS_KEY"],
            region_name="auto",
        )
    return _client


def sha256(content):
    return hashlib.sha256(content).hexdigest()


def archive_key(source, filename, when):
    return f"{PREFIX}{source}/{when.astimezone(timezone.utc).strftime(STAMP_FORMAT)}/{filename}"


def _read_state():
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {}


def _write_state(state):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def lookup(source, filename):
    """The last archived version of a file: {"sha256": ..., "key": ...}, or None."""
    return _read_state().get(f"{source}/{filename}")


def archive_file(source, filename, content, now=None, client=None):
    """Upload this version of a raw file to R2 unless it is already there. Returns its R2 key, or None
    when archiving is off or the upload failed (the run goes on either way)."""
    digest = sha256(content)
    state = _read_state()
    name = f"{source}/{filename}"
    if state.get(name, {}).get("sha256") == digest:
        return state[name]["key"]  # same content as the last upload: nothing to do

    cfg = settings()
    if cfg is None:
        return None
    key = archive_key(source, filename, now or datetime.now(timezone.utc))
    try:
        (client or get_client(cfg)).put_object(Bucket=cfg["R2_BUCKET"], Key=key, Body=content,
                                               Metadata={"sha256": digest})
    except Exception as exc:  # a backup must never break the pipeline
        log.warning("R2 archive: upload of %s failed (%s); it will be retried on the next run", name, exc)
        return None
    state[name] = {"sha256": digest, "key": key}
    _write_state(state)
    log.info("R2 archive: %s -> %s", name, key)
    return key


def upload_existing(raw_dir=RAW_DIR, client=None):
    """Archive the raw files already on disk, dated by their file time. Safe to run again."""
    uploaded = 0
    for path in sorted(raw_dir.glob("*/*")):
        if path.is_file():
            when = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            before = lookup(path.parent.name, path.name)
            key = archive_file(path.parent.name, path.name, path.read_bytes(), now=when, client=client)
            uploaded += key is not None and (before is None or before["key"] != key)
    log.info("R2 archive: %d files uploaded", uploaded)
    return uploaded


def restore(day, target_dir, client=None):
    """Write into target_dir/raw/ the latest archived version of every file at the end of `day` (UTC)."""
    target_dir = Path(target_dir).resolve()
    if target_dir == DATA_DIR.resolve():
        raise ValueError("restore into a separate folder, never into the live data folder")
    cfg = settings()
    if cfg is None and client is None:
        raise RuntimeError(f"R2 is not configured: set {', '.join(SETTINGS)} in .env")
    bucket = cfg["R2_BUCKET"] if cfg else None
    client = client or get_client(cfg)

    cutoff = f"{day}T235959Z"
    latest = {}  # (source, filename) -> key of the newest version on or before the cutoff
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=PREFIX):
        for obj in page.get("Contents", []):
            parts = obj["Key"][len(PREFIX):].split("/")
            if len(parts) != 3:
                continue
            source, stamp, filename = parts
            if stamp <= cutoff and obj["Key"] > latest.get((source, filename), ""):
                latest[(source, filename)] = obj["Key"]

    for (source, filename), key in sorted(latest.items()):
        path = target_dir / "raw" / source / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(client.get_object(Bucket=bucket, Key=key)["Body"].read())
    log.info("R2 archive: restored %d files as of %s into %s", len(latest), day, target_dir / "raw")
    return len(latest)


def publish(warehouse_path=WAREHOUSE_PATH, log_dir=LOG_DIR, client=None, tag=None):
    """Upload the warehouse and the log files, so the dashboard can show runs made elsewhere (GitHub).
    Returns False, and does nothing, when R2 is not configured."""
    cfg = settings()
    if cfg is None and client is None:
        log.info("R2 is not configured: the warehouse is not published")
        return False
    bucket = cfg["R2_BUCKET"] if cfg else None
    client = client or get_client(cfg)
    now = datetime.now(timezone.utc)
    client.put_object(Bucket=bucket, Key=WAREHOUSE_KEY, Body=Path(warehouse_path).read_bytes(),
                      Metadata={"published_at": now.strftime(STAMP_FORMAT)})
    tag = tag or os.getenv("GITHUB_RUN_ID") or now.strftime(STAMP_FORMAT)
    logs = sorted(Path(log_dir).glob("*.log"))
    for path in logs:
        client.put_object(Bucket=bucket, Key=f"{LOGS_PREFIX}{tag}__{path.name}", Body=path.read_bytes())
    log.info("R2: published %s and %d log file(s)", WAREHOUSE_KEY, len(logs))
    return True


def fetch(target_dir, client=None, known_etag=None):
    """Download the published warehouse into target_dir (only if it changed since `known_etag`) and the
    log files not downloaded yet. Returns the warehouse's ETag, to pass back on the next call."""
    cfg = settings()
    if cfg is None and client is None:
        raise RuntimeError(f"R2 is not configured: set {', '.join(SETTINGS)} in .env")
    bucket = cfg["R2_BUCKET"] if cfg else None
    client = client or get_client(cfg)
    target_dir = Path(target_dir)
    (target_dir / "logs").mkdir(parents=True, exist_ok=True)

    etag = client.head_object(Bucket=bucket, Key=WAREHOUSE_KEY)["ETag"]
    if etag != known_etag:
        part = target_dir / "warehouse.duckdb.part"
        part.write_bytes(client.get_object(Bucket=bucket, Key=WAREHOUSE_KEY)["Body"].read())
        os.replace(part, target_dir / "warehouse.duckdb")  # atomic: a reader never sees half a file
        log.info("R2: downloaded the published warehouse into %s", target_dir)
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=LOGS_PREFIX):
        for obj in page.get("Contents", []):
            path = target_dir / "logs" / obj["Key"][len(LOGS_PREFIX):]
            if not path.exists():
                path.write_bytes(client.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read())
    return etag


def main():
    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s")

    parser = argparse.ArgumentParser(description="Cloud archive of the raw layer (Cloudflare R2)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("upload-existing", help="upload the raw files already on disk")
    commands.add_parser("publish", help="upload the warehouse and the logs (for the dashboard's --remote mode)")
    fetch_cmd = commands.add_parser("fetch", help="download the published warehouse and logs")
    fetch_cmd.add_argument("--to", default=str(DATA_DIR / "remote"), help="folder to download into")
    restore_cmd = commands.add_parser("restore", help="rebuild data/raw as it was on a day, in another folder")
    restore_cmd.add_argument("--date", required=True, help="YYYY-MM-DD (UTC)")
    restore_cmd.add_argument("--to", required=True, help="an empty folder, not the live data folder")
    args = parser.parse_args()

    if args.command == "publish":  # part of the daily workflow: without R2 it simply does nothing
        publish()
        return
    if settings() is None:
        parser.error(f"R2 is not configured: set {', '.join(SETTINGS)} in .env")
    if args.command == "upload-existing":
        upload_existing()
    elif args.command == "fetch":
        fetch(args.to)
    else:
        datetime.strptime(args.date, "%Y-%m-%d")  # fails early on a wrong date format
        restore(args.date, args.to)


if __name__ == "__main__":
    main()
