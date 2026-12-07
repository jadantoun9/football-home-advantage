# Project Plan: Is Home Advantage Dying?

**DSC 620, Data Engineering (LAU), pair project, 100 points**
**Deadlines:** proposal **Tue Nov 10, 11:59 PM** · final repository (tag `v1.0`), report and slides **Tue Dec 8, 9:00 AM** · presentations Dec 8–11.
**Our internal deadline:** tag `v1.0` by **Sun Dec 6**, which leaves two days of buffer.

> **Status, Nov 10:** the whole pipeline, the dashboard, the tests, CI and scheduling, the report and the slides are built (see README). What remains is human work: both of us read and understand every file, commit our parts to GitHub, set the repository secret, tag `v1.0`, and rehearse.

---

## 1. The question

> **How big is home advantage in Europe's top 5 football leagues, did it disappear when matches were played in empty stadiums (COVID, 2020–21), has it come back since fans returned, and do bookmakers price it correctly?**

**Who asks it:** football analysts, betting analysts, club staff, and fans.

**What the answer looks like:**
- Home win % per season and league. For example: "45% in normal seasons, about 40% behind closed doors, now …"
- Home advantage measured as home points per game minus away points per game.
- The home win % the bookmakers predicted against the actual rate, per season.
- Home advantage against current stadium capacity.

---

## 2. Sources (3 sources, 3 types)

| # | Source | Type | What it gives us | Access | Key | Changes |
|---|---|---|---|---|---|---|
| 1 | football-data.co.uk | **File** (CSV) | 2005/06 to now: results, shots, cards, **betting odds** | HTTP download, `mmz4281/{season}/{league}.csv` | No | Twice a week in season |
| 2 | football-data.org API v4 | **API** (JSON) | Current season: every match with its status (scheduled, finished, postponed), official IDs, teams with their stadium (venue) | REST, `X-Auth-Token`, 10 requests per minute, `dateFrom`/`dateTo` filters | Yes, free | Live |
| 3 | Wikipedia "List of football stadiums in {country}" | **Web page** (HTML) | Stadium name, city, **capacity**, home team | `pandas.read_html`, robots.txt checked, honest User-Agent, 2 s between pages | No | Rarely |

**Why each source is needed:**
- Only co.uk has the 20-year history and the odds, which the COVID comparison and the bookmaker part of the question need.
- Only the API has the current season with live status changes, which makes incremental extraction real.
- Only Wikipedia has stadium capacity.

**Terms:**
- co.uk: *"free … intended for private individuals only, NOT commercial or data training products"*. We are a non-commercial student project and download each finished season only once.
- football-data.org: free plan (€0/month).
- Wikipedia: CC BY-SA, and robots.txt allows `/wiki/`.

**Facts found while testing (Nov 9):**
- The CSV columns change between seasons: 68 columns in 05/06, 132 in 25/26 and 114 in 26/27.
- The free API tier refuses past seasons (403), so history must come from co.uk.
- Both match sources had exactly 500 finished matches in 26/27.
- Wikipedia capacities contain footnotes, for example `90,000[2]`.
- Team names differ between sources: `Man United`, `Manchester United FC` and `Manchester United`.

---

## 3. Architecture

```
 football-data.co.uk ─┐
 football-data.org ───┼─► EXTRACT ─► data/raw/  (untouched files + manifest.csv + watermarks.json)
 Wikipedia ───────────┘                 │
                                        ▼
                        TRANSFORM ─► staging tables (one per source) ─► team mapping ─► joins + business rules
                                        │
                                        ▼
                           TEST ─► data tests (stop / quarantine / warn) ─► quarantine table
                                        │
                                        ▼
                           LOAD ─► DuckDB star schema (data/warehouse.duckdb), idempotent
                                        │
                                        ▼
                          SERVE ─► Dash dashboard (dashboard/app.py)

 run_pipeline.py runs all of it with one command, writes logs/pipeline_<date>.log and one row in etl_run_log.
```

---

## 4. Phases: what we build and what earns the points

### Phase 1: Extract (15 points). Started on Nov 9

- [x] One module per source in `src/extract/`, with a shared helper (`common.py`) for the User-Agent, retries with backoff, handling `429`/`Retry-After`, the robots.txt check, raw saving and the manifest.
- [x] Raw files saved **untouched** in `data/raw/<source>/`, with every file logged in `data/raw/manifest.csv` (time, source, URL, file, record count).
- [x] Keys in `.env` (never committed), with names only in `.env.example`.
- [x] **co.uk:** all seasons from 2005/06. **Finished seasons are downloaded once**; the current season is re-downloaded on every run and replaces the old file.
- [x] **API incremental:**
  - The watermark (date of the last successful run) is saved per league in `data/state/watermarks.json`.
  - Each run asks for `dateFrom = watermark − 3 days` (the **overlap window**, which catches score corrections) up to `today + 14 days` (which catches rescheduled matches).
  - The first run pulls the whole season.
  - Staging keeps the newest version of each `match_id`, so updates replace rows instead of adding them.
- [x] **Wikipedia:** re-downloaded only if the saved copy is more than 7 days old (politeness).
- [x] `run_pipeline.py` runs the extract step with logging to `logs/`.

### Phase 2: Transform (12 points). Week 2

**Profile each source first.** ✅ First version done on Nov 9: `python -m src.transform.profile_sources` writes [profiling.md](profiling.md). Elie reviews it and owns this step. The brief requires profiling, and the report must say what it revealed. Write it up in `docs/profiling.md`, with real numbers for each source:
- rows and columns
- missing values per column
- duplicates
- value ranges for goals, odds and capacity
- distinct values for results, statuses and team names
- date formats, encodings, and columns that appear or disappear between seasons

Facts we already know to include:
- The number of columns changes across seasons (68 → 132 → 114).
- Ligue 1 2019/20 has only 279 matches (the season was cancelled for COVID).
- Capacities contain footnotes, such as `90,000[2]`.
- The API's goals are null for matches not yet played.
- Team names differ across the three sources.

**Every staging table does the same cleaning steps, as the brief lists them:**
- rename columns
- cast types
- standardise values
- turn placeholder values (`""`, `-`, `nan`) into real missing values
- remove duplicates
- flag invalid rows instead of deleting them

**Staging, one table per source** (`src/transform/`):
- `stg_matches_history` (co.uk):
  - Parse both date formats (`dd/mm/yy` and `dd/mm/yyyy`).
  - Handle the column changes between seasons by mapping the odds columns to one standard set.
  - Cast types and remove empty rows.
- `stg_matches_live` (API): flatten the JSON, keep the newest version per `match_id`, and cast goals to nullable integers.
- `stg_teams` (API teams): names, short names, three-letter codes, venue.
- `stg_stadiums` (Wikipedia):
  - Clean capacities: `90,000[2]` becomes `90000`.
  - Clean names: remove `[n 1]` footnotes.
  - Standardise the columns, which differ from page to page.

**Team mapping:** `seeds/team_mapping.csv`, a hand-checked file. It maps each co.uk name and each Wikipedia home-team name to the API's team name, and becomes `dim_team`.

**Joins (at least 2), each logging row counts before and after:**
1. History matches ⨝ team mapping, for home and away. The row count must stay the same, and unmapped names go to quarantine.
2. Live matches ⨝ history matches for the current season, on (date, home, away). This is the reconciliation between sources: do both say the same score?
3. Teams ⨝ stadiums, on venue name, with a fallback on home team. This is a left join, and unmatched rows give a warning.

**Business rules (at least 2), documented in the report:**
- **BR1, crowd period:** matches from **2020-03-13 to 2021-06-30** are "closed doors" (fans absent or heavily restricted). Everything else is "normal". This simplification is documented: some early 2020–21 matches allowed small crowds.
- **BR2, fair probabilities:** `p_home = (1/odds_home) / (1/odds_home + 1/odds_draw + 1/odds_away)`. This removes the bookmaker's margin.
- **BR3, odds column priority** across the changing columns: market average `AvgH`, then `BbAvH`, then `B365H`.
- **BR4, points:** win = 3, draw = 1, loss = 0. Home advantage = home points per game − away points per game.
- **BR5, season:** a season starts on July 1. For example, 2020-08-15 belongs to `2020/21`.

### Phase 3: Data quality (8 points). Week 2

`src/quality/`. The tests run on every pipeline run, and each test has a severity:

| # | Test | Type | Severity |
|---|---|---|---|
| 1 | `match_key` is unique in the fact table | unique | **stop** |
| 2 | Date, home team and away team are not null | not-null | quarantine |
| 3 | `FTR` is in {H, D, A} | accepted values | quarantine |
| 4 | `FTR` agrees with the goals (H means home goals > away goals) | consistency | quarantine |
| 5 | Goals are between 0 and 15, and odds are above 1.0 | range | quarantine |
| 6 | Every team in the fact table exists in `dim_team` | **relationships** | **stop** |
| 7 | Every team name is in the mapping file | relationships | quarantine |
| 8 | Raw rows = loaded + quarantined | row count | **stop** |
| 9 | Each finished season has its expected number of matches (380, or 306 for 18-team leagues) | row count | warn |
| 10 | Finished 26/27 scores agree between co.uk and the API | reconciliation | warn |
| 11 | Stadium capacity is between 1,000 and 100,000 | range | quarantine |
| 12 | Newest match is less than 10 days old during the season | freshness | warn |

- The **quarantine table** stores the source, record key, test name, reason, the raw record as JSON, and the `run_id`.
- Each run reports **rows in, rows loaded and rows quarantined**.

### Phase 4: Load, star schema in DuckDB (10 points). Week 3

**Grain of the fact table: one row per finished league match.**

```
                 dim_date (date_key, date, year, month, weekday, crowd_period)
                     │
dim_team ──(home)──┐ │ ┌── dim_league (league_key, code, name, country)
dim_team ──(away)──┤ │ │
                   ▼ ▼ ▼
               fact_match (match_key, date_key, season_key, league_key,
                           home_team_key, away_team_key,
                           home_goals, away_goals, result, home_points, away_points,
                           home_shots, away_shots, odds_h/d/a, prob_h/d/a)
                     ▲
                     │
               dim_season (season_key, label, start_year, crowd_period_summary)

dim_team: team_key, name, short_name, country, stadium, capacity
```

- That's **4 dimensions**, including a date dimension. `dim_team` is used twice, once for the home team and once for the away team.
- **Idempotent loading:** each run rebuilds the tables inside one transaction (`CREATE OR REPLACE`, or `DELETE` then `INSERT`). The **proof**: run twice and compare row counts and a checksum of each table.
- **`etl_run_log`:** run_id, start, end, status, rows extracted, loaded and quarantined.

### Phase 5: Dashboard (5 points). Week 3

`dashboard/app.py` (Dash) reads **only** from the warehouse.
- **Key figures:** home win % in normal seasons, behind closed doors, and since fans returned.
- **Chart 1:** home win, draw and away win % by season, with the closed-doors period shaded.
- **Chart 2:** bookmakers' predicted home win % against the actual rate, by season.
- **Chart 3:** home advantage (points per game difference) against stadium capacity, one point per team.
- **Callbacks (at least 2):** a league picker updates charts 1 and 2 and the key figures; a season slider updates chart 3.

### Engineering (5 points). Week 3

- `python run_pipeline.py` runs everything. Options: `--steps`, `--skip-extract` and `--full-refresh`.
- Logging goes to the console and to `logs/`.
- **At least 6 unit tests** (`pytest`, in `tests/`):
  - the date parser (both formats)
  - capacity cleaning
  - fair probabilities (they must sum to 1)
  - the season from a date
  - the crowd period
  - odds column priority
  - result consistency
  - the incremental date window
- The README must let a stranger run the project from a fresh clone. We test this on a third laptop.

### Extensions (choose 2)

1. **Continuous integration:** a GitHub Actions workflow runs `pytest` and a small end-to-end pipeline run on sample files (`tests/fixtures/`) on every push, without keys or internet.
2. **Scheduling:** a GitHub Actions `schedule` (daily cron) runs the pipeline. `data/` is restored and saved with `actions/cache`, the key comes from a repository secret, and every run writes a row to `etl_run_log`. If the cache is unreliable, we use cron on a laptop instead.
- *Stretch goal, only if everything else is done:* SCD2 history on `dim_team` (stadium and name changes).

---

## 5. Repository layout

```
home-advantage/
  README.md              question, sources, how to run, screenshot
  requirements.txt       every package, with versions
  .env.example           FOOTBALL_DATA_ORG_KEY=
  .gitignore             .env, data/, logs/, .venv/
  run_pipeline.py        one command: extract, transform, test, load
  src/extract/           one module per source + common.py
  src/transform/         staging + joins + business rules
  src/quality/           data tests + quarantine
  src/load/              schema + loading
  dashboard/app.py       Dash application
  tests/                 pytest unit tests + fixtures
  seeds/                 team_mapping.csv, stadium_aliases.csv (committed: small, hand-made)
  docs/                  plan, proposal, architecture and schema diagrams, report, slides
  .github/workflows/     ci.yml, schedule.yml
```

---

## 6. Timeline

| Dates | Milestone | Done when |
|---|---|---|
| **Nov 9–10** | **Proposal** (`docs/DSC620 Proposal.pdf`, ready) | Submitted on Blackboard (aim for 9 PM on the 10th) |
| Nov 11–17 (week 1) | Repository on GitHub (professor added if private); first commits by **both** of us; README v0; **profiling** (`docs/profiling.md`); start the Dash tutorial | `python run_pipeline.py --steps extract` works from a fresh clone |
| Nov 18–24 (week 2) | Staging, team mapping, joins, business rules, data tests, quarantine | Row counts add up; all 12 tests run |
| Nov 25–Dec 1 (week 3) | Star schema and idempotent load, run log, dashboard, unit tests, CI, scheduling | Full pipeline runs twice with identical tables; dashboard answers the question |
| Dec 2–6 (week 4) | Report (8–12 pages), slides, fresh-clone test, rehearsal; **tag `v1.0` on Dec 6** | Report PDF and slides PDF in `docs/` |
| Dec 8, 9:00 AM | Final deadline | — |
| Dec 8–11 | Presentation: 15 min + 5 min of questions, both of us | Live demo works; a backup recording is ready |

---

## 7. Who does what

The commit history is graded, so each of us commits our own work.

| Partner A: Jad Antoun | Partner B: Elie Shakkour |
|---|---|
| Extraction and incremental extraction (phase 1) | Staging per source (phase 2) |
| Load: star schema, idempotency, run log (phase 4) | Team mapping, joins, business rules (phase 2) |
| Scheduling extension | Data tests and quarantine (phase 3) |
| Unit tests for extraction and loading | Dashboard (phase 5) |
| | CI extension, and unit tests for the transforms |
| **Together:** report, slides, rehearsal, fresh-clone test | |

**Each of us must be able to explain every line**, including the other person's code. The questions are graded individually (10 points). Review each other's pull requests.

**AI disclosure:** the report must say where an AI assistant was used (Claude helped choose the topic, test the sources and write the first extraction code), and what we changed.

---

## 8. Risks and what we do about them

| Risk | What we do |
|---|---|
| A source is down during the live demo | `--skip-extract` rebuilds everything from the saved raw files; a backup recording of the demo |
| The API key leaks | `.env` is in `.gitignore` from the first commit; CI uses a repository secret |
| The README fails on a fresh clone (−10) | Test it on a third laptop in week 4 |
| Team names don't match | A hand-checked mapping file; unmapped names go to quarantine, never silently dropped |
| co.uk changes its columns again | Map the odds columns with an explicit priority list, plus a test that warns when an expected column disappears |
| Running out of time | Phases are ordered so the pipeline works end-to-end by Dec 1; extensions and the stretch goal come last |

---

## 9. Report (15 points): 8–12 pages, PDF, written for a data team that will take over the pipeline

The brief prescribes this structure. Each section uses real numbers from our runs.

| # | Section | What goes in it | Owner |
|---|---|---|---|
| 1 | Question and users | The question, the plain-words explanation and why it matters (reuse the proposal) | Jad |
| 2 | Sources | A table: type, access, volume, update frequency, terms; **plus what profiling revealed** about each source | Elie |
| 3 | Architecture | **One diagram** from the sources to the dashboard, showing the raw, staging and warehouse layers (`docs/architecture.png`) | Jad |
| 4 | Extraction | How each source is pulled; how failures, rate limits and politeness are handled; how incremental extraction works (watermark, overlap, look-ahead) | Jad |
| 5 | Transformation and data quality | Staging steps, joins with row counts before and after, business rules, the 12 tests, and **row counts extracted / loaded / quarantined, with the reasons** | Elie |
| 6 | Data model | **The star schema diagram** (`docs/schema.png`), the grain of the fact table, and why that grain | Jad |
| 7 | Results | Dashboard screenshots, and **the answer to the question, in numbers** | Elie |
| 8 | Running and reliability | How to run it, what the log shows, and **proof that a re-run changes nothing** (identical row counts and checksums) | Jad |
| 9 | Limitations and next steps | For example: the closed-doors period is approximated; capacity is the current stadium, not the historical one; there is only one bookmaker before 2019 | Both |
| 10 | Contributions and AI disclosure | Who did what, consistent with the commit history; where an AI assistant was used and what we changed | Both |

**Diagrams** go in `docs/`: the architecture diagram, the star schema diagram and dashboard screenshots. Draw them with draw.io or Excalidraw and export them as PNG.

---

## 10. Presentation (15 points + 10 for questions): 15 minutes + 5 minutes of questions, both present

The brief suggests 10 minutes for one person. Scaled to 15 minutes:

| Minutes | Part | Who |
|---|---|---|
| 0–2 | The question in plain words, and why it matters | Jad |
| 2–4 | The three sources and why each is needed | Elie |
| 4–6 | Architecture: raw, staging, warehouse; incremental extraction | Jad |
| 6–9 | **Live run** of `python run_pipeline.py`: show the log, the quarantine counts, and a re-run that changes nothing | Jad |
| 9–12 | The dashboard and **the answer** | Elie |
| 12–14 | One problem in the data and how we solved it (team names across sources, or the columns changing across seasons) | Elie |
| 14–15 | Limitations and wrap-up | Both |

- **Slides:** about 10–12, exported to `docs/slides.pdf`.
- **Before the talk:** rehearse twice with a timer. Run the pipeline once that morning, so the live run is incremental and fast. Keep a **backup screen recording** of the demo in case the Wi-Fi fails.
- **Questions are graded individually.** Each of us explains the other's code to the other once before the presentation.

---

## 11. Final submission checklist (Dec 8, 9:00 AM; we aim for Dec 6)

- [ ] The repository is public, **or private with the professor added** (his GitHub username is on Blackboard).
- [ ] The README has the question, the sources, how to run it, and **one screenshot**. It is tested from a fresh clone on another laptop.
- [ ] `requirements.txt` lists every package with its version; `.env.example` has the variable names; `.gitignore` excludes `.env` and `data/`.
- [ ] No key or large data file anywhere in the git history.
- [ ] Both of us have regular commits of our own work.
- [ ] Tag `v1.0` is created and pushed: `git tag v1.0 && git push origin v1.0`. Commits after the deadline are not graded.
- [ ] The report PDF and slides PDF are uploaded to Blackboard (and kept in `docs/`).
- [ ] The presentation slot is checked on Blackboard.

---

## 12. Final checklist, against the grading table

- [ ] **Proposal (5):** precise question, sources pass every check, 50+ records from each.
- [ ] **Extraction (15):** done by code, raw kept untouched, key in `.env`, errors, rate limits and politeness handled, incremental with watermark and overlap.
- [ ] **Transformation (12):** staging per source, joins with row-count checks, business rules documented.
- [ ] **Data quality (8):** tests on every run, quarantine with reasons, row counts that add up.
- [ ] **Warehouse (10):** star schema with a stated grain; idempotent loading proven.
- [ ] **Dashboard (5):** answers the question, 3 charts, at least 2 callbacks.
- [ ] **Engineering (5):** one command, logging, at least 6 unit tests, a README that works, a clean repository.
- [ ] **Report (15):** 8–12 pages, the 10 required sections, diagrams, real numbers.
- [ ] **Presentation (15):** 15 minutes, live run, both of us present.
- [ ] **Questions (10):** each of us can explain every line.
- [ ] **No deductions:** no committed key, the README works, robots.txt and terms respected.
