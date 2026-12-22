"""Turn raw FPL data into the plain rows the points model reads."""

import csv
import re
from collections import defaultdict
from datetime import datetime

import requests

from fpl.api import Client

POSITIONS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}
STATS = [
    "minutes", "starts", "goals_scored", "assists", "clean_sheets", "goals_conceded",
    "own_goals", "penalties_saved", "penalties_missed", "yellow_cards", "red_cards", "saves",
    "bonus", "defensive_contribution", "expected_goals", "expected_assists", "total_points",
]  # fmt: skip
PAST_SEASON = "2025-26"
PAST_URL = (
    "https://raw.githubusercontent.com/vaastav/Fantasy-Premier-League/master/"
    f"data/{PAST_SEASON}/gws/merged_gw.csv"
)


def _rows(raw: list[dict]) -> list[dict]:
    """One row per player per fixture, with the team they played for that day."""
    unique = {(int(r["element"]), int(r["fixture"])): r for r in raw}
    home = {key: r["was_home"] in (True, "True") for key, r in unique.items()}
    # A side's team is whoever the other side lists as its opponent.
    team = {(f, not home[p, f]): int(r["opponent_team"]) for (p, f), r in unique.items()}
    return [
        {
            "player": player,
            "gw": int(r["round"]),
            "fixture": fixture,
            "home": home[player, fixture],
            "team": team[fixture, home[player, fixture]],
            "opponent": int(r["opponent_team"]),
            **{s: float(r[s]) for s in STATS},
        }
        for (player, fixture), r in unique.items()
    ]


def _totals(season: dict) -> dict:
    return {s: float(season[s]) for s in STATS}


def current_season(client: Client) -> tuple[list[dict], dict, dict]:
    """(rows, players, last-season totals by player) for the live season."""
    elements = client.bootstrap()["elements"]
    summaries = {e["id"]: client.element_summary(e["id"]) for e in elements}
    # Mid-gameweek, matches still to come are listed with 0 minutes, as if players were dropped.
    done = {f["id"] for f in client.fixtures() if f["finished_provisional"]}
    rows = _rows([r for s in summaries.values() for r in s["history"] if r["fixture"] in done])
    last = max(h["season_name"] for s in summaries.values() for h in s["history_past"])
    priors = {
        player: _totals(h)
        for player, s in summaries.items()
        for h in s["history_past"]
        if h["season_name"] == last
    }
    players = {
        e["id"]: {"position": POSITIONS[e["element_type"]], "team": e["team"]} for e in elements
    }
    return rows, players, priors


def past_season(client: Client) -> tuple[list[dict], dict, dict]:
    """The same for last season, for tuning. FPL does not publish it by gameweek."""
    path = client.data_dir / f"{PAST_SEASON}.csv"
    if not path.exists():
        response = requests.get(PAST_URL, timeout=60)
        response.raise_for_status()
        path.write_bytes(response.content)
    with open(path, encoding="utf-8", newline="") as f:
        raw = list(csv.DictReader(f))
    rows = _rows(raw)
    players = {
        int(r["element"]): {"position": "GKP" if r["position"] == "GK" else r["position"]}
        for r in raw
    }
    for row in rows:
        players[row["player"]]["team"] = row["team"]
    # The file has no lasting player id, so match on name. Players who have since left
    # the league get no totals and fall back to position averages.
    ids = {r["name"]: int(r["element"]) for r in raw}
    before = f"{int(PAST_SEASON[:4]) - 1}/{PAST_SEASON[2:4]}"
    priors = {}
    for e in client.bootstrap()["elements"]:
        player = ids.get(f"{e['first_name']} {e['second_name']}")
        for h in client.element_summary(e["id"])["history_past"] if player else []:
            if h["season_name"] == before:
                priors[player] = _totals(h)
    return rows, players, priors


def rival_ownership(client: Client, entry_id: int) -> dict[int, float]:
    """Effective ownership among the 50 managers around this team's overall rank.

    1.0 means the average rival starts the player; captains count twice. Overall
    ownership is misleading here because it includes millions of abandoned teams.
    """
    latest = client.entry_history(entry_id)["current"][-1]
    page = (latest["overall_rank"] - 1) // 50 + 1
    rivals = [r["entry"] for r in client.overall_standings(page)["standings"]["results"]]
    rivals = [r for r in rivals if r != entry_id]
    total = defaultdict(float)
    for rival in rivals:
        for pick in client.entry_picks(rival, latest["event"])["picks"]:
            # Cap at 2 and skip the bench, so last week's chips do not distort it.
            if pick["position"] <= 11:
                total[pick["element"]] += min(pick["multiplier"], 2) / len(rivals)
    return dict(total)


def availability(element: dict, gws: list[dict], now: datetime) -> dict[int, float]:
    """Chance the player is available in each of `gws` (events, next one first)."""
    chance = element["chance_of_playing_next_round"]
    if chance is None:
        chance = 100 if element["status"] in "ad" else 0
    chance /= 100
    if element["status"] == "u":  # left the club
        return {e["id"]: 0.0 for e in gws}
    back = re.search(r"(?:Expected back|Suspended until) (\d+ \w{3})", element["news"])
    result = {}
    for n, event in enumerate(gws):
        if n and back:
            deadline = datetime.fromisoformat(event["deadline_time"])
            dates = [
                datetime.strptime(f"{back[1]} {now.year + y} +0000", "%d %b %Y %z")
                for y in (-1, 0, 1)
            ]
            date = min(dates, key=lambda d: abs(d - now))
            result[event["id"]] = float(deadline >= date)
        else:
            # shortcut: guessed weekly recovery rates, fit them once enough snapshots exist
            recovery = 0.5 if chance else 0.1
            result[event["id"]] = 1 - (1 - chance) * (1 - recovery) ** n
    return result
