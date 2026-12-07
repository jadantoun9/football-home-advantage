"""Transform step: raw files -> staging tables -> integrated tables, all saved in the DuckDB schema `staging`.

Every table is rebuilt with CREATE OR REPLACE, so running the step twice gives the same tables.
"""

import logging
from datetime import date

import pandas as pd

from . import integrate, staging

log = logging.getLogger(__name__)


def write_table(con, name, df):
    """Replace staging.<name> with the content of a DataFrame (dates become DuckDB DATE columns)."""
    df = df.copy()
    for col in df.columns:
        first = df[col].dropna().head(1)
        if len(first) and isinstance(first.iloc[0], date) and not isinstance(first.iloc[0], pd.Timestamp):
            df[col] = pd.to_datetime(df[col]).dt.date.astype("datetime64[s]")
    con.register("incoming", df)
    con.execute(f"CREATE OR REPLACE TABLE staging.{name} AS SELECT * FROM incoming")
    con.unregister("incoming")


def run_transform(con):
    con.execute("CREATE SCHEMA IF NOT EXISTS staging")

    history, history_stats = staging.stg_matches_history()
    live, live_stats = staging.stg_matches_live()
    teams, _ = staging.stg_teams()
    stadiums, stadium_stats = staging.stg_stadiums()
    mapping, _ = staging.stg_team_mapping()
    aliases = staging.stg_stadium_aliases()
    closed_doors = staging.stg_closed_doors()

    matches, reconciliation = integrate.build_matches(history, live, mapping, closed_doors)
    all_teams = integrate.build_teams(mapping, teams, stadiums, aliases)

    tables = {
        "stg_matches_history": history,
        "stg_matches_live": live,
        "stg_teams": teams,
        "stg_stadiums": stadiums,
        "stg_team_mapping": mapping,
        "stg_closed_doors": closed_doors,
        "int_matches": matches,
        "int_teams": all_teams,
        "int_reconciliation": reconciliation,
    }
    for name, df in tables.items():
        write_table(con, name, df)
    log.info("transform: %d staging tables written (%s)", len(tables),
             ", ".join(f"{n}={len(df)}" for n, df in tables.items()))
    return {
        "rows_extracted": history_stats["rows_in"] + live_stats["rows_in"] + stadium_stats["rows_in"],
        "rows_staged": len(matches),
    }
