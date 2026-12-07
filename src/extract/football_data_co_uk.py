"""Source 1 (file): match results, statistics and betting odds from football-data.co.uk.

One CSV per league and season, e.g. https://www.football-data.co.uk/mmz4281/2627/E0.csv
(season "2627" = 2026/27). The current season's file is updated about twice a week.

Extraction strategy:
- finished seasons never change, so each one is downloaded only once;
- the current season is downloaded again on every run and replaces the previous copy.
Terms: free for private, non-commercial use (not for commercial or AI-training products).
"""

import csv
import io
import logging
import time
from datetime import date

from .common import RAW_DIR, allowed_by_robots, http_get, log_manifest, save_raw

SOURCE = "football_data_co_uk"
URL_TEMPLATE = "https://www.football-data.co.uk/mmz4281/{season}/{league}.csv"

LEAGUES = {
    "E0": "Premier League",
    "D1": "Bundesliga",
    "I1": "Serie A",
    "SP1": "La Liga",
    "F1": "Ligue 1",
}
FIRST_SEASON = 2005  # 2005/06

log = logging.getLogger(__name__)


def season_start_year(day):
    """A football season starts on July 1: 2020-08-15 -> 2020, 2021-03-01 -> 2020."""
    return day.year if day.month >= 7 else day.year - 1


def season_code(start_year):
    """2005 -> '0506', 2026 -> '2627' (the code used in the file URLs)."""
    return f"{start_year % 100:02d}{(start_year + 1) % 100:02d}"


def decode(content):
    """Recent files are UTF-8 (sometimes with a BOM); some old files are Latin-1."""
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("latin-1")


def count_matches(content):
    """Count data rows; old files end with empty lines of commas, so only rows with a date count."""
    return sum(1 for row in csv.DictReader(io.StringIO(decode(content))) if row.get("Date"))


def extract(full_refresh=False, today=None):
    """Download every league-season file that is new or may have changed. Returns a summary."""
    current = season_start_year(today or date.today())
    downloaded, skipped, matches = 0, 0, 0
 
    for start_year in range(FIRST_SEASON, current + 1):
        season = season_code(start_year)
        for league in LEAGUES:
            filename = f"{season}_{league}.csv"
            finished = start_year < current
            if finished and (RAW_DIR / SOURCE / filename).exists() and not full_refresh:
                skipped += 1  # a finished season never changes: we already have it
                continue

            url = URL_TEMPLATE.format(season=season, league=league)
            if not allowed_by_robots(url):
                log.warning("robots.txt forbids %s; skipped", url)
                continue

            response = http_get(url)
            path = save_raw(SOURCE, filename, response.content)
            n = count_matches(response.content)
            log_manifest(SOURCE, url, path, n)
            log.info("co.uk %s %-15s %4d matches -> %s", season, LEAGUES[league], n, filename)
            downloaded += 1
            matches += n
            time.sleep(1)  # politeness: at most one request per second

    log.info("co.uk: %d files downloaded (%d matches), %d finished-season files already present",
             downloaded, matches, skipped)
    return {"source": SOURCE, "files": downloaded, "records": matches, "skipped": skipped}
