"""Load step: build the star schema in DuckDB from the staging tables, leaving out quarantined rows.

Grain of the fact table: one row per finished league match.
Dimensions: dim_date, dim_season, dim_league, dim_team (used twice: home team and away team).

Idempotent: every table is rebuilt with CREATE OR REPLACE inside one transaction, from the staging tables.
Running the load twice on the same staging data produces identical tables; `fingerprints()` proves it.
"""

import logging

log = logging.getLogger(__name__)

STAR_TABLES = ["dim_date", "dim_season", "dim_league", "dim_team", "fact_match"]

DIM_DATE = """
CREATE OR REPLACE TABLE dim_date AS
WITH days AS (
    SELECT CAST(d AS DATE) AS full_date
    FROM generate_series((SELECT min(match_date) FROM staging.int_matches)::TIMESTAMP,
                         (SELECT max(match_date) FROM staging.int_matches)::TIMESTAMP,
                         INTERVAL 1 DAY) AS t(d)
)
SELECT
    CAST(strftime(full_date, '%Y%m%d') AS INTEGER)                    AS date_key,
    full_date,
    year(full_date)                                                     AS year,
    month(full_date)                                                    AS month,
    monthname(full_date)                                                AS month_name,
    dayofmonth(full_date)                                               AS day,
    isodow(full_date)                                                   AS day_of_week,   -- 1 = Monday
    dayname(full_date)                                                  AS day_name,
    isodow(full_date) >= 6                                              AS is_weekend
FROM days
"""

# The crowd period (BR1) is NOT a property of a day: on 2022-01-15 the Bundesliga was behind closed doors
# and the Premier League was not. So it is stored on each match in fact_match, and dim_season only says
# what share of the season's matches were played behind closed doors (all leagues together).
DIM_SEASON = """
CREATE OR REPLACE TABLE dim_season AS
SELECT
    season                                                              AS season_key,
    any_value(season_label)                                             AS season_label,
    make_date(season, 7, 1)                                             AS start_date,
    make_date(season + 1, 6, 30)                                        AS end_date,
    round(100 * avg(CAST(crowd_period = '2. Closed doors' AS INTEGER)), 1) AS pct_closed_doors
FROM staging.int_matches
GROUP BY season
"""

DIM_LEAGUE = """
CREATE OR REPLACE TABLE dim_league AS
SELECT * FROM (VALUES
    ('E0',  'Premier League', 'England'),
    ('D1',  'Bundesliga',     'Germany'),
    ('I1',  'Serie A',        'Italy'),
    ('SP1', 'La Liga',        'Spain'),
    ('F1',  'Ligue 1',        'France')
) AS t(league_key, league_name, country)
"""

DIM_TEAM = """
CREATE OR REPLACE TABLE dim_team AS
SELECT
    t.team_key,
    t.team_name,
    t.couk_name,
    t.api_name,
    t.league_code                                                       AS league_key,
    l.country,
    t.stadium,
    t.city,
    -- a capacity that failed a data test (T12) is quarantined: the team stays, its capacity becomes NULL
    CASE WHEN q.record_key IS NULL THEN t.capacity END                  AS capacity,
    t.capacity_match,
    t.in_current_season
FROM staging.int_teams t
JOIN dim_league l ON l.league_key = t.league_code
LEFT JOIN (SELECT DISTINCT record_key FROM quarantine WHERE table_name = 'int_teams') q
       ON q.record_key = t.team_key
"""

FACT_MATCH = """
CREATE OR REPLACE TABLE fact_match AS
SELECT
    m.match_key,
    CAST(strftime(m.match_date, '%Y%m%d') AS INTEGER)                   AS date_key,
    m.season                                                            AS season_key,
    m.league_code                                                       AS league_key,
    m.home_team_key,
    m.away_team_key,
    m.source,
    m.crowd_period,                                                     -- BR1, per league and date
    m.home_goals,
    m.away_goals,
    m.home_goals - m.away_goals                                         AS goal_difference,
    m.result,
    m.home_points,
    m.away_points,
    CAST(m.result = 'H' AS INTEGER)                                     AS is_home_win,
    CAST(m.result = 'D' AS INTEGER)                                     AS is_draw,
    CAST(m.result = 'A' AS INTEGER)                                     AS is_away_win,
    m.home_shots,
    m.away_shots,
    m.home_shots_on_target,
    m.away_shots_on_target,
    m.home_fouls,
    m.away_fouls,
    m.home_yellow,
    m.away_yellow,
    m.home_red,
    m.away_red,
    m.odds_home,
    m.odds_draw,
    m.odds_away,
    m.odds_source,
    m.prob_home,
    m.prob_draw,
    m.prob_away,
    m.bookmaker_margin
FROM staging.int_matches m
WHERE m.match_key NOT IN (SELECT record_key FROM quarantine WHERE table_name = 'int_matches')
"""

RUN_LOG = """
CREATE TABLE IF NOT EXISTS etl_run_log (
    run_id            VARCHAR,
    started_at        TIMESTAMP,
    ended_at          TIMESTAMP,
    status            VARCHAR,
    steps             VARCHAR,
    rows_extracted    INTEGER,
    rows_staged       INTEGER,
    rows_loaded       INTEGER,
    rows_quarantined  INTEGER,
    fingerprint       VARCHAR,
    message           VARCHAR
)
"""


def fingerprints(con):
    """Row count and an order-independent hash of every row, per star table. Equal fingerprints = equal tables."""
    out = {}
    for table in STAR_TABLES:
        n, h = con.execute(f"SELECT count(*), coalesce(bit_xor(hash(t)), 0) FROM {table} t").fetchone()
        out[table] = (n, h)
    return out


def fingerprint_text(fp):
    return "; ".join(f"{t}={n}:{h % 10**8:08d}" for t, (n, h) in fp.items())


def run_load(con):
    con.execute("BEGIN TRANSACTION")
    try:
        for sql in (DIM_LEAGUE, DIM_DATE, DIM_SEASON, DIM_TEAM, FACT_MATCH):
            con.execute(sql)

        # T15 (stop): every staged match is either loaded or quarantined, none lost, none counted twice
        staged = con.execute("SELECT count(*) FROM staging.int_matches").fetchone()[0]
        loaded = con.execute("SELECT count(*) FROM fact_match").fetchone()[0]
        quarantined = con.execute("SELECT count(DISTINCT record_key) FROM quarantine "
                                  "WHERE table_name = 'int_matches'").fetchone()[0]
        if staged != loaded + quarantined:
            raise RuntimeError(f"T15 row count failed: {staged} staged != {loaded} loaded + {quarantined} quarantined")
        log.info("T15 rows add up: %d staged = %d loaded + %d quarantined", staged, loaded, quarantined)
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")  # the warehouse keeps its previous, correct state
        raise

    fp = fingerprints(con)
    log.info("star schema: %s", ", ".join(f"{t} {n:,} rows" for t, (n, _) in fp.items()))
    log.info("fingerprint: %s", fingerprint_text(fp))
    return {"rows_loaded": loaded, "fingerprint": fingerprint_text(fp)}


def write_run_log(con, row):
    con.execute(RUN_LOG)
    con.execute("INSERT INTO etl_run_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
        row["run_id"], row["started_at"], row["ended_at"], row["status"], row["steps"],
        row.get("rows_extracted"), row.get("rows_staged"), row.get("rows_loaded"), row.get("rows_quarantined"),
        row.get("fingerprint"), row.get("message"),
    ])
