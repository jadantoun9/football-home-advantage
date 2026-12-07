"""Build "docs/DSC620 Proposal.pdf": a one-page proposal plus pages printing 50 records per source (the proof).

    python docs/build_proposal.py --jad-id 2021xxxxx --elie-id 2021xxxxx

The proof pages are read from the raw files our extractors saved in data/raw/ (run the pipeline first).
"""

import argparse
import io
import json
from pathlib import Path
from xml.sax.saxutils import escape

import pandas as pd
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
OUT = ROOT / "docs" / "DSC620 Proposal.pdf"

# ---------- fonts: TrueType, so accented names (Köln, Atlético) render correctly ----------
FONT_DIR = Path("/System/Library/Fonts/Supplemental")
for name, file in [("Sans", "Arial.ttf"), ("Sans-Bold", "Arial Bold.ttf"), ("Sans-Italic", "Arial Italic.ttf"),
                   ("Sans-BoldItalic", "Arial Bold Italic.ttf")]:
    pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / file)))
pdfmetrics.registerFontFamily("Sans", normal="Sans", bold="Sans-Bold", italic="Sans-Italic",
                              boldItalic="Sans-BoldItalic")

# ---------- design tokens ----------
INK = colors.HexColor("#111827")
BODY = colors.HexColor("#374151")
MUTED = colors.HexColor("#6b7280")
ACCENT = colors.HexColor("#0f4c81")
TINT = colors.HexColor("#eef4fb")
RULE = colors.HexColor("#e5e7eb")
ZEBRA = colors.HexColor("#f8fafc")

PAGE_W, PAGE_H = A4
MARGIN_X = 2.0 * cm
W = PAGE_W - 2 * MARGIN_X - 12  # the frame keeps 6 pt of padding on each side


def style(name, size, leading, font="Sans", color=BODY, **kw):
    return ParagraphStyle(name, fontName=font, fontSize=size, leading=leading, textColor=color, **kw)


S = {
    "overline": style("overline", 8, 10, "Sans-Bold", ACCENT),
    "title": style("title", 17, 21, "Sans-Bold", INK, spaceBefore=3, spaceAfter=6),
    "meta": style("meta", 9.8, 13.5, color=BODY),
    "h": style("h", 12, 15, "Sans-Bold", ACCENT, spaceBefore=8, spaceAfter=4),
    "body": style("body", 9.8, 13.6),
    "question": style("question", 11, 15.5, "Sans-Bold", INK),
    "cell": style("cell", 8.8, 11.4),
    "cellhead": style("cellhead", 8.4, 10.4, "Sans-Bold", ACCENT),
    "cellsmall": style("cellsmall", 7.8, 10, color=MUTED),
    "statnum": style("statnum", 14, 17, "Sans-Bold", ACCENT),
    "statlabel": style("statlabel", 9.2, 12, "Sans-Bold", INK),
    "statsmall": style("statsmall", 8.2, 10.6, color=MUTED),
    "caption": style("caption", 8.5, 12, color=MUTED, spaceAfter=8),
    "ph": style("ph", 13, 16, "Sans-Bold", INK, spaceAfter=3),
    "trow": style("trow", 7.6, 9.2),
    "thead": style("thead", 7.4, 9.2, "Sans-Bold", ACCENT),
    "mono": style("mono", 7.4, 10.4, "Courier", INK),
}


def P(text, s="body"):
    return Paragraph(text, S[s])


# ---------- page decoration: running header and footer with page numbers ----------

def decorate(canvas, doc):
    canvas.saveState()
    canvas.setStrokeColor(RULE)
    canvas.setLineWidth(0.6)
    canvas.line(MARGIN_X, 1.35 * cm, PAGE_W - MARGIN_X, 1.35 * cm)
    canvas.setFont("Sans", 7.5)
    canvas.setFillColor(MUTED)
    canvas.drawString(MARGIN_X, 0.95 * cm, "Is Home Advantage Dying?  ·  Jad Antoun & Elie Shakkour  ·  DSC 620")
    canvas.drawRightString(PAGE_W - MARGIN_X, 0.95 * cm, f"Page {doc.page} of 5")
    canvas.restoreState()


# ---------- table helpers ----------

def clean(value):
    text = "" if value is None or str(value) == "nan" else str(value)
    return escape(text)


def data_table(header, rows, widths, pad=1.5):
    """A light table: tinted header, thin rules, zebra rows, generous padding."""
    data = [[P(escape(h), "thead") for h in header]]
    for r in rows:
        data.append([P(clean(v), "trow") for v in r])
    t = Table(data, colWidths=[W * w for w in widths], repeatRows=1)
    st = [
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BACKGROUND", (0, 0), (-1, 0), TINT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, ACCENT),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, RULE),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), pad),
        ("BOTTOMPADDING", (0, 0), (-1, -1), pad),
    ]
    for i in range(2, len(data), 2):
        st.append(("BACKGROUND", (0, i), (-1, i), ZEBRA))
    t.setStyle(TableStyle(st))
    return t


# ---------- samples read from the raw layer ----------
LEAGUE_NAMES = {"E0": "Premier League", "D1": "Bundesliga", "I1": "Serie A", "SP1": "La Liga", "F1": "Ligue 1",
                "PL": "Premier League", "BL1": "Bundesliga", "SA": "Serie A", "PD": "La Liga", "FL1": "Ligue 1"}
RESULT = {"H": "Home win", "D": "Draw", "A": "Away win"}


def sample_couk():
    """The 10 most recent matches of each league, from the current-season CSV files."""
    rows = []
    for league in ["E0", "D1", "I1", "SP1", "F1"]:
        df = pd.read_csv(RAW / "football_data_co_uk" / f"2627_{league}.csv", encoding="utf-8-sig")
        for _, r in df.dropna(subset=["Date"]).tail(10).iterrows():
            rows.append([LEAGUE_NAMES[league], r["Date"], r["HomeTeam"], r["AwayTeam"],
                         f"{int(r['FTHG'])} – {int(r['FTAG'])}", RESULT[r["FTR"]],
                         f"{r['B365H']:.2f}", f"{r['B365D']:.2f}", f"{r['B365A']:.2f}"])
    return rows


def sample_api():
    """Per league: the 6 latest finished matches and the 4 next scheduled ones."""
    rows = []
    for code in ["PL", "BL1", "SA", "PD", "FL1"]:
        matches = json.loads((RAW / "football_data_org" / f"{code}__matches__full.json").read_text())["matches"]
        finished = [m for m in matches if m["status"] == "FINISHED"][-6:]
        upcoming = [m for m in matches if m["status"] in ("SCHEDULED", "TIMED")][:4]
        for m in finished + upcoming:
            s = m["score"]["fullTime"]
            rows.append([LEAGUE_NAMES[code], m["id"], m["utcDate"][:16].replace("T", "  "),
                         m["status"].capitalize(), m["homeTeam"]["shortName"], m["awayTeam"]["shortName"],
                         "" if s["home"] is None else f"{s['home']} – {s['away']}"])
    return rows


def sample_wikipedia():
    """The first 10 rows of each country's main stadium table, values exactly as scraped."""
    rows = []
    for country in ["England", "Germany", "Italy", "Spain", "France"]:
        html = (RAW / "wikipedia_stadiums" / f"{country}.html").read_text(encoding="utf-8")
        table = pd.read_html(io.StringIO(html), match="Capacity")[0]
        team_col = next(c for c in table.columns if str(c).startswith("Home team"))
        for _, r in table.head(10).iterrows():
            rows.append([country, r["Stadium"], r["Capacity"], r["City"], r[team_col]])
    return rows


def log_lines():
    """The summary lines of the two runs in logs/pipeline_2026-11-09.log."""
    wanted = ("pipeline started", "co.uk:", "api ", "wikipedia:", "files=", "pipeline finished")
    out = []
    for line in (ROOT / "logs" / "pipeline_2026-11-09.log").read_text(encoding="utf-8").splitlines():
        if not line.startswith("2026-11-09 21:0") or " INFO    " not in line:
            continue
        stamp, message = line.split(" INFO    ", 1)
        message = message.split(": ", 1)[1]
        if any(w in message for w in wanted):
            message = message.replace(", log file=pipeline_2026-11-09.log", "")
            out.append(f"{stamp[11:19]}  {message}")
    return out


# ---------- page 1: the proposal ----------

def page_one(jad_id, elie_id):
    story = [
        P("DSC 620 DATA ENGINEERING  ·  COURSE PROJECT PROPOSAL", "overline"),
        P("Is Home Advantage Dying? Fans, Empty Stadiums and Bookmakers in Europe's Top 5 Football Leagues",
          "title"),
    ]
    meta = Table([[P(f"<b>Team</b>   Jad Antoun (ID {escape(jad_id)})   ·   Elie Shakkour (ID {escape(elie_id)})",
                     "meta"),
                   P("<b>Submitted</b>   November 10, 2026", "meta")]],
                 colWidths=[W * 0.64, W * 0.36])
    meta.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.6, RULE), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 7), ("ALIGN", (1, 0), (1, 0), "RIGHT")]))
    story.append(meta)

    # 1. Question
    story.append(P("1   The question", "h"))
    box = Table([[P("How big is home advantage in Europe's top 5 football leagues, did it disappear when matches "
                    "were played in empty stadiums during COVID (2020–21), has it come back since fans returned, "
                    "and do bookmakers price it correctly?", "question")]], colWidths=[W])
    box.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), TINT), ("LINEBEFORE", (0, 0), (0, -1), 3, ACCENT),
                             ("LEFTPADDING", (0, 0), (-1, -1), 12), ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                             ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    story += [box, Spacer(1, 5)]
    who = Table([
        [P("<b>In plain words</b>"),
         P("In a football league, every team plays every other team twice: once in its own stadium (<i>at home</i>) "
           "and once in the opponent's (<i>away</i>). Home teams win clearly more often than away teams; this is "
           "called <b>home advantage</b>. Its cause is debated: the support of the crowd, the away team's travel, "
           "knowing the pitch, or referees swayed by the noise. During COVID, matches were played in empty stadiums "
           "for more than a year: the crowd disappeared while everything else stayed the same. Comparing results "
           "before, during and after that period shows how much of home advantage really comes from the fans.")],
        [P("<b>Why it matters</b>"),
         P("A win is worth 3 points and a draw 1, so home advantage shapes the league table, and with it prize "
           "money, European places and relegation; it tells clubs what a full stadium is worth. For bookmakers it is "
           "money: odds imply a probability (odds of 2.00 mean about 50%), so if they kept favouring home teams when "
           "the fans vanished, their prices were wrong. "
           "<b>Who asks it:</b> club and betting analysts, sports journalists and football fans.")],
        [P("<b>The answer</b>"),
         P("Home win % and home-minus-away points per game by league and season, for three periods (normal, "
           "closed doors 2020–21, fans back); the home win % the odds predicted versus the actual one; and home "
           "advantage versus stadium capacity.")],
    ], colWidths=[W * 0.17, W * 0.83])
    who.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                             ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    story.append(who)

    # 2. Sources
    story.append(P("2   Sources", "h"))
    head = ["Source", "Type", "Access", "Updates", "Terms of use"]
    src_rows = [
        [P("<b>football-data.co.uk</b><br/>Results, statistics and betting odds since 2005/06<br/><font color='#0f4c81'>Role: the 20-year history and the odds</font>", "cell"),
         "File (CSV)", "Download, one CSV per league and season; no key", "Twice a week",
         "Free for private, non-commercial use"],
        [P("<b>football-data.org API v4</b><br/>Current-season matches (status, score), teams, stadiums<br/><font color='#0f4c81'>Role: the live season, incremental</font>", "cell"),
         "API (JSON)", "REST; free key in .env; 10 requests per minute", "Every matchday",
         "Free plan (€0 per month)"],
        [P("<b>Wikipedia</b><br/>“List of football stadiums in” the 5 countries: capacity, home team<br/><font color='#0f4c81'>Role: stadium capacity</font>", "cell"),
         "Web page", "pandas.read_html; robots.txt checked, honest User-Agent, 2 s pause",
         "Rarely", "CC BY-SA"],
    ]
    data = [[P(h, "cellhead") for h in head]] + [
        [r[0]] + [P(escape(c), "cell") for c in r[1:]] for r in src_rows]
    src = Table(data, colWidths=[W * w for w in (0.37, 0.115, 0.245, 0.105, 0.165)])
    src.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (-1, 0), TINT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, ACCENT), ("LINEBELOW", (0, 1), (-1, -1), 0.3, RULE),
        ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5)]))
    story += [src,
              Spacer(1, 3),
              P("Links: football-data.co.uk/data.php · docs.football-data.org · "
                "en.wikipedia.org/wiki/List_of_football_stadiums_in_England (+ 4 countries)",
                "cellsmall"),
              ]

    # 3. Proof
    story.append(P("3   Proof: real records pulled by our code on November 9, 2026", "h"))

    def stat(number, label, detail):
        return [P(number, "statnum"), P(label, "statlabel"), Spacer(1, 1), P(detail, "statsmall")]

    cards = Table([[
        stat("38,523", "matches from the CSV files",
             "110 files, 5 leagues × 22 seasons<br/>Printout of 50: page 2"),
        stat("1,752", "matches from the API",
             "Full 2026/27 season + 96 teams<br/>Printout of 50: page 3"),
        stat("480", "stadiums from Wikipedia", "5 pages, one per country<br/>Printout of 50: page 4"),
    ]], colWidths=[W / 3] * 3)
    cards.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (-1, -1), TINT),
        ("LINEAFTER", (0, 0), (1, 0), 4, colors.white),
        ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    story += [cards, PageBreak()]
    return story


# ---------- proof pages ----------

def proof_page(title, caption, header, rows, widths, pad=1.5):
    return [P(title, "ph"), P(caption, "caption"), data_table(header, rows, widths, pad), PageBreak()]


def build(jad_id, elie_id):
    doc = SimpleDocTemplate(str(OUT), pagesize=A4, leftMargin=MARGIN_X, rightMargin=MARGIN_X,
                            topMargin=1.5 * cm, bottomMargin=1.75 * cm,
                            title="Project Proposal: Is Home Advantage Dying?",
                            author="Jad Antoun, Elie Shakkour")
    story = page_one(jad_id, elie_id)

    story += proof_page(
        "Proof 1 · football-data.co.uk: 50 matches",
        "The 10 most recent matches of each league in the 2026/27 files (data/raw/football_data_co_uk/2627_*.csv). "
        "Selected columns: date, teams, full-time score and result, and Bet365 odds for a home win, draw and away win.",
        ["League", "Date", "Home team", "Away team", "Score", "Result", "Odds H", "Odds D", "Odds A"],
        sample_couk(), (0.15, 0.11, 0.16, 0.16, 0.08, 0.10, 0.08, 0.08, 0.08))

    story += proof_page(
        "Proof 2 · football-data.org API: 50 matches",
        "For each league, the 6 latest finished matches and the 4 next ones (data/raw/football_data_org/"
        "*__matches__full.json). Upcoming matches change from Scheduled or Timed to Finished, which is why an "
        "incremental run updates each match by its id.",
        ["League", "Match id", "Kick-off (UTC)", "Status", "Home team", "Away team", "Score"],
        sample_api(), (0.15, 0.09, 0.17, 0.10, 0.205, 0.205, 0.07))

    story += proof_page(
        "Proof 3 · Wikipedia stadium lists: 50 stadiums",
        "First 10 rows of each country's main table, exactly as scraped; footnotes such as [2] are cleaned later.",
        ["Country", "Stadium", "Capacity (raw)", "City", "Home team"],
        sample_wikipedia(), (0.095, 0.295, 0.13, 0.20, 0.28), pad=1.3)

    # page 5: the log, in a shaded box
    lines = log_lines()
    log_box = Table([[P("<br/>".join(escape(l).replace("  ", "&nbsp;&nbsp;") for l in lines), "mono")]],
                    colWidths=[W])
    log_box.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), ZEBRA), ("BOX", (0, 0), (-1, -1), 0.5, RULE),
                                 ("LEFTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 8),
                                 ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    story += [
        P("Proof 4 · Incremental extraction and the pipeline log", "ph"),
        P("<b>Incremental extraction.</b> For the API we save a watermark (the date of the last successful run) for "
          "each league. Each run asks only for matches from <i>watermark minus 3 days</i> (an overlap that catches "
          "corrected scores) to <i>today plus 14 days</i> (rescheduled matches), and keeps the newest version of each "
          "match id, so a re-run updates rows and never duplicates them. Finished CSV seasons are downloaded once; the "
          "current season is refreshed on every run. Every response is saved untouched in data/raw/ and logged in a "
          "manifest (source, URL, time, number of records).", "body"),
        Spacer(1, 6),
        P("Summary lines from logs/pipeline_2026-11-09.log. The first run downloads every season; the second, "
          "seven minutes later, skips the 105 finished-season files, refreshes only the current season, and asks the "
          "API only for the window from November 6 to November 23. The Wikipedia pages were saved by an earlier run "
          "the same day and are re-downloaded only when older than 7 days.", "caption"),
        log_box,
    ]

    doc.build(story, onFirstPage=decorate, onLaterPages=decorate)
    print(f"written {OUT}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--jad-id", default="202409268")
    parser.add_argument("--elie-id", default="202103559")
    args = parser.parse_args()
    build(args.jad_id, args.elie_id)
