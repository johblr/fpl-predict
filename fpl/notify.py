"""Send plans to a phone through ntfy.

Anyone who knows the topic can read the messages, so they must never contain logins,
team ids or other managers' names.
"""

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import requests

from fpl.api import HOUR, Client
from fpl.auth import AuthError, save
from fpl.data import POSITIONS
from fpl.quotes import club_quote

HOURS_BEFORE = 3
MAX_BYTES = 4000  # ntfy turns anything over 4096 into an attachment


@dataclass
class Config:
    server: str
    topic: str

    @classmethod
    def from_env(cls):
        topic = os.environ.get("NTFY_TOPIC", "").strip()
        if not re.fullmatch(r"[-_A-Za-z0-9]{20,64}", topic):
            raise RuntimeError(
                "NTFY_TOPIC in .env must be 20-64 letters, digits, - or _. It works like a "
                "password, so make it random; see README.md."
            )
        return cls(os.environ.get("NTFY_SERVER", "").strip() or "https://ntfy.sh", topic)


def publish(config: Config, title: str, message: str, urgent: bool = False) -> None:
    body = message.encode()
    if len(body) > MAX_BYTES:
        message = body[:MAX_BYTES].decode(errors="ignore") + "\n(cut short)"
    response = requests.post(
        config.server,
        json={
            "topic": config.topic,
            "title": title,
            "message": message,
            "priority": 4 if urgent else 3,
        },
        timeout=30,
    )
    response.raise_for_status()


def next_deadline(client: Client, now: datetime) -> tuple[int, datetime]:
    # Twice a day is enough here. A fresher copy each time would add gigabytes of snapshots.
    for event in client.bootstrap(max_age=12 * HOUR)["events"]:
        deadline = datetime.fromisoformat(event["deadline_time"])
        if deadline > now:
            return event["id"], deadline
    raise RuntimeError("no gameweeks left this season")


def last_result(data_dir: Path, gw: int) -> str | None:
    """'sent', 'failed' (the alert went out) or None for a gameweek."""
    return record(data_dir, gw).get("result")


def due(data_dir: Path, gw: int, deadline: datetime, now: datetime) -> bool:
    return (
        deadline - now <= timedelta(hours=HOURS_BEFORE)
        and last_result(data_dir, gw) != "sent"
    )


def mark(
    data_dir: Path, gw: int, result: str, news: dict | None = None, warned: bool = False
) -> None:
    """`news` is what you have been told about the planned squad; see `squad_news`.

    `warned` means you know that a check for late news failed.
    """
    entry = {"result": result, "news": news or {}, "warned": warned}
    save(data_dir / "notified.json", {str(gw): entry})


def record(data_dir: Path, gw: int) -> dict:
    path = data_dir / "notified.json"
    return json.loads(path.read_text()).get(str(gw), {}) if path.exists() else {}


def squad_news(squad, elements: dict) -> dict:
    """{player: [FPL's news, link to the club's page]}, with text keys because it is saved as JSON."""
    return {
        str(p): [elements[int(p)]["news"], elements[int(p)].get("scout_news_link")]
        for p in squad
        if int(p) in elements
    }


def late_news(
    data_dir: Path, gw: int, deadline: datetime, elements: dict
) -> tuple[tuple[str, str] | None, dict]:
    """((title, text) or None, news to save) for planned players whose news has changed."""
    told = record(data_dir, gw)["news"]
    news = told | squad_news(told, elements)
    names, lines = [], []
    for p, (text, link) in news.items():
        if text == told[p][0]:
            continue
        player = elements[int(p)]
        names.append(player["web_name"])
        lines.append(f"{player['web_name']}: {text or 'no longer flagged'}")
        if text and link:
            # An unchanged link is an older article, which could contradict the new flag.
            quote = club_quote(player) if link != told[p][1] else None
            lines += [f'"{quote}"'] if quote else []
            lines.append(link)
        lines.append("")
    if not names:
        return None, news
    lines.append(
        f"Your plan was made before this. Deadline {deadline.astimezone():%a %d %b %H:%M %Z}."
    )
    return (f"GW{gw} late news: {', '.join(names)}", "\n".join(lines)), news


def failure(error: Exception, gw: int) -> tuple[str, str]:
    # Only the kind of error: its text can include team ids.
    reason = (
        "FPL refused the login. Put a new FPL_REFRESH_TOKEN in .env."
        if isinstance(error, AuthError)
        else f"Error: {type(error).__name__}. The log has the details."
    )
    return f"GW{gw}: no plan yet", reason


def message(advice, deadline: datetime) -> tuple[str, str]:
    """(title, text) for a plan."""
    week, elements = advice.best.weeks[0], advice.elements

    def names(ids):
        return ", ".join(elements[p]["web_name"] for p in ids)

    def at(ids, number):
        return [p for p in ids if elements[p]["element_type"] == number]

    def worth(ids):
        return sum(sum(advice.expected[p].values()) for p in ids)

    weeks = len(advice.best.weeks)
    lines = [f"Deadline {deadline.astimezone():%a %d %b %H:%M %Z}"]
    if week.chip:
        lines.append(f"CHIP: {week.chip}{' (already active)' if advice.active else ''}")
    if week.hits:
        lines.append(f"HITS: -{week.hits * 4} points")
    lines.append(f"\nTransfers: {len(week.buys) or 'none'} ({advice.free} free)")
    for number, position in POSITIONS.items():
        out, into = at(week.sells, number), at(week.buys, number)
        if out:
            gain = worth(into) - worth(out)
            lines.append(f"{position}: {names(out)} -> {names(into)} ({gain:+.1f} over {weeks} GWs)")
    lines.append("\nTeam")
    lines += [names(at(week.starters, number)) for number in POSITIONS]
    lines.append(f"Bench: {names(week.bench)}")
    lines.append(f"Captain: {names([week.captain])}, vice {names([week.vice])}")

    flagged = [p for p in week.starters + week.bench if elements[p]["news"]]
    if flagged:
        lines.append("\nCheck")
        lines += [f"{elements[p]['web_name']}: {elements[p]['news']}" for p in flagged]

    lines.append("\nWhy")
    lines.append(
        f"{advice.best.points:.0f} points over {weeks} GWs, against "
        f"{advice.untouched.points:.0f} if you change nothing"
    )
    missing = sorted(
        (p for p, held in advice.ownership.items() if held >= 0.5 and p not in week.starters),
        key=advice.ownership.get,
        reverse=True,
    )[:3]
    if missing:
        held = ", ".join(f"{names([p])} {advice.ownership[p]:.0%}" for p in missing)
        lines.append(f"Not starting, but popular with rivals: {held}")
    other = advice.alternative
    kind = "Safer" if advice.other_caution > advice.caution else "Bolder"
    lines.append(
        f"{kind} option: {other.points:.0f} points, captain {names([other.weeks[0].captain])} "
        f"(fpl plan --caution {advice.other_caution:g})"
    )
    return f"GW{week.gw} plan: {week.points:.0f} points", "\n".join(lines)
