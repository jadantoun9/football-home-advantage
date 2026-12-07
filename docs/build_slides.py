"""Build "docs/DSC620 Slides.pdf" (16:9) for the 15-minute presentation. Numbers come from the warehouse.

    python docs/build_slides.py        (run the pipeline first)

Each slide shows who presents it (bottom right), following docs/PROJECT_PLAN.md, section 10.
"""

import sys
from pathlib import Path

import duckdb
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import Frame, Paragraph

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pdfkit import ACCENT, BODY, GREEN, INK, MUTED, ORANGE, RULE, TINT, ZEBRA, style  # noqa: E402
from src.config import WAREHOUSE_PATH  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "DSC620 Slides.pdf"
IMG = ROOT / "docs" / "img"
W, H = 960, 540
M = 48  # side margin

S = {
    "body": style("sb", 17, 24, color=BODY, spaceAfter=8),
    "bullet": style("sbu", 16.5, 23, color=BODY, leftIndent=18, bulletIndent=2, spaceAfter=7),
    "small": style("ss", 13, 18, color=BODY, spaceAfter=5),
    "smallb": style("ssb", 13, 18, color=BODY, leftIndent=14, bulletIndent=0, spaceAfter=4),
    "card_t": style("ct", 17, 22, "Sans-Bold", INK, spaceAfter=8),
    "card": style("cb", 14.5, 20, color=BODY, spaceAfter=4),
    "q": style("q", 22, 31, "Sans-Bold", INK),
}


def numbers():
    con = duckdb.connect(str(WAREHOUSE_PATH), read_only=True)
    q = lambda sql: con.execute(sql).df()  # noqa: E731
    d = {"periods": q("""SELECT f.crowd_period AS period, count(*) AS n, avg(is_home_win) AS home,
                                avg(is_away_win) AS away, avg(home_points - away_points) AS ppg,
                                avg(prob_home) AS predicted, avg(home_shots - away_shots) AS shots
                         FROM fact_match f JOIN dim_date d USING (date_key) GROUP BY 1 ORDER BY 1""").set_index("period"),
         "loaded": q("SELECT count(*) AS n FROM fact_match").n[0],
         "staged": q("SELECT count(*) AS n FROM staging.int_matches").n[0],
         "quarantined": q("SELECT count(DISTINCT record_key) AS n FROM quarantine WHERE table_name='int_matches'").n[0],
         "tests": q("SELECT severity, count(*) AS n FROM data_test_results GROUP BY 1"),
         "runs": q("SELECT run_id, steps, fingerprint FROM etl_run_log WHERE status='success' ORDER BY started_at DESC LIMIT 2"),
         "leagues": q("""SELECT l.league_name, f.crowd_period, avg(home_points - away_points) AS ppg
                         FROM fact_match f JOIN dim_date d USING (date_key) JOIN dim_league l USING (league_key)
                         GROUP BY 1, 2""").pivot(index="league_name", columns="crowd_period", values="ppg"),
         "cards": q("""SELECT f.crowd_period AS period, avg(away_yellow - home_yellow) AS cards,
                              avg(away_fouls - home_fouls) AS fouls
                       FROM fact_match f JOIN dim_date d USING (date_key) GROUP BY 1""").set_index("period"),
         "cards_leagues": q("""SELECT l.league_name, avg(away_yellow - home_yellow) AS cards
                       FROM fact_match f JOIN dim_date d USING (date_key) JOIN dim_league l USING (league_key)
                       WHERE f.crowd_period = '2. Closed doors' GROUP BY 1""").set_index("league_name").cards}
    cap = q("""WITH h AS (SELECT home_team_key AS team_key, avg(home_points) AS ph, count(*) AS n
                          FROM fact_match GROUP BY 1),
                    a AS (SELECT away_team_key AS team_key, avg(away_points) AS pa FROM fact_match GROUP BY 1)
               SELECT t.capacity, ph - pa AS gap, n FROM h JOIN a USING (team_key) JOIN dim_team t USING (team_key)
               WHERE t.capacity IS NOT NULL""")
    d["cap1_r"] = cap[cap.n >= 19][["capacity", "gap"]].corr().iloc[0, 1]  # teams with one season or more
    d["cap5_r"] = cap[cap.n >= 95][["capacity", "gap"]].corr().iloc[0, 1]  # five seasons or more
    con.close()
    return d


class Deck:
    def __init__(self, path):
        self.c = canvas.Canvas(str(path), pagesize=(W, H))
        self.c.setTitle("Is Home Advantage Dying? Slides")
        self.c.setAuthor("Jad Antoun, Elie Shakkour")
        self.n = 0

    def slide(self, title, section="", presenter=""):
        if self.n:
            self.c.showPage()
        self.n += 1
        c = self.c
        c.setFillColor(ACCENT)
        c.rect(0, H - 6, W, 6, stroke=0, fill=1)
        if section:
            c.setFont("Sans-Bold", 10.5)
            c.setFillColor(ACCENT)
            c.drawString(M, H - 42, section.upper())
        c.setFont("Sans-Bold", 28)
        c.setFillColor(INK)
        c.drawString(M, H - 78, title)
        c.setStrokeColor(RULE)
        c.setLineWidth(0.8)
        c.line(M, 34, W - M, 34)
        c.setFont("Sans", 9.5)
        c.setFillColor(MUTED)
        c.drawString(M, 20, "Is Home Advantage Dying?  ·  Jad Antoun & Elie Shakkour  ·  DSC 620")
        c.drawRightString(W - M, 20, f"{presenter + '  ·  ' if presenter else ''}{self.n}")

    def text(self, flowables, x, y, w, h):
        Frame(x, y, w, h, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0).addFromList(
            list(flowables), self.c)

    def bullets(self, items, x, y, w, h, s="bullet"):
        self.text([Paragraph(t, S[s], bulletText="•") for t in items], x, y, w, h)

    def image(self, path, x, y, w, h):
        iw, ih = ImageReader(str(path)).getSize()
        scale = min(w / iw, h / ih)
        dw, dh = iw * scale, ih * scale
        self.c.drawImage(str(path), x + (w - dw) / 2, y + (h - dh) / 2, dw, dh, mask="auto")

    def card(self, x, y, w, h, title, lines, bar=ACCENT, bg=TINT):
        c = self.c
        c.setFillColor(bg)
        c.roundRect(x, y, w, h, 8, stroke=0, fill=1)
        c.setFillColor(bar)
        c.rect(x, y, 4, h, stroke=0, fill=1)
        self.text([Paragraph(title, S["card_t"])] + [Paragraph(t, S["card"]) for t in lines],
                  x + 16, y + 10, w - 28, h - 22)

    def stat(self, x, y, w, h, number, label, color=ACCENT):
        c = self.c
        c.setFillColor(TINT)
        c.roundRect(x, y, w, h, 8, stroke=0, fill=1)
        c.setFillColor(color)
        c.rect(x, y, 4, h, stroke=0, fill=1)
        c.setFont("Sans-Bold", 34)
        c.drawString(x + 18, y + h - 48, number)
        self.text([Paragraph(label, S["card"])], x + 18, y + 6, w - 30, h - 64)

    def save(self):
        self.c.save()


def build():
    d = numbers()
    per = d["periods"]
    b, cl, a = (per.loc[p] for p in ["1. Before COVID", "2. Closed doors", "3. Fans back"])
    deck = Deck(OUT)
    c = deck.c

    # 1. title
    deck.n += 1
    c.setFillColor(ACCENT)
    c.rect(0, 0, W, H, stroke=0, fill=1)
    c.setFillColor(colors_white := "#ffffff")
    c.setFont("Sans-Bold", 13)
    c.drawString(M + 10, H - 120, "DSC 620 DATA ENGINEERING  ·  COURSE PROJECT")
    c.setFont("Sans-Bold", 50)
    c.drawString(M + 10, H - 190, "Is Home Advantage Dying?")
    c.setFont("Sans", 22)
    c.drawString(M + 10, H - 232, "Fans, empty stadiums and bookmakers in Europe's top 5 football leagues")
    c.setFont("Sans", 16)
    c.drawString(M + 10, 120, "Jad Antoun  ·  Elie Shakkour")
    c.setFillColor("#c9dcf0")
    c.setFont("Sans", 13)
    c.drawString(M + 10, 94, "Lebanese American University  ·  December 2026")
    c.drawRightString(W - M, 94, f"{d['loaded']:,} matches  ·  3 sources  ·  one command")
    del colors_white

    # 2. question
    deck.slide("The question", "1 · question and users", "Jad")
    c.setFillColor(TINT)
    c.roundRect(M, 318, W - 2 * M, 112, 10, stroke=0, fill=1)
    c.setFillColor(ACCENT)
    c.rect(M, 318, 5, 112, stroke=0, fill=1)
    deck.text([Paragraph("How big is home advantage in Europe's top 5 leagues, did it disappear when stadiums "
                         "were empty during COVID (2020–21), has it come back since fans returned, and do "
                         "bookmakers price it correctly?", S["q"])], M + 24, 326, W - 2 * M - 48, 96)
    deck.bullets([
        "Every team plays every other team twice: once <b>at home</b>, once <b>away</b>. Home teams win far more "
        "often: <b>home advantage</b>. Why? The crowd? Travel? Referees?",
        "COVID removed the crowd for a year and kept everything else: a <b>natural experiment</b>.",
        "<b>Why it matters:</b> points decide titles, prize money and relegation; for bookmakers, mispriced odds "
        "are lost money. <b>Asked by</b> club and betting analysts, journalists and football fans.",
    ], M, 50, W - 2 * M, 250)

    # 3. sources
    deck.slide("Three sources, three types", "2 · sources", "Elie")
    cw = (W - 2 * M - 40) / 3
    for i, (t, lines, bar) in enumerate([
        ("football-data.co.uk · FILE", ["One CSV per league and season", "2005/06 → today: 110 files",
                                        "results, cards, <b>betting odds</b>", "twice a week · no key",
                                        "<b>Role:</b> 20 years of history and the odds"], ACCENT),
        ("football-data.org · API", ["REST / JSON, free key in .env", "10 requests per minute",
                                     "current season: status, scores, teams", "updated every matchday",
                                     "<b>Role:</b> the live season, incremental"], ORANGE),
        ("Wikipedia · WEB PAGE", ["“List of football stadiums in …”", "5 countries, 480 rows",
                                  "robots.txt checked, 2 s pause", "honest User-Agent",
                                  "<b>Role:</b> stadium capacity"], GREEN),
    ]):
        deck.card(M + i * (cw + 20), 175, cw, 250, t, lines, bar=bar)
    deck.bullets(["Both match sources cover this season, so we test that they agree: <b>500 of 500</b> finished "
                  "matches have the same score.",
                  "Names differ everywhere: only 65 of 96 team names match (“Ath Madrid” vs "
                  "“Atleti”) → a hand-checked mapping file."], M, 50, W - 2 * M, 105, s="small")

    # 4. architecture
    deck.slide("Architecture", "3 · from the sources to the dashboard", "Jad")
    deck.image(IMG / "architecture.png", M - 10, 44, W - 2 * M + 20, 380)

    # 5. extraction
    deck.slide("Extraction: polite, robust, incremental", "4 · extract", "Jad")
    deck.bullets([
        "Raw files saved <b>untouched</b> in data/raw/, every file logged in a <b>manifest</b> (source, URL, time, rows).",
        "Retries with backoff on network errors and 5xx; waits on <b>429</b> as the server says; key in <b>.env</b>.",
        "<b>Incremental API:</b> watermark per league; each run asks only for "
        "<b>watermark − 3 days</b> (corrected scores) → <b>today + 14 days</b> (rescheduled matches).",
        "Finished CSV seasons downloaded <b>once</b>; Wikipedia re-read only every 7 days.",
    ], M, 60, 520, 360)
    deck.stat(M + 560, 280, 160, 140, "233 s", "first run: 105 files, 36,771 matches")
    deck.stat(M + 560 + 180, 280, 160, 140, "78 s", "next run: 5 files, 96 API matches instead of 1,752",
              color=GREEN)
    deck.card(M + 560, 55, 340, 205, "Second run, minutes later", [
        "co.uk: 5 files downloaded, 105 already present",
        "api PL: 20 matches (incremental), window Nov 6 → Nov 23",
        "wikipedia: 0 pages, 5 still fresh"], bar=MUTED, bg=ZEBRA)

    # 6. transformation
    deck.slide("Transformation: staging, joins, business rules", "5 · transform", "Elie")
    deck.card(M, 115, 270, 310, "Staging, one table per source", [
        "rename · cast · placeholders → NULL", "dedupe · both date formats",
        "stg_matches_history 38,523", "stg_matches_live 1,752 (newest version)", "stg_stadiums 478 · stg_teams 96"])
    deck.card(M + 290, 115, 290, 310, "Joins, row counts checked", [
        "J1 history × mapping: 38,523 → 38,523", "J2 live × mapping → live × history: 500/500 agree",
        "J3 teams × stadiums: 210 → 210", "capacity found for 95 of 96 current teams",
        "an error is raised if a count changes"], bar=ORANGE)
    deck.card(M + 600, 115, 264, 310, "Business rules", [
        "BR1 crowd period: closed-doors dates per league (seed table)", "BR2 fair probabilities (margin removed)",
        "BR3 odds priority across column changes", "BR4 points: 3 / 1 / 0", "BR5 season from the source"],
        bar=GREEN)
    deck.text([Paragraph("Every rule is a small pure function in <i>src/transform/rules.py</i>, unit-tested; the "
                         "joins log their counts in every run.", S["small"])], M, 55, W - 2 * M, 45)

    # 7. data quality
    sev = dict(zip(d["tests"].severity, d["tests"].n))
    deck.slide(f"Data quality: {sum(sev.values()) + 1} tests on every run", "5 · test", "Elie")
    deck.card(M, 205, 280, 220, f"stop ({sev.get('stop', 0) + 1})", [
        "unique match key", "team keys exist in dim_team (relationships)",
        "rows in = rows loaded + rows quarantined", "→ nothing is loaded, warehouse unchanged"], bar=INK)
    deck.card(M + 300, 205, 280, 220, f"quarantine ({sev.get('quarantine', 0)})", [
        "nulls · accepted values · result vs goals", "goals 0–15, odds > 1 · team mapped",
        "date in season · capacity · API = CSV", "→ set aside with the reason"], bar=ORANGE)
    deck.card(M + 600, 205, 264, 220, f"warn ({sev.get('warn', 0)})", [
        "matches per season (Ligue 1 2019/20: 279)",
        "capacity found (Monaco missing) · fresh", "cards and fouls: in range, present"], bar=GREEN)
    deck.stat(M, 50, 864, 135, f"{d['staged']:,} = {d['loaded']:,} + {d['quarantined']}",
              "staged matches = loaded into the star schema + quarantined (a match that was cancelled). "
              "Checked on every run (T15).")

    # 8. the problem we found
    deck.slide("The problem we found: COVID moved the calendar", "5 · one problem and how we solved it", "Elie")
    deck.stat(M, 265, 250, 155, "221", "matches quarantined by test T09 on the first full run", color=ORANGE)
    deck.bullets([
        "T09: “match date is outside the season of its file”. Were 221 rows wrong?",
        "No: the <b>2019/20 season</b>, stopped in March 2020, <b>finished in July and August 2020</b>.",
        "Our rule “a season starts on July 1” put them in 2020/21: the <b>rule</b> was wrong, not the data.",
        "Fix (BR5): take the season <b>from the source</b> (file name, API season) and allow dates up to August 31.",
        "Result: 222 → <b>1</b> quarantined. The run log keeps both runs as evidence.",
    ], M + 280, 120, W - 2 * M - 280, 300)
    deck.text([Paragraph("Second problem: names. 15 of 96 automatic team matches were wrong (Leeds United → "
                         "“Man United”, Athletic Club → “Valencia”): the mapping is hand-checked "
                         "and stored in seeds/.", S["small"])], M, 70, W - 2 * M, 70)

    # 9. star schema
    deck.slide("Star schema: one row per finished match", "6 · load", "Jad")
    deck.image(IMG / "schema.png", M, 45, 560, 375)
    deck.bullets([
        "<b>Grain:</b> one finished league match. Per team would double the rows; per hour is impossible (kick-off "
        "times only since 2019/20).",
        "<b>4 dimensions</b>: date, season, league, team (used twice: home and away). The crowd period is on the "
        "fact: it depends on the league, not only the day.",
        "<b>Idempotent:</b> rebuilt in one transaction; a re-run gives identical fingerprints.",
    ], M + 580, 60, W - 2 * M - 580, 360, s="small")

    # 10. live demo
    deck.slide("Live demo", "7 · run it", "Jad")
    steps = [("python dashboard/app.py", "open the “Pipeline health” tab: every past run and test"),
             ("python run_pipeline.py", "extract (incremental) → transform → 18 tests → load, about 80 s"),
             ("look at the log", "watermark window, row counts of every join, test results, quarantine"),
             ("back to the dashboard", "the new run appears by itself within 10 s, same fingerprint"),
             ("“The answer” tab", "filter by league and season; move the chart 4 slider")]
    for i, (cmd, what) in enumerate(steps):
        y = 362 - i * 70
        c.setFillColor(ZEBRA)
        c.roundRect(M, y, W - 2 * M, 54, 8, stroke=0, fill=1)
        c.setFillColor(ACCENT)
        c.setFont("Sans-Bold", 20)
        c.drawString(M + 18, y + 18, str(i + 1))
        c.setFillColor(INK)
        c.setFont("Courier-Bold", 16)
        c.drawString(M + 52, y + 19, cmd)
        c.setFont("Sans", 13.5)
        c.setFillColor(BODY)
        c.drawString(M + 450, y + 20, what)

    # 11. the answer
    deck.slide("The answer: the crowd matters", "8 · results", "Elie")
    for i, (r, name, color) in enumerate([(b, "before COVID", ACCENT), (cl, "behind closed doors", ORANGE),
                                          (a, "since fans returned", GREEN)]):
        deck.stat(M + i * 295, 318, 275, 128, f"{100 * r.home:.1f}%",
                  f"home wins {name}<br/>{r.ppg:+.2f} pts/game · {int(r.n):,} matches", color=color)
    deck.image(IMG / "charts_row1.png", M - 6, 40, W - 2 * M + 12, 268)

    # 12. bookmakers and leagues
    deck.slide("Bookmakers, leagues and stadiums", "8 · results", "Elie")
    deck.image(IMG / "charts_row2.png", M - 6, 170, W - 2 * M + 12, 280)
    lg = d["leagues"]
    deck.bullets([
        f"Without fans, home advantage fell by <b>{1 - cl.ppg / b.ppg:.0%}</b> (z = 5.4, not chance); home teams' "
        f"shot edge halved ({b.shots:+.1f} → {cl.shots:+.1f}). Since fans returned: back to "
        f"<b>{(a.ppg - cl.ppg) / (b.ppg - cl.ppg):.0%}</b> of the drop.",
        f"Bookmakers adjusted but not enough: predicted <b>{100 * cl.predicted:.1f}%</b> home wins behind closed "
        f"doors, actual <b>{100 * cl.home:.1f}%</b>. It vanished or reversed in <b>Ligue 1</b> "
        f"({lg.loc['Ligue 1', '2. Closed doors']:+.2f}) and the <b>Premier League</b> "
        f"({lg.loc['Premier League', '2. Closed doors']:+.2f}). Stadium size: no link once each team has 5 "
        f"seasons (r = {d['cap5_r']:.2f}); the r = {d['cap1_r']:.2f} with one-season teams was luck.",
    ], M, 44, W - 2 * M, 125, s="small")

    # 13. why: the referee
    cards = d["cards"]
    cb, cc, ca = (cards.loc[p] for p in ["1. Before COVID", "2. Closed doors", "3. Fans back"])
    deck.slide("Why? Without a crowd, referees stopped favouring the home team", "8 · results", "Jad")
    for i, (r, name, color) in enumerate([(cb, "before COVID", ACCENT), (cc, "behind closed doors", ORANGE),
                                          (ca, "since fans returned", GREEN)]):
        deck.stat(M + i * 295, 330, 275, 105, f"{r.cards:+.2f}",
                  f"more yellow cards for the away team per match, {name}", color=color)
    deck.image(IMG / "charts_referees.png", M - 6, 74, W - 2 * M + 12, 245)
    cl_lg = d["cards_leagues"]
    deck.text([Paragraph(f"Behind closed doors the gap was between {cl_lg.min():+.2f} and {cl_lg.max():+.2f} in "
                         "every league. Cards and fouls are the referee's calls: the crowd works through the "
                         "referee (or the players), not only through the team.", S["small"])], M, 40, W - 2 * M, 34)

    # 14. pipeline health
    deck.slide("Watching the pipeline: the “Pipeline health” tab", "8 · serve and run", "Elie")
    deck.image(IMG / "health_top.png", M - 6, 180, W - 2 * M + 12, 250)
    deck.bullets([
        "<b>Every run</b> from etl_run_log: duration, status, rows loaded and set aside. The first run "
        "(222 set aside, the season bug) stays as evidence.",
        "<b>Click any run</b>: every data test (severity, failing rows, an example row) and its log.",
        "<b>The quarantine table</b> of that run, with the reason for each row.",
        "The dashboard <b>refreshes itself</b> within 10 s of a new run (it checks the run log), and the pipeline "
        "locks the warehouse only for the last 2 seconds.",
    ], M, 44, W - 2 * M, 130, s="small")

    # 15. reliability and limits
    deck.slide("Reliability and limitations", "9 · engineering and limits", "Both")
    deck.card(M, 115, 420, 310, "Engineering", [
        "one command, a log file and an etl_run_log row per run",
        "61 pytest tests incl. an end-to-end run on synthetic sample data",
        "extension 1, CI: tests on every push (GitHub Actions)", "extension 2, scheduling: daily run at 06:00 UTC",
        "dashboard tab for pipeline health, auto-refresh", "README checked from a fresh clone · no key in git"])
    deck.card(M + 440, 115, 424, 310, "Limitations", [
        "closed-doors windows are league-wide, not per match", "capacity is today's stadium, not attendance",
        "odds source changes in 2019 (margins not comparable)", "COVID also brought busy calendars, 5 subs",
        "cards: referee or players? the data cannot tell",
        "free API: current season only, scores delayed"], bar=ORANGE)
    deck.text([Paragraph("Next: attendance per match, expected goals (xG), and SCD2 history of stadium moves.",
                         S["small"])], M, 55, W - 2 * M, 45)

    # 16. questions
    deck.slide("Thank you · questions", "", "Both")
    deck.text([Paragraph(f"<b>{100 * b.home:.1f}% → {100 * cl.home:.1f}% → {100 * a.home:.1f}%</b> home wins: "
                         "before COVID, behind closed doors, since fans returned.", S["q"]),
               Paragraph("Repository: README (how to run), docs/ (report, slides, profiling, plan), "
                         "run_pipeline.py, dashboard/app.py.", S["body"])], M, 150, W - 2 * M, 200)
    deck.save()
    print(f"written {OUT} ({deck.n} slides)")


if __name__ == "__main__":
    build()
