"""Find what a club said about a player, on the page FPL links to. Plain text matching, no AI."""

import html
import re
import unicodedata
from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

import requests

AGENT = "python-requests"
MAX_LENGTH = 300
NEWS_WORDS = re.compile(
    r"\b(injur\w*|ruled out|out (for|of|until)|sidelined|suspen\w*|doubt\w*|assess\w*|train\w*|"
    r"return\w*|available|unavailable|knock|ill|illness|fit|fitness|recover\w*|miss|missed|"
    r"scan|surgery|setback|progress\w*)\b",
    re.IGNORECASE,
)


def club_quote(player: dict) -> str | None:
    """The first sentence with news of the player, or None if there is none to be had."""
    try:
        return find(_page(player["scout_news_link"]), player)
    except (requests.RequestException, ValueError):
        return None  # a missing quote must never hold up the alert


def find(page: str, player: dict) -> str | None:
    page = re.sub(r"(?is)<(head|script|style|nav|header|footer|h1)\b.*?</\1>", " ", page)
    page = re.sub(r"(?i)</(p|h\d|li|div)>|<br[^>]*>", "\n", page)
    page = html.unescape(re.sub(r"<[^>]+>", " ", page))
    words = player["web_name"].replace(".", " ").split()
    # Clubs don't write FPL's initials, as in "J.Araujo" or "Bruno G."
    name = _plain(" ".join([w for w in words if len(w) > 2] or words))
    name = name.removeprefix("Van ")  # clubs write both "Van" and "van"
    full_name = _plain(f"{player['first_name']} {player['second_name']} {name}").split()
    # A following surname means someone else: "Enzo Maresca" is not Enzo Fernández.
    named = re.compile(rf"\b{re.escape(name)}\b(?: ([A-Z][\w-]+))?")
    for line in page.split("\n"):
        for sentence in re.split(r"(?<=[.?!])\s+", " ".join(line.split())):
            matches = named.finditer(_plain(sentence))
            match = next((m for m in matches if not m[1] or m[1] in full_name), None)
            if match and NEWS_WORDS.search(sentence):
                if len(sentence) <= MAX_LENGTH:
                    return sentence
                start = max(0, match.start() - MAX_LENGTH // 2)  # keep the name in view
                return f"...{sentence[start : start + MAX_LENGTH]}..."
    return None


def _plain(text: str) -> str:
    """Without accents and curly apostrophes, which clubs and FPL use differently."""
    text = text.replace("’", "'")
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _page(url: str) -> str:
    if not url.startswith("https://") or not _allowed(url):
        raise ValueError("not a page to read")
    response = _get(url)
    response.raise_for_status()
    if not _allowed(response.url):  # short links lead to another site
        raise ValueError("not a page to read")
    return response.content.decode(errors="ignore")


def _allowed(url: str) -> bool:
    """Whether the site's robots.txt lets scripts read this page."""
    response = _get(urljoin(url, "/robots.txt"))
    if 400 <= response.status_code < 500:
        return True  # no rules
    response.raise_for_status()
    rules = RobotFileParser()
    rules.parse(response.text.splitlines())
    return rules.can_fetch(AGENT, url)


def _get(url: str) -> requests.Response:
    return requests.get(url, headers={"User-Agent": AGENT}, timeout=20)
