"""Source 2 (API): current-season matches and teams from the football-data.org API v4.

Free plan: needs a key (X-Auth-Token header), allows 10 requests per minute,
and only serves the current season (past seasons return 403).
Docs: https://docs.football-data.org/general/v4/index.html

Incremental extraction:
- the watermark is the date of the last successful extraction, saved per league;
- the first run (no watermark) pulls the whole current season;
- later runs ask only for matches dated from (watermark - OVERLAP_DAYS) to (today + LOOKAHEAD_DAYS):
  the overlap re-reads recent matches whose score or status may have been corrected,
  the look-ahead catches matches that were rescheduled in the coming weeks;
- every match has a stable id and a lastUpdated time, so staging keeps the newest version
  of each match: a re-run updates rows, it never duplicates them.
"""

import logging
import os
import time
from datetime import date, timedelta

from .common import get_watermark, http_get, log_manifest, save_raw, set_watermark

SOURCE = "football_data_org"
API = "https://api.football-data.org/v4"
COMPETITIONS = ["PL", "BL1", "SA", "PD", "FL1"]  # the top 5 leagues
OVERLAP_DAYS = 3
LOOKAHEAD_DAYS = 14
SECONDS_BETWEEN_CALLS = 6.5  # 10 calls per minute at most

log = logging.getLogger(__name__)


def incremental_window(watermark, today):
    """Return (date_from, date_to) for an incremental pull, or None for a full first pull."""
    if watermark is None:
        return None
    date_from = date.fromisoformat(watermark) - timedelta(days=OVERLAP_DAYS)
    date_to = today + timedelta(days=LOOKAHEAD_DAYS)
    return date_from, date_to


def _call(url, key, params=None):
    """One API call, then a pause so we never exceed the rate limit."""
    response = http_get(url, headers={"X-Auth-Token": key}, params=params)
    time.sleep(SECONDS_BETWEEN_CALLS)
    return response


def extract(full_refresh=False, today=None):
    key = os.getenv("FOOTBALL_DATA_ORG_KEY")
    if not key:
        raise RuntimeError("FOOTBALL_DATA_ORG_KEY is missing from .env (free key: football-data.org)")
    today = today or date.today()
    total_matches, files = 0, 0

    for code in COMPETITIONS:
        # Teams (names, short names, stadium) are small: refresh them on every run.
        url = f"{API}/competitions/{code}/teams"
        response = _call(url, key)
        teams = response.json()["teams"]
        path = save_raw(SOURCE, f"{code}__teams.json", response.content)
        log_manifest(SOURCE, url, path, len(teams))
        files += 1

        # Matches: full season on the first run, a date window afterwards.
        watermark_key = f"{SOURCE}:{code}"
        window = None if full_refresh else incremental_window(get_watermark(watermark_key), today)
        url = f"{API}/competitions/{code}/matches"
        if window is None:
            params, filename = None, f"{code}__matches__full.json"
        else:
            date_from, date_to = window
            params = {"dateFrom": date_from.isoformat(), "dateTo": date_to.isoformat()}
            filename = f"{code}__matches__{date_from}_{date_to}.json"

        response = _call(url, key, params)
        matches = response.json()["matches"]
        path = save_raw(SOURCE, filename, response.content)
        log_manifest(SOURCE, response.url, path, len(matches))
        set_watermark(watermark_key, today.isoformat())  # only after the data is safely saved
        files += 1
        total_matches += len(matches)
        log.info("api %-4s %3d teams, %4d matches (%s) -> %s",
                 code, len(teams), len(matches), "full season" if window is None else "incremental", filename)

    return {"source": SOURCE, "files": files, "records": total_matches}
