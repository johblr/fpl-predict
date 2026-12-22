"""Command line: `fpl sync`, `status`, `predict` and `backtest`."""

import argparse
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import requests

from fpl import data, model
from fpl.api import Client
from fpl.auth import AuthError
from fpl.backtest import backtest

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
        gameweek = current
        team = client.entry_picks(entry_id, gameweek)
        if team["active_chip"] == "freehit" and gameweek > 1:  # that squad was temporary
            gameweek -= 1
            team = client.entry_picks(entry_id, gameweek)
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
        sys.exit("fpl: no gameweeks left this season")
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


def main() -> None:
    parser = argparse.ArgumentParser(prog="fpl")
    commands = {"sync": sync, "status": status, "predict": predict, "backtest": run_backtest}
    parser.add_argument("command", choices=commands)
    command = commands[parser.parse_args().command]
    raw_id = os.environ.get("FPL_ENTRY_ID", "").strip()
    if raw_id and not raw_id.isdecimal():
        sys.exit("fpl: FPL_ENTRY_ID must be a number")
    try:
        client = Client(DATA_DIR, os.environ.get("FPL_REFRESH_TOKEN", "").strip())
        command(client, int(raw_id) if raw_id else None)
    except (AuthError, requests.RequestException) as error:
        sys.exit(f"fpl: {error}")
