"""End-to-end test: run the whole pipeline (without extraction) on the small sample files in tests/fixtures,
twice, in a temporary data folder. Needs no key and no internet, so it also runs in CI."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest

from tests.fixtures.couk_sample import write_couk_sample

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def warehouse(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("data")
    shutil.copytree(ROOT / "tests" / "fixtures" / "raw", data_dir / "raw")
    write_couk_sample(data_dir / "raw")  # synthetic co.uk files: the real ones may not be committed
    env = {**os.environ, "HOME_ADVANTAGE_DATA_DIR": str(data_dir)}
    for _ in range(2):  # two runs: the second must change nothing
        result = subprocess.run([sys.executable, "run_pipeline.py", "--skip-extract"], cwd=ROOT, env=env,
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    return data_dir / "warehouse.duckdb"


def test_rows_add_up(warehouse):
    con = duckdb.connect(str(warehouse), read_only=True)
    staged = con.execute("SELECT count(*) FROM staging.int_matches").fetchone()[0]
    loaded = con.execute("SELECT count(*) FROM fact_match").fetchone()[0]
    quarantined = con.execute("SELECT count(DISTINCT record_key) FROM quarantine "
                              "WHERE table_name = 'int_matches'").fetchone()[0]
    assert staged == 70 + 0  # 40 + 30 CSV matches; every finished API match is also in the CSV sample
    assert staged == loaded + quarantined


def test_second_run_changes_nothing(warehouse):
    con = duckdb.connect(str(warehouse), read_only=True)
    runs = con.execute("SELECT status, fingerprint FROM etl_run_log ORDER BY started_at").fetchall()
    assert [r[0] for r in runs] == ["success", "success"]
    assert runs[0][1] == runs[1][1]


def test_every_run_keeps_its_test_results(warehouse):
    """data_test_results holds the last run; data_test_history keeps the tests of both runs (dashboard details)."""
    con = duckdb.connect(str(warehouse), read_only=True)
    per_run = con.execute("SELECT count(*) FROM data_test_results").fetchone()[0]
    assert con.execute("SELECT count(*) FROM data_test_history").fetchone()[0] == 2 * per_run
    assert con.execute("SELECT count(*) FROM quarantine_history").fetchone()[0] == \
        2 * con.execute("SELECT count(*) FROM quarantine").fetchone()[0]


def test_star_schema_keys_join(warehouse):
    con = duckdb.connect(str(warehouse), read_only=True)
    orphans = con.execute("""
        SELECT count(*) FROM fact_match f
        LEFT JOIN dim_date d USING (date_key) LEFT JOIN dim_season s USING (season_key)
        LEFT JOIN dim_league l USING (league_key)
        LEFT JOIN dim_team h ON h.team_key = f.home_team_key LEFT JOIN dim_team a ON a.team_key = f.away_team_key
        WHERE d.date_key IS NULL OR s.season_key IS NULL OR l.league_key IS NULL
           OR h.team_key IS NULL OR a.team_key IS NULL""").fetchone()[0]
    assert orphans == 0


def test_cards_and_fouls_reach_the_fact_table(warehouse):
    con = duckdb.connect(str(warehouse), read_only=True)
    with_cards, total = con.execute("SELECT count(home_yellow), count(*) FROM fact_match").fetchone()
    assert with_cards == total == 70  # every sample match comes from a CSV with cards
    tests = dict(con.execute("SELECT test, status FROM data_test_results").fetchall())
    assert tests["T16 cards and fouls in range"] == "pass"
