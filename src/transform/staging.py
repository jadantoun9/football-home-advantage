"""Staging: one clean table per source, built only from the raw files.

Every staging function does the same steps (from the course):
rename columns, cast types, standardise values, turn placeholders into missing values,
remove duplicates, and report how many rows came in and went out.
Nothing is silently deleted: rows that cannot be cleaned are kept and checked by the data tests.
"""

import io
import json
import logging
import re
import unicodedata
from datetime import datetime

import pandas as pd

from ..config import RAW_DIR, SEEDS_DIR
from . import rules

log = logging.getLogger(__name__)

PLACEHOLDERS = {"", "-", "nan", "NaN", "None", "null"}

# Match statistics kept from the CSV files (co.uk column -> our name). Missing stays missing, never 0:
# Ligue 1 has no fouls in 2005/06 and 2006/07, and API-only matches have no statistics at all.
MATCH_STATS = {
    "HS": "home_shots", "AS": "away_shots", "HST": "home_shots_on_target", "AST": "away_shots_on_target",
    "HF": "home_fouls", "AF": "away_fouls", "HY": "home_yellow", "AY": "away_yellow",
    "HR": "home_red", "AR": "away_red",
}
INT_COLUMNS = ["home_goals", "away_goals", *MATCH_STATS.values()]
API_TO_COUK = {"PL": "E0", "BL1": "D1", "SA": "I1", "PD": "SP1", "FL1": "F1"}


# ---------- cleaning helpers (unit-tested) ----------

def parse_match_date(text):
    """co.uk uses dd/mm/yy until 2017/18 and dd/mm/yyyy after: accept both. Returns a date or None."""
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except (ValueError, AttributeError):
            continue
    return None


def strip_footnotes(text):
    """'London Stadium[n 1]' -> 'London Stadium'; '62,652[1] (105,000 expected)[2]' keeps the text part."""
    return re.sub(r"\[[^\]]*\]", "", str(text)).strip()


def parse_capacity(text):
    """'90,000[2]' -> 90000; '62,652[1] (105,000 expected)[2]' -> 62652 (the first number). None if no number."""
    match = re.search(r"\d[\d,.  ]*", strip_footnotes(text))
    if not match:
        return None
    digits = re.sub(r"\D", "", match.group())
    return int(digits) if digits else None


def normalise_name(text):
    """Make names comparable across sources: no accents, no brackets, lower case, single spaces.

    'Allianz Arena (Munich Football Arena)' -> 'allianz arena'; 'Stade Vélodrome' -> 'stade velodrome'
    """
    text = strip_footnotes(text)
    text = re.sub(r"\([^)]*\)", " ", text)  # drop text in brackets (former names, translations)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9]+", " ", text.lower())
    return " ".join(text.split())


def to_missing(value):
    """Turn placeholder strings ('', '-', 'nan') into a real missing value (None)."""
    if value is None:
        return None
    text = str(value).strip()
    return None if text in PLACEHOLDERS else text


def to_int(value):
    value = to_missing(value)
    try:
        return int(float(value)) if value is not None else None
    except ValueError:
        return None


# ---------- source 1: football-data.co.uk ----------

def stg_matches_history(raw_dir=RAW_DIR):
    """One row per match from every CSV file, with standard names and types."""
    records, rows_in, empty_rows = [], 0, 0
    for path in sorted((raw_dir / "football_data_co_uk").glob("*.csv")):
        season_code, league = path.stem.split("_")
        content = path.read_bytes()
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("latin-1")
        raw = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
        rows_in += len(raw)
        for row in raw.to_dict("records"):
            if to_missing(row.get("Date")) is None:
                empty_rows += 1  # trailing lines of commas at the end of old files: not matches
                continue
            match_date = parse_match_date(row["Date"])
            odds_h, odds_d, odds_a, odds_label = rules.pick_odds(row)  # BR3
            records.append({
                "league_code": league,
                "match_date": match_date,
                "home_team_raw": to_missing(row.get("HomeTeam")),
                "away_team_raw": to_missing(row.get("AwayTeam")),
                "home_goals": to_int(row.get("FTHG")),
                "away_goals": to_int(row.get("FTAG")),
                "result": to_missing(row.get("FTR")),
                **{name: to_int(row.get(col)) for col, name in MATCH_STATS.items()},
                "odds_home": odds_h, "odds_draw": odds_d, "odds_away": odds_a, "odds_source": odds_label,
                "file_season": season_code,
                "season": 2000 + int(season_code[:2]),  # the season is the file's season (see rules.BR5)
                "source_file": path.name,
            })

    df = pd.DataFrame(records)
    df["match_key"] = (df["league_code"] + "|" + df["match_date"].astype(str) + "|"
                       + df["home_team_raw"].fillna("?") + "|" + df["away_team_raw"].fillna("?"))
    before = len(df)
    df = df.drop_duplicates(subset=["match_key"], keep="last")
    for col in INT_COLUMNS:
        df[col] = df[col].astype("Int64")
    log.info("stg_matches_history: %d rows read, %d empty rows skipped, %d duplicates removed, %d rows out",
             rows_in, empty_rows, before - len(df), len(df))
    return df.reset_index(drop=True), {"rows_in": rows_in, "empty_rows": empty_rows,
                                       "duplicates": before - len(df), "rows_out": len(df)}


# ---------- source 2: football-data.org API ----------

def stg_matches_live(raw_dir=RAW_DIR):
    """Every match seen in any API file; keeps the newest version of each match id (update, not duplicate)."""
    records = []
    for path in sorted((raw_dir / "football_data_org").glob("*__matches__*.json")):
        competition = path.stem.split("__")[0]
        for m in json.loads(path.read_text(encoding="utf-8"))["matches"]:
            kickoff = pd.Timestamp(m["utcDate"])
            records.append({
                "api_match_id": m["id"],
                "league_code": API_TO_COUK[competition],
                "match_date": kickoff.date(),
                "kickoff_utc": kickoff.tz_localize(None),
                "status": m["status"],
                "season": int(m["season"]["startDate"][:4]),  # the API states the season of each match
                "matchday": m.get("matchday"),
                "home_team_api": m["homeTeam"]["name"],
                "away_team_api": m["awayTeam"]["name"],
                "home_goals": m["score"]["fullTime"]["home"],
                "away_goals": m["score"]["fullTime"]["away"],
                "last_updated": pd.Timestamp(m["lastUpdated"]).tz_localize(None),
                "source_file": path.name,
            })
    df = pd.DataFrame(records)
    rows_in = len(df)
    df = (df.sort_values(["api_match_id", "last_updated", "source_file"])
            .drop_duplicates(subset=["api_match_id"], keep="last"))  # newest version of each match wins
    df["home_goals"] = df["home_goals"].astype("Int64")
    df["away_goals"] = df["away_goals"].astype("Int64")
    log.info("stg_matches_live: %d match records in %d files, %d distinct matches kept (newest version)",
             rows_in, df["source_file"].nunique(), len(df))
    return df.reset_index(drop=True), {"rows_in": rows_in, "duplicates": rows_in - len(df), "rows_out": len(df)}


def stg_teams(raw_dir=RAW_DIR):
    """Teams of the current season with their stadium (venue), from the API."""
    records = []
    for path in sorted((raw_dir / "football_data_org").glob("*__teams.json")):
        competition = path.stem.split("__")[0]
        for t in json.loads(path.read_text(encoding="utf-8"))["teams"]:
            records.append({
                "api_team_id": t["id"],
                "league_code": API_TO_COUK[competition],
                "api_name": t["name"],
                "api_short_name": t["shortName"],
                "tla": t.get("tla"),
                "venue": to_missing(t.get("venue")),
                "founded": t.get("founded"),
            })
    df = pd.DataFrame(records).drop_duplicates(subset=["api_team_id"])
    log.info("stg_teams: %d teams", len(df))
    return df.reset_index(drop=True), {"rows_in": len(records), "rows_out": len(df)}


# ---------- source 3: Wikipedia ----------

def stg_stadiums(raw_dir=RAW_DIR):
    """Stadium rows from every table with a capacity column, cleaned; duplicate rows removed."""
    frames = []
    for path in sorted((raw_dir / "wikipedia_stadiums").glob("*.html")):
        tables = pd.read_html(io.StringIO(path.read_text(encoding="utf-8")), match="Capacity")
        for t in tables:
            t.columns = [str(c) for c in t.columns]
            team_col = next((c for c in t.columns if c.startswith("Home team")), None)
            frames.append(pd.DataFrame({
                "country": path.stem,
                "stadium_raw": t["Stadium"],
                "capacity_raw": t["Capacity"],
                "city_raw": t["City"] if "City" in t else None,
                "home_team_raw": t[team_col] if team_col else None,
            }))
    df = pd.concat(frames, ignore_index=True)
    rows_in = len(df)
    df["stadium"] = df["stadium_raw"].map(lambda v: strip_footnotes(v) if to_missing(v) else None)
    df["capacity"] = df["capacity_raw"].map(lambda v: parse_capacity(v) if to_missing(v) else None).astype("Int64")
    df["city"] = df["city_raw"].map(lambda v: strip_footnotes(v) if to_missing(v) else None)
    df["home_team"] = df["home_team_raw"].map(lambda v: strip_footnotes(v) if to_missing(v) else None)
    df["stadium_norm"] = df["stadium"].map(lambda v: normalise_name(v) if v else None)
    df = df.drop(columns=["stadium_raw", "city_raw", "home_team_raw"])
    df["capacity_raw"] = df["capacity_raw"].astype(str)
    df = df.drop_duplicates(subset=["country", "stadium", "home_team"])
    log.info("stg_stadiums: %d rows read from %d pages, %d duplicate rows removed, %d rows out",
             rows_in, df["country"].nunique(), rows_in - len(df), len(df))
    return df.reset_index(drop=True), {"rows_in": rows_in, "duplicates": rows_in - len(df), "rows_out": len(df)}


# ---------- seeds: small hand-checked files ----------

def stg_stadium_aliases(seeds_dir=SEEDS_DIR):
    """API venue name -> the name Wikipedia uses for the same stadium (sponsor names, renamings)."""
    return pd.read_csv(seeds_dir / "stadium_aliases.csv", dtype=str)

def stg_closed_doors(seeds_dir=SEEDS_DIR):
    """BR1. The closed-doors windows per league and season (lines starting with # are documentation)."""
    df = pd.read_csv(seeds_dir / "closed_doors.csv", dtype=str, comment="#")
    for col in ["closed_from", "closed_to"]:
        df[col] = pd.to_datetime(df[col], format="%Y-%m-%d").dt.date
    log.info("stg_closed_doors: %d windows for %d leagues", len(df), df["league_code"].nunique())
    return df


def stg_team_mapping(seeds_dir=SEEDS_DIR):
    df = pd.read_csv(seeds_dir / "team_mapping.csv", dtype=str, keep_default_na=False)
    df = df.map(to_missing)
    df["team_key"] = df["league_code"] + ":" + df["couk_name"]  # stable natural key, the same on every run
    log.info("stg_team_mapping: %d teams (%d linked to the API)", len(df), df["api_name"].notna().sum())
    return df, {"rows_in": len(df), "rows_out": len(df)}
