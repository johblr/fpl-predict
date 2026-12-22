# fpl-predict

A Fantasy Premier League assistant. It is read-only so far: it fetches and stores data, and cannot change your team.

## Setup

1. Install [uv](https://docs.astral.sh/uv/).
2. Run `cp .env.example .env && chmod 600 .env`.
3. Fill in `.env`. `FPL_ENTRY_ID` is the number in the address of your FPL Points page.

## Commands

```bash
uv run --env-file .env fpl sync     # fetch everything; about 3 minutes the first time
uv run --env-file .env fpl status   # next deadline, squad, bank and chips left
uv run pytest
```

Without `FPL_REFRESH_TOKEN`, `status` shows your squad as it was at the last deadline.

## Getting the refresh token

The token can change your team, so treat it like a password.

1. Create a new browser profile that you will use only for this.
2. Log in at https://fantasy.premierleague.com in that profile.
3. Open the developer tools, then Application (Storage in Firefox) > Local Storage > `https://fantasy.premierleague.com`.
4. Find the key starting `oidc.user:` and copy the `refresh_token` value into `.env`.
5. Close the profile without logging out, and don't browse FPL in it again. FPL can cancel the token when the same login is used elsewhere.

Each machine needs its own login: a refresh token works once, and the replacement is saved only on the machine that used it.
If FPL rejects the token, repeat these steps. If it rejects a fresh one too, compare the ID at the end of the `oidc.user:` key with `CLIENT_ID` in `fpl/auth.py`; FPL has changed it before.

## Data

Everything is in `data/`, which git ignores.

- `cache.db`: raw API responses. Every `bootstrap-static` response is kept, because FPL does not publish past injury news. Back this file up if you care about backtests.
- `token.json`: the current login. Deleting it means logging in again.
