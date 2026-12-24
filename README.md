# Pandemic backend

Flask + Flask-SocketIO + SQLAlchemy.

```bash
uv sync                       # or: pip install -r requirements.txt
.venv/bin/python app.py       # http://localhost:5000, database in instance/pandemic.db
```

## Layout

| file | what |
|---|---|
| `lib/game_logic.py`   | the Pandemic rules: pure functions on the game-state dict |
| `lib/game_actions.py` | socket event name -> rule call (used live AND when replaying) |
| `lib/game_events.py`  | Socket.IO glue: who is asking, run the command, record it, broadcast |
| `lib/event_store.py`  | diff / patch / checksum, and the replay checker |
| `lib/undo.py`         | what can be undone, per game |
| `lib/locking.py`      | the one lock every handler runs under |
| `app.py`              | creates the app, runs the migrations, restores games |
| `server_state.py`     | the shared in-memory state: players, lobbies, games, undo, chat |
| `games.py`            | game setup, recording every change, restoring, what players are sent |
| `lobby_events.py`     | socket events: login, lobbies, roles, chat |
| `routes.py`           | HTTP routes: login cookie, lobby list, replays, share links |
| `replay.py`           | the replay of a recorded game |
| `db.py`               | SQLAlchemy tables and queries |
| `migrations/`         | database migrations (Alembic), run at start |
| `tools/verify_games.py` | checks recorded games against the current rules |

## How games are stored (event sourcing)

Every successful command is one row in `game_events`:

* `event`, `player_id`, `data` - the command as it was sent
* `changes` - a patch from the state before to the state after (~700 bytes, vs ~21 KB for a full state)
* `state_hash` - checksum of the state after
* `snapshot` - the full state, only for event #0 (the setup), every `SNAPSHOT_EVERY` (100) events,
  the end of a game, and after a failed write

A game is restored by taking its latest snapshot and applying the recorded changes after it - only
stored data is used, never the rules code, so old games always load even after the rules change.
Every game has a `seed`, so its shuffles (setup and epidemics) are reproducible.

Games saved by the earlier version (the `games` table) are imported automatically on start-up as a
snapshot; the old table is left untouched.

## Checking recorded games against the rules

```bash
.venv/bin/python -m tools.verify_games            # all games
.venv/bin/python -m tools.verify_games <lobby_id> # one game
.venv/bin/python -m tools.verify_games --first    # stop each game at its first problem
.venv/bin/python -m tools.verify_games --json
```

For every event it starts from the *recorded* state before it, runs the recorded command with the
**current** code, and compares with what was recorded. It also redoes each game's setup from its
stored inputs and checks every change against its checksum. Exit code 1 when something differs:

```
BROKEN  es-game (9fd50ad8, playing, 25 events)
    #20 treat_disease by Ann: mismatch
        cities.Chicago.disease.Yellow: recorded 0, replayed 1
        cubes_left.Yellow: recorded 10, replayed 9
```

Problem kinds: `mismatch` (different result), `refused` (now illegal), `crash` (the rules raised),
`corrupt` (stored data does not match its checksum), `snapshot`, `gap` (missing events).
A difference is not always a bug: after an intended rule change it shows exactly which recorded
moves that change affects.

## Tests

```bash
.venv/bin/python -m unittest discover tests
.venv/bin/python -m tools.run_tests          # the same tests, several files at a time
```

After changing a sentence the players see, write the list the Hebrew test uses again:
`python3 tools/server_sentences.py ../front/src/lib/__fixtures__/server_sentences.json`

Rules, event store, persistence, migrations (an empty and an old database,
renaming down and up), undo, and the live socket updates. GitHub Actions runs
them on every push (`.github/workflows/tests.yml`), then migrates a new
database and runs `tools.verify_games` on it.

The frontend's patch code is tested against cases made by this code:

```bash
.venv/bin/python -m tools.make_patch_fixtures ../front/src/lib/__fixtures__/patches.json
```

Run it again when `lib/event_store.make_diff` changes, and commit the new file
in the frontend.

## Database migrations

`migrations/` (Flask-Migrate / Alembic). The server applies pending ones when
it starts, after copying a SQLite file to `<file>.before-<revision>`. To add
one after changing a model in `db.py`:

```bash
DATABASE_URL=sqlite:////tmp/scratch.db .venv/bin/flask --app app db migrate -m "what changed"
```

then read the generated file in `migrations/versions/` before committing it.

## Undo and replay

**Undo** (`lib/undo.py`, socket event `undo`): a player can take back their own
actions, last one first, until something secret is revealed. Moves, building,
treating, sharing, curing, storing an event, event cards except Forecast, and
discarding down to 7 during the actions can be undone. Ending the actions (cards
are drawn), infecting, answering a Dispatcher request and the end of the game
clear the undo history. In a room with the option **unlimited undo** any player
can take back any command, step by step, also drawn cards, infections and other
players' turns; only a seat changing hands and the end of the game can't be
undone. The history is kept in memory and rebuilt from the
event log when the server starts. An undo is stored in the event log as an
`undo` event, so nothing is ever deleted from the recorded game.

**Forecast** takes two commands: `play_event` uses the card up, then the game
waits until its player has put the 6 cards back (`forecast_peek`,
`arrange_forecast`). With unlimited undo, one undo takes back both: the card
returns, and the original order.

**Replay** (`GET /replay/<game_id>`, only for the game's players): the first
state plus the changes of every event, all through `public_view`, so the draw
piles and the seed stay secret, even after the game. Undone moves are left
out together with their undo, and so are the "undid" log lines. This is safe
because the state after an undo is the state before the move it took back.
The page `/replay/<id>` steps through it.

## Running and settings

The server runs Flask-SocketIO in **threading** mode (WebSockets through
`simple-websocket`); eventlet is no longer used. Every socket handler runs
under one lock (`lib/locking.py`), so commands never interleave.

    python app.py                                  # development (port 5000)
    gunicorn -c gunicorn.conf.py app:app           # production: ONE worker (the games live in its memory)

Environment variables: `FRONTEND_ORIGINS` (addresses allowed to use the HTTP
routes and the socket, comma-separated), `SECRET_KEY` (random at each start
if unset; nothing depends on it surviving a restart), `COOKIE_SECURE=1` (login
cookie over HTTPS only), `DATABASE_URL`.

Limits: lobby names up to 40 characters, 4-6 epidemic cards, 2-4 players;
chat messages up to 200 characters, at most 5 per 10 seconds, members only.

**Places** (`lib/capacity.py`): at most `MAX_PLAYERS` (30) players are connected
at once, each in up to 4 tabs, and only with a login. The others see "Sorry, we
are full" and get in once there is a place. A dropped connection keeps its
place for a minute. At most `PLAYERS_PER_ADDRESS` (5) come from one internet
address. While someone waits for a place, players who haven't touched the page
for 15 minutes are asked "Are you still here?"; without an answer within a
minute their place goes to the next one (their seat in the game stays). Any request or live message over 64 KB is refused.

**How much one person can make** (`lib/limits.py`): 30 new guests and accounts an
hour from one internet address (`NEW_PLAYERS_PER_HOUR`), 10 new rooms an hour for a
player and 20 for an address (`ROOMS_PER_HOUR`), 3 rooms waiting at once, and 1000
moves an hour for a player.

**Names** (`lib/names.py`): two names that look the same are the same name, also
with a Russian "а" in it or characters nobody can see (those are taken out).

**Watchers:** anyone logged in may watch a running game, unless the room is
private. Any of its players can throw a watcher out (`remove_watcher`, for good)
or close the game to all watchers (`set_door`); private games start closed, and
their players can open them. Who is out, and the door, survive a restart.

**Messages from outside** are read into dataclasses (`lib/forms.py`): the moves in
`lib/game_actions.py`, the rooms' in `lobby_events.py`, the accounts' in
`routes.py`. A new field is one line in its class: it is then accepted, used and
saved. Anything else in a message is left out, and what can't be right is
refused. Errors aren't hidden in the code: they end in one place (`lib/door.py`),
which puts everything back (or, if the move was saved already, keeps it:
`lib/before.py`), logs the error and tells the player. `tests/test_faults.py`
puts a bug before every line of the live handlers to check that. `tests/test_junk.py` sends random junk and checks that nothing crashes or
is saved.

After a restart the unfinished games, the lobbies still waiting for players
(table `waiting_lobbies`) and the undo history (rebuilt from the event log)
all come back.

## Email (password reset)

Accounts may give an email address (confirmed by a link sent to it). Once
confirmed, it works for logging in too, like the name. With one, "Forgot your password?" on the login page sends a reset link: it works
once, for an hour. A new password (by the link, or on the profile page) logs out
every other device, also from an open game, and ends the links sent before. Only hashes of the links' codes are stored.

At most 3 emails an hour go to one inbox, and 10 an hour are sent for one
internet address (`lib/account_mail.MailLimit`), so nobody can spam a stranger
from the game's address. The confirmation email doesn't show the player's name
(it could hold any text).

The mail goes out through an SMTP account, set in `back/.env` (never
committed; copy `.env.example`):

1. Make a Gmail account for the game and turn on 2-Step Verification.
2. Google account → Security → 2-Step Verification → **App passwords**: make one.
3. In `back/.env`: `SMTP_USER=` the Gmail address, `SMTP_PASSWORD=` the App Password.
4. Restart the server. Its log says `[mail] sent ...` for each email.

Where the mail ports are blocked (Render's free plan), use Brevo instead,
which sends over HTTPS: in its free account confirm the sender address
(Senders, Domains & Dedicated IPs), make an API key (SMTP & API -> API Keys),
and set `BREVO_API_KEY` and `MAIL_FROM` (the sender). With both set, Brevo is
used. `uv run python -m tools.send_test_mail you@example.com` checks either.

Without any mail settings the server is in test mode: the emails are printed in
its log instead (the tests and `npm run e2e` always run in test mode: `MAIL_MODE=test`). The
links point to `PUBLIC_URL` (default: the first of `FRONTEND_ORIGINS`).
Another mail service works the same way: `SMTP_HOST` and `SMTP_PORT`.

## Errors by email

Set `ERROR_EMAIL` to your address: a crash, or a game that couldn't be saved, is
then emailed there (`lib/alerts.py`), the same one at most once an hour and 10
emails a day in all. The email has the place in the code but not the players'
data; the log has everything. Without it, errors are only in the log. The first
lines of the log say which: `[errors] ...`.

**Wrong passwords** (`routes.password_try`): 5 for one name from one address, then
a wait of up to 5 minutes, and 20 an hour from one address. The same for a logged-in
account asked for its own password, there per account.

## Log in with Google

"Continue with Google" on the login page (and "Connect Google" on the
profile) shows when `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are set
(`lib/google_login.py`). The player goes to Google's page and comes back to
`/auth/google/callback`, which logs them in to:

- the account already connected to that Google account;
- else the account whose confirmed email is the Google account's, if Google
  still owns that address (Gmail or Google Workspace): it is connected;
- else a new account named after the Google name ("Dana 2" if taken). A
  guest in that browser becomes it and keeps their games.

An account connects Google on its profile ("Connect Google"), after giving
its password: being logged in isn't enough, since whoever owns the Google
account could log in to it from then on. An account made with Google has no
password until it adds one on the profile; adding one, or changing its email,
needs a Google login in the last 15 minutes.

Registering the game with Google (free, once):

1. [console.cloud.google.com](https://console.cloud.google.com), signed in with
   the game's Gmail: create a project, e.g. "Pandemic Game".
2. **APIs & Services → OAuth consent screen** (or **Google Auth Platform**):
   app name, support email, audience **External**, contact email. Under
   **Audience → Test users**, add the Google accounts that may log in while the
   app is in testing (yours, friends': up to 100).
3. **Clients → Create client**, type **Web application**. Under
   **Authorized redirect URIs** add `http://localhost:5000/auth/google/callback`
   (and later the real one, `https://<your address>/api/auth/google/callback`).
   No "JavaScript origins" are needed.
4. Copy the Client ID and Client secret into `back/.env` as `GOOGLE_CLIENT_ID`
   and `GOOGLE_CLIENT_SECRET`, and restart the server.

The callback address is the server's own address, as the browser reached it:
open the game at `localhost` (not `127.0.0.1`), or register both. After
Google, the player goes back to `PUBLIC_URL`. To let anyone (not only the test
users) log in, **Publish app** on the consent screen: for the name and email
only, Google needs no review (a logo would need one).
