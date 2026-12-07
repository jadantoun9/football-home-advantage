"""Business rules, written as small pure functions so they can be unit-tested and explained one by one.

BR1  crowd period      : a match was played behind closed doors if its date falls in one of its league's
                          windows in seeds/closed_doors.csv (dates differ per league and season)
BR2  fair probabilities : remove the bookmaker's margin from the three odds
BR3  odds priority      : market average (AvgH) > Betbrain average (BbAvH) > Bet365 (B365H)
BR4  points             : win 3, draw 1, loss 0
BR5  season             : a match belongs to the season its source says (CSV file name, API season field);
                          the date alone is not enough: COVID pushed the end of 2019/20 into August 2020.
                          season_start_year() (July 1 boundary) is only used to know which season is current.
"""

from datetime import date

# BR1. The closed-doors period was not the same in every league: Germany played its first match without
# fans on March 11, 2020, Ligue 1 was cancelled without ever playing behind closed doors, crowds came back
# at different dates, and the Bundesliga went back to empty stadiums in winter 2021/22. So the windows
# come from a small documented table, seeds/closed_doors.csv (one row per league and window, with the
# crowd rule and a source). "Closed doors" means no spectators or a token crowd (see the seed's header).
# A match outside every window of its league is "before COVID" if it was played before the date when
# all five leagues had stopped (March 13, 2020), and "fans back" otherwise.
COVID_STOP = date(2020, 3, 13)

PERIOD_BEFORE = "1. Before COVID"
PERIOD_CLOSED = "2. Closed doors"
PERIOD_AFTER = "3. Fans back"

# BR3. Column triplets (home, draw, away) in priority order, with a label saved next to the odds.
ODDS_PRIORITY = [
    (("AvgH", "AvgD", "AvgA"), "market average"),
    (("BbAvH", "BbAvD", "BbAvA"), "Betbrain average"),
    (("B365H", "B365D", "B365A"), "Bet365"),
]


def season_start_year(day):
    """The season running on a given day (July 1 boundary): 2020-09-15 -> 2020; 2021-03-01 -> 2020.

    Used to know which season is current, NOT to assign matches to seasons (see BR5).
    """
    return day.year if day.month >= 7 else day.year - 1


def season_window(start_year):
    """BR5. Dates a season's matches may have: July 1 to August 31 of the next year
    (normally they end in May; 2019/20 ended in August 2020 because of COVID)."""
    return date(start_year, 7, 1), date(start_year + 1, 8, 31)


def season_label(start_year):
    """2020 -> '2020/21'."""
    return f"{start_year}/{(start_year + 1) % 100:02d}"


def closed_doors_windows(rows):
    """BR1. {league_code: [(closed_from, closed_to), ...]} from the rows of seeds/closed_doors.csv
    (dicts or a DataFrame's records, dates as date objects or ISO text)."""
    windows = {}
    for row in rows:
        start, end = (d if isinstance(d, date) else date.fromisoformat(str(d))
                      for d in (row["closed_from"], row["closed_to"]))
        windows.setdefault(row["league_code"], []).append((start, end))
    return windows


def crowd_period(day, league_code, windows):
    """BR1. Which of the three periods a match belongs to, given its date and league."""
    if any(start <= day <= end for start, end in windows.get(league_code, [])):
        return PERIOD_CLOSED
    if day < COVID_STOP:
        return PERIOD_BEFORE
    return PERIOD_AFTER


def points(goals_for, goals_against):
    """BR4. Points earned by a team in one match."""
    if goals_for > goals_against:
        return 3
    if goals_for == goals_against:
        return 1
    return 0


def result_code(home_goals, away_goals):
    """'H' home win, 'D' draw, 'A' away win."""
    if home_goals > away_goals:
        return "H"
    if home_goals == away_goals:
        return "D"
    return "A"


def fair_probabilities(odds_home, odds_draw, odds_away):
    """BR2. Turn decimal odds into probabilities that sum to 1.

    1/odds is the bookmaker's implied probability; the three add up to more than 1 (the margin, how the
    bookmaker earns money). Dividing each by their sum removes the margin.
    Returns (p_home, p_draw, p_away, margin), or None if any odd is missing or not above 1.
    """
    odds = (odds_home, odds_draw, odds_away)
    if any(o is None or o != o or o <= 1 for o in odds):  # o != o is True only for NaN
        return None
    implied = [1 / o for o in odds]
    total = sum(implied)
    return implied[0] / total, implied[1] / total, implied[2] / total, total - 1


def pick_odds(row):
    """BR3. Return (home, draw, away, label) from the first complete triplet in priority order.

    `row` is a dict-like record of one CSV line (values as text). Returns (None, None, None, None)
    when no triplet is complete.
    """
    for (h, d, a), label in ODDS_PRIORITY:
        values = [row.get(col) for col in (h, d, a)]
        try:
            numbers = [float(v) for v in values]
        except (TypeError, ValueError):
            continue  # column missing or empty in this season: try the next triplet
        if all(n > 0 for n in numbers):
            return numbers[0], numbers[1], numbers[2], label
    return None, None, None, None
