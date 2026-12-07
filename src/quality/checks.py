"""Data tests, run on every pipeline run, each with a severity:

- stop       : the pipeline stops before loading (the warehouse keeps its previous, correct state)
- quarantine : the failing rows are set aside in the `quarantine` table with the reason, and not loaded
- warn       : logged and recorded; nothing is removed

Every test is a function that returns the failing rows as a DataFrame with `record_key` and `reason`.
"""

import csv
import glob
import json
import logging
import os
from datetime import date, timedelta
from fnmatch import fnmatchcase

import pandas as pd

from ..config import SEEDS_DIR

log = logging.getLogger(__name__)

ACCEPTED_PATH = SEEDS_DIR / "accepted_issues.csv"

STOP, QUARANTINE, WARN = "stop", "quarantine", "warn"


class QualityStop(Exception):
    """Raised when a test with severity 'stop' fails."""


def expected_matches(league, season):
    """Matches in a complete season: 20 teams play 380, 18 teams play 306 (Ligue 1 has 18 since 2023/24)."""
    if league == "D1" or (league == "F1" and season >= 2023):
        return 306
    return 380


def failures(df, mask, reason, key="match_key"):
    """Rows where `mask` is True, as (record_key, reason, record) rows."""
    bad = df[mask.fillna(True)] if hasattr(mask, "fillna") else df[mask]
    return pd.DataFrame({"record_key": bad[key].astype(str), "reason": reason,
                         "record": bad.apply(lambda r: json.dumps(r.to_dict(), default=str), axis=1)
                         if len(bad) else pd.Series(dtype=str)})


# ---------- the tests (all take the dict of staging tables) ----------

def t01_unique_match_key(t):
    m = t["int_matches"]
    return failures(m, m["match_key"].duplicated(keep=False), "match_key appears more than once")


def t02_not_null(t):
    m = t["int_matches"]
    mask = m["match_date"].isna() | m["home_team_raw"].isna() | m["away_team_raw"].isna()
    return failures(m, mask, "date or team name is missing")


def t03_status_finished(t):
    m = t["int_matches"]
    return failures(m, m["status"] != "FINISHED", "match was not played (status is not FINISHED)")


def t04_result_accepted(t):
    m = t["int_matches"]
    return failures(m, ~m["result"].isin(["H", "D", "A"]), "result is not H, D or A")


def t05_result_consistent(t):
    m = t["int_matches"]
    hg, ag = m["home_goals"], m["away_goals"]
    expected = pd.Series(["H" if h > a else "D" if h == a else "A" if pd.notna(h) and pd.notna(a) else None
                          for h, a in zip(hg, ag)], index=m.index)
    mask = expected.notna() & (m["result"] != expected)
    return failures(m, mask, "result does not agree with the goals")


def t06_value_ranges(t):
    m = t["int_matches"]
    goals_bad = ~m["home_goals"].between(0, 15) | ~m["away_goals"].between(0, 15)
    odds = m[["odds_home", "odds_draw", "odds_away"]]
    odds_bad = (odds.notna() & (odds <= 1)).any(axis=1)
    mask = (goals_bad.fillna(False) & m["home_goals"].notna()) | odds_bad
    return failures(m, mask, "goals outside 0-15 or odds not above 1.0")


def t07_team_mapped(t):
    m = t["int_matches"]
    mask = m["home_team_key"].isna() | m["away_team_key"].isna()
    return failures(m, mask, "team name not found in seeds/team_mapping.csv")


def t08_relationships(t):
    m, teams = t["int_matches"], t["int_teams"]
    known = set(teams["team_key"])
    mask = (m["home_team_key"].notna() & ~m["home_team_key"].isin(known)) | \
           (m["away_team_key"].notna() & ~m["away_team_key"].isin(known))
    return failures(m, mask, "team_key has no row in the team dimension")


def t09_date_in_season(t):
    m = t["int_matches"]
    dates = pd.to_datetime(m["match_date"])
    start = pd.to_datetime(m["season"].astype(str) + "-07-01")
    end = pd.to_datetime((m["season"] + 1).astype(str) + "-08-31")
    mask = (dates < start) | (dates > end)
    return failures(m, mask, "match date is outside its season (July 1 to August 31 of the next year)")


def t10_expected_counts(t):
    m = t["int_matches"]
    current = m["season"].max()
    counts = m[m["season"] < current].groupby(["league_code", "season"]).size().reset_index(name="n")
    counts["expected"] = [expected_matches(l, s) for l, s in zip(counts["league_code"], counts["season"])]
    bad = counts[counts["n"] != counts["expected"]].copy()
    bad["record_key"] = bad["league_code"] + " " + bad["season"].astype(str)
    return pd.DataFrame({"record_key": bad["record_key"],
                         "reason": [f"{n} matches instead of {e}" for n, e in zip(bad["n"], bad["expected"])],
                         "record": "{}"})


def t11_sources_agree(t):
    """The same game in both sources must have the same score and date (within 1 day).

    Severity quarantine: when the sources disagree we cannot tell which one is right, so the match is set
    aside (not loaded) until they agree again; a later run brings it back by itself.
    """
    r, m = t["int_reconciliation"], t["int_matches"]
    disagree = r[r["in_csv"] & ~(r["scores_agree"] & r["dates_agree"])]
    return failures(m, m["match_key"].isin(disagree["csv_match_key"]),
                    "score or date (more than 1 day) differs between the API and the CSV")


def t18_closed_doors_valid(t, leagues=("E0", "D1", "I1", "SP1", "F1")):
    """BR1's table must be usable: known leagues, from <= to, windows inside the COVID years, no overlap."""
    c = t["stg_closed_doors"].copy()
    for col in ["closed_from", "closed_to"]:
        c[col] = pd.to_datetime(c[col]).dt.date
    c["record_key"] = c["league_code"] + " " + c["closed_from"].astype(str)
    c = c.sort_values(["league_code", "closed_from"]).reset_index(drop=True)
    bad = (~c["league_code"].isin(leagues) | (c["closed_from"] > c["closed_to"])
           | (c["closed_from"] < date(2020, 3, 1)) | (c["closed_to"] > date(2022, 6, 30)))
    previous_end = c.groupby("league_code")["closed_to"].shift()
    overlaps = previous_end.notna() & (c["closed_from"] <= previous_end)
    return failures(c, bad | overlaps, "closed-doors window is invalid or overlaps another",
                    key="record_key")


def t12_capacity_range(t):
    teams = t["int_teams"]
    mask = teams["capacity"].notna() & ~teams["capacity"].between(1000, 100000)
    return failures(teams, mask, "stadium capacity outside 1,000-100,000", key="team_key")


def t13_capacity_found(t):
    teams = t["int_teams"]
    mask = teams["in_current_season"] & teams["capacity"].isna()
    return failures(teams, mask, "no stadium capacity found for a current team", key="team_key")


def t14_freshness(t, today=None):
    m = t["int_matches"]
    today = today or date.today()
    newest = pd.to_datetime(m.loc[m["status"] == "FINISHED", "match_date"]).max().date()
    in_season = today.month not in (6, 7)  # June-July: no league football, old data is normal
    stale = in_season and (today - newest) > timedelta(days=10)
    return pd.DataFrame({"record_key": ["newest match"] if stale else [],
                         "reason": [f"newest match is {newest}, more than 10 days ago"] if stale else [],
                         "record": ["{}"] if stale else []})


DISCIPLINE_RANGES = {"fouls": (0, 50), "yellow": (0, 12), "red": (0, 5)}


def t16_discipline_ranges(t):
    """Cards and fouls must be plausible. Severity warn: a wrong card count must not remove a valid result."""
    m = t["int_matches"]
    mask = pd.Series(False, index=m.index)
    for stat, (low, high) in DISCIPLINE_RANGES.items():
        for side in ("home", "away"):
            col = m[f"{side}_{stat}"]
            mask |= (col.notna() & ~col.between(low, high)).fillna(False)
    return failures(m, mask, "fouls outside 0-50, yellow cards outside 0-12 or red cards outside 0-5")


def t17_discipline_complete(t):
    """Matches from the CSV without cards or fouls (the API has none, so only CSV rows are checked)."""
    m = t["int_matches"]
    cols = [f"{side}_{stat}" for stat in DISCIPLINE_RANGES for side in ("home", "away")]
    mask = (m["source"] == "csv") & m[cols].isna().any(axis=1)
    return failures(m, mask, "cards or fouls missing in the CSV")


TESTS = [
    ("T01 unique match_key", "unique", STOP, t01_unique_match_key, "int_matches"),
    ("T02 date and teams not null", "not-null", QUARANTINE, t02_not_null, "int_matches"),
    ("T03 status is FINISHED", "accepted values", QUARANTINE, t03_status_finished, "int_matches"),
    ("T04 result in H/D/A", "accepted values", QUARANTINE, t04_result_accepted, "int_matches"),
    ("T05 result agrees with goals", "consistency", QUARANTINE, t05_result_consistent, "int_matches"),
    ("T06 goals 0-15, odds > 1", "range", QUARANTINE, t06_value_ranges, "int_matches"),
    ("T07 team names mapped", "relationships", QUARANTINE, t07_team_mapped, "int_matches"),
    ("T08 team keys exist in dim_team", "relationships", STOP, t08_relationships, "int_matches"),
    ("T09 date inside its season", "range", QUARANTINE, t09_date_in_season, "int_matches"),
    ("T10 expected matches per season", "row count", WARN, t10_expected_counts, "int_matches"),
    ("T11 API and CSV agree (score, date)", "reconciliation", QUARANTINE, t11_sources_agree, "int_matches"),
    ("T12 capacity 1,000-100,000", "range", QUARANTINE, t12_capacity_range, "int_teams"),
    ("T13 capacity found for current teams", "completeness", WARN, t13_capacity_found, "int_teams"),
    ("T14 data is fresh", "freshness", WARN, t14_freshness, "int_matches"),
    ("T16 cards and fouls in range", "range", WARN, t16_discipline_ranges, "int_matches"),
    ("T17 cards and fouls present", "completeness", WARN, t17_discipline_complete, "int_matches"),
    ("T18 closed-doors table valid", "range", STOP, t18_closed_doors_valid, "stg_closed_doors"),
]
# T15 (rows in = rows loaded + rows quarantined, severity stop) runs in the load step, after loading.


HISTORY = """
CREATE TABLE IF NOT EXISTS data_test_history (
    run_id VARCHAR, test VARCHAR, kind VARCHAR, severity VARCHAR, table_name VARCHAR,
    failed_rows BIGINT, status VARCHAR, example VARCHAR);
ALTER TABLE data_test_history ADD COLUMN IF NOT EXISTS accepted_rows BIGINT;
ALTER TABLE data_test_history ADD COLUMN IF NOT EXISTS new_rows BIGINT;
ALTER TABLE data_test_history ADD COLUMN IF NOT EXISTS review VARCHAR;
ALTER TABLE data_test_history ADD COLUMN IF NOT EXISTS accepted_reason VARCHAR;
ALTER TABLE data_test_history ADD COLUMN IF NOT EXISTS new_keys VARCHAR;
CREATE TABLE IF NOT EXISTS quarantine_history (
    run_id VARCHAR, table_name VARCHAR, record_key VARCHAR, test VARCHAR, reason VARCHAR, record VARCHAR);
"""


# ---------- review: accepted findings vs new ones ----------

def load_accepted(path=ACCEPTED_PATH):
    """seeds/accepted_issues.csv: the findings a person reviewed and accepted, with the reason."""
    if not path.exists():
        return pd.DataFrame(columns=["test", "record_key", "reason"])
    return pd.read_csv(path, dtype=str, comment="#", keep_default_na=False)


def review(test_name, severity, failed, accepted):
    """Split a test's failing rows into accepted ones and new ones.

    Returns (accepted_rows, new_rows, reasons, first_new_row). A stop test is never accepted: it always stops.
    """
    if failed.empty:
        return 0, 0, None, None
    rules = accepted[accepted["test"] == test_name.split()[0]]
    if severity == STOP or rules.empty:
        return 0, len(failed), None, failed.iloc[0]
    matched = failed["record_key"].map(
        lambda key: next((r for p, r in zip(rules["record_key"], rules["reason"]) if fnmatchcase(key, p)), None))
    new = failed[matched.isna()]
    reasons = "; ".join(dict.fromkeys(matched.dropna())) or None
    return int(matched.notna().sum()), len(new), reasons, (new.iloc[0] if len(new) else None)


MAX_KEYS = 50  # the new keys kept per test, so the dashboard can accept them (more: write a pattern by hand)


def new_keys(test_name, severity, failed, accepted):
    """The record keys of the failing rows that are not accepted yet (at most MAX_KEYS)."""
    if failed.empty:
        return []
    rules = accepted[accepted["test"] == test_name.split()[0]]
    keys = list(failed["record_key"].astype(str))
    if severity != STOP:
        keys = [k for k in keys if not any(fnmatchcase(k, p) for p in rules["record_key"])]
    return keys[:MAX_KEYS + 1]


def accept_findings(test_id, keys, reason, path=ACCEPTED_PATH, today=None):
    """Add findings to seeds/accepted_issues.csv (used by the dashboard's Accept button).

    One line per key; keys already listed are skipped. A key is escaped so that it matches only itself.
    Returns the number of lines added. The file is in git: commit it so the daily run uses it too.
    """
    reason = " ".join(str(reason or "").split())
    if not reason:
        raise ValueError("a reason is required to accept a finding")
    listed = set(load_accepted(path).query("test == @test_id")["record_key"])
    lines = [[test_id, glob.escape(k), reason, (today or date.today()).isoformat()]
             for k in dict.fromkeys(keys) if glob.escape(k) not in listed]
    if lines:
        new_file = not path.exists()
        needs_newline = not new_file and not path.read_text(encoding="utf-8").endswith("\n")
        with path.open("a", encoding="utf-8", newline="") as f:
            if new_file:
                f.write("test,record_key,reason,accepted_on\n")
            elif needs_newline:
                f.write("\n")
            csv.writer(f, lineterminator="\n").writerows(lines)
    return len(lines)


def run_quality(con, run_id, accepted=None):
    """Run every test on the staging tables; save results and quarantine; stop if a 'stop' test fails.

    Each finding is also reviewed against seeds/accepted_issues.csv: "accepted" (known, with its reason)
    or "NEW". New findings are logged as warnings and, on GitHub Actions, shown as annotations on the run.
    """
    accepted = load_accepted() if accepted is None else accepted
    tables = {name: con.execute(f"SELECT * FROM staging.{name}").df()
              for name in ["int_matches", "int_teams", "int_reconciliation", "stg_closed_doors"]}
    results, quarantined = [], []
    for name, kind, severity, test, table in TESTS:
        failed = test(tables)
        status = "pass" if failed.empty else ("FAIL" if severity == STOP else severity)
        n_accepted, n_new, reasons, first_new = review(name, severity, failed, accepted)
        keys = new_keys(name, severity, failed, accepted) if n_new else []
        shown = first_new if first_new is not None else (failed.iloc[0] if len(failed) else None)
        results.append({"run_id": run_id, "test": name, "kind": kind, "severity": severity, "table_name": table,
                        "failed_rows": len(failed), "status": status,
                        "example": None if shown is None else f"{shown['record_key']}: {shown['reason']}",
                        "accepted_rows": n_accepted, "new_rows": n_new,
                        "review": "" if failed.empty else ("NEW" if n_new else "accepted"),
                        "accepted_reason": reasons,
                        "new_keys": json.dumps(keys) if keys else None})
        if failed.empty:
            log.info("%-38s %-10s pass", name, severity)
        elif n_new == 0:
            log.info("%-38s %-10s %s, accepted (%d rows: %s)", name, severity, status, len(failed), reasons)
        else:
            log.warning("%-38s %-10s %s, NEW (%d new of %d rows: %s)", name, severity, status, n_new,
                        len(failed), first_new["reason"])
            if os.getenv("GITHUB_ACTIONS"):  # an annotation on the run page on GitHub
                print(f"::warning title=New data issue ({name.split()[0]})::{n_new} new rows, "
                      f"e.g. {first_new['record_key']}: {first_new['reason']}", flush=True)
        if severity == QUARANTINE and not failed.empty:
            quarantined.append(failed.assign(run_id=run_id, test=name, table_name=table))

    results = pd.DataFrame(results)
    columns = ["run_id", "table_name", "record_key", "test", "reason", "record"]
    quarantine = (pd.concat(quarantined, ignore_index=True)[columns] if quarantined
                  else pd.DataFrame(columns=columns))
    con.register("results_df", results)
    con.register("quarantine_df", quarantine)
    con.execute("CREATE OR REPLACE TABLE data_test_results AS SELECT * FROM results_df")
    con.execute("CREATE OR REPLACE TABLE quarantine AS SELECT * FROM quarantine_df")  # rows set aside by this run
    # History for the dashboard (one block per run, like etl_run_log): the two tables above hold only the
    # last run, which the load step uses; these keep every run so any past run can be inspected.
    con.execute(HISTORY)
    con.execute("INSERT INTO data_test_history BY NAME SELECT * FROM results_df")
    con.execute("INSERT INTO quarantine_history BY NAME SELECT * FROM quarantine_df")
    con.unregister("results_df")
    con.unregister("quarantine_df")

    n_quarantined = quarantine.loc[quarantine["table_name"] == "int_matches", "record_key"].nunique()
    log.info("quality: %d tests, %d passed, %d accepted, %d with new findings, %d matches quarantined",
             len(results), (results["status"] == "pass").sum(), (results["review"] == "accepted").sum(),
             (results["review"] == "NEW").sum(), n_quarantined)
    failed_stops = results[results["status"] == "FAIL"]
    if not failed_stops.empty:
        raise QualityStop("stop-level test failed: " + ", ".join(failed_stops["test"]))
    return {"rows_quarantined": int(n_quarantined)}
