"""Read-only FPL API client with a SQLite cache of raw responses."""

import gzip
import json
import sqlite3
import time
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

from fpl.auth import AuthError, access_token

BASE = "https://fantasy.premierleague.com/api/"
BOOTSTRAP = "bootstrap-static/"
HOUR = 3600
REQUEST_GAP = 0.2  # seconds between requests, to stay polite


class Client:
    def __init__(self, data_dir: Path, refresh_token: str = ""):
        data_dir.mkdir(mode=0o700, exist_ok=True)
        self.data_dir = data_dir
        self.refresh_token = refresh_token
        self.db = sqlite3.connect(data_dir / "cache.db")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS responses "
            "(path TEXT, fetched_at REAL, body BLOB, PRIMARY KEY (path, fetched_at))"
        )
        self.session = requests.Session()
        # FPL answers 503 while it updates the game around deadlines.
        retry = Retry(total=4, backoff_factor=1, status_forcelist=[429, 500, 502, 503, 504])
        self.session.mount("https://", HTTPAdapter(max_retries=retry))

    def bootstrap(self, max_age: float = HOUR) -> dict:
        return self._cached(BOOTSTRAP, max_age)

    def fixtures(self) -> list:
        return self._cached("fixtures/", HOUR)

    def element_summary(self, player_id: int) -> dict:
        return self._cached(f"element-summary/{player_id}/", 12 * HOUR)

    def entry_history(self, entry_id: int) -> dict:
        return self._cached(f"entry/{entry_id}/history/", HOUR)

    def entry_picks(self, entry_id: int, gameweek: int) -> dict:
        return self._cached(f"entry/{entry_id}/event/{gameweek}/picks/", 12 * HOUR)

    def league(self, league_id: int, page: int = 1) -> dict:
        """A classic league's table, 50 managers per page."""
        return self._cached(
            f"leagues-classic/{league_id}/standings/?page_standings={page}", 12 * HOUR
        )

    def my_team(self, entry_id: int) -> dict:
        """The live squad. Never cached: it is private and changes with each transfer."""
        if not self.refresh_token:
            raise AuthError("FPL_REFRESH_TOKEN is not set")
        token = access_token(self.data_dir, self.refresh_token)
        response = self.session.get(
            f"{BASE}my-team/{entry_id}/",
            headers={"X-API-Authorization": f"Bearer {token}"},
            timeout=30,
            allow_redirects=False,  # never forward the token to another host
        )
        if response.status_code in (401, 403):
            raise AuthError(
                f"FPL refused access to team {entry_id} (HTTP {response.status_code}). "
                "Check FPL_ENTRY_ID, or log in again for a new FPL_REFRESH_TOKEN."
            )
        response.raise_for_status()
        return response.json()

    def _cached(self, path: str, max_age: float):
        row = self.db.execute(
            "SELECT fetched_at, body FROM responses WHERE path = ? "
            "ORDER BY fetched_at DESC LIMIT 1",
            (path,),
        ).fetchone()
        if row and time.time() - row[0] < max_age:
            return json.loads(gzip.decompress(row[1]))

        time.sleep(REQUEST_GAP)
        response = self.session.get(BASE + path, timeout=30)
        response.raise_for_status()
        data = response.json()
        with self.db:
            # Keep every bootstrap: FPL has no history of injury news or ownership.
            if path != BOOTSTRAP:
                self.db.execute("DELETE FROM responses WHERE path = ?", (path,))
            self.db.execute(
                "INSERT INTO responses VALUES (?, ?, ?)",
                (path, time.time(), gzip.compress(response.content)),
            )
        return data
