"""Expected FPL points per player per gameweek.

The rest of the bot only uses predict(), so another model can replace it by
taking the same inputs and returning the same {player: {gameweek: points}}.
"""

from collections import defaultdict
from dataclasses import dataclass
from math import exp, factorial

# Defensive actions needed for the bonus points. Not in the API.
DEFENSIVE_THRESHOLD = {"DEF": 10, "MID": 12, "FWD": 12}
RATES = ["expected_goals", "expected_assists", "saves", "defensive_contribution", "bonus", "other"]


@dataclass(frozen=True)
class Params:
    """Tuned on 2025-26 with `backtest`; results barely change around these values."""

    minutes_half_life: float = 2  # gameweeks
    minutes_prior: float = 1  # games' worth of weight on last season
    rate_half_life: float = 25
    rate_prior: float = 15
    team_half_life: float = 40
    team_prior: float = 8


def at_least(k: int, mean: float) -> float:
    """Poisson P(X >= k)."""
    return 1 - exp(-mean) * sum(mean**i / factorial(i) for i in range(k))


def expected_groups(size: int, mean: float) -> float:
    """Poisson E[floor(X / size)]: points paid per `size` saves or goals conceded."""
    return sum(at_least(k, mean) for k in range(size, size * 12, size))


def team_strengths(rows, gw, params):
    """Average xG per side, and each team's attack and defence multipliers (1 = average)."""
    xg = defaultdict(float)
    sides = {}
    for r in rows:
        key = r["fixture"], r["home"]
        xg[key] += r["expected_goals"]
        sides[key] = r["team"], r["opponent"], 0.5 ** ((gw - r["gw"]) / params.team_half_life)
    average = {
        home: sum(xg[k] for k in sides if k[1] == home) / sum(k[1] == home for k in sides)
        for home in (True, False)
    }
    attack, defence = defaultdict(lambda: 1.0), defaultdict(lambda: 1.0)
    for _ in range(10):  # each depends on the other; settles well within 10 rounds
        for strength, other, mine, theirs in ((attack, defence, 0, 1), (defence, attack, 1, 0)):
            actual, expected = defaultdict(float), defaultdict(float)
            for key, side in sides.items():
                actual[side[mine]] += side[2] * xg[key]
                expected[side[mine]] += side[2] * average[key[1]] * other[side[theirs]]
            prior = params.team_prior * (average[True] + average[False]) / 2
            for team in actual:
                strength[team] = (actual[team] + prior) / (expected[team] + prior)
    return average, attack, defence


def predict(rows, fixtures, players, priors, scoring, available=None, params=Params()):
    """Expected points as {player: {gameweek: points}}.

    rows: past player-matches, all before the first gameweek in `fixtures`
    fixtures: [{"gw", "home", "away"}] to predict, with team ids
    players: {id: {"position", "team"}}
    priors: {id: last season's totals}, where known
    scoring: game_config.scoring from bootstrap-static
    available: {id: {gameweek: chance of being fit}}, default 1
    """
    if not rows:
        raise ValueError("the points model needs at least one finished gameweek")
    gw = min(f["gw"] for f in fixtures)
    average, attack, defence = team_strengths(rows, gw, params)
    mean_xg = (average[True] + average[False]) / 2

    def total(stat):
        return sum(r[stat] for r in rows)

    # FPL awards more assists than xA implies, and finishing drifts from xG.
    goal_scale = total("goals_scored") / total("expected_goals")
    assist_scale = total("assists") / total("expected_assists")

    def stat(r, name):
        if name != "other":
            return r[name]
        return sum(
            r[s] * scoring[s]
            for s in ("yellow_cards", "red_cards", "own_goals", "penalties_missed", "penalties_saved")
        )

    # Position averages, for players with little or no history.
    typical = {}
    for position in {p["position"] for p in players.values()}:
        group = [r for r in rows if players[r["player"]]["position"] == position]
        nineties = sum(r["minutes"] for r in group) / 90 or 1
        typical[position] = {s: sum(stat(r, s) for r in group) / nineties for s in RATES}
    typical_play = sum(r["minutes"] > 0 for r in rows) / len(rows)
    typical_60 = sum(r["minutes"] >= 60 for r in rows) / len(rows)

    history = defaultdict(list)
    for r in rows:
        history[r["player"]].append(r)
    by_team = defaultdict(list)
    for f in fixtures:
        by_team[f["home"]].append((f["gw"], f["away"], True))
        by_team[f["away"]].append((f["gw"], f["home"], False))

    result = {}
    for player, info in players.items():
        position, past = info["position"], priors.get(player)

        # Chance of playing at all, and of reaching 60 minutes.
        play, sixty = typical_play, typical_60
        if past:
            sixty = 0.9 * past["starts"] / 38
            play = min(1, past["starts"] / 38 + 0.1)
        weight = params.minutes_prior
        play, sixty = play * weight, sixty * weight
        for r in history[player]:
            w = 0.5 ** ((gw - r["gw"]) / params.minutes_half_life)
            weight += w
            play += w * (r["minutes"] > 0)
            sixty += w * (r["minutes"] >= 60)
        play, sixty = play / weight, sixty / weight
        nineties = (sixty * 85 + (play - sixty) * 25) / 90

        # Rates per 90: this season, pulled towards last season, pulled towards the position.
        k = params.rate_prior
        weights = [0.5 ** ((gw - r["gw"]) / params.rate_half_life) for r in history[player]]
        played = sum(w * r["minutes"] for w, r in zip(weights, history[player])) / 90
        rate = {}
        for s in RATES:
            base = typical[position][s]
            if past:
                base = (stat(past, s) + k * base) / (past["minutes"] / 90 + k)
            seen = sum(w * stat(r, s) for w, r in zip(weights, history[player]))
            rate[s] = (seen + k * base) / (played + k)

        result[player] = {f["gw"]: 0.0 for f in fixtures}
        for match_gw, opponent, home in by_team[info["team"]]:
            # How much easier than an average game it is for this team to score.
            ease = average[home] * defence[opponent] / mean_xg
            conceded = average[not home] * attack[opponent] * defence[info["team"]] * goal_scale
            points = (
                (play - sixty) * scoring["short_play"]
                + sixty * scoring["long_play"]
                + nineties * ease * (
                    rate["expected_goals"] * goal_scale * scoring["goals_scored"][position]
                    + rate["expected_assists"] * assist_scale * scoring["assists"]
                )
                + nineties * (rate["bonus"] * scoring["bonus"] + rate["other"])
                + sixty * exp(-conceded) * scoring["clean_sheets"][position]
                + nineties * expected_groups(2, conceded) * scoring["goals_conceded"][position]
            )  # fmt: skip
            if position == "GKP":
                points += nineties * expected_groups(3, rate["saves"] * attack[opponent])
            else:
                points += (
                    sixty
                    * at_least(DEFENSIVE_THRESHOLD[position], rate["defensive_contribution"])
                    * scoring["defensive_contribution"][position]
                )
            chance = (available or {}).get(player, {}).get(match_gw, 1)
            result[player][match_gw] += chance * points
    return result
