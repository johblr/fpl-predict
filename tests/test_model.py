import pytest

from fpl import backtest, data, model

SCORING = {
    "long_play": 2, "short_play": 1, "assists": 3, "bonus": 1, "yellow_cards": -1,
    "red_cards": -3, "own_goals": -2, "penalties_missed": -2, "penalties_saved": 5,
    "goals_scored": {"GKP": 10, "DEF": 6, "MID": 5, "FWD": 4},
    "clean_sheets": {"GKP": 4, "DEF": 4, "MID": 1, "FWD": 0},
    "goals_conceded": {"GKP": -1, "DEF": -1, "MID": 0, "FWD": 0},
    "defensive_contribution": {"GKP": 0, "DEF": 2, "MID": 2, "FWD": 2},
}  # fmt: skip
POSITIONS = ["GKP", "DEF", "MID", "FWD"]
PLAYERS = {t * 10 + i: {"position": p, "team": t} for t in (1, 2) for i, p in enumerate(POSITIONS)}


def season(gws):
    """Two teams meeting weekly, alternating venue. Team 1 has the better xG."""
    rows = []
    for gw in range(1, gws + 1):
        for player, info in PLAYERS.items():
            team = info["team"]
            attacker = info["position"] in ("MID", "FWD")
            stats = dict.fromkeys(data.STATS, 0.0) | {
                "minutes": 90.0, "starts": 1.0, "goals_scored": float(attacker),
                "assists": 0.2, "expected_assists": 0.2, "total_points": 2.0 + team,
                "expected_goals": (0.8 if team == 1 else 0.4) if attacker else 0.0,
            }  # fmt: skip
            rows.append({"player": player, "gw": gw, "fixture": gw, "team": team,
                         "home": (team == 1) == (gw % 2 == 1), "opponent": 3 - team} | stats)  # fmt: skip
    return rows


def predict(fixtures, **kwargs):
    return model.predict(season(6), fixtures, PLAYERS, {}, SCORING, **kwargs)


def test_poisson_helpers():
    assert model.at_least(1, 1.5) == pytest.approx(0.7768698)
    # E[floor(X/2)] has the closed form (mean - P(X odd)) / 2
    assert model.expected_groups(2, 1.5) == pytest.approx((1.5 - (1 - model.exp(-3)) / 2) / 2)


def test_better_attack_scores_more():
    points = predict([{"gw": 7, "home": 1, "away": 2}])
    assert points[13][7] > points[23][7] > 0


def test_double_and_blank_gameweeks():
    one = {"gw": 7, "home": 1, "away": 2}
    assert predict([one, one])[13][7] == pytest.approx(2 * predict([one])[13][7])
    assert predict([one, {"gw": 8, "home": 2, "away": 9}])[13][8] == 0


def test_unavailable_player_scores_nothing_that_week():
    fixtures = [{"gw": gw, "home": 1, "away": 2} for gw in (7, 8)]
    points = predict(fixtures, available={13: {7: 0.0, 8: 1.0}})
    assert points[13][7] == 0 < points[13][8]


def test_needs_history():
    with pytest.raises(ValueError):
        model.predict([], [{"gw": 1, "home": 1, "away": 2}], PLAYERS, {}, SCORING)


def test_backtest_never_shows_the_model_the_future(monkeypatch):
    seen = []

    def spy(rows, fixtures, *args, **kwargs):
        seen.append((max(r["gw"] for r in rows), sorted({f["gw"] for f in fixtures})))
        return model.predict(rows, fixtures, *args, **kwargs)

    monkeypatch.setattr(backtest, "predict", spy)
    scores = backtest.backtest(season(9), PLAYERS, {}, SCORING, horizon=2)
    assert seen == [(5, [6, 7]), (6, [7, 8]), (7, [8, 9])]
    assert scores["last-five form"]["error"] == pytest.approx(0)  # points are constant


def test_rank_correlation():
    assert backtest.rank_correlation([1, 2, 3], [10, 20, 30]) == pytest.approx(1)
    assert backtest.rank_correlation([1, 2, 3], [3, 2, 1]) == pytest.approx(-1)
    assert backtest.rank_correlation([1, 1, 1], [1, 2, 3]) == 0
