# fpl-predict

A Fantasy Premier League assistant. It recommends transfers, line-ups and chips. It is read-only: you make the changes yourself.

This project is not connected to the Premier League. The [FPL terms](https://fantasy.premierleague.com/en/help/terms) do not allow automated access to the game, and breaking them can cost you your team. Use it at your own risk.

## Setup

1. Install [uv](https://docs.astral.sh/uv/).
2. Run `cp .env.example .env && chmod 600 .env`.
3. Fill in `.env`. `FPL_ENTRY_ID` is the number in the address of your FPL Points page.

## Commands

```bash
uv run --env-file .env fpl sync     # fetch everything; about 3 minutes the first time
uv run --env-file .env fpl status   # next deadline, squad, bank and chips left
uv run --env-file .env fpl predict  # best players over the next 6 gameweeks; run sync first
uv run --env-file .env fpl backtest # how good the predictions have been
uv run --env-file .env fpl plan     # recommended transfers, line-up and chip; needs a login
uv run --env-file .env fpl notify   # send the plan to your phone now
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

## Points model

`fpl/model.py` estimates minutes, then uses Poisson rates for goals, assists, clean sheets, saves and defensive points. To swap it, replace `predict()` and keep its inputs and output.

`fpl backtest` predicts each past gameweek from earlier results only, and compares the model with two simple methods:

- **error**: typical miss in points (lower is better)
- **bias**: average over- or under-prediction (closer to 0 is better)
- **rank**: how well players are put in order (1 is perfect, 0 is random)
- **top 20**: average points scored by each method's 20 favourite players

The backtest does not use past injury news, so it sometimes backs players who were known to be out. Live predictions do use it.

The first run downloads last season's results from [vaastav/Fantasy-Premier-League](https://github.com/vaastav/Fantasy-Premier-League) into `data/`.

## Optimiser

`fpl plan` picks the transfers, line-ups and chips that score most over the next 6 gameweeks, each worth 90% of the one before. It only prints advice. Every plan is replayed against the FPL rules by separate code before it is shown.

The settings at the top of `fpl/optimiser.py` are judgement calls, not fitted to data. `MIN_GAIN` matters most: it is how many points a chip must add before the plan spends it early. Raise it to hold chips for longer.

What rivals own does not change expected points, but it changes how far you can move against them. Set `FPL_LEAGUE_ID` in `.env` (the number in the league page's address) to compare with one classic league, up to its top 50. Without it, the comparison is with the 50 managers around your overall rank. Captains count twice, so 175% means the average rival gets 1.75 times that player's points.

`--caution` sets how much that matters. The default, 0.01, only settles close calls in favour of players your rivals own. 0 ignores them and just scores the most points, higher follows them more, and negative values gamble on unpopular players. Phone messages always use the default, which is `CAUTION` in `fpl/optimiser.py`.

It assumes prices stay as they are, and it cannot run while a free hit is active.

## Phone notifications

1. Generate a topic with `python3 -c "import secrets; print('fpl-' + secrets.token_hex(16))"` and put it in `.env` as `NTFY_TOPIC`.
2. Install the ntfy app and subscribe to that topic.
3. Check it with `uv run --env-file .env fpl notify --test`.

The topic works like a password: anyone who knows it can read your plans. Messages never include your login, your team ID or other managers' names.

## Running it on Fedora

This sends the plan about 3 hours before each deadline. To change that, edit `HOURS_BEFORE` in `fpl/notify.py`. The machine must be on at some point in those 3 hours. If planning fails, for example because the login expired, you get one alert and it keeps trying until the deadline.

After the plan is sent, it checks FPL's injury news every 30 minutes until the deadline. If the news changes for a player in the plan, you get an alert. You also get one alert if the check itself fails. When FPL links to a new club page, the alert quotes the first sentence that seems to be about the player's fitness. The matching is simple and can pick the wrong sentence, so quotes never change the plan. The plan is not worked out again either: run `fpl plan` if the news matters.

1. Install the tools:

   ```bash
   sudo dnf install uv git
   ```

2. Clone it. The timer expects the project in `~/repos/fpl-predict`:

   ```bash
   git clone https://github.com/johblr/fpl-predict.git ~/repos/fpl-predict
   cd ~/repos/fpl-predict
   ```

3. Create `.env` as in Setup. If you also run this on another machine, use the same IDs and `NTFY_TOPIC`, but a **new** refresh token from a separate login.
4. Check it with `uv run --env-file .env fpl plan`, then start the timer:

   ```bash
   mkdir -p ~/.config/systemd/user
   cp deploy/fpl.* ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now fpl.timer
   loginctl enable-linger   # keeps it running when you are logged out
   ```

`systemctl --user list-timers fpl.timer` shows the next check, and `journalctl --user -u fpl.service` shows the logs.

Messages show times in the machine's time zone. To use another, add a line such as `TZ=Europe/London` to `.env`.

To update, run `git pull` in `~/repos/fpl-predict`. If files in `deploy/` changed, repeat the `cp` and `daemon-reload` commands.

## Data

Everything is in `data/`, which git ignores.

- `cache.db`: raw API responses. Every `bootstrap-static` response is kept, because FPL does not publish past injury news. Back this file up if you care about backtests.
- `token.json`: the current login. Deleting it means logging in again.

## Licence

[MIT](LICENSE). It covers the code, not the FPL data the code downloads.
