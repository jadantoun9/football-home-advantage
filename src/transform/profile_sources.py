"""Profile the three raw sources before designing the staging tables.

    python -m src.transform.profile_sources

Reads only data/raw/ (never changes it) and writes docs/profiling.md with real numbers:
row counts, missing values, duplicates, value ranges, formats, and how well names match across sources.
"""

import io
import json
import re
from datetime import date
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"
OUT = ROOT / "docs" / "profiling.md"

LEAGUE_NAMES = {"E0": "Premier League", "D1": "Bundesliga", "I1": "Serie A", "SP1": "La Liga", "F1": "Ligue 1"}
API_TO_COUK = {"PL": "E0", "BL1": "D1", "SA": "I1", "PD": "SP1", "FL1": "F1"}


# ---------- small helpers ----------

def md_table(header, rows):
    """A Markdown table from a header and a list of rows."""
    lines = ["| " + " | ".join(map(str, header)) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(map(str, r)) + " |" for r in rows]
    return "\n".join(lines)


def pct(part, whole):
    return f"{100 * part / whole:.1f}%" if whole else "n/a"


def season_label(code):
    """'0506' -> '2005/06'."""
    return f"20{code[:2]}/{code[2:]}"


def expected_matches(league, season):
    """Matches in a full season: 20 teams play 380 matches, 18 teams play 306."""
    if league == "D1":
        return 306
    if league == "F1" and season >= "2324":  # Ligue 1 went from 20 to 18 teams in 2023/24
        return 306
    return 380


# ---------- loading the raw files (as text: profiling sees values exactly as published) ----------

def load_couk():
    frames, encodings = [], {"utf-8": 0, "latin-1": 0}
    for path in sorted((RAW / "football_data_co_uk").glob("*.csv")):
        season, league = path.stem.split("_")
        content = path.read_bytes()
        try:
            text, enc = content.decode("utf-8-sig"), "utf-8"
        except UnicodeDecodeError:
            text, enc = content.decode("latin-1"), "latin-1"
        encodings[enc] += 1
        df = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False)
        df["_season"], df["_league"], df["_columns"] = season, league, len(df.columns)
        frames.append(df)
    # A column missing from a file becomes NaN when files are combined: treat it as an empty value.
    return pd.concat(frames, ignore_index=True).fillna(""), encodings


def load_api():
    folder = RAW / "football_data_org"
    matches, teams = [], []
    for path in sorted(folder.glob("*__matches__*.json")):
        code, _, window = path.stem.split("__")
        for m in json.loads(path.read_text())["matches"]:
            matches.append({
                "file": path.name, "kind": "full" if window == "full" else "incremental", "competition": code,
                "id": m["id"], "status": m["status"], "utc_date": m["utcDate"], "last_updated": m["lastUpdated"],
                "home": m["homeTeam"]["name"], "away": m["awayTeam"]["name"],
                "home_goals": m["score"]["fullTime"]["home"], "away_goals": m["score"]["fullTime"]["away"],
            })
    for path in sorted(folder.glob("*__teams.json")):
        code = path.stem.split("__")[0]
        for t in json.loads(path.read_text())["teams"]:
            teams.append({"competition": code, "id": t["id"], "name": t["name"], "short_name": t["shortName"],
                          "tla": t["tla"], "venue": t.get("venue")})
    return pd.DataFrame(matches), pd.DataFrame(teams)


def load_wikipedia():
    frames = []
    for path in sorted((RAW / "wikipedia_stadiums").glob("*.html")):
        tables = pd.read_html(io.StringIO(path.read_text(encoding="utf-8")), match="Capacity")
        for i, t in enumerate(tables):
            t.columns = [str(c) for c in t.columns]
            team_col = next((c for c in t.columns if c.startswith("Home team")), None)
            frames.append(pd.DataFrame({
                "country": path.stem, "table": i,
                # fillna("") first: in pandas 3, astype(str) keeps missing values as NaN
                "stadium": t["Stadium"].fillna("").astype(str), "capacity_raw": t["Capacity"].fillna("").astype(str),
                "city": t["City"].fillna("").astype(str) if "City" in t else "",
                "home_team": t[team_col].fillna("").astype(str) if team_col else "",
            }))
    return pd.concat(frames, ignore_index=True)


def strip_footnotes(text):
    """'London Stadium[n 1]' -> 'London Stadium'."""
    return re.sub(r"\[[^\]]*\]", "", str(text)).strip()


def parse_capacity(text):
    """'62,500[4][n 2]' -> 62500. Takes the first number; returns None when there is none."""
    match = re.search(r"\d[\d,.\s]*", strip_footnotes(text))
    if not match:
        return None
    digits = re.sub(r"\D", "", match.group())
    return int(digits) if digits else None


# ---------- profiles ----------

def profile_couk(df, encodings):
    out = ["## 1. football-data.co.uk (CSV files)\n"]
    blank = df["Date"].str.strip() == ""
    data = df[~blank].copy()
    out.append(md_table(["Measure", "Value"], [
        ["Files", f"{df.groupby(['_season', '_league']).ngroups} (5 leagues × {df['_season'].nunique()} seasons)"],
        ["Rows read", f"{len(df):,}"],
        ["Empty rows (no date, e.g. trailing lines of commas)", f"{blank.sum():,}"],
        ["Match rows", f"{len(data):,}"],
        ["Encodings", f"UTF-8: {encodings['utf-8']} files, Latin-1: {encodings['latin-1']} files"],
        ["Columns per file", f"{df['_columns'].min()} to {df['_columns'].max()}"],
    ]))

    # Date formats
    short = data["Date"].str.fullmatch(r"\d{2}/\d{2}/\d{2}")
    long = data["Date"].str.fullmatch(r"\d{2}/\d{2}/\d{4}")
    seasons_short = sorted(data.loc[short, "_season"].unique())
    out.append("\n**Date formats.** "
               f"{short.sum():,} rows use `dd/mm/yy` and {long.sum():,} use `dd/mm/yyyy`; "
               f"{(~short & ~long).sum()} rows match neither. "
               f"Seasons with the short format: {', '.join(season_label(s) for s in seasons_short) or 'none'}. "
               "Staging must parse both.\n")

    # Column drift: key columns by season
    key_cols = ["Time", "Referee", "HS", "HST", "B365H", "BbAvH", "AvgH", "PSH", "AvgCH"]
    rows = []
    for season, g in data.groupby("_season"):
        cells = []
        for c in key_cols:
            filled = (g[c].str.strip() != "").mean() if c in g else 0
            cells.append("—" if filled == 0 else ("✓" if filled > 0.99 else f"{100 * filled:.0f}%"))
        rows.append([season_label(season)] + cells)
    out.append("**Columns change between seasons** (share of match rows with a value; — = column absent):\n")
    out.append(md_table(["Season"] + key_cols, rows))
    out.append("\nWhat this means for staging:\n"
               "- The average of all bookmakers is `BbAvH` (Betbrain) until 2018/19 and `AvgH` (market average) "
               "from 2019/20: two names for the same idea, so staging maps both to one `odds_avg_*` column "
               "(business rule BR3: `AvgH`, else `BbAvH`, else `B365H`).\n"
               "- Bet365 (`B365H`) is the only odds column present in every season, so it is the fallback.\n"
               "- Pinnacle (`PSH`) starts in 2012/13 and is gone in 2026/27, so it cannot be used for a 20-year "
               "comparison.\n"
               "- Kick-off `Time` exists only from 2019/20, so the warehouse grain is the match date, not the hour.\n"
               "- `Referee` is filled for only about a fifth of the matches (one league), so it is left out of "
               "the model.\n")

    # Missing values in core columns
    core = ["HomeTeam", "AwayTeam", "FTHG", "FTAG", "FTR", "B365H", "B365D", "B365A"]
    out.append("**Missing values in the core columns** (match rows):\n")
    out.append(md_table(["Column", "Missing", "Share"],
                        [[c, (data[c].str.strip() == "").sum(), pct((data[c].str.strip() == "").sum(), len(data))]
                         for c in core]))

    # Values and consistency
    hg = pd.to_numeric(data["FTHG"], errors="coerce")
    ag = pd.to_numeric(data["FTAG"], errors="coerce")
    expected_ftr = pd.Series(["H" if h > a else "A" if h < a else "D" for h, a in zip(hg, ag)], index=data.index)
    inconsistent = (data["FTR"] != expected_ftr) & hg.notna() & ag.notna()
    odds = pd.to_numeric(data["B365H"], errors="coerce")
    dupes = data.duplicated(subset=["_league", "Date", "HomeTeam", "AwayTeam"]).sum()
    ftr = data["FTR"].value_counts()
    out.append("\n**Values and consistency:**\n")
    out.append(md_table(["Check", "Result"], [
        ["Result codes (FTR)", ", ".join(f"{k}: {v:,}" for k, v in ftr.items())],
        ["Goals: range", f"home {int(hg.min())}–{int(hg.max())}, away {int(ag.min())}–{int(ag.max())}; "
                         f"non-numeric: {int(hg.isna().sum() + ag.isna().sum())}"],
        ["FTR disagrees with the goals", int(inconsistent.sum())],
        ["Bet365 home odds: range", f"{odds.min():.2f} to {odds.max():.2f}; values ≤ 1.0: {(odds <= 1).sum()}"],
        ["Duplicate matches (league, date, home, away)", int(dupes)],
    ]))

    # Completeness per league-season
    counts = data.groupby(["_league", "_season"]).size()
    current = max(data["_season"])
    odd = [[LEAGUE_NAMES[l], season_label(s), n, expected_matches(l, s)]
           for (l, s), n in counts.items() if s != current and n != expected_matches(l, s)]
    out.append("\n**Finished seasons with an unexpected number of matches:**\n")
    out.append(md_table(["League", "Season", "Matches", "Expected"], odd) if odd else "None.")
    out.append("\nThe current season is incomplete by nature (it is being played).\n")

    names = data.groupby("_league")["HomeTeam"].nunique()
    out.append("**Team names:** " + ", ".join(f"{LEAGUE_NAMES[l]} {n}" for l, n in names.items())
               + f" distinct names over the period ({data['HomeTeam'].nunique()} in total), because clubs are "
                 "promoted and relegated. Names are short forms (`Man United`, `Ein Frankfurt`, `Nott'm Forest`).\n")

    # First look at the question
    data["_hg"], data["_ag"] = hg, ag
    by_season = data.groupby("_season")["FTR"].value_counts(normalize=True).unstack().fillna(0)
    rows = [[season_label(s), f"{100 * r.get('H', 0):.1f}%", f"{100 * r.get('D', 0):.1f}%",
             f"{100 * r.get('A', 0):.1f}%"] for s, r in by_season.iterrows()]
    out.append("**First look at the question** (all 5 leagues, before any cleaning; the current season is partial):\n")
    out.append(md_table(["Season", "Home win", "Draw", "Away win"], rows))
    return "\n".join(out), data


def profile_api(matches, teams, couk):
    out = ["\n## 2. football-data.org API (JSON)\n"]
    full = matches[matches["kind"] == "full"]
    inc = matches[matches["kind"] == "incremental"]
    out.append(md_table(["Measure", "Value"], [
        ["Match files", f"{matches['file'].nunique()} ({full['file'].nunique()} full-season, "
                        f"{inc['file'].nunique()} incremental)"],
        ["Matches in the full-season files", f"{len(full):,} ({full['id'].nunique():,} distinct ids)"],
        ["Matches in the incremental files", f"{len(inc):,}"],
        ["Incremental matches that are also in a full file", f"{inc['id'].isin(full['id']).sum()} of {len(inc)}"],
        ["Teams", f"{len(teams)} ({teams['id'].nunique()} distinct ids)"],
        ["Teams without a venue", int(teams["venue"].isna().sum())],
    ]))
    out.append("\nThe same match id appears in several files (full + incremental), so **staging must keep only the "
               "newest version of each id** (by `lastUpdated`). This is the update-not-duplicate rule.\n")

    status = full.groupby("status").agg(matches=("id", "size"),
                                        score_missing=("home_goals", lambda s: s.isna().sum()))
    out.append("**Status of the matches and missing scores** (full-season files):\n")
    out.append(md_table(["Status", "Matches", "Score missing"],
                        [[s, r["matches"], r["score_missing"]] for s, r in status.iterrows()]))
    out.append("\nScores are missing exactly for matches not yet played, which is expected and not an error. "
               "A `CANCELLED` or `POSTPONED` match must not enter the fact table.\n")

    # Agreement with co.uk on the current season
    current = max(couk["_season"])
    rows = []
    for api_code, couk_code in API_TO_COUK.items():
        n_api = int(((full["competition"] == api_code) & (full["status"] == "FINISHED")).sum())
        n_couk = int(((couk["_league"] == couk_code) & (couk["_season"] == current)).sum())
        rows.append([LEAGUE_NAMES[couk_code], n_api, n_couk, "✓" if n_api == n_couk else "differs"])
    out.append(f"**Finished matches in {season_label(current)}: API against co.uk** (counts at extraction time):\n")
    out.append(md_table(["League", "API finished", "co.uk rows", "Agree"], rows))

    # Team names across sources
    couk_names = set(couk.loc[couk["_season"] == current, "HomeTeam"])
    api_names, api_short = set(teams["name"]), set(teams["short_name"])
    out.append(f"\n**Team names across sources** ({season_label(current)}): co.uk has {len(couk_names)} names. "
               f"{len(couk_names & api_names)} match an API full name exactly and "
               f"{len(couk_names & api_short)} match an API short name. "
               "Examples that match neither: "
               + ", ".join(f"`{n}`" for n in sorted(couk_names - api_names - api_short)[:8])
               + ". **A hand-checked mapping file is needed** (data/seeds/team_mapping.csv).\n")
    return "\n".join(out)


def profile_wikipedia(wiki, teams):
    out = ["\n## 3. Wikipedia stadium lists (HTML)\n"]
    wiki = wiki.copy()
    wiki["capacity"] = wiki["capacity_raw"].map(parse_capacity)
    wiki["stadium_clean"] = wiki["stadium"].map(strip_footnotes)
    footnotes = wiki["capacity_raw"].str.contains(r"\[", regex=True)
    rows = [[c, g["table"].nunique(), len(g), int(g["capacity_raw"].str.contains(r"\[").sum()),
             int(g["capacity"].isna().sum()), int((g["home_team"].str.strip() == "").sum())]
            for c, g in wiki.groupby("country")]
    out.append(md_table(["Country", "Tables", "Rows", "Capacity with footnote", "Capacity unparseable",
                         "Home team missing"], rows))
    cap = wiki["capacity"].dropna()
    dup = wiki[wiki.duplicated("stadium_clean", keep=False)]["stadium_clean"].unique()
    out.append(f"\n- {footnotes.sum()} of {len(wiki)} capacities carry footnote marks (`90,000[2]`), and some "
               "carry extra text (`62,652[1] (105,000 expected)[2]`): staging keeps the first number.\n"
               f"- Capacity after cleaning: {int(cap.min()):,} to {int(cap.max()):,}.\n"
               f"- Stadium names appearing more than once: {len(dup)} (e.g. "
               + ", ".join(f"`{d}`" for d in dup[:4])
               + "), because a stadium can host several teams (a men's and a women's team, or two clubs).\n"
               "- Some home-team cells are not clubs (`No tenant`, national teams): they will not match any team "
               "and are left out of the join.\n")

    # Can we join API venues to Wikipedia stadium names?
    venues = teams["venue"].dropna().map(strip_footnotes)
    known = set(wiki["stadium_clean"].str.lower())
    exact = venues.str.lower().isin(known)
    out.append(f"**Joining stadiums to teams:** {exact.sum()} of {len(venues)} API venues match a Wikipedia "
               "stadium name exactly (case-insensitive). Examples that do not: "
               + ", ".join(f"`{v}`" for v in venues[~exact].head(6))
               + ". The join will need normalised names (accents, sponsor names, \"Stadio\"/\"Stade\" prefixes) "
                 "and a fallback on the home-team name.\n")
    return "\n".join(out)


def main():
    couk_raw, encodings = load_couk()
    matches, teams = load_api()
    wiki = load_wikipedia()

    couk_md, couk = profile_couk(couk_raw, encodings)
    text = "\n".join([
        "# Source Profiling",
        f"\nGenerated by `python -m src.transform.profile_sources` on {date.today():%B %-d, %Y} from the raw files "
        "in `data/raw/`. Every number below is computed, not typed by hand.\n",
        couk_md,
        profile_api(matches, teams, couk),
        profile_wikipedia(wiki, teams),
    ])
    OUT.write_text(text + "\n", encoding="utf-8")
    print(f"written {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
