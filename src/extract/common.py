"""Helpers shared by every extractor.

- one HTTP session with an honest User-Agent
- retries with exponential backoff for network errors, 5xx and rate limits (429)
- a robots.txt check for web pages
- saving responses untouched in data/raw/ (and every version in the R2 archive, see archive.py)
- a manifest that logs every file we save (source, URL, time, record count, hash, archive key)
- watermarks for incremental extraction (data/state/watermarks.json)
"""

import csv
import json
import logging
import time
from datetime import datetime, timezone
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests
from dotenv import load_dotenv

from ..config import DATA_DIR, PROJECT_ROOT, RAW_DIR, STATE_PATH
from . import archive

MANIFEST_PATH = RAW_DIR / "manifest.csv"

# Load API keys from the .env file at the project root (never committed).
load_dotenv(PROJECT_ROOT / ".env")

USER_AGENT = "DSC620-course-project/0.1 (Lebanese American University student project)"

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": USER_AGENT})

log = logging.getLogger(__name__)


# ---------- HTTP ----------

def _seconds_to_wait(response, attempt):
    """How long to wait before retrying: use the server's hint if it gives one."""
    for header in ("Retry-After", "X-RequestCounter-Reset"):
        value = response.headers.get(header)
        if value and value.isdigit():
            return int(value) + 1
    return 2 ** attempt  # exponential backoff: 2, 4, 8, 16 seconds


def http_get(url, max_retries=4, max_wait=300, **kwargs):
    """GET a URL; retry on network errors, server errors (5xx) and rate limits (429)."""
    kwargs.setdefault("timeout", 60)
    for attempt in range(1, max_retries + 1):
        try:
            response = SESSION.get(url, **kwargs)
        except requests.RequestException as exc:
            wait = 2 ** attempt
            log.warning("network error on %s: %s; retry %d/%d in %ds", url, exc, attempt, max_retries, wait)
            time.sleep(wait)
            continue

        if response.status_code == 429 or response.status_code >= 500:
            wait = _seconds_to_wait(response, attempt)
            if wait > max_wait:
                raise RuntimeError(f"Rate limit: would need to wait {wait}s for {url}")
            log.warning("HTTP %d on %s; retry %d/%d in %ds", response.status_code, url, attempt, max_retries, wait)
            time.sleep(wait)
            continue

        response.raise_for_status()  # other 4xx errors (bad key, wrong URL) are not worth retrying
        return response
    raise RuntimeError(f"Giving up on {url} after {max_retries} attempts")


def allowed_by_robots(url):
    """Return True if the site's robots.txt allows our User-Agent to fetch this URL."""
    parts = urlparse(url)
    parser = RobotFileParser()
    parser.parse(http_get(f"{parts.scheme}://{parts.netloc}/robots.txt").text.splitlines())
    return parser.can_fetch(USER_AGENT, url)


# ---------- raw layer ----------

def save_raw(source, filename, content):
    """Save a response exactly as received. Re-running overwrites the same file, never duplicates.

    Every version is also kept in the cloud archive (archive.py, Cloudflare R2) when it is configured,
    so an overwritten file can always be recovered.
    """
    folder = RAW_DIR / source
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename
    path.write_bytes(content)
    archive.archive_file(source, filename, content)
    return path


MANIFEST_COLUMNS = ["extracted_at_utc", "source", "url", "file", "records", "sha256", "archive_key"]


def _upgrade_manifest():
    """Older manifests have no sha256/archive_key columns: add them, empty, to the existing lines."""
    with MANIFEST_PATH.open(newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    if rows and rows[0] != MANIFEST_COLUMNS:
        with MANIFEST_PATH.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(MANIFEST_COLUMNS)
            for row in rows[1:]:
                writer.writerow(row + [""] * (len(MANIFEST_COLUMNS) - len(row)))


def log_manifest(source, url, path, records):
    """Append one line per saved file: when, what, where from, how many records, its content hash
    and where that version is archived in R2 (empty when archiving is off)."""
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    is_new = not MANIFEST_PATH.exists()
    if not is_new:
        _upgrade_manifest()
    digest = archive.sha256(path.read_bytes())
    archived = archive.lookup(source, path.name)
    with MANIFEST_PATH.open("a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if is_new:
            writer.writerow(MANIFEST_COLUMNS)
        writer.writerow([
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            source,
            url,
            str(path.relative_to(DATA_DIR.parent)),
            records,
            digest,
            archived["key"] if archived and archived["sha256"] == digest else "",
        ])


# ---------- watermarks (incremental extraction) ----------

def _read_state():
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {}


def get_watermark(key):
    """Return the saved watermark for this key, or None on the very first run."""
    return _read_state().get(key)


def set_watermark(key, value):
    """Save a watermark. Called only after the data for that key was saved successfully."""
    state = _read_state()
    state[key] = value
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
