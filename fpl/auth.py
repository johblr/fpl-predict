"""Exchange the FPL refresh token for access tokens.

Each refresh token works once: every exchange returns a replacement, which must
be saved or the login is lost. FPL_REFRESH_TOKEN only seeds the chain.
"""

import fcntl
import hashlib
import json
import os
import time
from pathlib import Path

import requests

TOKEN_URL = "https://account.premierleague.com/as/token"
# The FPL website's public client. A refresh token only works with the client that issued it.
CLIENT_ID = "bfcbaf69-aade-4c1b-8f00-c1cb8a193030"


class AuthError(Exception):
    pass


def access_token(data_dir: Path, seed: str) -> str:
    # The lock stops two runs spending the same single-use token.
    with open(data_dir / "token.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = data_dir / "token.json"
        seed_hash = hashlib.sha256(seed.encode()).hexdigest()
        state = json.loads(path.read_text()) if path.exists() else {}
        if state.get("seed_hash") != seed_hash:  # first run, or a new token in .env
            state = {"seed_hash": seed_hash, "refresh_token": seed}
        if state.get("expires_at", 0) > time.time() + 60:
            return state["access_token"]

        # No retry: a request that timed out may already have used up the token.
        response = requests.post(
            TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "client_id": CLIENT_ID,
                "refresh_token": state["refresh_token"],
            },
            timeout=30,
        )
        if response.status_code in (400, 401):
            raise AuthError(
                f"FPL rejected the refresh token (HTTP {response.status_code}). "
                "Log in again and put a new FPL_REFRESH_TOKEN in .env; see README.md."
            )
        response.raise_for_status()
        new = response.json()
        state["refresh_token"] = new.get("refresh_token", state["refresh_token"])
        state["access_token"] = new["access_token"]
        state["expires_at"] = time.time() + new["expires_in"]
        _save(path, state)
        return state["access_token"]


def _save(path: Path, state: dict) -> None:
    """Replace the file in one step, so a crash cannot leave half a token."""
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(state, f)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)
