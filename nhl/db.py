"""SQLite schema and connection helper."""
import os
import sqlite3

DEFAULT_DB = os.environ.get("NHL_DB", os.path.join(os.path.dirname(__file__), "..", "data", "nhl.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    game_id          INTEGER PRIMARY KEY,
    season           INTEGER NOT NULL,          -- e.g. 20262027
    game_type        INTEGER NOT NULL,          -- 1 pre, 2 regular, 3 playoffs
    game_date        TEXT NOT NULL,             -- local date YYYY-MM-DD
    start_utc        TEXT,
    venue            TEXT,
    home_team_id     INTEGER, home_abbrev TEXT,
    away_team_id     INTEGER, away_abbrev TEXT,
    home_score       INTEGER, away_score INTEGER,
    home_sog         INTEGER, away_sog   INTEGER,
    game_state       TEXT,                      -- FUT, PRE, LIVE, CRIT, FINAL, OFF
    last_period_type TEXT,                      -- REG, OT, SO
    details_loaded   INTEGER NOT NULL DEFAULT 0,-- 1 once final boxscore + pbp stored
    updated_at       TEXT
);
CREATE INDEX IF NOT EXISTS ix_games_date ON games(game_date);
CREATE INDEX IF NOT EXISTS ix_games_season ON games(season, game_type);

CREATE TABLE IF NOT EXISTS players (
    player_id   INTEGER PRIMARY KEY,
    first_name  TEXT, last_name TEXT,
    position    TEXT,
    last_team_id INTEGER
);

CREATE TABLE IF NOT EXISTS skater_game_stats (
    game_id INTEGER, player_id INTEGER, team_abbrev TEXT, is_home INTEGER,
    position TEXT, goals INTEGER, assists INTEGER, points INTEGER, plus_minus INTEGER,
    pim INTEGER, hits INTEGER, pp_goals INTEGER, sog INTEGER, faceoff_pct REAL,
    toi_sec INTEGER, blocked_shots INTEGER, shifts INTEGER, giveaways INTEGER, takeaways INTEGER,
    PRIMARY KEY (game_id, player_id)
);
CREATE INDEX IF NOT EXISTS ix_sgs_player ON skater_game_stats(player_id);

CREATE TABLE IF NOT EXISTS goalie_game_stats (
    game_id INTEGER, player_id INTEGER, team_abbrev TEXT, is_home INTEGER,
    starter INTEGER, decision TEXT, shots_against INTEGER, saves INTEGER,
    goals_against INTEGER, save_pct REAL, ev_ga INTEGER, pp_ga INTEGER, sh_ga INTEGER, toi_sec INTEGER,
    PRIMARY KEY (game_id, player_id)
);

-- One row per play-by-play event (shots, goals, hits, penalties, faceoffs...)
CREATE TABLE IF NOT EXISTS events (
    game_id INTEGER, event_id INTEGER, sort_order INTEGER,
    period INTEGER, period_type TEXT, time_in_period TEXT, seconds_elapsed INTEGER,
    situation_code TEXT,               -- away goalie|away skaters|home skaters|home goalie
    event_type TEXT, team_id INTEGER,
    x INTEGER, y INTEGER, zone TEXT, shot_type TEXT,
    player1_id INTEGER,                -- shooter / scorer / winner / hitter / committer
    player2_id INTEGER,                -- assist1 / loser / hittee / drawn-by / blocker
    player3_id INTEGER,                -- assist2
    goalie_id INTEGER,
    penalty_type TEXT, penalty_min INTEGER,
    home_score INTEGER, away_score INTEGER,
    PRIMARY KEY (game_id, event_id)
);
CREATE INDEX IF NOT EXISTS ix_events_type ON events(event_type);

-- Daily snapshot so you can chart standings over time
CREATE TABLE IF NOT EXISTS standings_snapshots (
    snapshot_date TEXT, season INTEGER, team_abbrev TEXT, team_name TEXT,
    conference TEXT, division TEXT, games_played INTEGER, wins INTEGER, losses INTEGER,
    ot_losses INTEGER, points INTEGER, point_pct REAL, regulation_wins INTEGER,
    goals_for INTEGER, goals_against INTEGER, l10_wins INTEGER, l10_losses INTEGER,
    l10_ot_losses INTEGER, streak TEXT, league_rank INTEGER, wildcard_rank INTEGER,
    PRIMARY KEY (snapshot_date, team_abbrev)
);

-- MoneyPuck team-game advanced stats. One row per team/game/situation. The columns below are the
-- core set; the loader adds every other MoneyPuck column (Fenwick, score-adjusted, danger bands...).
CREATE TABLE IF NOT EXISTS mp_team_games (
    game_id INTEGER, team_abbrev TEXT, opp_abbrev TEXT, season INTEGER, game_date TEXT,
    is_home INTEGER, situation TEXT,                -- all, 5on5, 5on4, 4on5, other
    xg_pct REAL, corsi_pct REAL, fenwick_pct REAL, ice_time REAL,
    xg_for REAL, xg_against REAL, score_venue_adj_xg_for REAL, score_venue_adj_xg_against REAL,
    goals_for INTEGER, goals_against INTEGER,
    sog_for INTEGER, sog_against INTEGER, shot_att_for INTEGER, shot_att_against INTEGER,
    hd_shots_for INTEGER, hd_shots_against INTEGER, hd_xg_for REAL, hd_xg_against REAL,
    PRIMARY KEY (game_id, team_abbrev, situation)
);
CREATE INDEX IF NOT EXISTS ix_mp_team ON mp_team_games(team_abbrev, game_date);

-- MoneyPuck season-to-date summaries. Only key columns are declared here; the loader adds every
-- stat column MoneyPuck publishes (snake_case). season = start year, season_type = regular/playoffs.
CREATE TABLE IF NOT EXISTS mp_skater_seasons (
    season INTEGER, season_type TEXT, player_id INTEGER, name TEXT, team TEXT, position TEXT,
    situation TEXT, PRIMARY KEY (season, season_type, player_id, situation)
);
CREATE TABLE IF NOT EXISTS mp_goalie_seasons (
    season INTEGER, season_type TEXT, player_id INTEGER, name TEXT, team TEXT, position TEXT,
    situation TEXT, PRIMARY KEY (season, season_type, player_id, situation)
);
CREATE TABLE IF NOT EXISTS mp_line_seasons (           -- forward lines and defense pairs
    season INTEGER, season_type TEXT, line_id TEXT, name TEXT, team TEXT, position TEXT,
    situation TEXT, PRIMARY KEY (season, season_type, line_id, situation)
);

-- Predictions for upcoming games (python -m nhl.predict). `predictions` holds the latest run;
-- `prediction_history` keeps every run so predictions can be graded once games are final.
CREATE TABLE IF NOT EXISTS predictions (
    game_id INTEGER PRIMARY KEY, game_date TEXT, start_utc TEXT, away TEXT, home TEXT,
    matchup_type TEXT, type_description TEXT, type_home_win_hist REAL,
    p_home_win REAL, home_xg REAL, away_xg REAL, exp_total REAL,
    p_home_over_1_5 REAL, p_home_over_2_5 REAL, p_home_over_3_5 REAL,
    p_away_over_1_5 REAL, p_away_over_2_5 REAL, p_away_over_3_5 REAL,
    p_over_5_5 REAL, p_over_6_5 REAL, p_over_7_5 REAL, predicted_at TEXT
);
CREATE TABLE IF NOT EXISTS prediction_history (
    game_id INTEGER, game_date TEXT, start_utc TEXT, away TEXT, home TEXT,
    matchup_type TEXT, type_description TEXT, type_home_win_hist REAL,
    p_home_win REAL, home_xg REAL, away_xg REAL, exp_total REAL,
    p_home_over_1_5 REAL, p_home_over_2_5 REAL, p_home_over_3_5 REAL,
    p_away_over_1_5 REAL, p_away_over_2_5 REAL, p_away_over_3_5 REAL,
    p_over_5_5 REAL, p_over_6_5 REAL, p_over_7_5 REAL, predicted_at TEXT,
    PRIMARY KEY (game_id, predicted_at)
);
CREATE TABLE IF NOT EXISTS prediction_models (     -- which inputs each outcome's model uses
    outcome TEXT PRIMARY KEY, level TEXT, inputs TEXT, metric TEXT,
    held_out_score REAL, held_out_base_rate REAL, held_out_earlier_best REAL, fitted_at TEXT
);

CREATE TABLE IF NOT EXISTS ingest_log (
    run_at TEXT, job TEXT, detail TEXT
);
"""


def connect(path: str = DEFAULT_DB) -> sqlite3.Connection:
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path, timeout=120)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con
