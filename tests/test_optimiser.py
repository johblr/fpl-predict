from itertools import count

import pytest

from fpl.optimiser import SQUAD, check, optimise, swing, worth

WHOLE_SEASON = {"start_event": 1, "stop_event": 38}


class Game:
    """A legal 15-player squad scoring 2 each (keepers and bench 1), each at a different club."""

    def __init__(self, gws=(1, 2)):
        self.gws, self.ids = gws, count(1)
        self.players, self.expected = {}, {}
        starters = {"GKP": 1, "DEF": 4, "MID": 4, "FWD": 2}
        self.squad = {
            self.add(position, 2 if i < starters[position] else 1): 50
            for position, n in SQUAD.items()
            for i in range(n)
        }

    def add(self, position, points, price=50, team=None):
        player = next(self.ids)
        self.players[player] = {
            "position": position, "team": team or 100 + player, "price": price, "buyable": True,
        }  # fmt: skip
        by_gw = points if isinstance(points, dict) else dict.fromkeys(self.gws, points)
        self.expected[player] = {gw: float(by_gw.get(gw, 0)) for gw in self.gws}
        return player

    def solve(self, bank=0, free=1, chips=(), **kwargs):
        chips = [{"name": c} | WHOLE_SEASON if isinstance(c, str) else c for c in chips]
        return optimise(
            self.expected, self.players, self.squad, bank, free, chips, time_limit=20, **kwargs
        )


def test_untouched_squad_picks_best_eleven():
    week = Game().solve(transfers=False).weeks[0]
    assert week.points == 11 * 2 + 2  # eleven starters, captain doubled
    assert not week.buys and week.chip is None


def test_hit_only_when_it_pays():
    game = Game(gws=(1,))
    game.add("MID", 9), game.add("FWD", 5)  # the second gains 3 for a 4-point hit
    assert game.solve().weeks[0].hits == 0
    game.add("DEF", 9)
    week = game.solve().weeks[0]
    assert (len(week.buys), week.hits) == (2, 1)


def test_saves_a_transfer_for_a_better_week():
    game = Game(gws=(1, 2))
    game.add("MID", {2: 9}), game.add("FWD", {2: 9})
    weeks = game.solve().weeks
    assert [w.hits for w in weeks] == [0, 0]
    assert sum(len(w.buys) for w in weeks) == 2


def test_free_transfers_stop_at_five():
    game = Game(gws=(1, 2))
    for position in ("DEF", "DEF", "DEF", "MID", "MID", "MID"):
        game.add(position, {2: 20})
    weeks = game.solve(free=5, transfers=True).weeks
    assert sum(len(w.buys) for w in weeks) == 6  # one must go in week 1: a sixth is never saved
    assert len(weeks[0].buys) >= 1 and sum(w.hits for w in weeks) == 0


def test_uses_selling_price_not_current_price():
    game = Game(gws=(1,))
    star = game.add("MID", 9, price=52)
    for p in game.squad:
        game.players[p]["price"] = 60  # risen, but still sells for 50
    assert game.solve(bank=1).weeks[0].buys == []
    assert game.solve(bank=2).weeks[0].buys == [star]


def test_club_limit():
    game = Game(gws=(1,))
    for position in ("DEF", "DEF", "MID", "MID"):
        game.add(position, 20, team=7)
    assert len(game.solve(free=5).weeks[0].buys) == 3


def test_does_not_buy_unavailable_players():
    game = Game(gws=(1,))
    game.players[game.add("MID", 20)]["buyable"] = False
    assert game.solve().weeks[0].buys == []


def test_active_wildcard_is_free_and_keeps_saved_transfers():
    game = Game(gws=(1, 2))
    for position in ("DEF", "DEF", "MID", "MID", "FWD"):
        game.add(position, {1: 9, 2: 9})
    late = [game.add(p, {2: 30}) for p in ("DEF", "MID", "MID")]
    weeks = game.solve(free=2, chips=["wildcard"], active="wildcard").weeks
    assert weeks[0].chip == "wildcard" and weeks[0].hits == 0 and len(weeks[0].buys) >= 5
    assert set(late) <= set(weeks[1].squad) and weeks[1].hits == 0


def test_expiring_chip_is_used_but_a_lasting_one_is_held():
    expiring = {"name": "bboost", "start_event": 1, "stop_event": 2}
    assert "bboost" in [w.chip for w in Game().solve(chips=[expiring]).weeks]
    assert [w.chip for w in Game().solve(chips=["bboost"]).weeks] == [None, None]


def test_one_chip_per_week_and_right_scores():
    game = Game(gws=(1,))
    game.expected[1][1] = 3.0
    chips = [{"name": c, "start_event": 1, "stop_event": 1} for c in ("bboost", "3xc")]
    week = game.solve(chips=chips).weeks[0]
    assert week.chip == "bboost"  # bench of 4 beats a third captain share of 3
    assert week.points == 3 + 10 * 2 + 3 + 4


def test_free_hit_squad_is_temporary():
    game = Game(gws=(1, 2))
    stars = {game.add(p, {1: 12}) for p in ("DEF", "DEF", "DEF", "MID", "MID", "MID")}
    week, after = game.solve(chips=["freehit"]).weeks
    assert week.chip == "freehit" and stars <= set(week.starters)
    assert not week.buys and set(after.squad) == set(game.squad)


def test_check_rejects_an_illegal_plan():
    game = Game(gws=(1,))
    game.add("MID", 9)
    plan = game.solve()
    args = (game.players, game.squad)
    check(plan, *args, 0, 1, [])
    with pytest.raises(RuntimeError, match="hits not paid"):
        check(plan, *args, 0, 0, [])
    with pytest.raises(RuntimeError, match="overspent"):
        check(plan, *args, -1, 1, [])
    plan.weeks[0].chip = "3xc"
    with pytest.raises(RuntimeError, match="3xc not available"):
        check(plan, *args, 0, 1, [])


def test_worth_matches_the_change_in_squared_exposure():
    for owned in (0, 0.5, 1.78):
        for copies in (1, 2, 3):
            risk = (copies - owned) ** 2 - (copies - 1 - owned) ** 2
            assert worth({7: owned}, 0.1, 7, copies) == pytest.approx(1 - 0.1 * risk)


def test_caution_keeps_a_popular_player_a_slightly_better_one_would_replace():
    game = Game(gws=(1,))
    popular = next(p for p in game.squad if game.players[p]["position"] == "FWD")
    game.expected[popular][1] = 5.0
    better = game.add("FWD", 5.2, price=100)  # affordable only by selling the popular one
    game.squad[popular] = 100
    rivals = {popular: 1.8}
    assert game.solve(ownership=rivals).weeks[0].buys == []  # not worth a transfer at 0.2
    game.expected[better][1] = 7.0
    ignoring = game.solve(ownership=rivals).weeks[0]
    cautious = game.solve(ownership=rivals, caution=0.2).weeks[0]
    assert ignoring.buys == [better] and ignoring.captain == better
    assert cautious.buys == [] and cautious.captain == popular
    assert swing(cautious, game.expected, rivals) < swing(ignoring, game.expected, rivals)


def test_ownership_changes_nothing_without_caution():
    game = Game(gws=(1,))
    game.add("MID", 9)
    assert game.solve(ownership={1: 1.8}).weeks == game.solve().weeks
