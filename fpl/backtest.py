"""Replay past gameweeks, predicting each from earlier results only."""

from collections import defaultdict

from fpl.model import Params, predict

FIRST_GW = 6  # earlier gameweeks have too little history to judge
TOP = 20


def _ranks(values):
    """Ranks with ties averaged."""
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for n in order[i : j + 1]:
            ranks[n] = (i + j) / 2
        i = j + 1
    return ranks


def rank_correlation(a, b):
    a, b = _ranks(a), _ranks(b)
    mean = (len(a) - 1) / 2
    top = sum((x - mean) * (y - mean) for x, y in zip(a, b))
    spread = sum((x - mean) ** 2 for x in a) * sum((y - mean) ** 2 for y in b)
    return top / spread**0.5 if spread else 0.0


def baselines(before, players, games, gw):
    """Points per appearance, and average points over the last five gameweeks."""
    points, played = defaultdict(float), defaultdict(int)
    recent, recent_games = defaultdict(float), defaultdict(int)
    for r in before:
        points[r["player"]] += r["total_points"]
        played[r["player"]] += r["minutes"] > 0
        if r["gw"] >= gw - 5:
            recent[r["player"]] += r["total_points"]
            recent_games[r["player"]] += 1
    return {
        "points per game": {p: games[p] * points[p] / (played[p] or 1) for p in players},
        "last-five form": {p: games[p] * recent[p] / (recent_games[p] or 1) for p in players},
    }


def backtest(rows, players, priors, scoring, horizon=1, params=Params()):
    """{method: scores}, averaged over gameweeks, for total points over `horizon` gameweeks.

    Judged on players who appeared in the three gameweeks before, a choice that
    depends on neither the model nor the result.
    """
    last = max(r["gw"] for r in rows)
    scores = defaultdict(lambda: defaultdict(list))
    for gw in range(FIRST_GW, last - horizon + 2):
        before = [r for r in rows if r["gw"] < gw]
        target = [r for r in rows if gw <= r["gw"] < gw + horizon]
        actual, games, team = defaultdict(float), defaultdict(int), {}
        for r in target:
            actual[r["player"]] += r["total_points"]
            games[r["player"]] += 1
            team.setdefault(r["player"], r["team"])
        judged = sorted({r["player"] for r in before if r["gw"] >= gw - 3 and r["minutes"]} & set(team))
        fixtures = {
            r["fixture"]: {"gw": r["gw"], "home": r["team"], "away": r["opponent"]}
            for r in target
            if r["home"]
        }
        # Every player seen so far is passed in, at the club they are at now.
        known = {p: info | {"team": team.get(p, info["team"])} for p, info in players.items()}
        expected = predict(before, list(fixtures.values()), known, priors, scoring, params=params)
        methods = {"model": {p: sum(expected[p].values()) for p in judged}}
        methods |= baselines(before, judged, games, gw)
        real = [actual[p] for p in judged]
        for name, guess in methods.items():
            guesses = [guess[p] for p in judged]
            errors = [g - a for g, a in zip(guesses, real)]
            picks = sorted(judged, key=guess.get, reverse=True)[:TOP]
            s = scores[name]
            s["error"].append((sum(e * e for e in errors) / len(errors)) ** 0.5)
            s["bias"].append(sum(errors) / len(errors))
            s["rank"].append(rank_correlation(guesses, real))
            s["top"].append(sum(actual[p] for p in picks) / TOP)
    return {m: {k: sum(v) / len(v) for k, v in s.items()} for m, s in scores.items()}
