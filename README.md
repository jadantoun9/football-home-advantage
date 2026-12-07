# Is Home Advantage Dying?

**DSC 620 Data Engineering (LAU) · course project · Jad Antoun & Elie Shakkour**

> **How big is home advantage in Europe's top 5 football leagues, did it disappear when matches were played in empty stadiums (COVID, 2020–21), has it come back since fans returned, and do bookmakers price it correctly?**

**The answer** (38,523 matches, 2005/06 to November 2026):

| Period | Home win | Away win | Home − away points per game | Home win % predicted by the odds | Away − home yellow cards per match |
|---|---|---|---|---|---|
| Before COVID | 46.1% | 28.2% | +0.54 | 44.9% | +0.32 |
| **Closed doors** (dates per league, 2,105 matches) | **39.7%** | **35.0%** | **+0.14** | 41.7% | **−0.01** |
| Fans back | 43.7% | 31.1% | +0.38 | 43.9% | +0.27 |

- Without fans, home advantage fell by about 75%.
- Since fans returned it has recovered only partly.
- Bookmakers lowered their home odds behind closed doors, but not enough.
- It vanished in the Premier League, turned negative in Ligue 1 (−0.14), and survived best in La Liga.
- **Why:** referees. Away players got about 0.3 more yellow cards per match than home players, except behind closed doors, in all five leagues.
- Stadium size makes no difference once each team has enough matches: having a crowd matters, not its size.

![Dashboard](docs/img/dashboard.png)

The dashboard has two tabs: **The answer** (6 charts, each with a "how to read it" note) and **Pipeline health** (run history, data test results, quarantine; open it directly at http://127.0.0.1:8050/#health). It checks the run log every 10 seconds and redraws itself after each pipeline run.

![Pipeline health tab](docs/img/health.png)

## Sources

| Source | Type | Access | Key | Updates | Terms |
|---|---|---|---|---|---|
| [football-data.co.uk](https://www.football-data.co.uk/data.php): results, shots, fouls, cards and betting odds, one CSV per league and season since 2005/06 | File (CSV) | HTTP download | No | Twice a week | Free for private individuals only, no commercial use: **its files are never committed**, the pipeline downloads them |
| [football-data.org API v4](https://docs.football-data.org/general/v4/index.html): current-season matches (status, score) and teams | API (JSON) | REST, 10 requests per minute | **Yes, free** | Every matchday | Free plan: current season only, scores arrive with a delay |
| [Wikipedia, "List of football stadiums in {country}"](https://en.wikipedia.org/wiki/List_of_football_stadiums_in_England): stadium capacities | Web page | `pandas.read_html`, robots.txt checked | No | Rarely | CC BY-SA |

## How to run (from a fresh clone)

Requires Python 3.11+ (developed with 3.14).

```bash
git clone <this repository> && cd home-advantage
python3 -m venv .venv
source .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                   # then paste your free key from https://www.football-data.org/client/register
python run_pipeline.py                 # extract -> transform -> quality -> load (about 4 minutes the first time)
python dashboard/app.py                # then open http://127.0.0.1:8050
```

| Command | What it does |
|---|---|
| `python run_pipeline.py` | The whole pipeline. The first run downloads everything; later runs are incremental (about 80 s, mostly the API's rate limit) |
| `python run_pipeline.py --skip-extract` | Rebuilds staging, tests and warehouse from the raw files already saved (2 s, no internet) |
| `python run_pipeline.py --steps extract` | Runs only some steps (`extract`, `transform`, `quality`, `load`) |
| `python run_pipeline.py --full-refresh` | Ignores the watermarks and downloads everything again |
| `python dashboard/app.py --remote` | The dashboard on the **daily GitHub runs** instead of this computer's: the workflow publishes the warehouse and log to R2 after each run; the dashboard downloads them and checks for a new run every 5 minutes (needs the R2 settings in `.env`) |
| `python -m src.extract.archive upload-existing` | Archives the raw files already on disk in R2 (once, after setting up the bucket) |
| `python -m src.extract.archive restore --date 2026-11-20 --to /tmp/snapshot` | Rebuilds `data/raw/` as it was at the end of that day, in a separate folder. Then `HOME_ADVANTAGE_DATA_DIR=/tmp/snapshot python run_pipeline.py --skip-extract` rebuilds that day's warehouse there, without touching the live data |
| `pytest` | 61 tests, including an end-to-end run on sample files (no key needed; the football-data.co.uk sample is synthetic, written by `tests/fixtures/couk_sample.py`) |
| `python -m src.transform.profile_sources` | Profiles the raw sources and writes `docs/profiling.md` |

**What a run prints:** every step logs to the console and to `logs/pipeline_<date>.log`, and adds one row to the `etl_run_log` table. A successful run ends like this:

```
T15 rows add up: 38524 staged = 38523 loaded + 1 quarantined
star schema: dim_date 7,804 rows, dim_season 22 rows, dim_league 5 rows, dim_team 210 rows, fact_match 38,523 rows
pipeline 20261109-223949 SUCCESS in 81.3s | extracted=40859 staged=38524 loaded=38523 quarantined=1
```

## How it works

![Architecture](docs/img/architecture.png)

1. **Extract** (`src/extract/`). One module per source.
   - Responses are saved untouched in `data/raw/`, and every file is logged in `data/raw/manifest.csv`.
   - Retries use increasing waits, `429` responses and rate limits are respected, and requests send an honest User-Agent.
   - Incremental API extraction: a watermark per league, a 3-day overlap and a 14-day look-ahead.
   - Finished CSV seasons are downloaded only once.
   - `data/raw/` keeps only the latest copy of each file. **Every version is also archived in Cloudflare R2** (`src/extract/archive.py`) under a dated key that is never overwritten, `raw/<source>/<UTC time>/<file>`, and only when its content changed. The manifest records each file's sha256 and archive key. It is optional: it switches on when the four `R2_*` settings are in `.env` (or the repository secrets).
2. **Transform** (`src/transform/`).
   - One staging table per source (`staging.stg_*`).
   - A hand-checked team-name mapping (`seeds/team_mapping.csv`: "Nott'm Forest" in the CSV = "Nottingham Forest FC" in the API). Tests T07 and T08 check that every match finds both of its teams.
   - Three joins, each with a row-count check.
   - Five business rules (`rules.py`), among them:
     - **BR1 crowd period**: closed-doors dates differ per league and season, so they come from a small documented table, `seeds/closed_doors.csv` (window, crowd rule and source for each row).
     - **BR2 fair probabilities**: the three implied probabilities (1/odds) add up to more than 1 because of the bookmaker's margin; each one is divided by their sum.
   - **The current season is in two sources.** The CSV is the reference. The same game is matched on its teams (league, season, home, away) with the dates checked within one day. An API match is used only until the CSV has it, so no game is counted twice.
   - The CSV files start with a byte-order mark and are read with `encoding="utf-8-sig"`. API matches still `IN_PLAY` or `PAUSED` (the free plan delays scores) wait for a later run.
3. **Test** (`src/quality/`). 18 data tests with severities *stop*, *quarantine* and *warn*. Failing rows go to the `quarantine` table with the reason. Every finding is checked against `seeds/accepted_issues.csv` (known findings, each with the reason it was accepted): it is shown as *accepted* or *NEW*, and a NEW one is also flagged on the GitHub run page. A NEW finding can be accepted from the dashboard: the **Accept** button (with a required reason) adds it to that file; commit it so the daily run uses it too.
4. **Load** (`src/load/`). A DuckDB star schema rebuilt in one transaction, so a re-run gives identical tables, proven by table fingerprints in `etl_run_log`.
5. **Serve** (`dashboard/app.py`). A Dash app with two tabs, 6 charts and 9 callbacks, reading the warehouse read-only. In the "Pipeline health" tab, clicking a run shows its details: every data test, its warnings, its quarantined rows and its log (each run's tests are kept in `data_test_history` and `quarantine_history`). The pipeline opens the warehouse only after extraction, so the dashboard is locked out for about 2 seconds per run.

**Star schema.** The grain is **one row per finished league match**. There are four dimensions: date, season, league and team (used twice). The crowd period is a column of `fact_match`, because it depends on the league as well as the day.

![Star schema](docs/img/schema.png)

**Our two extensions** (both run on GitHub Actions):
- **CI** (`.github/workflows/ci.yml`): pytest and an end-to-end run on every push.
- **Scheduling** (`.github/workflows/schedule.yml`): the pipeline runs daily at 06:00 UTC, with `data/` kept in the Actions cache and the API key stored as a repository secret named `FOOTBALL_DATA_ORG_KEY`.

## Project layout

```
run_pipeline.py        one command for the whole pipeline
src/config.py          paths (HOME_ADVANTAGE_DATA_DIR moves the data folder; CI uses it)
src/extract/           one module per source + common.py (HTTP, retries, robots.txt, manifest, watermarks)
src/transform/         staging.py, rules.py (business rules), integrate.py (joins), run.py, profile_sources.py
src/quality/checks.py  the 18 data tests and the quarantine
src/load/warehouse.py  star schema, idempotent load, run log
dashboard/app.py       Dash application (The answer + Pipeline health)
seeds/                 team_mapping.csv, stadium_aliases.csv, closed_doors.csv, accepted_issues.csv (hand-checked, committed)
tests/                 pytest unit tests + fixtures (API and Wikipedia samples; synthetic co.uk sample)
docs/                  plan, proposal, profiling, report, slides, diagrams, screenshots
data/, logs/, .env     not committed (.gitignore)
```

## Documents

[Report (PDF)](docs/DSC620%20Report.pdf) · [Slides (PDF)](docs/DSC620%20Slides.pdf) · [Profiling](docs/profiling.md) · [Plan](docs/PROJECT_PLAN.md)

The proposal PDF is not in the repository: its proof pages print football-data.co.uk records (submitted on Blackboard; rebuild it with `python docs/build_proposal.py`).
