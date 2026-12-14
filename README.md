# NHL data pipeline

A local SQLite store of NHL games, box scores, play-by-play, standings and advanced stats. It keeps
itself current as games are played, and comes with saved queries for a daily look. Pure Python
standard library: no dependencies.

## Data sources

All of these were checked against live data on 2026-12-14.

| Source | What it gives us | Refresh cadence | Auth | Reliability notes |
|---|---|---|---|---|
| **NHL Web API** `api-web.nhle.com/v1` | Schedule, live scores, box scores (skater + goalie), full play-by-play with x/y shot coordinates, standings | Live (seconds behind the broadcast) | None | Official source behind NHL.com. Undocumented, so paths can change between seasons; we rate-limit to 4 req/s. |
| **NHL Stats API** `api.nhle.com/stats/rest/en` | Season and game aggregates (team summary, PP/PK %, faceoffs, player leaderboards) | Within minutes of a final | None | Also official/undocumented. Not ingested yet; useful for cross-checks and split stats. |
| **MoneyPuck** `moneypuck.com/.../gameByGame/all_teams.csv` | Team-game **expected goals (xG)**, Corsi, Fenwick, high-danger shots, split by situation (all, 5v5, PP, PK), back to 2008 | Daily (file updated each morning) | None | Independent, widely used public xG model. Game IDs and team codes join 1:1 with the NHL API (verified). |

Considered, not used yet:
- **ESPN hidden API**: redundant with the NHL API.
- **Hockey-Reference**: scraping is against its terms and it rate-limits hard.
- **Natural Stat Trick**: no bulk API.
- **Betting odds** (e.g. The Odds API, paid key): worth adding in phase 3 as a benchmark. Market odds are the bar any win model has to beat.

## Tables

| Table | Grain | Source |
|---|---|---|
| `games` | one row per game (scores, state, OT/SO) | NHL schedule + boxscore |
| `skater_game_stats` / `goalie_game_stats` | player × game | NHL boxscore |
| `events` | every play-by-play event (shots, goals, hits, penalties, faceoffs) with coordinates and strength (`situation_code`) | NHL play-by-play |
| `players` | player directory | NHL play-by-play rosters |
| `standings_snapshots` | team × day (one snapshot per refresh day, so you get standings history going forward) | NHL standings |
| `mp_team_games` | team × game × situation (xG, Corsi, high-danger) | MoneyPuck |
| `ingest_log` | one row per job run | — |

## Running it

```bash
python -m nhl.ingest backfill --season 20262027   # ~5 min per season (box score + play-by-play for every game)
python -m nhl.ingest moneypuck --since 2023       # ~10 s; seasons are start years
python -m nhl.ingest refresh                      # one-shot: recent games, newly final games, standings
python -m nhl.ingest watch --moneypuck-since 2025 # run forever (see below)
```

`watch` polls every 60 s while any game is live. Between games it sleeps until the next puck drop
(at most 15 min). It loads full box score and play-by-play once a game is official (`OFF`) and reloads
MoneyPuck once a day. Every job is idempotent, so you can rerun anything safely.

To run on a schedule instead of a long-lived process, use cron:
```
*/5 * * * *  cd /path/to/nhl-data && python3 -m nhl.ingest refresh >> data/ingest.log 2>&1
30 12 * * *  cd /path/to/nhl-data && python3 -m nhl.ingest moneypuck --since 2025 >> data/ingest.log 2>&1
```

The DB lives at `data/nhl.db` (override with `NHL_DB=...`).

## Daily queries

```bash
python -m nhl.query                 # list saved queries
python -m nhl.query daily           # run everything tagged "-- daily"
python -m nhl.query hot_players --param days=7 --param top=10
python -m nhl.query team_form --csv team_form.csv
python -m nhl.query --sql "select * from games where home_abbrev='TOR' order by game_date desc limit 5"
```

| Query | Shows |
|---|---|
| `scoreboard` | Yesterday's results plus today's slate with puck-drop times (ET) |
| `standings` | Latest league table with L10 and streak |
| `hot_players` | Top point-getters over the last N days |
| `goalie_form` | Save % / GAA / record over the last N days |
| `team_form` | Each team's last N games: GF/GA, 5v5 xG%, Corsi%, PDO (luck indicator) |
| `todays_matchups` | Today's games with both teams' season form side by side |

To add a query, drop a `.sql` file in `queries/`. The first comment line is its description. Add
`-- daily` to include it in `daily`, and `-- param: name=default` lines for `:name` binds.

## Query workbench (browser UI)

```bash
python3 -m nhl.web --open        # http://127.0.0.1:8050
```

A local page for writing, saving and running queries:
- **Saved queries** are listed on the left. Click one to load it and run it.
- **Parameters:** write `:name` anywhere in the SQL and an input box for it appears. Values you
  type are saved as that query's defaults.
- **Daily:** tick *Include in daily* to add a query to the **Run daily** dashboard, which runs
  every daily query and stacks the results.
- **Results:** click a column header to sort; **Download CSV** exports what's shown (up to
  5,000 rows).
- **Schema browser:** expand a table and click a column to insert its name into the editor.
- **Shortcuts:** Ctrl/⌘+Enter runs, Ctrl/⌘+S saves.

Queries run on a read-only connection with a 15-second limit, so nothing typed here can change the
data. Saved queries are written to `queries/*.sql`, so they also work with `python3 -m nhl.query`.
The page only listens on your own computer; add `--host 0.0.0.0` to open it from a phone on the
same Wi-Fi.

## Roadmap: phase 3, modeling

The data already supports team-level outcome models: MoneyPuck history goes back to 2008, and NHL
detail can be backfilled season by season. Planned approach:
1. **Feature view**: one row per game with *pre-game* features only. These are rolling team xG%,
   GF/GA per 60, PP/PK, PDO, goalie rolling save %, rest days / back-to-backs, home ice, and
   travel. Strictly lagged, so there is no leakage.
2. **Models**:
   - Logistic regression for win probability.
   - Poisson / negative-binomial regression for goals for each side. From those you also get
     totals and puck lines.
   - Later, possibly gradient boosting.
3. **Evaluation**: walk-forward by date; measure log-loss and Brier score against a
   home-ice-only baseline and against market odds.
