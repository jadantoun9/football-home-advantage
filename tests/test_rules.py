"""Unit tests for the business rules (src/transform/rules.py)."""

from datetime import date

import pytest

from src.transform import rules


def test_season_start_year_uses_july_first_boundary():
    assert rules.season_start_year(date(2020, 9, 15)) == 2020
    assert rules.season_start_year(date(2021, 3, 1)) == 2020
    assert rules.season_start_year(date(2021, 7, 1)) == 2021


def test_season_window_allows_the_late_covid_finish_of_2019_20():
    start, end = rules.season_window(2019)
    assert start == date(2019, 7, 1)
    assert end >= date(2020, 8, 23)  # the last 2019/20 league matches were played in August 2020


def test_season_label():
    assert rules.season_label(2020) == "2020/21"
    assert rules.season_label(2009) == "2009/10"


WINDOWS = rules.closed_doors_windows([  # a small made-up table in the format of seeds/closed_doors.csv
    {"league_code": "D1", "closed_from": "2020-03-11", "closed_to": "2020-06-27"},
    {"league_code": "D1", "closed_from": "2021-12-28", "closed_to": "2022-02-13"},
    {"league_code": "E0", "closed_from": date(2020, 6, 17), "closed_to": date(2021, 5, 16)},
])


@pytest.mark.parametrize("day, league, period", [
    (date(2020, 3, 8), "E0", rules.PERIOD_BEFORE),
    (date(2020, 3, 11), "D1", rules.PERIOD_CLOSED),   # Germany closed its doors before England stopped
    (date(2020, 3, 11), "E0", rules.PERIOD_BEFORE),
    (date(2020, 6, 27), "D1", rules.PERIOD_CLOSED),   # last day of a window is included
    (date(2021, 5, 23), "E0", rules.PERIOD_AFTER),    # fans back for the last round in England
    (date(2022, 1, 15), "D1", rules.PERIOD_CLOSED),   # second German window
    (date(2022, 1, 15), "E0", rules.PERIOD_AFTER),    # same day, other league
    (date(2020, 10, 3), "F1", rules.PERIOD_AFTER),    # a league with no window in the table
])
def test_crowd_period_depends_on_the_league(day, league, period):
    assert rules.crowd_period(day, league, WINDOWS) == period


def test_points_and_result_code():
    assert rules.points(2, 1) == 3 and rules.points(1, 1) == 1 and rules.points(0, 3) == 0
    assert rules.result_code(2, 1) == "H" and rules.result_code(0, 0) == "D" and rules.result_code(1, 4) == "A"


def test_fair_probabilities_sum_to_one_and_remove_the_margin():
    p_home, p_draw, p_away, margin = rules.fair_probabilities(2.0, 3.5, 4.0)
    assert p_home + p_draw + p_away == pytest.approx(1.0)
    assert margin == pytest.approx(1 / 2.0 + 1 / 3.5 + 1 / 4.0 - 1)
    assert p_home > p_draw > p_away  # lower odds = more likely


@pytest.mark.parametrize("odds", [(None, 3.0, 4.0), (1.0, 3.0, 4.0), (float("nan"), 3.0, 4.0)])
def test_fair_probabilities_reject_missing_or_impossible_odds(odds):
    assert rules.fair_probabilities(*odds) is None


def test_pick_odds_follows_the_priority_order():
    # 2019/20 onwards: the market average exists and wins
    row = {"AvgH": "2.10", "AvgD": "3.40", "AvgA": "3.60", "B365H": "2.00", "B365D": "3.50", "B365A": "3.75"}
    assert rules.pick_odds(row) == (2.10, 3.40, 3.60, "market average")
    # older seasons: no AvgH column, the Betbrain average is used
    row = {"BbAvH": "1.90", "BbAvD": "3.30", "BbAvA": "4.20", "B365H": "1.91", "B365D": "3.40", "B365A": "4.33"}
    assert rules.pick_odds(row)[3] == "Betbrain average"
    # averages empty: fall back to Bet365; nothing usable: all None
    assert rules.pick_odds({"AvgH": "", "B365H": "2.5", "B365D": "3.2", "B365A": "2.9"})[3] == "Bet365"
    assert rules.pick_odds({"AvgH": "", "B365H": ""}) == (None, None, None, None)
