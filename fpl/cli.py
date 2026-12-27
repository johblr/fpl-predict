"""Command line: `fpl sync`, `status`, `predict`, `backtest`, `plan` and `notify`."""

import argparse
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import requests

from fpl import data, model, notify
from fpl.api import Client
from fpl.auth import AuthError
from fpl.backtest import backtest
from fpl.optimiser import CAUTION, Plan, optimise, swing

DATA_DIR = Path(__file__).parent.parent / "data"
HORIZON = 6


def chips_left(chips: list, used: list, gameweek: int) -> list:
    """Chips not yet played whose window has not closed by `gameweek`."""
    return [
        chip
        for chip in chips
        if gameweek <= chip["stop_event"]
        and not any(
            u["name"] == chip["name"] and chip["start_event"] <= u["event"] <= chip["stop_event"]
            for u in used
        )
    ]


def sync(client: Client, entry_id: int | None) -> None:
    players = client.bootstrap()["elements"]
    client.fixtures()
    if entry_id:
        client.entry_history(entry_id)
    for i, player in enumerate(players, 1):
        client.element_summary(player["id"])
        if i % 100 == 0 or i == len(players):
            print(f"{i}/{len(players)} players", flush=True)


def status(client: Client, entry_id: int | None) -> None:
    boot = client.bootstrap()
    current = next((e["id"] for e in boot["events"] if e["is_current"]), None)
    upcoming = next((e for e in boot["events"] if e["is_next"]), None)
    if upcoming:
        deadline = datetime.fromisoformat(upcoming["deadline_time"]).astimezone()
        print(f"Next: GW{upcoming['id']}, deadline {deadline:%a %d %b %Y %H:%M %Z}")
    else:
        print("No gameweeks left this season")
    if not entry_id:
        print("Set FPL_ENTRY_ID in .env to see your team")
        return

    if client.refresh_token:
        team = client.my_team(entry_id)
        bank, picks = team["transfers"]["bank"], team["picks"]
        print("Squad: live")
        for chip in team["chips"]:
            if chip["status_for_entry"] == "active":
                print(f"Chip active for this deadline: {chip['name']}")
    elif current:
        gameweek, team = data.settled_picks(client, entry_id, current)
        bank, picks = team["entry_history"]["bank"], team["picks"]
        print(f"Squad: as of the GW{gameweek} deadline (no login, later transfers not shown)")
    else:
        print("Squad: hidden until the first deadline unless you log in")
        return

    players = {p["id"]: p for p in boot["elements"]}
    teams = {t["id"]: t["short_name"] for t in boot["teams"]}
    print(f"Bank: £{bank / 10:.1f}m")
    for pick in sorted(picks, key=lambda p: p["position"]):
        player = players[pick["element"]]
        role = "C" if pick["is_captain"] else "V" if pick["is_vice_captain"] else ""
        bench = "bench" if pick["position"] > 11 else ""
        print(
            f"  {player['web_name']:<20} {teams[player['team']]} "
            f"£{player['now_cost'] / 10:.1f}m {role}{bench} {player['news']}".rstrip()
        )
    if upcoming:
        used = client.entry_history(entry_id)["chips"]
        print("Chips left:")
        for chip in chips_left(boot["chips"], used, upcoming["id"]):
            print(f"  {chip['name']} (GW{chip['start_event']}-{chip['stop_event']})")


def predictions(client: Client) -> dict:
    """{player: {gameweek: points}} for the next HORIZON gameweeks."""
    boot = client.bootstrap()
    events = [e for e in boot["events"] if not e["finished"] and not e["is_current"]][:HORIZON]
    if not events:
        raise RuntimeError("no gameweeks left this season")
    gws = [e["id"] for e in events]
    fixtures = [
        {"gw": f["event"], "home": f["team_h"], "away": f["team_a"]}
        for f in client.fixtures()
        if f["event"] in gws
    ]
    rows, players, priors = data.current_season(client)
    now = datetime.now(UTC)
    available = {e["id"]: data.availability(e, events, now) for e in boot["elements"]}
    return model.predict(
        rows, fixtures, players, priors, boot["game_config"]["scoring"], available
    )


def predict(client: Client, entry_id: int | None) -> None:
    expected = predictions(client)
    boot = client.bootstrap()
    players = {p["id"]: p for p in boot["elements"]}
    teams = {t["id"]: t["short_name"] for t in boot["teams"]}
    gws = sorted(next(iter(expected.values())))
    header = "".join(f"{f'GW{gw}':>6}" for gw in gws)
    for number, position in data.POSITIONS.items():
        print(f"{position:<25} price{header} total")
        group = [p for p in expected if players[p]["element_type"] == number]
        for p in sorted(group, key=lambda p: -sum(expected[p].values()))[:10]:
            player, by_gw = players[p], expected[p]
            print(
                f"  {player['web_name'][:18]:<19}{teams[player['team']]} "
                f"{player['now_cost'] / 10:5.1f}"
                + "".join(f"{by_gw[gw]:6.1f}" for gw in gws)
                + f"{sum(by_gw.values()):6.1f}"
            )


def run_backtest(client: Client, entry_id: int | None) -> None:
    scoring = client.bootstrap()["game_config"]["scoring"]
    seasons = {
        f"{data.PAST_SEASON} (used for tuning)": data.past_season(client),
        "This season (not used for tuning)": data.current_season(client),
    }
    for name, season in seasons.items():
        for horizon in (1, HORIZON):
            print(f"{name}, points over {horizon} GW")
            print(f"  {'':<16} error   bias   rank  top 20")
            for method, s in backtest(*season, scoring, horizon).items():
                print(
                    f"  {method:<16}{s['error']:6.2f} {s['bias']:+6.2f} "
                    f"{s['rank']:6.2f} {s['top']:7.2f}"
                )


@dataclass
class Advice:
    best: Plan
    untouched: Plan
    chipless: Plan
    alternative: Plan
    caution: float
    other_caution: float
    active: str | None  # chip already switched on
    free: int
    expected: dict
    elements: dict
    ownership: dict
    managers: list
    total: int


def advise(
    client: Client, entry_id: int | None, league_id: int | None, caution: float = CAUTION
) -> Advice:
    if not entry_id:
        raise RuntimeError("planning needs FPL_ENTRY_ID in .env")
    team = client.my_team(entry_id)
    active = next((c["name"] for c in team["chips"] if c["status_for_entry"] == "active"), None)
    if active == "freehit":
        # shortcut: FPL then only shows the temporary squad; support it if plans run after one
        raise RuntimeError("cannot plan while a free hit is active; run again after the deadline")

    expected = predictions(client)
    first = min(next(iter(expected.values())))
    boot = client.bootstrap()
    elements = {e["id"]: e for e in boot["elements"]}
    players = {
        e["id"]: {
            "position": data.POSITIONS[e["element_type"]],
            "team": e["team"],
            "price": e["now_cost"],
            "buyable": e["can_transact"] and e["can_select"],
        }
        for e in boot["elements"]
    }
    used = [c for c in client.entry_history(entry_id)["chips"] if c["event"] < first]
    money = team["transfers"]
    free = 1 if money["limit"] is None else money["limit"]
    if active != "wildcard":  # a wildcard keeps the saved ones, however many moves it makes
        free = max(0, free - money["made"])
    managers, ownership = data.rivals(client, entry_id, league_id)
    total = client.entry_history(entry_id)["current"][-1]["total_points"]
    other = 0.0 if caution else CAUTION
    args = {
        "expected": expected,
        "players": players,
        "squad": {p["element"]: p["selling_price"] for p in team["picks"]},
        "bank": money["bank"],
        "free": free,
        "active": active,
        "ownership": ownership,
        "caution": caution,
    }
    chips = chips_left(boot["chips"], used, first)
    forced = [c for c in chips if c["name"] == active and c["start_event"] <= first]
    with ProcessPoolExecutor(3) as pool:
        solving = [
            pool.submit(optimise, **args | change)
            for change in (
                {"chips": chips},
                {"chips": forced, "transfers": False},
                {"chips": forced},
                {"chips": chips, "caution": other},
            )
        ]
        best, untouched, chipless, alternative = [s.result() for s in solving]
    return Advice(
        best, untouched, chipless, alternative, caution, other, active, free, expected,
        elements, ownership, managers, total,
    )  # fmt: skip


def plan(
    client: Client, entry_id: int | None, league_id: int | None = None, caution: float = CAUTION
) -> None:
    print("Working out the best plan, which can take a minute or two...", flush=True)
    advice = advise(client, entry_id, league_id, caution)
    best, elements, ownership = advice.best, advice.elements, advice.ownership

    def position_of(p):
        return data.POSITIONS[elements[p]["element_type"]]

    def names(ids):
        return ", ".join(elements[p]["web_name"] for p in ids) or "none"

    week = best.weeks[0]
    print(f"\nGW{week.gw}: {week.points:.1f} expected points")
    print(f"Chip: {week.chip or 'none'}{' (already active)' if advice.active else ''}")
    print(f"Transfers: {len(week.buys)}, {advice.free} free, {week.hits * 4} points in hits")
    for position in data.POSITIONS.values():
        out = [p for p in week.sells if position_of(p) == position]
        into = [p for p in week.buys if position_of(p) == position]
        if out:
            print(f"  {position}  out: {names(out)}\n       in:  {names(into)}")
    print("Starting XI:")
    for position in data.POSITIONS.values():
        print(f"  {position}  {names(p for p in week.starters if position_of(p) == position)}")
    print(f"Bench, in order: {names(week.bench)}")
    print(f"Captain: {names([week.captain])}, vice: {names([week.vice])}")
    flagged = [p for p in week.starters + week.bench if elements[p]["news"]]
    for p in flagged:
        print(f"  Check: {elements[p]['web_name']}: {elements[p]['news']}")

    if league_id:
        print("\nYour league, points compared with you:")
        for m in advice.managers:
            print(f"  {m['entry_name'][:24]:<25}{m['total'] - advice.total:+5}")
    print(f"\nHeld by {'league rivals' if league_id else 'managers near your rank'}, on average:")
    popular = [p for p in sorted(ownership, key=ownership.get, reverse=True) if ownership[p] >= 0.4]
    for p in popular:
        held = (p in week.starters) + (p == week.captain) * (2 if week.chip == "3xc" else 1)
        print(f"  {elements[p]['web_name']:<18}{ownership[p]:5.0%}   you {held:.0%}")
    print("  Expected points over the plan, and typical weekly swing against them:")
    for label, value, option in (
        ("this plan", advice.caution, best),
        ("alternative", advice.other_caution, advice.alternative),
    ):
        average = sum(swing(w, advice.expected, ownership) for w in option.weeks) / len(option.weeks)
        print(
            f"    {label}, caution {value:g}: {option.points:.1f} points, +/-{average:.0f}, "
            f"captain {names([option.weeks[0].captain])}"
        )

    print("\nOutline after that (will change as news comes in):")
    for w in best.weeks[1:]:
        print(
            f"  GW{w.gw}: {w.points:.1f} points, chip {w.chip or 'none'}, "
            f"captain {names([w.captain])}, hits {w.hits * 4}\n"
            f"        out: {names(w.sells)}\n        in:  {names(w.buys)}"
        )
    print(f"\nOver {len(best.weeks)} gameweeks: {best.points:.1f} points")
    print(f"Current squad untouched: {advice.untouched.points:.1f} points")
    if any(w.chip and w.chip != advice.active for w in best.weeks):
        print(f"Same without spending more chips: {advice.chipless.points:.1f} points")
    if best.gap > 0.1:
        print(f"Time ran out: a better plan might exist, by at most {best.gap:.1f} points")


def send(client: Client, entry_id: int | None, league_id: int | None, if_due: bool) -> None:
    """Send the plan by ntfy.

    With `if_due`, only once, in the last hours before a deadline. After that, send any
    changes in the news about its players.
    """
    config = notify.Config.from_env()
    gw, deadline = notify.next_deadline(client, datetime.now(UTC))
    if if_due and notify.last_result(client.data_dir, gw) == "sent":
        told = notify.record(client.data_dir, gw)
        warned = told.get("warned", False)
        try:
            # Just under the timer's 30 minutes, so that every run sees fresh news.
            elements = {e["id"]: e for e in client.bootstrap(max_age=20 * 60)["elements"]}
            alert, news = notify.late_news(client.data_dir, gw, deadline, elements)
        except Exception:
            # Say so once, or silence would look like no news.
            if not warned:
                notify.publish(
                    config,
                    f"GW{gw}: late news not checked",
                    "Could not read FPL's injury news. The bot keeps trying until the deadline, "
                    "but look at FPL yourself too.",
                    urgent=True,
                )
                notify.mark(client.data_dir, gw, "sent", told["news"], warned=True)
            raise
        if alert:
            notify.publish(config, *alert, urgent=True)
            notify.mark(client.data_dir, gw, "sent", news, warned)
        print(f"GW{gw} plan already sent; {'sent late news' if alert else 'no late news'}")
        return
    if if_due and not notify.due(client.data_dir, gw, deadline, datetime.now(UTC)):
        print(f"Nothing to do: GW{gw} deadline is {deadline.astimezone():%a %d %b %H:%M %Z}")
        return
    try:
        sync(client, entry_id)
        advice = advise(client, entry_id, league_id)
        notify.publish(config, *notify.message(advice, deadline))
    except Exception as error:
        # Say so on the phone, once per gameweek. The timer keeps trying until the deadline.
        if not if_due or notify.last_result(client.data_dir, gw) != "failed":
            notify.publish(config, *notify.failure(error, gw), urgent=True)
            if if_due:
                notify.mark(client.data_dir, gw, "failed")
        raise
    if if_due:
        week = advice.best.weeks[0]
        news = notify.squad_news(week.starters + week.bench, advice.elements)
        notify.mark(client.data_dir, gw, "sent", news)
    print(f"Sent the GW{gw} plan")


def main() -> None:
    parser = argparse.ArgumentParser(prog="fpl")
    commands = {
        "sync": sync,
        "status": status,
        "predict": predict,
        "backtest": run_backtest,
        "plan": plan,
        "notify": send,
    }
    parser.add_argument("command", choices=commands)
    parser.add_argument(
        "--caution",
        type=float,
        default=CAUTION,
        help="plan only: how much rivals' players count. 0 ignores them, higher follows them, "
        "negative gambles against them; default: %(default)s",
    )
    parser.add_argument(
        "--if-due",
        action="store_true",
        help=f"notify only: send once, in the {notify.HOURS_BEFORE} hours before a deadline",
    )
    parser.add_argument("--test", action="store_true", help="notify only: send a test message")
    options = parser.parse_args()
    if not -0.2 <= options.caution <= 0.3:
        parser.error("--caution must be between -0.2 and 0.3")
    command = commands[options.command]
    ids = {}
    for name in ("FPL_ENTRY_ID", "FPL_LEAGUE_ID"):
        raw = os.environ.get(name, "").strip()
        if raw and not raw.isdecimal():
            sys.exit(f"fpl: {name} must be a number")
        ids[name] = int(raw) if raw else None
    extra = {}
    if command is plan:
        extra = {"league_id": ids["FPL_LEAGUE_ID"], "caution": options.caution}
    if command is send:
        extra = {"league_id": ids["FPL_LEAGUE_ID"], "if_due": options.if_due}
    try:
        if command is send and options.test:
            notify.publish(notify.Config.from_env(), "Test", "Notifications work.")
            return
        client = Client(DATA_DIR, os.environ.get("FPL_REFRESH_TOKEN", "").strip())
        command(client, ids["FPL_ENTRY_ID"], **extra)
    except (AuthError, requests.RequestException, RuntimeError) as error:
        sys.exit(f"fpl: {error}")
