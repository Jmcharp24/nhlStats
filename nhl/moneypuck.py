"""MoneyPuck loaders: every column from the team game-by-game file, plus season-to-date
skater, goalie and line/pair summaries.

MoneyPuck seasons are start years (2026 = 2026-27). Column names are converted from MoneyPuck's
camelCase to snake_case (xGoalsFor -> xg_for, I_F_xGoals -> i_f_xg, onIce_corsiPercentage ->
on_ice_corsi_percentage). New columns MoneyPuck adds later are picked up automatically.
"""
import datetime as dt
import re

from . import sources

TEAM_FIX = {"L.A": "LAK", "N.J": "NJD", "S.J": "SJS", "T.B": "TBL"}

# MoneyPuck team-game columns we already stored under short names; existing queries depend on them.
TEAM_RENAMES = {
    "xGoalsPercentage": "xg_pct", "corsiPercentage": "corsi_pct", "fenwickPercentage": "fenwick_pct",
    "iceTime": "ice_time", "xGoalsFor": "xg_for", "xGoalsAgainst": "xg_against",
    "scoreVenueAdjustedxGoalsFor": "score_venue_adj_xg_for",
    "scoreVenueAdjustedxGoalsAgainst": "score_venue_adj_xg_against",
    "goalsFor": "goals_for", "goalsAgainst": "goals_against",
    "shotsOnGoalFor": "sog_for", "shotsOnGoalAgainst": "sog_against",
    "shotAttemptsFor": "shot_att_for", "shotAttemptsAgainst": "shot_att_against",       # Corsi
    "unblockedShotAttemptsFor": "fenwick_for", "unblockedShotAttemptsAgainst": "fenwick_against",
    "highDangerShotsFor": "hd_shots_for", "highDangerShotsAgainst": "hd_shots_against",
    "highDangerxGoalsFor": "hd_xg_for", "highDangerxGoalsAgainst": "hd_xg_against",
}
TEAM_ID_COLS = {"team", "season", "name", "gameId", "playerTeam", "opposingTeam", "home_or_away",
                "gameDate", "position", "situation"}
SUMMARY_ID_COLS = {"playerId", "lineId", "season", "name", "team", "position", "situation"}

SUMMARY_TABLES = {  # MoneyPuck file kind -> (table, id column in file, id column in table)
    "skaters": ("mp_skater_seasons", "playerId", "player_id"),
    "goalies": ("mp_goalie_seasons", "playerId", "player_id"),
    "lines": ("mp_line_seasons", "lineId", "line_id"),
}


def snake(name: str) -> str:
    n = name.replace("xGoals", "Xg")
    n = re.sub(r"(?<=[a-z])x(?=[A-Z])|^x(?=[A-Z])", "X", n)        # xOnGoal, fromxRebounds
    n = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", n)
    return re.sub(r"_+", "_", n).lower().replace("penality", "penalty")


def num(v):
    if v in (None, ""):
        return None
    f = float(v)
    return int(f) if f.is_integer() else f


def ensure_columns(con, table, cols):
    have = {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}
    for c in cols:
        if c not in have:
            con.execute(f'ALTER TABLE "{table}" ADD COLUMN "{c}" NUMERIC')


def _insert(con, table, cols, rows):
    sql = (f'INSERT OR REPLACE INTO "{table}" ({", ".join(chr(34) + c + chr(34) for c in cols)}) '
           f'VALUES ({", ".join("?" * len(cols))})')
    con.executemany(sql, rows)


def current_season() -> int:
    today = dt.date.today()
    return today.year if today.month >= 8 else today.year - 1


# ---------------------------------------------------------------- team game-by-game

def load_team_games(con, since_season: int) -> int:
    rows_iter = sources.moneypuck_team_games(since_season)
    batch, n, cols, header = [], 0, None, None
    for r in rows_iter:
        if header is None:
            header = [h for h in r.keys() if h not in TEAM_ID_COLS]
            stat_cols = [TEAM_RENAMES.get(h) or snake(h) for h in header]
            ensure_columns(con, "mp_team_games", stat_cols)
            cols = ["game_id", "team_abbrev", "opp_abbrev", "season", "game_date", "is_home",
                    "situation"] + stat_cols
        gd = r["gameDate"]
        batch.append([int(r["gameId"]), TEAM_FIX.get(r["playerTeam"], r["playerTeam"]),
                      TEAM_FIX.get(r["opposingTeam"], r["opposingTeam"]), int(r["season"]),
                      f"{gd[:4]}-{gd[4:6]}-{gd[6:8]}", int(r["home_or_away"] == "HOME"),
                      r["situation"]] + [num(r[h]) for h in header])
        if len(batch) >= 5000:
            _insert(con, "mp_team_games", cols, batch); n += len(batch); batch = []
    if batch:
        _insert(con, "mp_team_games", cols, batch); n += len(batch)
    con.commit()
    return n


# ---------------------------------------------------------------- season summaries

def load_season_summary(con, season: int, season_type: str, kind: str) -> int:
    """Replace one season's snapshot of skaters / goalies / lines. Returns rows, or 0 if
    MoneyPuck has no file yet (e.g. playoffs before they start)."""
    table, file_id, id_col = SUMMARY_TABLES[kind]
    rows = sources.moneypuck_season_summary(season, season_type, kind)
    if not rows:
        return 0
    header = [h for h in rows[0].keys() if h not in SUMMARY_ID_COLS]
    stat_cols = [snake(h) for h in header]
    ensure_columns(con, table, stat_cols)
    cols = ["season", "season_type", id_col, "name", "team", "position", "situation"] + stat_cols
    con.execute(f'DELETE FROM "{table}" WHERE season=? AND season_type=?', (season, season_type))
    _insert(con, table, cols, [
        [season, season_type, int(r[file_id]) if kind != "lines" else r[file_id], r["name"],
         TEAM_FIX.get(r["team"], r["team"]), r["position"], r["situation"]]
        + [num(r[h]) for h in header] for r in rows])
    con.commit()
    return len(rows)


def load_all(con, since_season: int, log=print) -> str:
    n_team = load_team_games(con, since_season)
    log(f"team games: {n_team} rows")
    counts = {k: 0 for k in SUMMARY_TABLES}
    for season in range(since_season, current_season() + 1):
        for season_type in ("regular", "playoffs"):
            for kind in SUMMARY_TABLES:
                counts[kind] += load_season_summary(con, season, season_type, kind)
    return (f"{n_team} team-game rows, {counts['skaters']} skater, {counts['goalies']} goalie, "
            f"{counts['lines']} line rows (seasons {since_season}-{current_season()})")
