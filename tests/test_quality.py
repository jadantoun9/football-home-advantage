"""Unit tests for the data tests: each one must catch the bad row it is written for, and only that row."""

from datetime import date

import pandas as pd
import pytest

from src.quality import checks


def matches(**overrides):
    """Two good matches; `overrides` changes the second one."""
    rows = [
        {"match_key": "E0|2025-08-15|Liverpool|Bournemouth", "source": "csv", "status": "FINISHED",
         "season": 2025, "match_date": pd.Timestamp("2025-08-15"), "home_team_raw": "Liverpool",
         "away_team_raw": "Bournemouth", "home_team_key": "E0:Liverpool", "away_team_key": "E0:Bournemouth",
         "home_goals": 4, "away_goals": 2, "result": "H", "odds_home": 1.3, "odds_draw": 6.0, "odds_away": 8.5},
        {"match_key": "E0|2025-08-16|Brighton|Fulham", "source": "csv", "status": "FINISHED",
         "season": 2025, "match_date": pd.Timestamp("2025-08-16"), "home_team_raw": "Brighton",
         "away_team_raw": "Fulham", "home_team_key": "E0:Brighton", "away_team_key": "E0:Fulham",
         "home_goals": 1, "away_goals": 1, "result": "D", "odds_home": 1.9, "odds_draw": 3.6, "odds_away": 4.0},
    ]
    rows[1].update(overrides)
    df = pd.DataFrame(rows)
    df["home_goals"] = df["home_goals"].astype("Int64")
    df["away_goals"] = df["away_goals"].astype("Int64")
    return {"int_matches": df}


def test_good_rows_pass_every_match_test():
    t = matches()
    for test in (checks.t01_unique_match_key, checks.t02_not_null, checks.t03_status_finished,
                 checks.t04_result_accepted, checks.t05_result_consistent, checks.t06_value_ranges,
                 checks.t07_team_mapped, checks.t09_date_in_season):
        assert test(t).empty, test.__name__


def test_closed_doors_seed_is_read_and_valid():
    from src.transform import staging
    seed = staging.stg_closed_doors()
    assert set(seed["league_code"]) <= {"E0", "D1", "I1", "SP1", "F1"}
    assert checks.t18_closed_doors_valid({"stg_closed_doors": seed}).empty


def test_overlapping_closed_doors_windows_are_caught():
    seed = pd.DataFrame({"league_code": ["E0", "E0", "D1"],
                         "closed_from": [date(2020, 6, 17), date(2021, 1, 1), date(2020, 3, 11)],
                         "closed_to": [date(2021, 5, 16), date(2021, 2, 1), date(2020, 6, 27)]})
    failed = checks.t18_closed_doors_valid({"stg_closed_doors": seed})
    assert list(failed["record_key"]) == ["E0 2021-01-01"]  # starts inside the first E0 window


def test_same_game_with_different_dates_or_scores_is_quarantined():
    r = pd.DataFrame({"api_match_id": [1, 2, 3], "csv_match_key": ["a", "b", "c"], "in_csv": [True, True, True],
                      "scores_agree": [True, True, False], "dates_agree": [True, False, True]})
    m = pd.DataFrame({"match_key": ["a", "b", "c", "d"]})
    failed = checks.t11_sources_agree({"int_reconciliation": r, "int_matches": m})
    assert list(failed["record_key"]) == ["b", "c"]  # the CSV rows of the games that disagree: not loaded


def test_accepted_findings_are_told_apart_from_new_ones():
    accepted = pd.DataFrame({"test": ["T17", "T17"], "record_key": ["F1|2005-*", "I1|2015-03-02|Roma|Juventus"],
                             "reason": ["no fouls column", "missing in the CSV"]})
    failed = pd.DataFrame({"record_key": ["F1|2005-07-29|Paris SG|Metz", "I1|2015-03-02|Roma|Juventus",
                                          "E0|2026-11-08|Arsenal|Chelsea"], "reason": "cards or fouls missing"})
    n_accepted, n_new, reasons, first_new = checks.review("T17 cards and fouls present", "warn", failed, accepted)
    assert (n_accepted, n_new) == (2, 1)
    assert reasons == "no fouls column; missing in the CSV"
    assert first_new["record_key"] == "E0|2026-11-08|Arsenal|Chelsea"  # the new one is the one to look at
    # a stop test is never accepted, even if listed
    assert checks.review("T17 x", "stop", failed, accepted)[:2] == (0, 3)


def test_every_current_finding_is_in_the_accepted_list():
    """The seed parses, and its patterns cover the findings we reviewed (so a NEW one really is new)."""
    accepted = checks.load_accepted()
    assert set(accepted.columns) >= {"test", "record_key", "reason"}
    failed = pd.DataFrame({"record_key": ["F1|2006-09-30|Lyon|Nice", "F1|2007-05-26|Lens|Sedan"], "reason": "x"})
    assert checks.review("T17 cards and fouls present", "warn", failed, accepted)[:2] == (2, 0)
    later = pd.DataFrame({"record_key": ["F1|2007-08-04|Lyon|Auxerre"], "reason": "x"})  # 2007/08: not accepted
    assert checks.review("T17 cards and fouls present", "warn", later, accepted)[:2] == (0, 1)


def test_accepting_a_finding_adds_it_to_the_list_once(tmp_path):
    seed = tmp_path / "accepted_issues.csv"
    seed.write_text("# comment\ntest,record_key,reason,accepted_on\nT13,F1:Monaco,not on the page,2026-11-23")  # no final newline
    keys = ["E0|2026-11-29|Arsenal|Chelsea", "E0|2026-11-29|Arsenal|Chelsea", "D1 [x] *odd*"]
    assert checks.accept_findings("T17", keys, "  missing in   the CSV ", path=seed, today=date(2026, 11, 24)) == 2
    assert checks.accept_findings("T17", keys, "again", path=seed) == 0  # already listed: nothing added
    accepted = checks.load_accepted(seed)
    assert list(accepted["test"]) == ["T13", "T17", "T17"]
    assert accepted["reason"].iloc[1] == "missing in the CSV"
    failed = pd.DataFrame({"record_key": keys[1:] + ["D1 x odd"], "reason": "r"})
    # the odd key matches only itself, not as a pattern
    assert checks.review("T17 cards and fouls present", "warn", failed, accepted)[:2] == (2, 1)
    with pytest.raises(ValueError):
        checks.accept_findings("T17", ["k"], "   ", path=seed)


def test_result_that_disagrees_with_the_goals_is_caught():
    failed = checks.t05_result_consistent(matches(result="H"))  # 1-1 recorded as a home win
    assert list(failed["record_key"]) == ["E0|2025-08-16|Brighton|Fulham"]
    assert "does not agree" in failed["reason"].iloc[0]


def test_duplicate_key_and_impossible_values_are_caught():
    assert len(checks.t01_unique_match_key(matches(match_key="E0|2025-08-15|Liverpool|Bournemouth"))) == 2
    assert len(checks.t06_value_ranges(matches(odds_home=0.95))) == 1
    assert len(checks.t06_value_ranges(matches(home_goals=40))) == 1
    assert len(checks.t03_status_finished(matches(status="POSTPONED"))) == 1
    assert len(checks.t07_team_mapped(matches(away_team_key=None))) == 1


def test_date_outside_its_season_is_caught():
    assert checks.t09_date_in_season(matches(match_date=pd.Timestamp("2027-02-01"))).shape[0] == 1
    assert checks.t09_date_in_season(matches(season=2019, match_date=pd.Timestamp("2020-08-02"))).empty  # COVID


def test_relationship_test_needs_every_team_in_the_team_dimension():
    t = matches()
    t["int_teams"] = pd.DataFrame({"team_key": ["E0:Liverpool", "E0:Bournemouth", "E0:Brighton"]})
    failed = checks.t08_relationships(t)
    assert list(failed["record_key"]) == ["E0|2025-08-16|Brighton|Fulham"]  # Fulham is missing


def test_expected_match_counts():
    assert checks.expected_matches("E0", 2020) == 380
    assert checks.expected_matches("D1", 2020) == 306
    assert checks.expected_matches("F1", 2022) == 380 and checks.expected_matches("F1", 2023) == 306


def test_freshness_warns_only_in_season():
    t = matches()
    assert len(checks.t14_freshness(t, today=date(2025, 9, 30))) == 1   # 45 days old during the season
    assert checks.t14_freshness(t, today=date(2025, 8, 20)).empty


def discipline(source="csv", **overrides):
    """One match with plausible cards and fouls; `overrides` changes some of them."""
    row = {"match_key": "E0|2025-08-15|Liverpool|Bournemouth", "source": source,
           "home_fouls": 11, "away_fouls": 14, "home_yellow": 1, "away_yellow": 3, "home_red": 0, "away_red": 0}
    row.update(overrides)
    df = pd.DataFrame([row])
    for col in row:
        if col not in ("match_key", "source"):
            df[col] = df[col].astype("Int64")
    return {"int_matches": df}


def test_impossible_cards_are_caught_but_plausible_ones_pass():
    assert checks.t16_discipline_ranges(discipline()).empty
    assert len(checks.t16_discipline_ranges(discipline(away_yellow=20))) == 1
    assert len(checks.t16_discipline_ranges(discipline(home_red=-1))) == 1
    assert checks.t16_discipline_ranges(discipline(home_fouls=None)).empty  # missing is not out of range


def test_missing_cards_are_reported_only_for_csv_matches():
    assert checks.t17_discipline_complete(discipline()).empty
    assert len(checks.t17_discipline_complete(discipline(home_fouls=None, away_fouls=None))) == 1
    assert checks.t17_discipline_complete(discipline(source="api", home_yellow=None)).empty  # the API has no cards
