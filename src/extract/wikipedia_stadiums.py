"""Source 3 (web page): football stadium tables (capacity, city, home team) from Wikipedia.

Politeness: we check robots.txt, send an honest User-Agent, wait between pages,
and re-download a page only if our saved copy is older than REFRESH_DAYS
(stadium lists change rarely, so there is no reason to load Wikipedia's servers every day).
"""

import io
import logging
import time
from datetime import datetime

import pandas as pd

from .common import RAW_DIR, allowed_by_robots, http_get, log_manifest, save_raw

SOURCE = "wikipedia_stadiums"
URL_TEMPLATE = "https://en.wikipedia.org/wiki/List_of_football_stadiums_in_{country}"
COUNTRIES = ["England", "Germany", "Italy", "Spain", "France"]
REFRESH_DAYS = 7

log = logging.getLogger(__name__)


def is_fresh(path, max_age_days=REFRESH_DAYS):
    """True if the saved file exists and is younger than max_age_days."""
    if not path.exists():
        return False
    age = datetime.now() - datetime.fromtimestamp(path.stat().st_mtime)
    return age.days < max_age_days


def extract(full_refresh=False, today=None):
    downloaded, skipped, rows_total = 0, 0, 0
    for country in COUNTRIES:
        filename = f"{country}.html"
        if not full_refresh and is_fresh(RAW_DIR / SOURCE / filename):
            skipped += 1
            continue

        url = URL_TEMPLATE.format(country=country)
        if not allowed_by_robots(url):
            log.warning("robots.txt forbids %s; skipped", url)
            continue

        response = http_get(url)
        path = save_raw(SOURCE, filename, response.content)
        # Count rows of the tables that have a capacity column (the ones staging will use).
        rows = sum(len(t) for t in pd.read_html(io.StringIO(response.text), match="Capacity"))
        log_manifest(SOURCE, url, path, rows)
        log.info("wikipedia %-8s %4d stadium rows -> %s", country, rows, filename)
        downloaded += 1
        rows_total += rows
        time.sleep(2)  # politeness: wait between pages

    log.info("wikipedia: %d pages downloaded, %d still fresh (< %d days)", downloaded, skipped, REFRESH_DAYS)
    return {"source": SOURCE, "files": downloaded, "records": rows_total, "skipped": skipped}
