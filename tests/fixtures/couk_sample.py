"""Synthetic football-data.co.uk files for the end-to-end test.

football-data.co.uk's terms allow private use only, so its files are not committed to this repository:
the pipeline downloads them. The test needs CSV files in the same format, so this module writes made-up
ones at test time, in the same layout as the real files (same column names, dd/mm/yyyy dates and a
byte-order mark at the start, like the real files):

- 2021_E0.csv: 40 invented Premier League matches of 2020/21 (random scores, statistics and odds);
- 2627_E0.csv: the 30 finished matches of the API sample (tests/fixtures/raw/football_data_org) with the
  same teams, dates and scores, so that the reconciliation between the two sources can be tested.
  Statistics and odds are invented.
"""

import csv
import io
import json
import random
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
API_SAMPLE = ROOT / "tests" / "fixtures" / "raw" / "football_data_org" / "PL__matches__full.json"
MAPPING = ROOT / "seeds" / "team_mapping.csv"

COLUMNS = ["Div", "Date", "Time", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "FTR", "HS", "AS", "HST", "AST",
           "HF", "AF", "HY", "AY", "HR", "AR", "B365H", "B365D", "B365A", "AvgH", "AvgD", "AvgA"]


def _row(rng, day, home, away, home_goals, away_goals):
    p_home = rng.uniform(0.25, 0.65)
    p_draw = rng.uniform(0.2, 0.3)
    probs = (p_home, p_draw, 1 - p_home - p_draw)
    odds = [round(1 / (p * 1.05), 2) for p in probs]  # 5% bookmaker margin, like real odds
    shots_home, shots_away = rng.randint(5, 22), rng.randint(3, 18)
    result = "H" if home_goals > away_goals else "D" if home_goals == away_goals else "A"
    return {
        "Div": "E0", "Date": day.strftime("%d/%m/%Y"), "Time": "15:00", "HomeTeam": home, "AwayTeam": away,
        "FTHG": home_goals, "FTAG": away_goals, "FTR": result,
        "HS": shots_home, "AS": shots_away,
        "HST": rng.randint(home_goals, max(home_goals, shots_home // 2)),
        "AST": rng.randint(away_goals, max(away_goals, shots_away // 2)),
        "HF": rng.randint(6, 16), "AF": rng.randint(6, 16), "HY": rng.randint(0, 4), "AY": rng.randint(0, 5),
        "HR": int(rng.random() < 0.05), "AR": int(rng.random() < 0.05),
        "B365H": odds[0], "B365D": odds[1], "B365A": odds[2],
        "AvgH": round(odds[0] * 0.98, 2), "AvgD": round(odds[1] * 0.98, 2), "AvgA": round(odds[2] * 0.98, 2),
    }


def _write(path, rows):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    path.write_text(buffer.getvalue(), encoding="utf-8-sig")  # utf-8-sig writes the byte-order mark


def write_couk_sample(raw_dir):
    """Write the two synthetic CSV files into raw_dir/football_data_co_uk. Same output on every call."""
    rng = random.Random(620)
    out = Path(raw_dir) / "football_data_co_uk"
    out.mkdir(parents=True, exist_ok=True)
    with MAPPING.open(encoding="utf-8") as f:
        mapping = [r for r in csv.DictReader(f) if r["league_code"] == "E0"]
    api_to_couk = {r["api_name"]: r["couk_name"] for r in mapping if r["api_name"]}

    # 2020/21: 40 invented matches, 4 per matchday, every pairing different
    teams = sorted(r["couk_name"] for r in mapping)[:20]
    pairs = [(h, a) for h in teams for a in teams if h != a]
    rng.shuffle(pairs)
    rows, day = [], date(2020, 9, 12)
    for i, (home, away) in enumerate(pairs[:40]):
        if i and i % 4 == 0:
            day += timedelta(days=7)
        rows.append(_row(rng, day, home, away, rng.choice([0, 0, 1, 1, 1, 2, 2, 3]),
                         rng.choice([0, 0, 1, 1, 2, 3])))
    _write(out / "2021_E0.csv", rows)

    # 2026/27: the finished matches of the API sample, with their real teams, dates and scores
    matches = json.loads(API_SAMPLE.read_text(encoding="utf-8"))["matches"]
    rows = [_row(rng, date.fromisoformat(m["utcDate"][:10]), api_to_couk[m["homeTeam"]["name"]],
                 api_to_couk[m["awayTeam"]["name"]], m["score"]["fullTime"]["home"], m["score"]["fullTime"]["away"])
            for m in matches if m["status"] == "FINISHED"]
    _write(out / "2627_E0.csv", rows)
