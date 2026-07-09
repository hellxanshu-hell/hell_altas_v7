# Atlas Bot V2

A modular, production-quality Telegram Atlas game bot built on
`python-telegram-bot` v21+ and SQLite.

## Project structure

```
bot.py         entry point: builds the Application and starts polling
config.py      environment variables, constants, logging setup
database.py    SQLite persistence layer (users, games, settings)
game.py        pure game-state engine (lobby, turns, elimination) - no Telegram code
handlers.py    player-facing handlers: onboarding, lobby, gameplay, stats
admin.py       admin-only commands
geo.py         loads data/countries.json + data/cities.json, normalizes/validates answers
data/
  countries.json   <- your existing dataset (NOT recreated by this project)
  cities.json      <- your existing dataset (NOT recreated by this project)
requirements.txt
Procfile        Railway process definition
.env.example    documents every environment variable
```

> **Important:** this delivery includes small placeholder `data/countries.json`
> and `data/cities.json` files purely so the project runs out of the box.
> Replace both with your real datasets before deploying — `geo.py` reads
> them at startup and accepts either a flat list of strings or a list of
> `{"name": "..."}` objects, so your existing files will load as-is.

## Setup

1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Copy `.env.example` to `.env` and fill in:
   - `ATLAS_BOT_TOKEN` — from @BotFather
   - `ADMIN_ID` — your personal Telegram user ID (from @userinfobot)
3. Put your real `countries.json` / `cities.json` in `data/`.
4. Run it:
   ```bash
   python bot.py
   ```

## Deploying on Railway

1. Push this project to a GitHub repo.
2. Create a new Railway project from that repo.
3. In Railway → Variables, set `ATLAS_BOT_TOKEN` and `ADMIN_ID` (and any
   optional tuning vars from `.env.example`).
4. Railway will detect `requirements.txt` and the `Procfile` and run
   `python bot.py` as a worker. No web port is needed since the bot uses
   long polling.
5. SQLite persists to a file (`ATLAS_DB_PATH`, default `atlas_bot.db`) in
   the container's filesystem. Attach a Railway volume if you want stats
   to survive redeploys; otherwise the DB resets on each deploy.

## Commands

**Players**
- `/start` — register / show help
- `/startatlas` — open a Classic Atlas lobby (last-letter chaining)
- `/atlasfreestyle` — open a Freestyle Atlas lobby (no chaining)
- `/endgame` — stop the current game (host or group admins only)
- `/userscore` — your personal stats
- `/top` — leaderboard

**Admin (restricted to `ADMIN_ID`)**
- `/admin` — command list
- `/users` — recently registered users
- `/stats` — global bot statistics
- `/broadcast <message>` — DM every known user
- `/ban <user_id>` / `/unban <user_id>`
- `/games` — recent games log

## Game rules implemented

- Lobby with **Join** / **Force Start** inline buttons; only the host can
  force start (others get "Only the game host can force start.").
- Lobby auto-starts after `ATLAS_LOBBY_TIMEOUT` seconds if enough players
  joined; cancelled otherwise.
- If the host leaves the lobby before the game starts, host transfers
  automatically to the next-joined player.
- Every turn has a `ATLAS_TURN_TIMEOUT`-second timer; timing out
  eliminates that player and moves play to the next active player.
- Classic mode enforces the last-letter chaining rule and rejects
  duplicates and invalid answers; Freestyle mode only enforces validity
  and duplicates.
- Answers are validated against your countries/cities datasets with
  case-insensitive, accent-normalized, whitespace-tolerant matching.
- `/endgame` instantly stops a game, restricted to the host or a group
  admin.
- New `/start` users trigger a DM to `ADMIN_ID` with their name, username,
  and Telegram ID.
