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
| `mp_team_games` | team × game × situation: **every** MoneyPuck column, about 100 stats (see below) | MoneyPuck |
| `mp_skater_seasons` | skater × season × situation, season to date: individual and on/off-ice xG, Corsi, Fenwick, game score, about 150 stats | MoneyPuck |
| `mp_goalie_seasons` | goalie × season × situation: xG against vs goals against (GSAx), danger bands, rebounds | MoneyPuck |
| `mp_line_seasons` | forward line / defense pair × season (5v5): xG%, Corsi%, Fenwick%, goals | MoneyPuck |
| `ingest_log` | one row per job run | — |

### MoneyPuck columns

Columns use MoneyPuck's names converted to snake_case, with "xGoals" shortened to "xg"
(`xGoalsFor` → `xg_for`, `I_F_xGoals` → `i_f_xg`, `onIce_corsiPercentage` → `on_ice_corsi_percentage`).
A few core team columns have short names:

| Stat | Column(s) in `mp_team_games` |
|---|---|
| Corsi (all shot attempts) | `shot_att_for`, `shot_att_against`, `corsi_pct` |
| Fenwick (unblocked attempts) | `fenwick_for`, `fenwick_against`, `fenwick_pct` |
| Score-adjusted Corsi / Fenwick | `score_adjusted_shots_attempts_for/against`, `score_adjusted_unblocked_shot_attempts_for/against` |
| Expected goals | `xg_for`, `xg_against`, `xg_pct`, `score_venue_adj_xg_for/against`, `flurry_adjusted_xg_for/against` |
| Danger bands | `hd_shots_for`, `hd_xg_for`, `medium_danger_shots_for`, `low_danger_xg_for`, … (and `_against`) |
| Other events | `faceoffs_won_for`, `hits_for`, `takeaways_for`, `giveaways_for`, `penalties_for`, `rebounds_for`, … |

In the season tables, `i_f_*` is the player's individual stats, `on_ice_f_*` / `on_ice_a_*` is
everything for/against while they were on the ice, and `situation` is `all`, `5on5`, `5on4`, `4on5`
or `other`. `icetime` is in seconds. The `*_percentage` columns are per-game or per-season ratios,
so for multi-game totals, sum the raw counts instead of averaging percentages.

Season files are snapshots: each load replaces that season's rows. Playoff files appear once the
playoffs start. Names come from MoneyPuck as-is (a few accented letters are dropped); join on
`player_id` to `players` for NHL spellings.

## Running it

```bash
python -m nhl.ingest backfill --season 20262027   # ~5 min per season (box score + play-by-play for every game)
python -m nhl.ingest moneypuck --since 2023       # ~15 s; team games + skater/goalie/line seasons; seasons are start years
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
| `goalie_gsax` | Goalies ranked by goals saved above expected (daily) |
| `team_possession` | Season Corsi%, score-adjusted Corsi%, Fenwick%, xG%, PDO by team (`:situation`) |
| `skater_xg_leaders` | Skaters by expected goals, with finishing (G − xG) and on-ice CF%/FF%/xG% |
| `top_lines` | Best 5v5 forward lines (`:position=line`) or D pairs (`pairing`) by xG share |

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
