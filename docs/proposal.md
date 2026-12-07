# DSC 620 — Project Proposal

**Title:** Is Home Advantage Dying? Fans, Empty Stadiums and Bookmakers in Europe's Top 5 Football Leagues
**Team:** Jad Antoun (ID: 202409268) · Elie Shakkour (ID: 202103559)
*(The submitted version is "docs/DSC620 Proposal.pdf", built by docs/build_proposal.py.)*

## Question

**How big is home advantage in Europe's top 5 football leagues, did it disappear when matches were played in empty stadiums during COVID (2020–21), has it come back since fans returned, and do bookmakers price it correctly?**

*In plain words:*
- In a football league, every team plays every other team twice: once in its own stadium (at home) and once in the opponent's (away).
- Home teams win clearly more often than away teams. This is called **home advantage**.
- Its cause is debated: the support of the crowd, the away team's travel, knowing the pitch, or referees swayed by the noise.
- During COVID, matches were played in empty stadiums for more than a year. The crowd disappeared while everything else stayed the same.
- Comparing results before, during and after that period shows how much of home advantage really comes from the fans.

*Why it matters:*
- A win is worth 3 points and a draw 1, so home advantage directly shapes the league table, and with it prize money, European places and relegation.
- It tells clubs what a full stadium is worth in points.
- For bookmakers it is money. Their odds imply a probability for each result (odds of 2.00 mean about 50%). If they kept favouring home teams when the fans vanished, their prices were wrong.

*Who would ask it:* club and betting analysts, sports journalists, and football fans.
*The answer:* home win % and home-minus-away points per game by season and league, compared across three periods: normal, closed doors (2020–21) and after the return of fans. It also compares the home-win rate implied by the betting odds with the actual rate.

## Sources

| Source | Type | URL | Access | Key | Changes | Terms of use |
|---|---|---|---|---|---|---|
| football-data.co.uk: results, match statistics and betting odds, 2005/06 to now | File (CSV) | https://www.football-data.co.uk/data.php | HTTP download of one CSV per league and season | No | About twice a week during the season | Free for private, non-commercial use; robots.txt allows us |
| football-data.org API v4: current-season matches (status, scores), teams and venues | API (JSON) | https://www.football-data.org (docs: https://docs.football-data.org/general/v4/index.html) | REST, 10 requests per minute | Yes, free (kept in `.env`) | Live, every matchday | Free plan (€0/month) |
| Wikipedia, "List of football stadiums in England / Germany / Italy / Spain / France": capacity, city, home team | Web page (HTML) | https://en.wikipedia.org/wiki/List_of_football_stadiums_in_England (and the 4 others) | Scraping with `pandas.read_html`; robots.txt checked, honest User-Agent, 2 s between pages | No | Rarely | CC BY-SA; robots.txt allows `/wiki/` |

**Incremental extraction:**
- For the API, we save a watermark (the date of the last run) per league. Each run requests only matches from *watermark − 3 days* (the overlap window) to *today + 14 days*, and keeps the newest version of each match ID.
- Finished seasons of the CSV source are downloaded once; the current season is refreshed on every run.

## Proof: records pulled by our code (November 9, 2026)

| Source | Records pulled |
|---|---|
| football-data.co.uk | **38,523 matches**: 110 files, 5 leagues × 22 seasons (2005/06 to 2026/27) |
| football-data.org API | **1,752 matches** (full 2026/27 season of the 5 leagues) + **96 teams**; a second, incremental run returned 96 matches |
| Wikipedia | **480 stadium rows** from 5 pages |

*Screenshots attached:* `<1: pipeline log summary>` `<2: sample of 50 co.uk matches>` `<3: sample of 50 API matches>` `<4: sample of 50 stadium rows>`
