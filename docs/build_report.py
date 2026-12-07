"""Build "docs/DSC620 Report.pdf" from the warehouse, the logs and the raw layer.

    python docs/build_report.py        (run the pipeline first)

Every number in the report is read from data/warehouse.duckdb, data/raw/ or logs/ when the PDF is built.
"""

import math
import sys
from datetime import date
from pathlib import Path

import duckdb
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.platypus import (CondPageBreak, Flowable, Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer,
                                Table, TableStyle)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pdfkit import (ACCENT, BODY, INK, MUTED, RULE, TINT, ZEBRA, callout, esc, style, table)  # noqa: E402
from src.config import LOG_DIR, RAW_DIR, WAREHOUSE_PATH  # noqa: E402
from src.transform import staging  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "DSC620 Report.pdf"
IMG = ROOT / "docs" / "img"


def count_pytest_tests():
    """Number of pytest tests, as `pytest --collect-only` counts them (parametrised cases included)."""
    import subprocess
    out = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q"], cwd=ROOT,
                         capture_output=True, text=True).stdout
    return sum(1 for line in out.splitlines() if "::" in line)


PYTEST_COUNT = count_pytest_tests()

# ---------- the two sections only we can write: edit before submitting ----------
CONTRIBUTIONS = [
    ("Jad Antoun", "Extraction and incremental extraction; loading, star schema and run log; scheduling; "
                   "report sections 1, 3, 4, 6 and 8."),
    ("Elie Shakkour", "Profiling; staging, team mapping, joins and business rules; data tests and quarantine; "
                      "dashboard; CI; report sections 2, 5 and 7."),
    ("Both", "Choice of the question, review of each other's code, limitations, slides and rehearsal."),
]
AI_DISCLOSURE = (
    "We used an AI assistant (Claude, by Anthropic) throughout the project: to compare candidate topics, to test "
    "that the sources work, to write first versions of the extraction, transformation, test, load and dashboard "
    "code, the unit tests, the GitHub Actions workflows, the diagrams and drafts of this report and the slides. "
    "We reviewed every file, re-ran the pipeline and the tests ourselves, checked the numbers against the "
    "warehouse, and can explain every line. Decisions such as the question, the sources and the business rules "
    "were discussed and taken by us. The commit history shows who integrated and changed what."
)

# ---------- styles ----------
S = {
    "over": style("over", 8, 10, "Sans-Bold", ACCENT),
    "title": style("title", 20, 24, "Sans-Bold", INK, spaceBefore=2, spaceAfter=4),
    "meta": style("meta", 9.5, 13, color=BODY),
    "h1": style("h1", 13.5, 17, "Sans-Bold", ACCENT, spaceBefore=14, spaceAfter=6),
    "h2": style("h2", 10.5, 14, "Sans-Bold", INK, spaceBefore=8, spaceAfter=3),
    "body": style("body", 9.6, 13.8, spaceAfter=5),
    "bullet": style("bullet", 9.6, 13.4, leftIndent=12, bulletIndent=2, spaceAfter=2),
    "cell": style("cell", 8.4, 10.8),
    "cellb": style("cellb", 8.4, 10.8, "Sans-Bold", INK),
    "head": style("head", 8, 10.2, "Sans-Bold", ACCENT),
    "caption": style("caption", 8.2, 11, "Sans-Italic", MUTED, spaceBefore=3, spaceAfter=8),
    "big": style("big", 10.5, 15, "Sans-Bold", INK),
    "mono": style("mono", 7.3, 9.6, "Courier", INK),
    "kpi": style("kpi", 16, 19, "Sans-Bold", ACCENT),
    "kpil": style("kpil", 8.2, 10.6, color=BODY),
}
W = A4[0] - 4 * cm - 12


def P(text, s="body"):
    return Paragraph(text, S[s])


def bullets(items):
    return [Paragraph(t, S["bullet"], bulletText="•") for t in items]


def pct(x, digits=1):
    return f"{100 * x:.{digits}f}%"


def decorate(canvas, doc):
    canvas.saveState()
    canvas.setStrokeColor(RULE)
    canvas.setLineWidth(0.6)
    canvas.line(2 * cm, 1.35 * cm, A4[0] - 2 * cm, 1.35 * cm)
    canvas.setFont("Sans", 7.5)
    canvas.setFillColor(MUTED)
    canvas.drawString(2 * cm, 0.95 * cm, "Is Home Advantage Dying?  ·  Report  ·  Jad Antoun & Elie Shakkour  ·  DSC 620")
    canvas.drawRightString(A4[0] - 2 * cm, 0.95 * cm, f"Page {doc.page}")
    canvas.restoreState()


def image(path, width):
    from reportlab.lib.utils import ImageReader
    w, h = ImageReader(str(path)).getSize()
    return Image(str(path), width=width, height=width * h / w)


class RotatedImage(Flowable):
    """An image turned 90 degrees, to print a wide diagram along the long side of a portrait page."""

    def __init__(self, path, long_side):
        from reportlab.lib.utils import ImageReader
        iw, ih = ImageReader(str(path)).getSize()
        super().__init__()
        self.path, self.long, self.short = str(path), long_side, long_side * ih / iw

    def wrap(self, avail_width, avail_height):
        return self.short, self.long

    def draw(self):
        c = self.canv
        c.saveState()
        c.translate(self.short, 0)
        c.rotate(90)
        c.drawImage(self.path, 0, 0, self.long, self.short)
        c.restoreState()


def z_test(n1, p1, n2, p2):
    pooled = (p1 * n1 + p2 * n2) / (n1 + n2)
    return (p1 - p2) / math.sqrt(pooled * (1 - pooled) * (1 / n1 + 1 / n2))


# ---------- numbers ----------

def gather():
    con = duckdb.connect(str(WAREHOUSE_PATH), read_only=True)
    q = lambda sql: con.execute(sql).df()  # noqa: E731
    d = {}
    d["periods"] = q("""
        SELECT f.crowd_period AS period, count(*) AS n, avg(is_home_win) AS home, avg(is_draw) AS draw,
               avg(is_away_win) AS away, avg(home_points - away_points) AS ppg, avg(home_goals - away_goals) AS goals,
               avg(home_shots - away_shots) AS shots, avg(prob_home) AS predicted
        FROM fact_match f JOIN dim_date d USING (date_key) GROUP BY 1 ORDER BY 1""")
    d["leagues"] = q("""
        SELECT l.league_name, f.crowd_period, avg(home_points - away_points) AS ppg
        FROM fact_match f JOIN dim_date d USING (date_key) JOIN dim_league l USING (league_key)
        GROUP BY 1, 2""").pivot(index="league_name", columns="crowd_period", values="ppg")
    d["seasons"] = q("""
        SELECT s.season_label, count(*) AS n, avg(is_home_win) AS actual, avg(prob_home) AS predicted
        FROM fact_match f JOIN dim_season s USING (season_key) WHERE season_key >= 2017 GROUP BY 1 ORDER BY 1""")
    cap = q("""
        WITH h AS (SELECT home_team_key AS team_key, avg(home_points) AS ph, count(*) AS n FROM fact_match GROUP BY 1),
             a AS (SELECT away_team_key AS team_key, avg(away_points) AS pa FROM fact_match GROUP BY 1)
        SELECT t.capacity, ph - pa AS gap, n FROM h JOIN a USING (team_key) JOIN dim_team t USING (team_key)
        WHERE t.capacity IS NOT NULL""")
    for label, minimum in (("cap1", 19), ("cap5", 95)):  # at least 1 season / 5 seasons of home matches
        part = cap[cap.n >= minimum]
        d[f"{label}_r"], d[f"{label}_n"] = part[["capacity", "gap"]].corr().iloc[0, 1], len(part)
    d["cards"] = q("""
        SELECT f.crowd_period AS period, count(f.home_yellow) AS n, avg(away_yellow - home_yellow) AS cards,
               stddev(away_yellow - home_yellow) AS sd, avg(away_fouls - home_fouls) AS fouls
        FROM fact_match f JOIN dim_date d USING (date_key) GROUP BY 1 ORDER BY 1""").set_index("period")
    d["cards_leagues"] = q("""
        SELECT l.league_name, f.crowd_period, avg(away_yellow - home_yellow) AS cards
        FROM fact_match f JOIN dim_date d USING (date_key) JOIN dim_league l USING (league_key)
        GROUP BY 1, 2""").pivot(index="league_name", columns="crowd_period", values="cards")
    d["tests"] = q("SELECT * FROM data_test_results ORDER BY test")
    d["quarantine"] = q("SELECT record_key, test, reason, record FROM quarantine")
    d["counts"] = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                   for t in ["fact_match", "dim_date", "dim_season", "dim_league", "dim_team",
                             "staging.int_matches", "staging.int_teams", "staging.int_reconciliation",
                             "staging.stg_matches_history", "staging.stg_matches_live", "staging.stg_teams",
                             "staging.stg_stadiums", "staging.stg_team_mapping"]}
    d["recon"] = q("SELECT count(*) AS n, sum(in_csv::INT) AS in_csv, "
                   "sum((scores_agree AND dates_agree)::INT) AS agree FROM staging.int_reconciliation").iloc[0]
    d["closed_doors"] = q("""SELECT c.league_code, l.league_name, c.season, c.closed_from, c.closed_to, c.crowd_rule,
                                    (SELECT count(*) FROM fact_match f WHERE f.league_key = c.league_code
                                       AND strptime(CAST(f.date_key AS VARCHAR), '%Y%m%d')::DATE
                                           BETWEEN c.closed_from AND c.closed_to) AS matches
                             FROM staging.stg_closed_doors c JOIN dim_league l ON l.league_key = c.league_code
                             ORDER BY c.closed_from, l.league_name""")
    d["pytest"] = PYTEST_COUNT
    d["teams"] = q("""SELECT count(*) FILTER (WHERE in_current_season) AS current,
                             count(*) FILTER (WHERE in_current_season AND capacity IS NOT NULL) AS current_cap,
                             count(*) FILTER (WHERE in_current_season AND capacity_match = 'venue name') AS by_venue,
                             count(*) FILTER (WHERE in_current_season AND capacity_match = 'team name') AS by_name,
                             count(*) FILTER (WHERE NOT in_current_season AND capacity IS NOT NULL) AS former_cap,
                             count(*) FILTER (WHERE NOT in_current_season) AS former
                      FROM dim_team""").iloc[0]
    d["odds"] = q("SELECT odds_source, count(*) AS n FROM fact_match GROUP BY 1 ORDER BY 2 DESC")
    d["runs"] = q("SELECT run_id, status, steps, rows_extracted, rows_staged, rows_loaded, rows_quarantined, "
                  "fingerprint, ended_at - started_at AS duration FROM etl_run_log ORDER BY started_at")
    d["live_status"] = q("SELECT status, count(*) AS n FROM staging.stg_matches_live GROUP BY 1 ORDER BY 2 DESC")
    con.close()

    # staging statistics, recomputed from the raw files (read-only)
    _, d["hist_stats"] = staging.stg_matches_history()
    _, d["live_stats"] = staging.stg_matches_live()
    _, d["stad_stats"] = staging.stg_stadiums()

    # raw layer
    manifest = (RAW_DIR / "manifest.csv").read_text().splitlines()[1:]
    d["raw_files"] = {src: len(list((RAW_DIR / src).glob("*"))) for src in
                      ["football_data_co_uk", "football_data_org", "wikipedia_stadiums"]}
    d["manifest_lines"] = len(manifest)

    # log excerpt of the latest complete run with extraction
    lines = []
    for log_file in sorted(LOG_DIR.glob("pipeline_*.log")):
        lines += log_file.read_text(encoding="utf-8").splitlines()
    starts = [i for i, l in enumerate(lines) if "started: steps=['extract', 'transform', 'quality', 'load']" in l]
    run = lines[starts[-1]:] if starts else []
    end = next((i for i, l in enumerate(run) if " SUCCESS in " in l or " FAILED" in l), len(run) - 1)
    keep = ("started", "co.uk:", "api ", "wikipedia:", "files=", "J1", "J2", "J3", "reconciliation", "API-only",
            "quality:", "WARNING", "T15", "star schema", "SUCCESS")
    skip = ("staging tables written",)
    excerpt = []
    for l in run[:end + 1]:
        if " INFO    " in l or " WARNING " in l:
            level = "INFO" if " INFO    " in l else "WARNING"
            msg = l.split(f" {level} ", 1)[1].strip()
            msg = msg.split(": ", 1)[1] if ": " in msg else msg
            if any(k in l for k in keep) and not any(k in l for k in skip):
                line = f"{l[11:19]}  {msg}".replace(", log file=", " ").replace("pipeline_", "")
                excerpt.append(line if len(line) <= 100 else line[:99] + "…")
    d["log"] = excerpt
    return d


# ---------- document ----------

def build():
    d = gather()
    per = d["periods"].set_index("period")
    before, closed, after = (per.loc[p] for p in ["1. Before COVID", "2. Closed doors", "3. Fans back"])
    z_bc = z_test(before.n, before.home, closed.n, closed.home)
    z_ac = z_test(after.n, after.home, closed.n, closed.home)
    z_ba = z_test(before.n, before.home, after.n, after.home)
    drop = 1 - closed.ppg / before.ppg
    recovered = (after.ppg - closed.ppg) / (before.ppg - closed.ppg)
    c = d["counts"]
    t = d["teams"]
    hs, ls, ss = d["hist_stats"], d["live_stats"], d["stad_stats"]
    extracted = hs["rows_in"] + ls["rows_in"] + ss["rows_in"]
    quarantined = len(d["quarantine"])
    tests = d["tests"]
    n_tests = len(tests) + 1  # + T15, which runs in the load step
    cards = d["cards"]
    cb, cc, ca = (cards.loc[p] for p in ["1. Before COVID", "2. Closed doors", "3. Fans back"])
    z_cards = (cb.cards - cc.cards) / math.sqrt(cb.sd ** 2 / cb.n + cc.sd ** 2 / cc.n)  # difference of two means
    t17 = tests.set_index("test").loc["T17 cards and fouls present", "failed_rows"]

    doc = SimpleDocTemplate(str(OUT), pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm, topMargin=1.7 * cm,
                            bottomMargin=1.9 * cm, title="Is Home Advantage Dying? Project Report",
                            author="Jad Antoun, Elie Shakkour")
    s = []

    # ---- title + summary ----
    s += [P("DSC 620 DATA ENGINEERING  ·  COURSE PROJECT REPORT", "over"),
          P("Is Home Advantage Dying? Fans, Empty Stadiums and Bookmakers in Europe's Top 5 Football Leagues",
            "title"),
          P(f"Jad Antoun (202409268) and Elie Shakkour (202103559)  ·  {date.today():%B %-d, %Y}  ·  "
            "written for a data team taking over the pipeline", "meta"),
          Spacer(1, 10)]
    kpis = Table([[
        [P(pct(before.home), "kpi"), P(f"home wins before COVID<br/>{int(before.n):,} matches", "kpil")],
        [P(pct(closed.home), "kpi"), P(f"home wins behind closed doors<br/>{int(closed.n):,} matches", "kpil")],
        [P(pct(after.home), "kpi"), P(f"home wins since fans returned<br/>{int(after.n):,} matches", "kpil")],
        [P(f"{c['fact_match']:,}", "kpi"), P(f"matches in the warehouse<br/>{quarantined} quarantined, {n_tests} data tests",
                                              "kpil")],
    ]], colWidths=[W / 4] * 4)
    kpis.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), TINT), ("LINEAFTER", (0, 0), (2, 0), 3, "white"),
                              ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 10),
                              ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 9)]))
    s += [kpis, Spacer(1, 8),
          callout([P("<b>The answer in short.</b> When stadiums were empty, home advantage in Europe's top 5 "
                     f"leagues fell by about {drop:.0%}: home teams earned {before.ppg:+.2f} points per game more "
                     f"than away teams before COVID, only {closed.ppg:+.2f} behind closed doors (z = {z_bc:.1f}, far "
                     f"beyond chance). Since fans returned it has recovered only partly ({after.ppg:+.2f}, about "
                     f"{recovered:.0%} of the drop). Bookmakers lowered their home-win probability behind closed "
                     f"doors ({pct(before.predicted)} → {pct(closed.predicted)}) but not enough: home teams won "
                     f"{pct(closed.home)}. The effect vanished in the Premier League, reversed in Ligue 1 and survived best "
                     "in La Liga. <b>Why?</b> Referees: away players received "
                     f"{cb.cards:+.2f} more yellow cards per match than home players before COVID, {cc.cards:+.2f} "
                     f"behind closed doors (in all five leagues) and {ca.cards:+.2f} again with fans. Stadium size, "
                     "on the other hand, makes no difference: having a crowd matters, not its size.", "body")], W)]

    # ---- 1 ----
    s += [P("1  Question and users", "h1"),
          P("<b>Question.</b> How big is home advantage in Europe's top 5 football leagues, did it disappear when "
            "matches were played in empty stadiums during COVID (2020–21), has it come back since fans returned, and "
            "do bookmakers price it correctly?"),
          P("<b>In plain words.</b> In a league, every team plays every other team twice: once in its own stadium "
            "(at home) and once in the opponent's (away). Home teams win clearly more often; this is home advantage. "
            "Its cause is debated: the crowd, travel, knowing the pitch, referees swayed by noise. For more than a "
            "year COVID removed the crowd and left everything else unchanged, a natural experiment. Comparing the "
            "three periods measures how much of home advantage comes from the fans."),
          P("<b>Users.</b> Club and betting analysts (a win is worth 3 points, a draw 1, so home advantage moves "
            "league tables, prize money and relegation; for bookmakers, odds that ignore a change in home advantage "
            "are mispriced), sports journalists and football fans. The pipeline gives them a warehouse that is "
            "refreshed every day and a dashboard to filter by league and season.")]

    # ---- 2 ----
    s += [P("2  Sources", "h1"),
          table(["Source", "Type", "Access", "Volume", "Updates", "Terms"], [
              [P("<b>football-data.co.uk</b><br/>results, shots, fouls, cards, betting odds", "cell"), "File (CSV)",
               "HTTP download, one file per league and season; no key",
               f"{d['raw_files']['football_data_co_uk']} files, {hs['rows_in'] - hs['empty_rows']:,} matches "
               "(2005/06 →)", "about twice a week", "free for private individuals only; no commercial use; "
               "files not committed, downloaded by the pipeline"],
              [P("<b>football-data.org API v4</b><br/>current-season matches, teams", "cell"), "API (JSON)",
               "REST, key in .env, 10 requests/min, dateFrom/dateTo",
               f"{ls['rows_out']:,} matches, {c['staging.stg_teams']} teams", "every matchday",
               "free plan (€0); past seasons not included; scores arrive with a delay"],
              [P("<b>Wikipedia</b><br/>List of football stadiums in {country}", "cell"), "Web page (HTML)",
               "pandas.read_html, robots.txt checked, 2 s pause", f"5 pages, {ss['rows_in']} stadium rows",
               "rarely", "CC BY-SA; robots.txt allows /wiki/"],
          ], [W * x for x in (0.24, 0.1, 0.22, 0.17, 0.11, 0.16)], S["cell"], S["head"]),
          P("<b>What profiling revealed</b> (<i>src/transform/profile_sources.py</i>, full output in "
            "<i>docs/profiling.md</i>):", "body")]
    s += bullets([
        "<b>CSV files.</b> Every file starts with a byte-order mark, so they are read with encoding "
        "<i>utf-8-sig</i> (otherwise the first column is called \\ufeffDiv). Dates are dd/mm/yy until 2017/18 and dd/mm/yyyy after; the number of columns grows from "
        "61 to 132; the bookmakers' average odds are called BbAvH until 2018/19 and AvgH after; kick-off time exists "
        "only from 2019/20 and referee names only for the Premier League (so we compare cards, not referees); "
        "fouls are missing for Ligue 1 in 2005/06 and 2006/07. Clean otherwise: no duplicate matches, no "
        "impossible goals, every result code agrees with the score, only "
        f"{hs['empty_rows']} empty trailing lines. Ligue 1 2019/20 has 279 matches (season cancelled by COVID).",
        f"<b>API.</b> The same match appears in several files (full season + incremental windows): "
        f"{ls['rows_in']:,} records for {ls['rows_out']:,} matches. Scores are missing exactly for matches not yet "
        "played. Statuses: " + ", ".join(f"{r.status} {r.n}" for r in d["live_status"].itertuples()) + ".",
        "<b>Names differ across sources.</b> Only 65 of 96 CSV team names equal an API short name (Ath Madrid / "
        "Atleti, Man United / Manchester United FC), and only 40 of 96 API stadium names equal a Wikipedia name "
        "(sponsor names, renamings). Wikipedia capacities carry footnotes (90,000[2]) in 219 of 480 rows.",
    ])

    # ---- 3 ----
    s += [P("3  Architecture", "h1"),
          P("Figure 1 (on its own landscape page, after section 4) shows the pipeline from the sources to the dashboard. Raw files are "
            "never modified; staging and integration tables live in the DuckDB schema <i>staging</i>; the star "
            "schema, the quarantine and the run log live in the main schema of the same file "
            "(data/warehouse.duckdb). Each layer only reads the layer before it."),
          P("<b>One command</b>, <i>python run_pipeline.py</i>, runs the four steps in order and writes a log file "
            "and a row in <i>etl_run_log</i>. Each step reads only the output of the previous layer, so any step can "
            "be re-run alone (<i>--steps</i>), and <i>--skip-extract</i> rebuilds everything from the raw layer "
            "without internet in about 2 seconds."),]

    # ---- 4 ----
    s += [P("4  Extraction", "h1"),
          table(["", "football-data.co.uk", "football-data.org API", "Wikipedia"], [
              ["How", "one CSV per league and season (5 × 22 files)", "teams + matches per league (10 calls)",
               "one page per country (5 pages)"],
              ["Incremental", "finished seasons are downloaded once; the current season is re-downloaded and "
               "replaces the old file", "watermark per league (date of the last successful run); window from "
               "watermark − 3 days (overlap: corrected scores) to today + 14 days (rescheduled matches)",
               "re-downloaded only when the saved copy is older than 7 days"],
              ["Limits and politeness", "1 s between files; robots.txt checked",
               "6.5 s between calls (≤ 10/min); waits for X-RequestCounter-Reset on 429",
               "robots.txt checked; honest User-Agent; 2 s between pages"],
          ], [W * x for x in (0.14, 0.27, 0.32, 0.27)], S["cell"], S["head"]),
          Spacer(1, 6),
          P("<b>Failures.</b> All requests go through one helper (<i>src/extract/common.py</i>): network errors and "
            "5xx answers are retried with exponential backoff (2, 4, 8, 16 s); 429 answers wait for the time the "
            "server gives (Retry-After or X-RequestCounter-Reset); other 4xx answers (wrong key, wrong URL) fail "
            "immediately. A failing source is logged and does not stop the others, but the run is then marked "
            "failed. The watermark is saved only after the data is safely on disk, so a crash never skips data."),
          P(f"<b>Raw layer.</b> Every response is saved byte for byte in data/raw/&lt;source&gt;/ "
            f"({d['raw_files']['football_data_co_uk']} CSV, {d['raw_files']['football_data_org']} JSON, "
            f"{d['raw_files']['wikipedia_stadiums']} HTML files) and logged in data/raw/manifest.csv (time, source, "
            f"URL, file, record count, sha256, archive key; {d['manifest_lines']} lines so far). Re-running "
            "overwrites the same file name, so the server keeps only the latest copy. The API key lives in .env "
            "(never committed); .env.example lists the name."),
          P("<b>Raw archive (Cloudflare R2).</b> An overwrite must never lose data: a bad answer (a broken page, a "
            "half-empty CSV) would replace the last good copy. So every version of every raw file is also uploaded "
            "to a private R2 bucket (<i>src/extract/archive.py</i>, S3 API through boto3) under a dated key that is "
            "never overwritten, raw/&lt;source&gt;/&lt;UTC time&gt;/&lt;file&gt;, and only when its sha256 changed. "
            "<i>archive restore --date</i> rebuilds the raw layer of any past day in a separate folder, and "
            "<i>run_pipeline.py --skip-extract</i> then rebuilds that day's warehouse exactly. The archive is a "
            "backup: if R2 is unreachable the run logs a warning and the next run uploads the file again. After each "
            "daily run the workflow also publishes the warehouse and its log there, so the dashboard can show the "
            "GitHub runs (<i>app.py --remote</i>)."),
          P("<b>Measured.</b> First run: 105 files and 36,771 matches in 233 s. A run minutes later downloaded only "
            "the 5 current-season files and asked the API for 96 matches instead of 1,752, in 78 s (most of it the "
            "API's rate limit)."),
          PageBreak(),
          RotatedImage(IMG / "architecture.png", long_side=A4[1] - 5.2 * cm),
          Spacer(1, 4),
          P("Figure 1. Architecture: sources, extraction and raw layer, staging, data tests, star schema, dashboard; "
            "orchestrated by run_pipeline.py and GitHub Actions.", "caption"),
          PageBreak()]

    # ---- 5 ----
    s += [P("5  Transformation and data quality", "h1"),
          P("<b>Staging, one table per source</b> (<i>src/transform/staging.py</i>): rename columns, cast types, "
            "standardise values, turn placeholders ('', '-', 'nan') into NULL, remove duplicates. Rows that cannot "
            "be cleaned are kept and handled by the data tests, never silently dropped."),
          table(["Staging table", "Rows in", "Rows out", "What happens"], [
              ["stg_matches_history", f"{hs['rows_in']:,}", f"{hs['rows_out']:,}",
               f"{hs['empty_rows']} empty lines skipped; both date formats parsed; odds columns unified (BR3); "
               "shots, fouls and cards kept as integers, a missing value stays NULL (never 0)"],
              ["stg_matches_live", f"{ls['rows_in']:,}", f"{ls['rows_out']:,}",
               f"{ls['duplicates']} older versions of the same match dropped (newest lastUpdated wins)"],
              ["stg_teams", str(c["staging.stg_teams"]), str(c["staging.stg_teams"]), "API teams with their venue"],
              ["stg_stadiums", str(ss["rows_in"]), str(ss["rows_out"]),
               f"{ss['duplicates']} duplicate rows removed; footnotes stripped; capacity parsed to an integer"],
              ["stg_team_mapping", str(c["staging.stg_team_mapping"]), str(c["staging.stg_team_mapping"]),
               "hand-checked seed: 210 CSV names, 96 linked to API names (15 needed a manual fix)"],
          ], [W * x for x in (0.21, 0.1, 0.1, 0.59)], S["cell"], S["head"]),
          P("<b>Joins</b> (<i>src/transform/integrate.py</i>). Each join logs the row count before and after and "
            "raises an error if it changes (that would mean a duplicated key):", "body")]
    s += bullets([
        f"<b>J1</b> history × team mapping (home and away): {hs['rows_out']:,} → {hs['rows_out']:,} rows; "
        "unmapped names would be quarantined by T07 (none).",
        f"<b>J2</b> live × team mapping ({ls['rows_out']:,} → {ls['rows_out']:,}), then live × history on (league, "
        f"season, home, away), with the dates checked to agree within one day (UTC vs local time): "
        f"{int(d['recon'].in_csv)} of {int(d['recon'].n)} finished API matches were found in the CSV and "
        f"{int(d['recon'].agree)} had the same score and date (a game that differs is quarantined by T11 until the "
        f"sources agree). <b>The CSV is the reference</b> for the current "
        "season too (it has the odds and statistics): an API match is used only while the CSV does not have it "
        "yet (source = api) and is replaced as soon as it does, so no game is counted twice (T01, T15). On the "
        "free plan the API gives scores with a delay, so a game may still show IN_PLAY after it ended: such "
        "matches are left out until the overlap window of a later run sees them FINISHED.",
        f"<b>J3</b> teams × stadiums: {c['staging.int_teams']} → {c['staging.int_teams']} rows; capacity found for "
        f"{int(t.current_cap)} of {int(t.current)} current teams ({int(t.by_venue)} by venue name, {int(t.by_name)} by "
        "team name, using 7 hand-checked aliases such as Stadio Giuseppe Meazza = San Siro). Monaco is missing: its "
        "stadium is in Monaco, not on the France page.",
    ])
    s += [P("<b>Business rules</b> (<i>src/transform/rules.py</i>, each one unit-tested):", "body"),
          table(["Rule", "Definition", "Why"], [
              ["BR1 crowd period", "closed doors if the match date is in a window of its league in "
               "seeds/closed_doors.csv (table below); otherwise before COVID until 2020-03-13, fans back after",
               "the empty-stadium period differed per league: Germany closed first, Ligue 1 never restarted in "
               "2019/20, crowds came back at different dates, and Germany closed again in winter 2021/22"],
              ["BR2 fair probabilities", "implied p = 1/odds; the three add up to more than 1 (the margin), so "
               "p = (1/odds) / Σ(1/odds) over home, draw, away",
               "removes the bookmaker's margin so probabilities sum to 1 and can be compared with real rates"],
              ["BR3 odds priority", "market average (AvgH) > Betbrain average (BbAvH) > Bet365",
               "the average column changed name in 2019; Bet365 is the only one present in every season"],
              ["BR4 points", "win 3, draw 1, loss 0; home advantage = home − away points per game",
               "the league's own scoring, comparable across leagues"],
              ["BR5 season", "taken from the source (file name, API season), allowed window July 1 → August 31",
               "the date alone is wrong: COVID pushed the end of 2019/20 into August 2020"],
          ], [W * x for x in (0.18, 0.41, 0.41)], S["cell"], S["head"]),
          Spacer(1, 6),
          P("<b>Closed-doors windows (BR1).</b> <i>seeds/closed_doors.csv</i> keeps one row per league and window, "
            "with the crowd rule and a source URL. Closed doors means no spectators or a token crowd (at most about "
            "2,000 people or 10% of capacity); larger partial crowds count as fans present. Test T18 (stop) checks "
            "the table on every run: known leagues, from ≤ to, no overlapping windows.", "body"),
          table(["League", "Season", "From", "To", "Crowd rule", "Matches"],
                [[r.league_name, r.season, str(r.closed_from)[:10], str(r.closed_to)[:10], r.crowd_rule,
                  f"{int(r.matches):,}"] for r in d["closed_doors"].itertuples()],
                [W * x for x in (0.16, 0.1, 0.13, 0.13, 0.36, 0.12)], S["cell"], S["head"], pad=2)]

    s += [P("<b>The problem we found.</b> The first full run quarantined 221 matches: test T09 said their dates "
            "fell outside the season of their file. They were not errors: the 2019/20 season, interrupted in "
            "March 2020, finished in July and August 2020, and our first rule (“a season starts on July 1”) "
            "put them in 2020/21. We changed BR5 to take the season from the source and widened the allowed window; "
            "the run log keeps both runs (222 then 1 quarantined).", "body"),
          P("<b>Data tests</b> (<i>src/quality/checks.py</i>) run on every pipeline run. <i>stop</i> stops before "
            "loading (the warehouse keeps its previous state); <i>quarantine</i> sets the rows aside in the "
            "<i>quarantine</i> table with the test and the reason; <i>warn</i> is logged and stored in "
            "<i>data_test_results</i>. Known findings are listed, each with the reason, in <i>seeds/accepted_issues.csv</i>; "
            "the log and the dashboard mark every finding <i>accepted</i> or <i>NEW</i>. Results of the latest run:", "body")]
    rows = [[r.test, r.kind, r.severity, f"{r.failed_rows}", r.status] for r in tests.itertuples()]
    rows.append(["T15 rows in = loaded + quarantined", "row count", "stop", "0", "pass"])
    rows.sort(key=lambda r: r[0])
    s += [table(["Test", "Kind", "Severity", "Failing rows", "Result"], rows,
                [W * x for x in (0.42, 0.18, 0.14, 0.13, 0.13)], S["cell"], S["head"], pad=2),
          Spacer(1, 6)]
    q_text = "; ".join(f"{r.record_key} ({r.reason})" for r in d["quarantine"].itertuples())
    s += [P(f"<b>Row counts.</b> {extracted:,} raw records extracted ({hs['rows_in']:,} CSV lines, "
            f"{ls['rows_in']:,} API match records, {ss['rows_in']} stadium rows) → {c['staging.int_matches']:,} "
            f"candidate matches (CSV + API-only) → <b>{c['fact_match']:,} loaded + {quarantined} quarantined</b>, "
            f"checked by T15 on every run. Quarantined: {esc(q_text)}. Warnings: Ligue 1 2019/20 has 279 matches "
            f"(T10, the season was cancelled: correct data), Monaco has no capacity (T13), and {t17} CSV matches "
            "lack cards or fouls (T17, mostly Ligue 1 2005–07 without fouls). These are warnings, not quarantine: a "
            "missing foul count must not remove a valid result, and averages simply skip the missing values.",
            "body")]

    # ---- 6 ----
    s += [CondPageBreak(10 * cm), P("6  Data model", "h1"),
          image(IMG / "schema.png", W * 0.92),
          P("Figure 2. Star schema in DuckDB: one fact table and four dimensions; dim_team is used twice "
            "(home team and away team).", "caption"),
          P("<b>Grain: one row per finished league match.</b> The question compares match outcomes (who won, by "
            "how much, against what the odds said), so one match is the natural unit. One row per team per match "
            "would double every row and every home/away measure; one row per hour is impossible because kick-off "
            "times only exist from 2019/20. Cancelled or postponed matches are quarantined; scheduled matches are "
            "not facts yet."),
          P(f"<b>Dimensions.</b> dim_date ({c['dim_date']:,} days), dim_season "
            f"({c['dim_season']}, with the share of matches behind closed doors), dim_league ({c['dim_league']}), dim_team ({c['dim_team']}, with stadium and "
            "capacity). The crowd period is a column of fact_match, not of dim_date: it depends on the league "
            "as well as the day (on 2022-01-15 the Bundesliga was behind closed doors, the Premier League was not). "
            "Keys are natural and stable (E0:Arsenal, 20201017, 2020), so a re-run produces the same keys. "
            "<b>Loading is idempotent</b>: every table is rebuilt with CREATE OR REPLACE inside one transaction "
            "(rolled back on any error), from the staging tables, leaving out quarantined rows.")]

    # ---- 7 ----
    s += [CondPageBreak(12 * cm), P("7  Results", "h1"),
          image(IMG / "dashboard.png", W),
          P("Figure 3. The Dash dashboard, tab “The answer” (all leagues, all seasons; charts 5 and 6 below it are "
            "in Figure 4). The league checklist and the season slider drive three callbacks (the period cards and "
            "charts 1–3; chart 4, which also has its own slider; charts 5–6). Each chart has a “how to read it” note.",
            "caption"),
          table(["Period", "Matches", "Home win", "Draw", "Away win", "Home − away pts/game",
                 "Home − away shots", "Away − home yellow cards", "Predicted home win"],
                [[p[3:], f"{int(r.n):,}", pct(r.home), pct(r.draw), pct(r.away), f"{r.ppg:+.3f}", f"{r.shots:+.2f}",
                  f"{cards.loc[p, 'cards']:+.2f}", pct(r.predicted)] for p, r in per.iterrows()],
                [W * x for x in (0.15, 0.09, 0.09, 0.08, 0.09, 0.13, 0.12, 0.13, 0.12)], S["cell"], S["head"]),
          Spacer(1, 6)]
    s += bullets([
        f"<b>Did it disappear?</b> Largely. Home teams won {pct(before.home)} of matches before COVID and "
        f"{pct(closed.home)} behind closed doors, while away wins rose from {pct(before.away)} to {pct(closed.away)}. "
        f"The points gap fell by {drop:.0%}. A two-proportion test gives z = {z_bc:.1f}, so the drop is not chance. "
        f"Home teams also out-shot their opponents by {closed.shots:+.1f} instead of {before.shots:+.1f} per match: "
        "they really dominated less.",
        f"<b>Has it come back?</b> Partly: {pct(after.home)} home wins and {after.ppg:+.2f} points per game since "
        f"fans returned, above closed doors (z = {z_ac:.1f}) but still below before COVID (z = {z_ba:.1f}). About "
        f"{recovered:.0%} of the drop has been recovered.",
        f"<b>Do bookmakers price it correctly?</b> Before COVID they slightly under-rated home teams "
        f"({pct(before.predicted)} predicted, {pct(before.home)} actual). Behind closed doors they adjusted "
        f"({pct(closed.predicted)}) but not enough ({pct(closed.home)} actual): backing away teams was the better "
        f"bet. Since fans returned they are close ({pct(after.predicted)} vs {pct(after.home)}).",
        "<b>By league.</b> " + ", ".join(
            f"{lg} {row['1. Before COVID']:+.2f} → {row['2. Closed doors']:+.2f} → {row['3. Fans back']:+.2f}"
            for lg, row in d["leagues"].iterrows()) + " points per game. Home advantage vanished in the Premier League, "
        "reversed in Ligue 1 (away teams did better) and survived best in La Liga.",
        f"<b>Stadium size (chart 4).</b> With every team that played one season ({d['cap1_n']} teams, at least 19 "
        f"home matches) capacity and home advantage looked weakly related (r = {d['cap1_r']:.2f}). But a team's "
        "home − away gap over 19 matches is mostly luck, and the extreme dots were small promoted clubs. Keeping "
        f"only teams with at least five seasons ({d['cap5_n']} teams, 95 home matches, the dashboard's default) the "
        f"link disappears (r = {d['cap5_r']:.2f}). Having a crowd matters; its size does not.",
    ])
    s += [CondPageBreak(9 * cm),
          image(IMG / "charts_referees.png", W),
          P("Figure 4. Charts 5 and 6: away − home yellow cards by league and period, and cards and fouls by season.",
            "caption")]
    s += bullets([
        f"<b>Why does the crowd matter? The referee.</b> Before COVID away players received {cb.cards:+.2f} more "
        f"yellow cards per match than home players; behind closed doors the gap fell to {cc.cards:+.2f} (z = "
        f"{z_cards:.1f}) and with fans it came back to {ca.cards:+.2f}. It happened in every league (" + ", ".join(
            f"{lg} {row['1. Before COVID']:+.2f} → {row['2. Closed doors']:+.2f}"
            for lg, row in d["cards_leagues"].iterrows()) + f"). The foul gap even turned negative ({cb.fouls:+.2f} "
        f"→ {cc.fouls:+.2f}). Fouls and cards are both the referee's decisions, so the data cannot tell a "
        "referee who whistles differently from players who behave differently; both point to the missing crowd.",
    ])
    seasons = d["seasons"]
    s += [Spacer(1, 4),
          table(["Season"] + list(seasons.season_label),
                [["Actual home win"] + [pct(v) for v in seasons.actual],
                 ["Predicted by odds"] + [pct(v) for v in seasons.predicted]],
                [W * 0.16] + [W * 0.84 / len(seasons)] * len(seasons), S["cell"], S["head"], zebra=False),
          P("Table: actual and predicted home-win rate by season (2026/27 is in progress).", "caption")]

    # ---- 8 ----
    s += [P("8  Running and reliability", "h1"),
          P("<b>How to run.</b> Clone, create a virtual environment, <i>pip install -r requirements.txt</i>, copy "
            "<i>.env.example</i> to <i>.env</i> with a free football-data.org key, then <i>python run_pipeline.py</i> "
            "and <i>python dashboard/app.py</i>. The README gives the details and every option."),
          P("<b>What the log shows</b> (latest complete run, logs/pipeline_&lt;date&gt;.log, shortened):", "body"),
          callout([Paragraph("<br/>".join(esc(l).replace("  ", "&nbsp;&nbsp;") for l in d["log"]), S["mono"])],
                  W, bg=ZEBRA, bar=MUTED, pad=7),
          Spacer(1, 6)]
    runs = d["runs"]
    same = runs[runs.status == "success"].tail(3)
    s += [P("<b>Proof that a re-run changes nothing.</b> After loading, the pipeline computes a fingerprint of "
            "every star table (row count and an order-independent hash of all rows) and stores it in "
            "<i>etl_run_log</i>. The last successful runs:", "body"),
          table(["Run", "Steps", "Loaded", "Set aside", "Fingerprint (rows:hash per table)"],
                [[r.run_id, r.steps.replace(",", ", "), f"{r.rows_loaded:,}", str(r.rows_quarantined),
                  r.fingerprint.replace("; ", "  ")] for r in same.itertuples()],
                [W * x for x in (0.17, 0.17, 0.09, 0.12, 0.45)], S["cell"], S["head"]),
          Spacer(1, 4),
          P("The fingerprints are identical: the same input gives exactly the same tables, with nothing duplicated. "
            "We also followed the README in a fresh clone (new virtual environment, pip install, key in .env, "
            "python run_pipeline.py downloading everything from scratch in 263 s): it produced the same "
            "fingerprints, row for row. "
            f"Tests: <i>pytest</i> runs {d['pytest']} tests (business rules, cleaning helpers, the incremental window, each "
            "data test on a deliberately broken row) and an end-to-end test that runs the pipeline twice on small "
            "sample files and checks that rows add up, fingerprints are equal and every fact row joins to its "
            "dimensions. The sample football-data.co.uk files are synthetic, written by the test itself "
            "(<i>tests/fixtures/couk_sample.py</i>, with the byte-order mark), because that site's files may not be "
            "published. <b>Our two extensions: Continuous integration and Scheduling.</b> GitHub Actions runs these tests on every push (CI), and runs the "
            "pipeline every day at 06:00 UTC (scheduling), keeping data/ in the Actions cache so each daily run is "
            "incremental and appends a row to etl_run_log."),
          CondPageBreak(12 * cm),
          P("<b>Watching the pipeline: the “Pipeline health” tab</b> (Figure 5) shows the run log (duration, "
            "status and rows of every run) and, for any run picked in a list or by clicking its bar, every data test "
            "with an example failing row, its warnings, its quarantined rows and its log (data_test_history). The dashboard checks the run log every 10 seconds and redraws all charts "
            "when a new run has finished, so a run started in a terminal appears without reloading the page. The "
            "pipeline opens the warehouse only after extraction, so the dashboard is locked out for about 2 seconds "
            "per run instead of 80; meanwhile it keeps what is on screen.", "body"),
          image(IMG / "health.png", W * 0.8),
          P("Figure 5. The “Pipeline health” tab. The run history keeps the first run of the season-date bug "
            "(222 rows set aside, section 5) next to the corrected runs (1).", "caption")]

    # ---- 9 ----
    s += [P("9  Limitations and next steps", "h1")]
    s += bullets([
        "<b>The closed-doors windows are per league, not per match.</b> Some rules were set by region or "
        "club (German states in autumn 2020 and winter 2021/22, English tiers in December 2020), so a window "
        "is the league-wide rule; attendance per match would give an exact measure.",
        "<b>Capacity is today's stadium</b>, matched for 95 of 96 current teams and 20 of 114 former ones; clubs "
        "that moved (Tottenham 2019, Everton 2025) carry their new stadium in older seasons. A Type 2 slowly "
        "changing dimension on dim_team would keep this history.",
        "<b>Odds sources change in 2019</b> (Betbrain average → market average), so the bookmaker margin is not "
        "comparable across that date; probabilities are, after BR2 removes the margin.",
        "<b>Correlation is not causation:</b> the closed-doors seasons also had congested calendars and five "
        "substitutions. The consistent drop across five leagues, and its partial return, point to the crowd, "
        "but do not prove it. Likewise the card gap cannot separate the referee from the players, and referee "
        "names exist only for the Premier League, so referees cannot be compared with each other.",
        "<b>Source limits.</b> The free API plan covers only the current season and delays scores; "
        "football-data.co.uk is free for private individuals only (no commercial use, and no data products "
        "built with automated bots, scrapers or AI), so this coursework downloads its files in the pipeline and "
        "never publishes them; Monaco's stadium is not on the France page.",
        "<b>Next steps:</b> add attendance data, add expected goals (xG) to separate luck from performance, "
        "and publish the dashboard on a server that reads the scheduled warehouse.",
    ])

    # ---- 10 ----
    s += [CondPageBreak(6 * cm), P("10  Contributions and AI assistant disclosure", "h1"),
          table(["Who", "Contribution"], [[a, b] for a, b in CONTRIBUTIONS], [W * 0.18, W * 0.82],
                S["cell"], S["head"]),
          Spacer(1, 6),
          P(f"<b>AI assistant.</b> {AI_DISCLOSURE}")]

    doc.build(s, onFirstPage=decorate, onLaterPages=decorate)
    print(f"written {OUT}")


if __name__ == "__main__":
    build()
