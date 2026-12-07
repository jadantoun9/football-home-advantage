"""Unit tests for the cleaning helpers of the staging step and the extraction helpers."""

from datetime import date

import pytest

from src.extract import football_data_co_uk, football_data_org
from src.transform import staging


@pytest.mark.parametrize("text, expected", [
    ("15/08/2025", date(2025, 8, 15)),   # dd/mm/yyyy (2018/19 onwards)
    ("19/08/06", date(2006, 8, 19)),     # dd/mm/yy (until 2017/18)
    (" 01/02/2010 ", date(2010, 2, 1)),
    ("2025-08-15", None),
    ("", None),
])
def test_parse_match_date_accepts_both_formats(text, expected):
    assert staging.parse_match_date(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("90,000[2]", 90000),
    ("62,500[4][n 2]", 62500),
    ("62,652[1] (105,000 expected)[2]", 62652),
    ("81338", 81338),
    ("unknown", None),
])
def test_parse_capacity(text, expected):
    assert staging.parse_capacity(text) == expected


def test_normalise_name_makes_sources_comparable():
    assert staging.normalise_name("Allianz Arena (Munich Football Arena)") == "allianz arena"
    assert staging.normalise_name("Stade Vélodrome") == "stade velodrome"
    assert staging.normalise_name("London Stadium[n 1]") == "london stadium"
    assert staging.normalise_name("St. James' Park") == staging.normalise_name("St James' Park")


@pytest.mark.parametrize("value, expected", [("", None), (" - ", None), ("nan", None), ("Arsenal", "Arsenal")])
def test_placeholders_become_missing(value, expected):
    assert staging.to_missing(value) == expected


def test_season_code_used_in_file_urls():
    assert football_data_co_uk.season_code(2005) == "0506"
    assert football_data_co_uk.season_code(2026) == "2627"


def test_incremental_window_has_overlap_and_lookahead():
    assert football_data_org.incremental_window(None, date(2026, 11, 9)) is None  # first run: full season
    date_from, date_to = football_data_org.incremental_window("2026-11-09", date(2026, 11, 10))
    assert date_from == date(2026, 11, 6)   # watermark minus the 3-day overlap
    assert date_to == date(2026, 11, 24)    # today plus the 14-day look-ahead
