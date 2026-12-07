"""Dash dashboard: answers the question from the warehouse (data/warehouse.duckdb), read-only.

    python dashboard/app.py        then open http://127.0.0.1:8050

Two tabs (http://127.0.0.1:8050/#health opens the second one directly), nine callbacks:
  "The answer"       two filters (leagues, seasons) drive
                       1. update_trends    -> the three period cards and charts 1, 2 and 3
                       2. update_capacity  -> chart 4 (home advantage against stadium capacity, with its own slider)
                       3. update_referees  -> charts 5 and 6 (cards and fouls: did referees favour the home team?)
  "Pipeline health"    4. update_health    -> last run, run history, the list of runs
                       6. select_run       -> a click on a run's bar selects it in the list
                       7. update_run_detail -> that run: summary, error, every data test, warnings,
                                               quarantined rows and its log (data_test_history, quarantine_history)
                       9. accept_finding    -> the Accept button under a NEW finding: adds it, with the reason,
                                               to seeds/accepted_issues.csv
  5. watch_runs reads the run log every 10 seconds. When a new pipeline run has finished it changes
     `data-version`, and every chart is redrawn: a run shows up without reloading the page.
"""

import json
import sys
import threading
import time
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd
import plotly.graph_objects as go
from dash import MATCH, Dash, Input, Output, State, ctx, dcc, html, no_update
from dash.exceptions import PreventUpdate

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.config import DATA_DIR, LOG_DIR, PROJECT_ROOT, WAREHOUSE_PATH  # noqa: E402
from src.quality import checks  # noqa: E402

# Where the data comes from. By default: this computer's warehouse and logs (the runs made here).
# With --remote: the warehouse and logs of the daily GitHub Actions runs, which the workflow publishes to
# Cloudflare R2 after every run; they are downloaded into data/remote/ and checked again every 5 minutes.
REMOTE = "--remote" in sys.argv
REMOTE_DIR = DATA_DIR / "remote"
REMOTE_CHECK_SECONDS = 300
if REMOTE:
    from dotenv import load_dotenv

    from src.extract import archive
    load_dotenv(PROJECT_ROOT / ".env")
    _etag = archive.fetch(REMOTE_DIR)  # fails loudly if R2 is not configured or nothing was published yet

    def _keep_fetching():
        global _etag
        while True:
            time.sleep(REMOTE_CHECK_SECONDS)
            try:
                _etag = archive.fetch(REMOTE_DIR, known_etag=_etag)
            except Exception as exc:  # R2 unreachable: keep the copy we have, try again later
                print(f"remote: could not check R2 ({exc}); keeping the current copy", flush=True)

    threading.Thread(target=_keep_fetching, daemon=True).start()
WAREHOUSE = REMOTE_DIR / "warehouse.duckdb" if REMOTE else WAREHOUSE_PATH
LOG_DIRS = [REMOTE_DIR / "logs"] if REMOTE else [LOG_DIR]
SOURCE_TEXT = ("Data: the daily GitHub Actions runs, published to Cloudflare R2 (checked every 5 minutes)."
               if REMOTE else "Data: the pipeline runs on this computer (data/warehouse.duckdb).")

BLUE, ORANGE, GREY, GREEN, RED, AMBER = "#0f4c81", "#e07b39", "#9ca3af", "#2e8b57", "#dc2626", "#d4a017"
PERIOD_COLORS = {"1. Before COVID": BLUE, "2. Closed doors": ORANGE, "3. Fans back": GREEN}
LEAGUE_COLORS = {"Premier League": "#3d195b", "Bundesliga": "#d20515", "Serie A": "#008fd7",
                 "La Liga": "#ee8707", "Ligue 1": "#1b9e77"}
STATUS_COLORS = {"pass": GREEN, "success": GREEN, "warn": AMBER, "quarantine": ORANGE, "FAIL": RED,
                 "failed": RED, "not run": GREY, "accepted": "#64748b", "NEW": RED}


def query(sql, params=None):
    """Run one query on a short read-only connection.

    While the pipeline writes (the last seconds of a run) DuckDB refuses other connections: the callback
    then keeps what is on screen (PreventUpdate), and the next refresh tries again.
    """
    try:
        with duckdb.connect(str(WAREHOUSE), read_only=True) as con:
            return con.execute(sql, params or []).df()
    except duckdb.IOException as exc:  # "Could not set lock on file": the pipeline is writing
        raise PreventUpdate from exc


def data_version():
    """Identifies the last finished pipeline run; it changes when the pipeline has run again."""
    return str(query("SELECT max(ended_at) AS v FROM etl_run_log").v.iloc[0])


LEAGUES = query("SELECT league_key, league_name FROM dim_league ORDER BY league_name")
SEASONS = query("SELECT season_key, season_label FROM dim_season ORDER BY season_key")
FIRST, LAST = int(SEASONS.season_key.min()), int(SEASONS.season_key.max())
LABEL = dict(zip(SEASONS.season_key, SEASONS.season_label))

# Shared filter: list_contains(?, league_key) keeps the selected leagues; BETWEEN keeps the season range.
WHERE = "list_contains(?, f.league_key) AND f.season_key BETWEEN ? AND ?"


# ---------- figure helpers ----------

def layout_figure(fig, title, y_title, height=360):
    fig.update_layout(title=dict(text=title, x=0, font=dict(size=15)), height=height, template="plotly_white",
                      margin=dict(l=55, r=20, t=50, b=85), yaxis_title=y_title,
                      legend=dict(orientation="h", y=-0.2, x=0, xanchor="left", yanchor="top"),
                      font=dict(family="Helvetica, Arial, sans-serif", size=12),
                      uirevision="keep")  # a refresh after a new run keeps the user's zoom
    return fig


def shade_closed_doors(fig):
    """Grey band over the seasons without (or with very few) fans: end of 2019/20 and 2020/21."""
    fig.add_vrect(x0=2019.5, x1=2020.5, fillcolor=GREY, opacity=0.18, line_width=0,
                  annotation_text="closed doors", annotation_position="top left")
    return fig


def season_axis(fig, seasons):
    ticks = [s for s in seasons if s % 3 == 2 or s == seasons[-1]] if len(seasons) > 8 else list(seasons)
    fig.update_xaxes(tickmode="array", tickvals=ticks, ticktext=[LABEL[s][2:] for s in ticks], tickangle=0)
    return fig


def league_period_bars(expr, params, title, y_title):
    """Grouped bars: the average of `expr` per league and crowd period, plus all selected leagues together.

    GROUPING SETS computes both levels in one query; the 'all leagues' rows have league_name NULL.
    avg() skips missing values, so matches without the statistic (API-only matches) are left out.
    """
    df = query(f"""
        SELECT coalesce(l.league_name, 'All selected') AS league_name, f.crowd_period, avg({expr}) AS value
        FROM fact_match f JOIN dim_date d USING (date_key) JOIN dim_league l USING (league_key)
        WHERE {WHERE}
        GROUP BY GROUPING SETS ((l.league_name, f.crowd_period), (f.crowd_period))
        ORDER BY grouping(l.league_name) DESC, l.league_name, f.crowd_period""", params)
    fig = go.Figure()
    for period, color in PERIOD_COLORS.items():
        part = df[df.crowd_period == period]
        fig.add_bar(x=part.league_name, y=part.value, name=period[3:], marker_color=color)
    layout_figure(fig, title, y_title)
    fig.update_layout(barmode="group")
    fig.add_vline(x=0.5, line=dict(color=GREY, width=1, dash="dot"))  # separates the total from the leagues
    fig.add_hline(y=0, line=dict(color="#111827", width=1.2))  # below this line: the away team did better
    return fig


# ---------- layout helpers ----------

CARD = {"background": "#eef4fb", "borderRadius": "8px", "padding": "14px 18px", "flex": "1"}
MIN_HOME_MATCHES = 95  # default for chart 4: 5 seasons of home games, so each team's gap is reliable
NOTE = {"background": "#f8fafc", "borderLeft": f"3px solid {GREY}", "padding": "8px 12px", "fontSize": "12.5px",
        "color": "#374151", "lineHeight": "1.45", "marginTop": "4px"}
GRID = {"display": "grid", "gridTemplateColumns": "1fr 1fr", "gap": "16px"}
CELL = {"padding": "6px 10px", "borderBottom": "1px solid #e5e7eb", "fontSize": "13px", "textAlign": "left",
        "verticalAlign": "top"}
HEAD = CELL | {"background": "#eef4fb", "borderBottom": f"2px solid {BLUE}", "fontWeight": "bold"}


def note(*children):
    return html.Div(style=NOTE, children=[html.B("How to read it: "), *children])


def card(title, value, detail, color):
    return html.Div(style=CARD | {"borderLeft": f"5px solid {color}"}, children=[
        html.Div(title, style={"fontSize": "13px", "color": "#374151"}),
        html.Div(value, style={"fontSize": "24px", "fontWeight": "bold", "color": color}),
        html.Div(detail, style={"fontSize": "12px", "color": "#6b7280"}),
    ])


def html_table(df, columns, status_col=None):
    """A plain table; the `status_col` cell(s) are coloured by their value (pass, warn, quarantine, FAIL...)."""
    status_cols = [status_col] if isinstance(status_col, str) else list(status_col or [])
    def show(value):
        if value is None or (not isinstance(value, str) and pd.isna(value)):
            return ""
        if isinstance(value, (int, float)) and float(value).is_integer():  # numpy numbers included
            return f"{int(value):,}"
        return str(value)

    rows = []
    for _, r in df.iterrows():
        cells = []
        for col, _ in columns:
            style = CELL
            if col in status_cols:
                style = CELL | {"color": STATUS_COLORS.get(r[col], "#111827"), "fontWeight": "bold"}
            cells.append(html.Td(show(r[col]), style=style))
        rows.append(html.Tr(cells))
    return html.Table([html.Thead(html.Tr([html.Th(label, style=HEAD) for _, label in columns])),
                       html.Tbody(rows)], style={"width": "100%", "borderCollapse": "collapse"})


# ---------- layout ----------

app = Dash(__name__, title="Is Home Advantage Dying?")

answer_tab = html.Div([
    html.Div(style={"display": "flex", "gap": "30px", "alignItems": "center", "margin": "18px 0"}, children=[
        html.Div(style={"flex": "1"}, children=[
            html.Label("Leagues", style={"fontWeight": "bold"}),
            dcc.Checklist(id="leagues", inline=True, value=list(LEAGUES.league_key),
                          options=[{"label": f" {n}  ", "value": k} for k, n in zip(LEAGUES.league_key,
                                                                                    LEAGUES.league_name)]),
        ]),
        html.Div(style={"flex": "1.3"}, children=[
            html.Label("Seasons", style={"fontWeight": "bold"}),
            dcc.RangeSlider(id="seasons", min=FIRST, max=LAST, step=1, value=[FIRST, LAST],
                            marks={s: LABEL[s][2:] for s in range(FIRST, LAST + 1, 3)} | {LAST: LABEL[LAST][2:]}),
        ]),
    ]),

    html.Div(id="kpis", style={"display": "flex", "gap": "14px", "marginBottom": "10px"}),
    html.Div(style=GRID, children=[
        dcc.Graph(id="chart-results"),
        dcc.Graph(id="chart-bookmakers"),
        html.Div([dcc.Graph(id="chart-leagues"), note(
            "for each match we take the home team's points minus the away team's points: a home win is ",
            html.B("+3"), " (3 − 0), a draw ", html.B("0"), " (1 − 1), an away win ", html.B("−3"),
            " (0 − 3). Each bar is the average over all matches. Above 0, home teams do better; at 0 there "
            "is no home advantage; ", html.B("below 0, away teams do better"), ".",
        )]),
        html.Div([dcc.Graph(id="chart-capacity"), note(
            "the same measure for each team: its average points per game at home minus its average points "
            "per game away. Each dot is one team; hover to see its name. r is the correlation (0 = no link, "
            "1 = perfect). A team with few matches gives a noisy dot, so only teams with at least this many "
            "home matches are shown:",
            dcc.Slider(id="min-matches", min=19, max=190, step=19, value=MIN_HOME_MATCHES,
                       marks={k: f"{k // 19} season{'s' if k > 19 else ''}" for k in range(19, 191, 38)}),
        )]),
        html.Div([dcc.Graph(id="chart-cards"), note(
            "for each match, the away team's yellow cards minus the home team's. Above 0, away players are "
            "booked more often than home players. If the crowd pushes the referee to favour the home team, "
            "the bars should drop when the crowd disappears, and come back with it.",
        )]),
        html.Div([dcc.Graph(id="chart-cards-season"), note(
            "the same card gap season by season, with the gap in fouls (also called by the referee). "
            "The data cannot tell a referee who whistles less from players who foul less: both "
            "explanations involve the missing crowd.",
        )]),
    ]),
    html.P(id="footer", style={"color": "#6b7280", "fontSize": "12px", "marginTop": "12px"}),
])

health_tab = html.Div(style={"marginTop": "18px"}, children=[
    html.Div(id="health-cards", style={"display": "flex", "gap": "14px", "marginBottom": "14px"}),
    html.Div(style=GRID, children=[
        dcc.Graph(id="chart-runs"),
        html.Div([html.H4("Last runs", style={"margin": "8px 0"}), html.Div(id="runs-table")]),
    ]),
    html.H4("Run details", style={"margin": "22px 0 4px"}),
    html.P("Pick a run in the list, or click its bar in the run history.",
           style={"fontSize": "12.5px", "color": "#6b7280", "margin": "0 0 8px"}),
    dcc.Dropdown(id="run-picker", clearable=False, style={"maxWidth": "620px"}),
    html.Div(style=NOTE | {"marginTop": "10px"}, children=[
        html.B("Severities: "), html.B("stop", style={"color": RED}),
        " stops the pipeline before loading (the warehouse keeps its previous state); ",
        html.B("quarantine", style={"color": ORANGE}), " sets the failing rows aside with the reason; ",
        html.B("warn", style={"color": AMBER}), " records the problem and removes nothing.",
    ]),
    html.Div(id="run-detail"),
])

app.layout = html.Div(style={"fontFamily": "Helvetica, Arial, sans-serif", "maxWidth": "1200px",
                             "margin": "0 auto", "padding": "20px", "color": "#111827"}, children=[
    html.H1("Is Home Advantage Dying?", style={"marginBottom": "4px", "color": BLUE}),
    html.P("Home advantage in Europe's top 5 football leagues before COVID, behind closed doors (dates per league, mostly 2020–21) and "
           "since fans returned, and whether bookmakers priced it correctly.", style={"color": "#374151"}),
    html.P(SOURCE_TEXT, style={"color": "#6b7280", "fontSize": "12px", "marginTop": "-6px"}),
    dcc.Location(id="url"),
    dcc.Interval(id="refresh", interval=10_000),
    dcc.Store(id="data-version", data=data_version()),
    dcc.Tabs(id="tabs", value="answer", children=[
        dcc.Tab(label="The answer", value="answer", children=answer_tab),
        dcc.Tab(label="Pipeline health", value="health", children=health_tab),
    ]),
])


# ---------- callbacks ----------

@app.callback(Output("tabs", "value"), Input("url", "hash"))
def open_tab(url_hash):
    """http://127.0.0.1:8050/#health opens the Pipeline health tab directly."""
    return "health" if url_hash == "#health" else "answer"


@app.callback(Output("data-version", "data"), Input("refresh", "n_intervals"), State("data-version", "data"))
def watch_runs(_, current):
    """Every 10 s: has a new pipeline run finished? Only then are the charts redrawn."""
    latest = data_version()
    return latest if latest != current else no_update


@app.callback(
    Output("kpis", "children"), Output("chart-results", "figure"), Output("chart-bookmakers", "figure"),
    Output("chart-leagues", "figure"), Output("footer", "children"),
    Input("leagues", "value"), Input("seasons", "value"), Input("data-version", "data"),
)
def update_trends(leagues, seasons, _version):
    params = [leagues or ["none"], seasons[0], seasons[1]]

    # Three figures: home win % in each crowd period
    periods = query(f"""
        SELECT f.crowd_period, avg(f.is_home_win) AS home_win, avg(f.home_points - f.away_points) AS ppg_gap,
               count(*) AS matches
        FROM fact_match f JOIN dim_date d USING (date_key)
        WHERE {WHERE} GROUP BY 1 ORDER BY 1""", params)
    cards = [card(r.crowd_period[3:], f"{100 * r.home_win:.1f}% home wins",
                  f"home teams earn {r.ppg_gap:+.2f} points per game more · {int(r.matches):,} matches",
                  PERIOD_COLORS[r.crowd_period]) for _, r in periods.iterrows()]

    # Chart 1: share of home wins, draws and away wins by season
    by_season = query(f"""
        SELECT f.season_key, avg(is_home_win) AS home, avg(is_draw) AS draw, avg(is_away_win) AS away,
               avg(prob_home) AS predicted
        FROM fact_match f WHERE {WHERE} GROUP BY 1 ORDER BY 1""", params)
    x = list(by_season.season_key)
    fig1 = go.Figure()
    for col, name, color in [("home", "Home win", BLUE), ("draw", "Draw", GREY), ("away", "Away win", ORANGE)]:
        fig1.add_scatter(x=x, y=100 * by_season[col], name=name, mode="lines+markers", line=dict(color=color))
    layout_figure(shade_closed_doors(season_axis(fig1, x)), "1. Results by season", "% of matches")

    # Chart 2: what the odds predicted against what happened
    fig2 = go.Figure()
    fig2.add_scatter(x=x, y=100 * by_season["home"], name="Actual home wins", mode="lines+markers",
                     line=dict(color=BLUE))
    fig2.add_scatter(x=x, y=100 * by_season["predicted"], name="Predicted by the odds", mode="lines+markers",
                     line=dict(color=ORANGE, dash="dash"))
    layout_figure(shade_closed_doors(season_axis(fig2, x)), "2. Did bookmakers price it correctly?",
                  "home win %")

    # Chart 3: home advantage (points per game gap) by league and period, plus all selected leagues
    fig3 = league_period_bars("f.home_points - f.away_points", params,
                              "3. Home advantage by league and period", "home − away points per game")

    runs = query("SELECT ended_at, rows_loaded, rows_quarantined FROM etl_run_log "
                 "WHERE status = 'success' ORDER BY ended_at DESC LIMIT 1")
    footer = ""
    if len(runs):
        run = runs.iloc[0]
        footer = (f"Data: football-data.co.uk, football-data.org, Wikipedia. Last pipeline run "
                  f"{run.ended_at:%Y-%m-%d %H:%M}: {int(run.rows_loaded):,} matches loaded, "
                  f"{int(run.rows_quarantined)} quarantined.")
    return cards, fig1, fig2, fig3, footer


@app.callback(Output("chart-capacity", "figure"), Input("leagues", "value"), Input("seasons", "value"),
              Input("min-matches", "value"), Input("data-version", "data"))
def update_capacity(leagues, seasons, min_matches, _version):
    # A team's gap is noisy when it played few matches (one season = 19 home games), so the user sets a minimum.
    teams = query(f"""
        WITH home AS (SELECT home_team_key AS team_key, avg(home_points) AS ppg_home, count(*) AS n
                      FROM fact_match f WHERE {WHERE} GROUP BY 1),
             away AS (SELECT away_team_key AS team_key, avg(away_points) AS ppg_away
                      FROM fact_match f WHERE {WHERE} GROUP BY 1)
        SELECT t.team_name, l.league_name, t.capacity, ppg_home - ppg_away AS home_advantage, n
        FROM home JOIN away USING (team_key) JOIN dim_team t USING (team_key)
        JOIN dim_league l ON l.league_key = t.league_key
        WHERE t.capacity IS NOT NULL AND n >= ?""", [leagues or ["none"], seasons[0], seasons[1]] * 2 + [min_matches])
    fig = go.Figure()
    for league, part in teams.groupby("league_name"):
        fig.add_scatter(x=part.capacity, y=part.home_advantage, mode="markers", name=league,
                        marker=dict(color=LEAGUE_COLORS.get(league), size=8, opacity=0.8),
                        text=part.team_name, hovertemplate="%{text}<br>capacity %{x:,}<br>gap %{y:.2f}<extra></extra>")
    if len(teams) > 2:
        r = teams[["capacity", "home_advantage"]].corr().iloc[0, 1]
        title = f"4. Bigger stadium, bigger home advantage? (r = {r:.2f}, {len(teams)} teams)"
    else:
        title = "4. Bigger stadium, bigger home advantage? (too few teams: lower the minimum)"
    layout_figure(fig, title, "home − away points per game")
    fig.update_xaxes(title=None, ticksuffix=" seats")
    return fig


@app.callback(Output("chart-cards", "figure"), Output("chart-cards-season", "figure"),
              Input("leagues", "value"), Input("seasons", "value"), Input("data-version", "data"))
def update_referees(leagues, seasons, _version):
    params = [leagues or ["none"], seasons[0], seasons[1]]

    # Chart 5: yellow card gap by league and period
    fig5 = league_period_bars("f.away_yellow - f.home_yellow", params, "5. Did referees favour the home team?",
                              "away − home yellow cards per match")

    # Chart 6: yellow card gap and foul gap by season
    by_season = query(f"""
        SELECT f.season_key, avg(f.away_yellow - f.home_yellow) AS cards, avg(f.away_fouls - f.home_fouls) AS fouls
        FROM fact_match f WHERE {WHERE} GROUP BY 1 ORDER BY 1""", params)
    x = list(by_season.season_key)
    fig6 = go.Figure()
    fig6.add_scatter(x=x, y=by_season.cards, name="Yellow cards", mode="lines+markers", line=dict(color=BLUE))
    fig6.add_scatter(x=x, y=by_season.fouls, name="Fouls", mode="lines+markers", line=dict(color=ORANGE))
    layout_figure(shade_closed_doors(season_axis(fig6, x)), "6. Cards and fouls gap by season",
                  "away − home, per match")
    fig6.add_hline(y=0, line=dict(color="#111827", width=1.2))
    return fig5, fig6


def query_optional(sql, params=None):
    """Like query(), but an empty table when the table does not exist yet (warehouse built before it existed)."""
    try:
        return query(sql, params)
    except duckdb.CatalogException:
        return pd.DataFrame()


REVIEW_COLUMNS = ["accepted_rows", "new_rows", "review", "accepted_reason", "new_keys"]


def reviewed(tests):
    """Add the review columns when missing (runs made before findings were reviewed) and a short note:
    the reason it was accepted, or else an example failing row."""
    tests = tests.copy()
    for col in REVIEW_COLUMNS:
        if col not in tests:
            tests[col] = None
    tests["review"] = tests["review"].fillna("")
    tests["note"] = [f"accepted: {r}" if v == "accepted" and r else e
                     for v, r, e in zip(tests["review"], tests["accepted_reason"], tests["example"])]
    return tests


def with_t15(tests, run):
    """T15 runs inside the load step and is not in the test tables: rebuild its row from the run log."""
    if pd.notna(run.rows_loaded):
        adds_up = run.rows_staged == run.rows_loaded + run.rows_quarantined
        t15 = {"status": "pass" if adds_up else "FAIL", "failed_rows": 0 if adds_up else 1, "example": None,
               "review": "" if adds_up else "NEW"}
    else:
        t15 = {"status": "not run", "failed_rows": None, "example": "this run did not load"}
    t15_row = pd.DataFrame([{"test": "T15 rows staged = loaded + quarantined", "kind": "row count",
                             "severity": "stop", "table_name": "int_matches", **t15}])
    return reviewed(pd.concat([tests, t15_row]).sort_values("test") if len(tests) else t15_row)


def run_log_lines(run_id, started_at):
    """The log lines written by this run, from the log files we have (None when none of them has it)."""
    day = f"pipeline_{started_at:%Y-%m-%d}.log"
    paths = [p for d in LOG_DIRS if d.exists() for p in sorted(d.glob("*.log")) if p.name.endswith(day)]
    for path in paths:
        lines, inside = [], False
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if f"pipeline {run_id} started" in line:
                inside, lines = True, []
            if inside:
                lines.append(line)
                if f"pipeline {run_id} SUCCESS" in line or f"pipeline {run_id} FAILED" in line:
                    break
        if lines:
            return lines
    return None


def accept_form(r, run_id):
    """Under a NEW finding: a reason box and an Accept button, which add it to seeds/accepted_issues.csv.
    Not for a stop test (it always stops) nor for runs made before findings were reviewed."""
    if r.review != "NEW" or r.severity == "stop":
        return None
    keys = json.loads(r.new_keys) if isinstance(r.new_keys, str) and r.new_keys else []
    small = {"fontSize": "12px", "color": "#6b7280"}
    if not keys:
        return None
    if len(keys) > checks.MAX_KEYS:
        return html.Div(f"More than {checks.MAX_KEYS} new rows: too many to accept one by one. If they are all "
                        "acceptable, add a pattern (with *) to seeds/accepted_issues.csv by hand.", style=small)
    ident = {"test": r.test.split()[0], "run": run_id}
    shown = ", ".join(keys[:3]) + (f" and {len(keys) - 3} more" if len(keys) > 3 else "")
    return html.Div(style={"margin": "4px 0 10px 18px", "padding": "8px 10px", "background": "#fef2f2",
                           "borderRadius": "6px"}, children=[
        html.Div(f"Accept {len(keys)} row{'' if len(keys) == 1 else 's'}: {shown}", style=small),
        html.Div(style={"display": "flex", "gap": "8px", "marginTop": "6px", "alignItems": "center"}, children=[
            dcc.Input(id={"type": "accept-reason", **ident}, type="text", debounce=False,
                      placeholder="Why is this acceptable? (required, saved with it)",
                      style={"flex": "1", "padding": "5px 8px", "fontSize": "13px"}),
            html.Button("Accept", id={"type": "accept-btn", **ident}, n_clicks=0,
                        style={"padding": "5px 14px", "background": BLUE, "color": "white", "border": "none",
                               "borderRadius": "5px", "cursor": "pointer"}),
        ]),
        html.Div(id={"type": "accept-msg", **ident}, style={"fontSize": "12px", "marginTop": "6px"}),
    ])


@app.callback(Output({"type": "accept-msg", "test": MATCH, "run": MATCH}, "children"),
              Input({"type": "accept-btn", "test": MATCH, "run": MATCH}, "n_clicks"),
              State({"type": "accept-reason", "test": MATCH, "run": MATCH}, "value"),
              prevent_initial_call=True)
def accept_finding(n_clicks, reason):
    """The Accept button: writes the finding's new rows, with the reason, into seeds/accepted_issues.csv.
    The warehouse is not touched; the next run marks them accepted (after a push, the daily run too)."""
    if not n_clicks:
        raise PreventUpdate
    test_id, run_id = ctx.triggered_id["test"], ctx.triggered_id["run"]
    found = query("SELECT new_keys FROM data_test_history WHERE run_id = ? AND split_part(test, ' ', 1) = ?",
                  [run_id, test_id])
    keys = json.loads(found.new_keys.iloc[0]) if len(found) and found.new_keys.iloc[0] else []
    try:
        added = checks.accept_findings(test_id, keys, reason)
    except ValueError:
        return html.Span("Write the reason first: it is saved with the finding.", style={"color": RED})
    if added == 0:
        return html.Span("Already in seeds/accepted_issues.csv: nothing added. The next run shows it as accepted.",
                         style={"color": GREEN})
    return html.Span([html.B(f"Accepted: {added} line{'' if added == 1 else 's'} added to "
                             "seeds/accepted_issues.csv. ", style={"color": GREEN}),
                      "This run stays as it was; the next run on this computer shows it as accepted. "
                      "For the daily GitHub run, commit and push the file."])


@app.callback(Output("health-cards", "children"), Output("chart-runs", "figure"), Output("runs-table", "children"),
              Output("run-picker", "options"),
              Input("data-version", "data"), Input("tabs", "value"))
def update_health(_version, tab):
    if tab != "health":
        raise PreventUpdate  # drawn when the tab is opened (Dash does not render a hidden tab's content)
    runs = query("""
        SELECT run_id, started_at, status, steps, rows_staged, rows_loaded, rows_quarantined, message,
               date_diff('millisecond', started_at, ended_at) / 1000.0 AS seconds
        FROM etl_run_log ORDER BY started_at""")
    tests = query("SELECT * FROM data_test_results")
    newest = query("SELECT max(d.full_date) AS newest FROM fact_match f JOIN dim_date d USING (date_key)")
    last = runs.iloc[-1]
    tests = with_t15(tests, last)
    counts, reviews = tests["status"].value_counts(), tests["review"].value_counts()

    # cards
    newest_date = newest.newest.iloc[0].date()
    age = (date.today() - newest_date).days
    cards = [
        card("Last run", last.status.upper(),
             f"{last.started_at:%Y-%m-%d %H:%M} · {last.seconds:.1f} s · {last.steps}",
             STATUS_COLORS.get(last.status, GREY)),
        card("Rows in the last run", f"{int(last.rows_loaded):,} loaded" if pd.notna(last.rows_loaded) else "–",
             f"{int(last.rows_staged):,} staged = {int(last.rows_loaded):,} loaded + "
             f"{int(last.rows_quarantined)} set aside" if pd.notna(last.rows_loaded) else "", BLUE),
        card("Data tests", f"{counts.get('pass', 0)} of {len(tests)} pass",
             f"{reviews.get('accepted', 0)} accepted · {reviews.get('NEW', 0)} new · "
             f"{counts.get('FAIL', 0)} stop failures",
             RED if counts.get("FAIL", 0) else AMBER if reviews.get("NEW", 0) else GREEN),
        card("Freshness", f"{newest_date:%d %b %Y}", f"newest match, {age} day{'s' if age != 1 else ''} ago",
             GREEN if age <= 10 else AMBER),
    ]

    # run history chart: one bar per run, its height is the duration, its colour the status
    recent = runs.tail(25)
    labels = [f"{t:%m-%d %H:%M:%S}" for t in recent.started_at]
    fig = go.Figure(go.Bar(
        x=labels, y=recent.seconds, marker_color=[STATUS_COLORS.get(s, GREY) for s in recent.status],
        customdata=recent[["steps", "rows_loaded", "rows_quarantined", "status", "run_id"]].fillna("–").values,
        hovertemplate="%{x}<br>%{customdata[3]} in %{y:.1f} s<br>steps: %{customdata[0]}<br>"
                      "loaded %{customdata[1]}, quarantined %{customdata[2]}<br><i>click for details</i><extra></extra>"))
    layout_figure(fig, "Run history (height = duration; green = success, red = failed; click a bar)", "seconds")
    fig.update_xaxes(type="category", tickangle=-45)

    runs_table = html_table(
        runs.tail(8).iloc[::-1].assign(started=lambda d: d.started_at.dt.strftime("%m-%d %H:%M:%S"),
                                       seconds=lambda d: d.seconds.round(1)),
        [("started", "Started"), ("steps", "Steps"), ("status", "Status"), ("seconds", "Seconds"),
         ("rows_loaded", "Loaded"), ("rows_quarantined", "Set aside")], status_col="status")
    options = [{"label": f"{r.started_at:%Y-%m-%d %H:%M:%S}  ·  {r.status}  ·  {r.steps}", "value": r.run_id}
               for r in runs.iloc[::-1].itertuples()]
    return cards, fig, runs_table, options


@app.callback(Output("run-picker", "value"), Input("chart-runs", "clickData"), Input("run-picker", "options"),
              State("run-picker", "value"))
def select_run(click, options, current):
    """A click on a bar selects that run; otherwise keep the selection, or show the newest run."""
    if ctx.triggered_id == "chart-runs" and click:
        return click["points"][0]["customdata"][4]
    ids = [o["value"] for o in options or []]
    if current in ids:
        return no_update
    return ids[0] if ids else None


@app.callback(Output("run-detail", "children"), Input("run-picker", "value"), Input("data-version", "data"))
def update_run_detail(run_id, _version):
    """Everything about one run: summary, error, every data test, warnings, quarantined rows and its log."""
    if not run_id:
        raise PreventUpdate
    run = query("""SELECT *, date_diff('millisecond', started_at, ended_at) / 1000.0 AS seconds
                   FROM etl_run_log WHERE run_id = ? ORDER BY started_at DESC LIMIT 1""", [run_id]).iloc[0]
    tests = query_optional("SELECT * FROM data_test_history WHERE run_id = ?", [run_id])
    quarantine = query_optional("SELECT table_name, record_key, test, reason FROM quarantine_history "
                                "WHERE run_id = ? ORDER BY test, record_key", [run_id])

    def number(v):
        return f"{int(v):,}" if pd.notna(v) else "–"

    color = STATUS_COLORS.get(run.status, GREY)
    out = [html.Div(style={"display": "flex", "gap": "14px", "margin": "12px 0"}, children=[
        card("Status", run.status.upper(), f"run {run.run_id}", color),
        card("Duration", f"{run.seconds:.1f} s", f"{run.started_at:%Y-%m-%d %H:%M:%S} → {run.ended_at:%H:%M:%S}", BLUE),
        card("Steps", str(run.steps).replace(",", " → "),
             "new data downloaded" if "extract" in str(run.steps) else "rebuilt from saved files (--skip-extract)",
             BLUE),
        card("Rows", f"{number(run.rows_loaded)} loaded",
             f"{number(run.rows_extracted)} extracted → {number(run.rows_staged)} staged → "
             f"{number(run.rows_loaded)} loaded + {number(run.rows_quarantined)} set aside", BLUE),
    ])]
    if run.message:
        out.append(html.Div(style=NOTE | {"borderLeft": f"3px solid {RED}", "color": RED},
                            children=[html.B("Error: "), run.message]))
    if run.fingerprint:
        out.append(html.P(f"Fingerprint: {run.fingerprint}",
                          style={"fontSize": "12px", "color": "#6b7280", "fontFamily": "Menlo, monospace"}))

    # warnings, quarantine and stop failures in one short list
    if len(tests):
        tests = with_t15(tests, run)
        issues = tests[~tests.status.isin(["pass", "not run"])]
        new = issues[issues.review != "accepted"]
        accepted = issues[issues.review == "accepted"]

        def rows(n):
            return f"{number(n)} row{'' if n == 1 else 's'}"

        def finding(r, text):
            return html.Li([html.B(r.status, style={"color": STATUS_COLORS.get(r.status, GREY)}),
                            f"  {r.test}: {text}"])

        out.append(html.H4(f"New findings ({len(new)})", style={"margin": "14px 0 6px",
                                                                  "color": RED if len(new) else GREEN}))
        out.append(html.Ul([html.Div([
                                finding(r, f"{rows(r.new_rows if pd.notna(r.new_rows) else r.failed_rows)}"
                                        + (f" (e.g. {r.example})" if r.example else "")
                                        + ("" if r.review == "NEW" else "  [run made before findings were reviewed]")),
                                accept_form(r, run.run_id)])
                            for r in new.itertuples()], style={"fontSize": "13px"})
                   if len(new) else html.P("None: every finding of this run was already reviewed and accepted.",
                                           style={"fontSize": "13px"}))
        out.append(html.H4(f"Accepted findings ({len(accepted)}): known, reviewed, with the reason",
                           style={"margin": "14px 0 6px", "color": "#64748b"}))
        out.append(html.Ul([finding(r, f"{rows(r.failed_rows)}, accepted: {r.accepted_reason}")
                            for r in accepted.itertuples()], style={"fontSize": "13px", "color": "#374151"})
                   if len(accepted) else html.P("None.", style={"fontSize": "13px"}))
        out.append(html.P(["The list of accepted findings is ", html.Code("seeds/accepted_issues.csv"),
                           ". Accepting a finding changes nothing in the data: a quarantined row is still set "
                           "aside. It records that a person looked at it and why it happens."],
                          style={"fontSize": "12px", "color": "#6b7280"}))
        out.append(html.H4(f"All data tests ({len(tests)})", style={"margin": "14px 0 6px"}))
        out.append(html_table(tests, [("test", "Test"), ("kind", "Kind"), ("severity", "Severity"),
                                      ("failed_rows", "Failing rows"), ("status", "Result"),
                                      ("review", "Review"), ("note", "Reason accepted / example")],
                              status_col=["status", "review"]))
        out.append(html.H4(f"Quarantine: rows set aside by this run ({len(quarantine)})", style={"margin": "14px 0 6px"}))
        out.append(html_table(quarantine, [("table_name", "Table"), ("record_key", "Row"), ("test", "Test"),
                                           ("reason", "Reason")]) if len(quarantine)
                   else html.P("No rows set aside.", style={"fontSize": "13px"}))
    else:
        reason = ("this run did not include the quality step" if "quality" not in str(run.steps)
                  else "it stopped before the quality step, or it ran before test history was kept (23 Nov 2026)")
        out.append(html.P(f"No data test results were saved for this run: {reason}.",
                          style={"fontSize": "13px", "color": "#6b7280", "marginTop": "14px"}))

    lines = run_log_lines(run.run_id, run.started_at)
    out.append(html.Details(style={"marginTop": "14px"}, children=[
        html.Summary(f"Log of this run ({len(lines)} lines)" if lines else
                     "Log of this run: not on this machine (e.g. a run on GitHub Actions)",
                     style={"cursor": "pointer", "fontWeight": "bold", "fontSize": "13px"}),
        html.Pre("\n".join(lines or []), style={"fontSize": "11.5px", "background": "#f8fafc", "padding": "10px",
                                                "maxHeight": "420px", "overflow": "auto", "whiteSpace": "pre-wrap"}),
    ]))
    return out


if __name__ == "__main__":
    app.run(debug=False, port=8050)
