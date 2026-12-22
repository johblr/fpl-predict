"""Command line: `fpl sync` and `fpl status`."""

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

import requests

from fpl.api import Client
from fpl.auth import AuthError

DATA_DIR = Path(__file__).parent.parent / "data"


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


def main() -> None:
    parser = argparse.ArgumentParser(prog="fpl")
    parser.add_argument("command", choices=["sync", "status"])
    command = {"sync": sync, "status": status}[parser.parse_args().command]
    raw_id = os.environ.get("FPL_ENTRY_ID", "").strip()
    if raw_id and not raw_id.isdecimal():
        sys.exit("fpl: FPL_ENTRY_ID must be a number")
    try:
        client = Client(DATA_DIR, os.environ.get("FPL_REFRESH_TOKEN", "").strip())
        command(client, int(raw_id) if raw_id else None)
    except (AuthError, requests.RequestException) as error:
        sys.exit(f"fpl: {error}")
