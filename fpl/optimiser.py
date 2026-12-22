"""Choose transfers, line-ups and chips over several gameweeks as one integer program.

Prices are in tenths of a million, as FPL gives them, and assumed not to change.
"""

from collections import Counter
from dataclasses import dataclass
from functools import partial

import pulp

SQUAD = {"GKP": 2, "DEF": 5, "MID": 5, "FWD": 3}
STARTERS = {"GKP": (1, 1), "DEF": (3, 5), "MID": (2, 5), "FWD": (1, 3)}
CLUB_LIMIT = 3
MAX_FREE = 5
HIT = 4
DECAY = 0.9  # each gameweek counts this much of the one before
BENCH_WEIGHT = {"keeper": 0.03, 1: 0.2, 2: 0.1, 3: 0.05}  # rough chance each one comes on
FREE_TRANSFER_VALUE = 1.0  # points a transfer must be worth, else save it
# How much to give up to avoid falling behind similar managers. 0 ignores ownership, above 0
# favours popular players, below 0 favours unpopular ones to chase rank. Kept small so that it
# only settles close calls: more made gaining league places less likely (simulated at 2026-27 GW17).
CAUTION = 0.01
VARIANCE = 3.0  # a player's points variance is about 3x their expected points (2026-27, GW1-16)
# Points a chip must add before spending it, while it can still be used after the horizon.
MIN_GAIN = {"wildcard": 15, "freehit": 15, "bboost": 12, "3xc": 8}


@dataclass
class Week:
    gw: int
    squad: list  # permanent squad after this week's transfers
    buys: list
    sells: list
    hits: int
    chip: str | None
    starters: list
    bench: list  # keeper first, then outfield in substitution order
    captain: int
    vice: int
    points: float  # expected, after hits


@dataclass
class Plan:
    weeks: list[Week]
    gap: float  # how many points better the true optimum could be; 0 when proven best

    @property
    def points(self):
        return sum(w.points for w in self.weeks)


def worth(ownership, caution, player, copies):
    """Value of the nth copy of a player's points: 1 starts them, 2 captains, 3 triples.

    Holding m copies when rivals hold e on average moves you against them by
    (m - e) x points, with variance (m - e)^2 x VARIANCE x expected points. Going from
    m - 1 to m copies therefore adds (2m - 1 - 2e) units of risk, which is negative,
    a saving, for popular players. `caution` is the price of a unit, VARIANCE included.
    """
    return 1 - caution * (2 * copies - 1 - 2 * ownership.get(player, 0))


def swing(week, expected, ownership):
    """Typical gap (standard deviation) in one week between this line-up and rivals.

    shortcut: treats players as independent, so it understates several from one club.
    """
    copies = Counter(week.starters + (week.bench if week.chip == "bboost" else []))
    copies[week.captain] += 2 if week.chip == "3xc" else 1
    return (
        sum(
            (copies[p] - ownership.get(p, 0)) ** 2 * VARIANCE * max(0, by_gw[week.gw])
            for p, by_gw in expected.items()
        )
        ** 0.5
    )


def candidates(expected, players, squad, gws, ownership):
    """Drop players no sensible plan would buy, which makes solving several times faster."""
    keep = set(squad) | {p for p, e in ownership.items() if e > 0.2 and players[p]["buyable"]}
    total = {p: sum(by_gw.values()) for p, by_gw in expected.items()}
    for position in SQUAD:
        group = [
            p for p, info in players.items() if info["position"] == position and info["buyable"]
        ]
        keep.update(sorted(group, key=total.get, reverse=True)[:20])
        for gw in gws:
            keep.update(sorted(group, key=lambda p: expected[p][gw], reverse=True)[:5])
        # Keep cheap players unless three others cost no more and score no less.
        cheaper = []
        for p in sorted(group, key=lambda p: (players[p]["price"], -total[p])):
            if sum(t >= total[p] for t in cheaper) < 3:
                keep.add(p)
            cheaper.append(total[p])
    return sorted(keep)


def _solve(problem, time_limit):
    problem.solve(pulp.HiGHS(msg=False, timeLimit=time_limit, gapRel=1e-4))
    info = problem.solverModel.getInfo()
    if info.primal_solution_status != 2:  # 2 = a solution that meets every constraint
        raise RuntimeError(f"no legal plan found ({pulp.LpStatus[problem.status]})")
    return abs(info.mip_dual_bound - info.objective_function_value)


def _add_squad_rules(problem, chosen, pool, players, squad):
    for position, count in SQUAD.items():
        problem += pulp.lpSum(chosen[p] for p in pool if players[p]["position"] == position) == count
    # A real-life move can leave you holding four from one club, which FPL allows.
    owned = Counter(players[p]["team"] for p in squad)
    for team in {players[p]["team"] for p in pool}:
        limit = max(CLUB_LIMIT, owned[team])
        problem += pulp.lpSum(chosen[p] for p in pool if players[p]["team"] == team) <= limit


def _add_lineup_rules(problem, starts, captain, pool, players, playing):
    """`playing` is 1, or 0 in a week when the free hit squad plays instead."""
    problem += pulp.lpSum(starts[p] for p in pool) == 11 * playing
    problem += pulp.lpSum(captain[p] for p in pool) == playing
    for position, (low, high) in STARTERS.items():
        count = pulp.lpSum(starts[p] for p in pool if players[p]["position"] == position)
        problem += count >= low * playing
        problem += count <= high * playing


def _free_hit(expected, players, squad, bank, pool, gw, value):
    """Best one-week squad. Money is the same in any week, since prices are held fixed."""
    problem = pulp.LpProblem("free_hit", pulp.LpMaximize)
    chosen, starts, captain = (
        problem.add_variable_dicts(n, pool, cat="Binary") for n in ("squad", "start", "captain")
    )
    _add_squad_rules(problem, chosen, pool, players, squad)
    _add_lineup_rules(problem, starts, captain, pool, players, 1)
    problem += (
        pulp.lpSum(squad.get(p, players[p]["price"]) * chosen[p] for p in pool)
        <= bank + sum(squad.values())
    )
    for p in pool:
        problem += starts[p] <= chosen[p]
        problem += captain[p] <= starts[p]
    problem += pulp.lpSum(
        expected[p][gw]
        * ((value(p, 1) - 0.1) * starts[p] + 0.1 * chosen[p] + value(p, 2) * captain[p])
        for p in pool
    )
    _solve(problem, 20)
    return [p for p in pool if chosen[p].value() > 0.5], [p for p in pool if starts[p].value() > 0.5]


def optimise(
    expected,
    players,
    squad,
    bank,
    free,
    chips,
    active=None,
    transfers=True,
    ownership=None,
    caution=0.0,
    time_limit=60,
):
    """Best plan for the gameweeks in `expected`.

    expected: {player: {gameweek: points}}
    players: {id: {"position", "team", "price", "buyable"}}
    squad: {player: selling price}
    free: free transfers left this gameweek
    chips: unplayed chips, [{"name", "start_event", "stop_event"}]
    active: name of a chip already switched on for the first gameweek
    transfers: False to see what the current squad would score untouched
    ownership: {player: average copies held by rivals}, used when `caution` is not 0
    """
    ownership = ownership or {}
    value = partial(worth, ownership, caution)
    gws = sorted(next(iter(expected.values())))
    pool = candidates(expected, players, squad, gws, ownership)
    problem = pulp.LpProblem("fpl", pulp.LpMaximize)

    def per_week(name, cat="Binary", low=None, up=None):
        return problem.add_variable_dicts(name, (pool, gws), low, up, cat)

    own, start, captain = per_week("own"), per_week("start"), per_week("captain")
    buy, sell = per_week("buy"), per_week("sell")
    boosted, tripled = per_week("boosted"), per_week("tripled")
    # Bench places settle on whole numbers by themselves, so they need not be integers.
    benched = {place: per_week(f"bench_{place}", "Continuous", 0, 1) for place in BENCH_WEIGHT}
    # Never pays to take a hit just to save a free transfer: later points count for less.
    hits = problem.add_variable_dicts("hits", gws, 0, 15, "Integer")
    saved = problem.add_variable_dicts("free", gws, 0, MAX_FREE, "Integer")
    money = problem.add_variable_dicts("bank", gws, 0)
    chip = problem.add_variable_dicts("chip", (list(MIN_GAIN), gws), 0, 1, "Integer")

    for name in MIN_GAIN:
        windows = [c for c in chips if c["name"] == name]
        for gw in gws:
            if not any(c["start_event"] <= gw <= c["stop_event"] for c in windows):
                problem += chip[name][gw] == 0
        for c in windows:
            problem += (
                pulp.lpSum(chip[name][gw] for gw in gws if c["start_event"] <= gw <= c["stop_event"])
                <= 1
            )
    # Free hits cannot be played in back-to-back gameweeks.
    for a, b in zip(gws, gws[1:]):
        problem += chip["freehit"][a] + chip["freehit"][b] <= 1
    if active:
        problem += chip[active][gws[0]] == 1

    free_hits = {}
    score = []
    for n, gw in enumerate(gws):
        last = gws[n - 1] if n else None
        wildcard, freehit = chip["wildcard"][gw], chip["freehit"][gw]
        problem += pulp.lpSum(chip[name][gw] for name in MIN_GAIN) <= 1
        _add_squad_rules(problem, {p: own[p][gw] for p in pool}, pool, players, squad)
        _add_lineup_rules(
            problem,
            {p: start[p][gw] for p in pool},
            {p: captain[p][gw] for p in pool},
            pool,
            players,
            1 - freehit,
        )

        for p in pool:
            before = own[p][last] if n else int(p in squad)
            problem += own[p][gw] == before + buy[p][gw] - sell[p][gw]
            problem += buy[p][gw] + sell[p][gw] <= 1
            if not players[p]["buyable"] or not transfers:
                problem += buy[p][gw] == 0
            problem += captain[p][gw] <= start[p][gw]
            problem += tripled[p][gw] <= captain[p][gw]
            keeper = players[p]["position"] == "GKP"
            for place in BENCH_WEIGHT:
                if keeper != (place == "keeper"):
                    problem += benched[place][p][gw] == 0
            # Everyone owned either starts, sits on the bench, or is boosted.
            idle = pulp.lpSum(benched[place][p][gw] for place in BENCH_WEIGHT)
            problem += start[p][gw] + idle + boosted[p][gw] <= own[p][gw]
        for place in BENCH_WEIGHT:
            problem += (
                pulp.lpSum(benched[place][p][gw] for p in pool)
                == 1 - freehit - chip["bboost"][gw]
            )
        problem += pulp.lpSum(boosted[p][gw] for p in pool) == 4 * chip["bboost"][gw]
        problem += pulp.lpSum(tripled[p][gw] for p in pool) == chip["3xc"][gw]

        bought = pulp.lpSum(buy[p][gw] for p in pool)
        problem += money[gw] == (money[last] if n else bank) + pulp.lpSum(
            squad.get(p, players[p]["price"]) * sell[p][gw] - players[p]["price"] * buy[p][gw]
            for p in pool
        )
        problem += bought <= 15 * (1 - freehit)
        problem += hits[gw] >= bought - saved[gw] - 15 * wildcard
        if n == 0:
            problem += saved[gw] == free
        else:
            _carry(problem, saved[gw], saved[last], hits[last], buy, pool, last, chip)

        points = pulp.lpSum(
            expected[p][gw]
            * (
                value(p, 1) * (start[p][gw] + boosted[p][gw])
                + value(p, 2) * captain[p][gw]
                + value(p, 3) * tripled[p][gw]
                + pulp.lpSum(w * benched[place][p][gw] for place, w in BENCH_WEIGHT.items())
            )
            for p in pool
        )
        if any(c["name"] == "freehit" and c["start_event"] <= gw <= c["stop_event"] for c in chips):
            free_hits[gw] = _free_hit(expected, players, squad, bank, pool, gw, value)
            lineup = _lineup(expected, players, *free_hits[gw], gw, value)
            points += freehit * (
                sum(expected[p][gw] * value(p, 1) for p in lineup["starters"])
                + expected[lineup["captain"]][gw] * value(lineup["captain"], 2)
            )
        cost = [
            MIN_GAIN[c["name"]] * chip[c["name"]][gw]
            for c in chips
            if c["start_event"] <= gw <= c["stop_event"] and c["stop_event"] > gws[-1]
        ]
        score.append(DECAY**n * (points - HIT * hits[gw] - pulp.lpSum(cost)))

    left = problem.add_variable("left", 0, MAX_FREE)
    _carry(problem, left, saved[gws[-1]], hits[gws[-1]], buy, pool, gws[-1], chip)
    problem += pulp.lpSum(score) + DECAY ** len(gws) * FREE_TRANSFER_VALUE * left
    gap = _solve(problem, time_limit)

    def picked(variables, gw):
        return [p for p in pool if variables[p][gw].value() > 0.5]

    weeks = []
    for gw in gws:
        name = next((c for c in MIN_GAIN if chip[c][gw].value() > 0.5), None)
        lineup = free_hits[gw] if name == "freehit" else (picked(own, gw), picked(start, gw))
        weeks.append(
            Week(
                gw=gw,
                squad=picked(own, gw),
                buys=picked(buy, gw),
                sells=picked(sell, gw),
                hits=round(hits[gw].value()),
                chip=name,
                **_lineup(expected, players, *lineup, gw, value, name, round(hits[gw].value())),
            )
        )
    plan = Plan(weeks, gap)
    check(plan, players, squad, bank, free, chips)
    return plan


def _carry(problem, following, saved, hits, buy, pool, gw, chip):
    """Free transfers for the week after `gw`: what is left plus one.

    A wildcard or free hit keeps the saved ones but earns no extra.
    """
    bought = pulp.lpSum(buy[p][gw] for p in pool)
    special = chip["wildcard"][gw] + chip["freehit"][gw]
    problem += following <= saved + 1 - special
    problem += following <= saved - bought + hits + 1 + 15 * special


def _lineup(expected, players, squad, starters, gw, value, chip=None, hits=0):
    def points(p):
        return expected[p][gw]

    def armband(p):
        return points(p) * (value(p, 2) + (value(p, 3) if chip == "3xc" else 0))

    captain, vice = sorted(starters, key=armband, reverse=True)[:2]
    bench = sorted(
        set(squad) - set(starters), key=lambda p: (players[p]["position"] != "GKP", -points(p))
    )
    total = sum(map(points, starters)) + points(captain) * (2 if chip == "3xc" else 1)
    if chip == "bboost":
        total += sum(map(points, bench))
    return {
        "starters": starters,
        "bench": bench,
        "captain": captain,
        "vice": vice,
        "points": total - HIT * hits,
    }


def check(plan, players, squad, bank, free, chips):
    """Replay the plan against the rules, without the solver, and refuse an illegal one."""

    def require(ok, rule):
        if not ok:
            raise RuntimeError(f"GW{week.gw}: plan breaks a rule: {rule}")

    def count(group, key):
        return Counter(players[p][key] for p in group)

    owned, unused, previous = dict(squad), list(chips), None
    budget = bank + sum(squad.values())
    allowed = {team: max(CLUB_LIMIT, n) for team, n in count(squad, "team").items()}
    for week in plan.weeks:
        require(set(week.sells) <= set(owned), "sold a player not owned")
        require(not set(week.buys) & set(owned), "bought a player already owned")
        bank += sum(owned.pop(p) for p in week.sells) - sum(players[p]["price"] for p in week.buys)
        owned |= {p: players[p]["price"] for p in week.buys}
        require(bank >= 0, "overspent")
        require(set(owned) == set(week.squad), "squad does not match transfers")

        if week.chip:
            window = next(
                (
                    c
                    for c in unused
                    if c["name"] == week.chip and c["start_event"] <= week.gw <= c["stop_event"]
                ),
                None,
            )
            require(window, f"{week.chip} not available")
            unused.remove(window)
        require(not (week.chip == previous == "freehit"), "free hits in a row")
        previous = week.chip
        if week.chip == "freehit":
            require(not week.buys, "permanent transfers on a free hit")
        if week.chip not in ("wildcard", "freehit"):
            require(week.hits >= len(week.buys) - free, "hits not paid")
            free = min(MAX_FREE, max(0, free - len(week.buys)) + 1)

        playing = week.starters + week.bench
        if week.chip == "freehit":
            spent = sum(squad.get(p, players[p]["price"]) for p in playing)
            require(spent <= budget, "overspent on the free hit")
        else:
            require(set(playing) == set(owned), "line-up is not the squad")
        require(len(playing) == len(set(playing)) == 15, "squad size")
        require(count(playing, "position") == SQUAD, "squad positions")
        require(
            all(n <= allowed.get(t, CLUB_LIMIT) for t, n in count(playing, "team").items()),
            "too many from one club",
        )
        formation = count(week.starters, "position")
        require(
            len(week.starters) == 11
            and all(low <= formation[p] <= high for p, (low, high) in STARTERS.items()),
            "formation",
        )
        require(
            week.captain in week.starters
            and week.vice in week.starters
            and week.captain != week.vice,
            "captaincy",
        )
