"""Joins and business rules: from the staging tables to the tables the warehouse is built from.

Joins (each one logs the row count before and after, which must not change):
  J1  history matches  x team mapping   (co.uk names  -> team_key), home and away
  J2  live matches     x team mapping   (API names    -> team_key), then live x history on the same match
  J3  teams            x stadiums       (API venue or team name -> Wikipedia capacity)
"""

import logging

import pandas as pd

from . import rules
from .staging import INT_COLUMNS, MATCH_STATS, normalise_name

log = logging.getLogger(__name__)


def check_count(name, before, after):
    """A left join must keep exactly one row per left row: anything else means a duplicated key."""
    log.info("%s: %d rows before, %d after", name, before, after)
    if before != after:
        raise RuntimeError(f"{name} changed the row count ({before} -> {after}): duplicate keys on the right side")


def add_team_keys(matches, mapping, home_col, away_col, mapping_col, join_name):
    """J1/J2: replace the source's team names by our team_key, for the home and the away team."""
    lookup = mapping.dropna(subset=[mapping_col])[["league_code", mapping_col, "team_key"]]
    before = len(matches)
    out = matches.merge(lookup.rename(columns={mapping_col: home_col, "team_key": "home_team_key"}),
                        on=["league_code", home_col], how="left")
    out = out.merge(lookup.rename(columns={mapping_col: away_col, "team_key": "away_team_key"}),
                    on=["league_code", away_col], how="left")
    check_count(join_name, before, len(out))
    return out


def apply_match_rules(df, windows):
    """BR1, BR2, BR4, BR5 on a table of matches (one row per match). `windows`: rules.closed_doors_windows()."""
    df = df.copy()
    df["season_label"] = df["season"].map(rules.season_label)
    df["crowd_period"] = [rules.crowd_period(d, lg, windows) if pd.notna(d) else None   # BR1
                          for d, lg in zip(df["match_date"], df["league_code"])]
    played = df["home_goals"].notna() & df["away_goals"].notna()
    df["home_points"] = pd.array([rules.points(h, a) if p else None                    # BR4
                                  for h, a, p in zip(df["home_goals"], df["away_goals"], played)], dtype="Int64")
    df["away_points"] = pd.array([rules.points(a, h) if p else None
                                  for h, a, p in zip(df["home_goals"], df["away_goals"], played)], dtype="Int64")
    def as_float(v):  # pandas' missing value (pd.NA) cannot be compared: hand None to the rule instead
        return None if pd.isna(v) else float(v)

    probs = [rules.fair_probabilities(as_float(h), as_float(d), as_float(a))           # BR2
             for h, d, a in zip(df["odds_home"], df["odds_draw"], df["odds_away"])]
    df["prob_home"] = [p[0] if p else None for p in probs]
    df["prob_draw"] = [p[1] if p else None for p in probs]
    df["prob_away"] = [p[2] if p else None for p in probs]
    df["bookmaker_margin"] = [p[3] if p else None for p in probs]
    for col in ["prob_home", "prob_draw", "prob_away", "bookmaker_margin"]:
        df[col] = df[col].astype("Float64")
    return df


def build_matches(history, live, mapping, closed_doors):
    """The candidate rows for the fact table, and the reconciliation between the two match sources.

    The CSV is the reference for every match it has: for the current season, an API match is used only
    while the CSV does not have it yet, so the same game is never counted twice.
    """
    # J1: CSV matches get team keys
    hist = add_team_keys(history, mapping, "home_team_raw", "away_team_raw", "couk_name", "J1 history x mapping")
    hist["source"] = "csv"
    hist["status"] = "FINISHED"

    # J2: API matches get team keys
    live = live.rename(columns={"home_team_api": "home_team_raw", "away_team_api": "away_team_raw"})
    live = add_team_keys(live, mapping, "home_team_raw", "away_team_raw", "api_name", "J2 live x mapping")

    # Reconciliation: the same game in both sources, matched on its teams (league, season, home, away).
    # Each pairing happens once per season, so this key is unique. The dates are then checked: they may
    # differ by one day (the API gives UTC, the CSV local time); a different score or date is quarantined (T11).
    key = ["league_code", "season", "home_team_key", "away_team_key"]
    both = live[live["status"] == "FINISHED"].merge(
        hist[key + ["home_goals", "away_goals", "match_key", "match_date"]],
        on=key, how="left", suffixes=("_api", "_csv"))
    both["in_csv"] = both["match_key"].notna()
    both["scores_agree"] = ((both["home_goals_api"] == both["home_goals_csv"])
                            & (both["away_goals_api"] == both["away_goals_csv"])).fillna(False)
    days_apart = [abs((a - c).days) if pd.notna(a) and pd.notna(c) else None
                  for a, c in zip(both["match_date_api"], both["match_date_csv"])]
    both["dates_agree"] = [d is not None and d <= 1 for d in days_apart]
    both = both.rename(columns={"match_key": "csv_match_key"})
    reconciliation = both[key + ["api_match_id", "csv_match_key", "match_date_api", "match_date_csv", "home_goals_api",
                                 "away_goals_api", "home_goals_csv", "away_goals_csv", "in_csv",
                                 "scores_agree", "dates_agree"]]
    log.info("reconciliation: %d finished API matches, %d also in the CSV, %d with the same score and date",
             len(both), int(both["in_csv"].sum()), int((both["scores_agree"] & both["dates_agree"]).sum()))

    # API matches that the CSV does not have yet: finished ones (the CSV is updated twice a week),
    # and past matches that were cancelled or postponed (they will be quarantined by the data tests).
    # Left out, not quarantined: future matches (SCHEDULED, TIMED), which are not part of the fact grain,
    # and matches still IN_PLAY or PAUSED. On the free plan the API gives scores with a delay, so a game
    # can show as in play after it has ended; the overlap window of the next run picks it up as FINISHED.
    in_csv_ids = set(both.loc[both["in_csv"], "api_match_id"])
    not_final = ["SCHEDULED", "TIMED", "IN_PLAY", "PAUSED"]
    extra = live[~live["api_match_id"].isin(in_csv_ids) & ~live["status"].isin(not_final)].copy()
    extra["match_key"] = ("api|" + extra["api_match_id"].astype(str))
    extra["source"] = "api"
    extra["result"] = [rules.result_code(h, a) if pd.notna(h) and pd.notna(a) else None
                       for h, a in zip(extra["home_goals"], extra["away_goals"])]
    for col in ["odds_home", "odds_draw", "odds_away", "odds_source"]:
        extra[col] = None
    log.info("API-only matches added: %d (%s)", len(extra),
             ", ".join(f"{s}: {n}" for s, n in extra["status"].value_counts().items()) or "none")

    columns = ["match_key", "source", "status", "file_season", "season", "league_code", "match_date", "home_team_raw",
               "away_team_raw",
               "home_team_key", "away_team_key", "home_goals", "away_goals", "result",
               *MATCH_STATS.values(), "odds_home", "odds_draw", "odds_away", "odds_source"]
    for col in columns:
        if col not in extra:
            extra[col] = None
    matches = pd.concat([hist[columns], extra[columns]], ignore_index=True)
    for col in ["odds_home", "odds_draw", "odds_away"]:
        matches[col] = matches[col].astype("Float64")
    for col in INT_COLUMNS:
        matches[col] = matches[col].astype("Int64")
    windows = rules.closed_doors_windows(closed_doors.to_dict("records"))
    return apply_match_rules(matches, windows), reconciliation


def build_teams(mapping, teams, stadiums, aliases=None):
    """J3: one row per team with its stadium and capacity when we can find it.

    1st try: the API venue name (or its hand-checked alias, seeds/stadium_aliases.csv) equals a
             Wikipedia stadium name, after normalising both.
    2nd try: the team's name equals one of the names in the Wikipedia 'home team' cell.
    Teams no longer in the top 5 leagues have no API record, so only the 2nd try applies to them.
    """
    before = len(mapping)
    df = mapping.merge(teams[["league_code", "api_name", "api_team_id", "tla", "venue"]],
                       on=["league_code", "api_name"], how="left")
    check_count("J3a mapping x API teams", before, len(df))
    alias = dict(zip(aliases["api_venue"], aliases["wikipedia_stadium"])) if aliases is not None else {}

    # one row per normalised stadium name (a stadium shared by two clubs appears twice on Wikipedia)
    by_stadium = (stadiums.dropna(subset=["stadium_norm", "capacity"])
                  .drop_duplicates(subset=["stadium_norm"])
                  .set_index("stadium_norm")[["stadium", "capacity", "city"]])
    # one row per normalised team name found in a 'home team' cell (cells can list several clubs)
    team_rows = []
    for _, s in stadiums.dropna(subset=["home_team", "capacity"]).iterrows():
        for name in str(s["home_team"]).replace(" and ", ",").split(","):
            team_rows.append({"team_norm": normalise_name(name), "stadium": s["stadium"],
                              "capacity": s["capacity"], "city": s["city"]})
    by_team = pd.DataFrame(team_rows).drop_duplicates(subset=["team_norm"]).set_index("team_norm")

    stadium, capacity, city, how = [], [], [], []
    for _, t in df.iterrows():
        venue = normalise_name(alias.get(t["venue"], t["venue"])) if pd.notna(t["venue"]) else None
        names = [normalise_name(n) for n in (t["api_name"], t["api_short_name"], t["couk_name"]) if pd.notna(n)]
        if venue in by_stadium.index:
            hit, method = by_stadium.loc[venue], "venue name"
        else:
            found = next((n for n in names if n in by_team.index), None)
            hit, method = (by_team.loc[found], "team name") if found else (None, None)
        stadium.append(hit["stadium"] if hit is not None else (t["venue"] if pd.notna(t["venue"]) else None))
        capacity.append(hit["capacity"] if hit is not None else None)
        city.append(hit["city"] if hit is not None else None)
        how.append(method)
    df["stadium"], df["capacity"], df["city"], df["capacity_match"] = stadium, capacity, city, how
    df["capacity"] = df["capacity"].astype("Int64")
    df["team_name"] = df["api_short_name"].fillna(df["couk_name"])  # display name
    df["in_current_season"] = df["api_name"].notna()
    check_count("J3b teams x stadiums", before, len(df))
    current = df[df["in_current_season"]]
    log.info("J3: capacity found for %d of %d current teams (%d by venue, %d by team name) and %d of %d former teams",
             current["capacity"].notna().sum(), len(current), (current["capacity_match"] == "venue name").sum(),
             (current["capacity_match"] == "team name").sum(),
             df.loc[~df["in_current_season"], "capacity"].notna().sum(), (~df["in_current_season"]).sum())
    return df
