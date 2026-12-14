"""Ingestion jobs: backfill a season, refresh recent/live games, snapshot standings, load MoneyPuck.

Usage:
    python -m nhl.ingest backfill --season 20262027
    python -m nhl.ingest refresh
    python -m nhl.ingest watch              # loop forever; tight polling while games are live
    python -m nhl.ingest moneypuck --since 2023
"""
import argparse
import datetime as dt
import sys
import time

from . import sources
from .db import DEFAULT_DB, connect

FINAL_STATES = ("OFF", "FINAL")
LIVE_STATES = ("LIVE", "CRIT")
MP_TEAM_FIX = {"L.A": "LAK", "N.J": "NJD", "S.J": "SJS", "T.B": "TBL"}


def now_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def log(con, job, detail):
    con.execute("INSERT INTO ingest_log VALUES (?,?,?)", (now_utc(), job, detail))
    con.commit()
    print(f"[{job}] {detail}", flush=True)


def toi_to_sec(s):
    if not s or ":" not in s:
        return None
    m, sec = s.split(":")
    return int(m) * 60 + int(sec)


# ---------------------------------------------------------------- games / schedule

def upsert_game(con, g):
    home, away = g["homeTeam"], g["awayTeam"]
    con.execute(
        """INSERT INTO games (game_id, season, game_type, game_date, start_utc, venue,
               home_team_id, home_abbrev, away_team_id, away_abbrev, home_score, away_score,
               home_sog, away_sog, game_state, last_period_type, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(game_id) DO UPDATE SET
               game_date=excluded.game_date, start_utc=excluded.start_utc, venue=excluded.venue,
               home_score=excluded.home_score, away_score=excluded.away_score,
               home_sog=COALESCE(excluded.home_sog, games.home_sog),
               away_sog=COALESCE(excluded.away_sog, games.away_sog),
               game_state=excluded.game_state,
               last_period_type=COALESCE(excluded.last_period_type, games.last_period_type),
               updated_at=excluded.updated_at""",
        (g["id"], g["season"], g["gameType"], g.get("gameDate") or g["startTimeUTC"][:10],
         g.get("startTimeUTC"), (g.get("venue") or {}).get("default"),
         home["id"], home["abbrev"], away["id"], away["abbrev"],
         home.get("score"), away.get("score"), home.get("sog"), away.get("sog"),
         g.get("gameState"), (g.get("gameOutcome") or {}).get("lastPeriodType"), now_utc()))


def load_schedule_week(con, date: str):
    """Load one schedule week; returns the next week's start date (or None)."""
    wk = sources.schedule_week(date)
    n = 0
    for day in wk.get("gameWeek", []):
        for g in day["games"]:
            g.setdefault("gameDate", day["date"])
            upsert_game(con, g)
            n += 1
    con.commit()
    return wk.get("nextStartDate"), n


# ---------------------------------------------------------------- game details

def load_game_details(con, game_id: int):
    box = sources.boxscore(game_id)
    pbp = sources.play_by_play(game_id)
    upsert_game(con, {**box, "gameDate": box["gameDate"], "gameOutcome": pbp.get("gameOutcome") or box.get("gameOutcome")})

    con.execute("DELETE FROM skater_game_stats WHERE game_id=?", (game_id,))
    con.execute("DELETE FROM goalie_game_stats WHERE game_id=?", (game_id,))
    con.execute("DELETE FROM events WHERE game_id=?", (game_id,))

    for side, is_home in (("homeTeam", 1), ("awayTeam", 0)):
        abbrev = box[side]["abbrev"]
        stats = box.get("playerByGameStats", {}).get(side, {})
        for p in stats.get("forwards", []) + stats.get("defense", []):
            con.execute("INSERT INTO skater_game_stats VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                game_id, p["playerId"], abbrev, is_home, p.get("position"), p.get("goals"),
                p.get("assists"), p.get("points"), p.get("plusMinus"), p.get("pim"), p.get("hits"),
                p.get("powerPlayGoals"), p.get("sog"), p.get("faceoffWinningPctg"),
                toi_to_sec(p.get("toi")), p.get("blockedShots"), p.get("shifts"),
                p.get("giveaways"), p.get("takeaways")))
        for p in stats.get("goalies", []):
            if toi_to_sec(p.get("toi")) in (None, 0):
                continue  # dressed but did not play
            con.execute("INSERT INTO goalie_game_stats VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                game_id, p["playerId"], abbrev, is_home, int(bool(p.get("starter"))), p.get("decision"),
                p.get("shotsAgainst"), p.get("saves"), p.get("goalsAgainst"), p.get("savePctg"),
                p.get("evenStrengthGoalsAgainst"), p.get("powerPlayGoalsAgainst"),
                p.get("shorthandedGoalsAgainst"), toi_to_sec(p.get("toi"))))

    for r in pbp.get("rosterSpots", []):
        con.execute("""INSERT INTO players VALUES (?,?,?,?,?) ON CONFLICT(player_id) DO UPDATE SET
                       first_name=excluded.first_name, last_name=excluded.last_name,
                       position=excluded.position, last_team_id=excluded.last_team_id""",
                    (r["playerId"], r["firstName"]["default"], r["lastName"]["default"],
                     r.get("positionCode"), r.get("teamId")))

    for e in pbp.get("plays", []):
        d = e.get("details") or {}
        pd = e.get("periodDescriptor") or {}
        t = e.get("typeDescKey")
        p1 = (d.get("scoringPlayerId") or d.get("shootingPlayerId") or d.get("winningPlayerId")
              or d.get("hittingPlayerId") or d.get("committedByPlayerId") or d.get("playerId"))
        p2 = (d.get("assist1PlayerId") or d.get("losingPlayerId") or d.get("hitteePlayerId")
              or d.get("drawnByPlayerId") or d.get("blockingPlayerId"))
        tip = toi_to_sec(e.get("timeInPeriod"))
        elapsed = None if tip is None else (pd.get("number", 1) - 1) * 1200 + tip
        con.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            game_id, e["eventId"], e.get("sortOrder"), pd.get("number"), pd.get("periodType"),
            e.get("timeInPeriod"), elapsed, e.get("situationCode"), t, d.get("eventOwnerTeamId"),
            d.get("xCoord"), d.get("yCoord"), d.get("zoneCode"), d.get("shotType"),
            p1, p2, d.get("assist2PlayerId"), d.get("goalieInNetId"),
            d.get("descKey") if t == "penalty" else None, d.get("duration"),
            d.get("homeScore"), d.get("awayScore")))

    final = box.get("gameState") == "OFF"  # OFF = official; FINAL can still be corrected
    con.execute("UPDATE games SET details_loaded=? WHERE game_id=?", (int(final), game_id))
    con.commit()


def load_pending_details(con, limit=None):
    rows = con.execute(
        f"""SELECT game_id FROM games WHERE details_loaded=0 AND game_state IN {FINAL_STATES}
            AND game_type IN (2,3) ORDER BY game_date {'LIMIT %d' % limit if limit else ''}""").fetchall()
    for i, r in enumerate(rows, 1):
        try:
            load_game_details(con, r["game_id"])
        except Exception as ex:  # keep going; it will be retried next run
            print(f"  ! game {r['game_id']}: {ex}", file=sys.stderr)
        if i % 50 == 0:
            print(f"  details {i}/{len(rows)}", flush=True)
    return len(rows)


# ---------------------------------------------------------------- standings

def snapshot_standings(con, date="now"):
    s = sources.standings(date)
    rows = s.get("standings", [])
    for t in rows:
        con.execute("INSERT OR REPLACE INTO standings_snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            t["date"], t["seasonId"], t["teamAbbrev"]["default"], t["teamName"]["default"],
            t.get("conferenceAbbrev"), t.get("divisionAbbrev"), t["gamesPlayed"], t["wins"], t["losses"],
            t["otLosses"], t["points"], t.get("pointPctg"), t.get("regulationWins"),
            t.get("goalFor"), t.get("goalAgainst"), t.get("l10Wins"), t.get("l10Losses"),
            t.get("l10OtLosses"), f"{t.get('streakCode','')}{t.get('streakCount','')}",
            t.get("leagueSequence"), t.get("wildcardSequence")))
    con.commit()
    return len(rows)


# ---------------------------------------------------------------- MoneyPuck

def load_moneypuck(con, since_season: int):
    """since_season is a start year, e.g. 2023 for 2023-24."""
    n = 0
    for r in sources.moneypuck_team_games(since_season):
        f = lambda k: float(r[k]) if r.get(k) not in (None, "") else None
        team = MP_TEAM_FIX.get(r["playerTeam"], r["playerTeam"])
        opp = MP_TEAM_FIX.get(r["opposingTeam"], r["opposingTeam"])
        gd = r["gameDate"]
        con.execute("INSERT OR REPLACE INTO mp_team_games VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            int(r["gameId"]), team, opp, int(r["season"]), f"{gd[:4]}-{gd[4:6]}-{gd[6:8]}",
            int(r["home_or_away"] == "HOME"), r["situation"],
            f("xGoalsPercentage"), f("corsiPercentage"), f("fenwickPercentage"), f("iceTime"),
            f("xGoalsFor"), f("xGoalsAgainst"), f("scoreVenueAdjustedxGoalsFor"),
            f("scoreVenueAdjustedxGoalsAgainst"), f("goalsFor"), f("goalsAgainst"),
            f("shotsOnGoalFor"), f("shotsOnGoalAgainst"), f("shotAttemptsFor"), f("shotAttemptsAgainst"),
            f("highDangerShotsFor"), f("highDangerShotsAgainst"), f("highDangerxGoalsFor"),
            f("highDangerxGoalsAgainst")))
        n += 1
        if n % 20000 == 0:
            con.commit()
    con.commit()
    return n


# ---------------------------------------------------------------- jobs

def season_window(season: int):
    for s in sources.standings_seasons():
        if s["id"] == season:
            return s["standingsStart"], s["standingsEnd"]
    raise SystemExit(f"unknown season {season}")


def job_backfill(con, season: int, details=True):
    start, end = season_window(season)
    today = dt.date.today().isoformat()
    date, total = start, 0
    while date and date <= min(end, today):
        date, n = load_schedule_week(con, date)
        total += n
    log(con, "backfill", f"season {season}: {total} schedule rows through {min(end, today)}")
    if details:
        n = load_pending_details(con)
        log(con, "backfill", f"loaded details for {n} final games")


def job_refresh(con):
    """Re-pull last week + this week's schedule, load newly-final games, snapshot standings."""
    last_week = (dt.date.today() - dt.timedelta(days=7)).isoformat()
    load_schedule_week(con, last_week)
    load_schedule_week(con, "now")
    n = load_pending_details(con)
    s = snapshot_standings(con)
    live = con.execute(f"SELECT COUNT(*) FROM games WHERE game_state IN {LIVE_STATES}").fetchone()[0]
    log(con, "refresh", f"{n} games finalized, {s} standings rows, {live} live")
    return live


def next_start_seconds(con):
    r = con.execute("""SELECT MIN(start_utc) FROM games WHERE game_state IN ('FUT','PRE')
                       AND start_utc >= ?""", (now_utc()[:19],)).fetchone()[0]
    if not r:
        return None
    start = dt.datetime.fromisoformat(r.replace("Z", "+00:00"))
    return (start - dt.datetime.now(dt.timezone.utc)).total_seconds()


def job_watch(con, live_interval=60, idle_interval=900, mp_hour_utc=12, mp_since=None):
    """Run forever. Polls every `live_interval`s while games are live, otherwise sleeps until
    the next puck drop (capped at `idle_interval`). Reloads MoneyPuck once per day."""
    mp_done = None
    while True:
        try:
            live = job_refresh(con)
            today = dt.date.today()
            if mp_since and mp_done != today and dt.datetime.now(dt.timezone.utc).hour >= mp_hour_utc:
                log(con, "moneypuck", f"{load_moneypuck(con, mp_since)} rows")
                mp_done = today
        except Exception as ex:
            print(f"refresh failed: {ex}", file=sys.stderr)
            live = 0
        if live:
            wait = live_interval
        else:
            nxt = next_start_seconds(con)
            wait = idle_interval if nxt is None else max(live_interval, min(idle_interval, nxt))
        time.sleep(wait)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="nhl.ingest")
    ap.add_argument("--db", default=DEFAULT_DB)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backfill"); b.add_argument("--season", type=int, required=True)
    b.add_argument("--no-details", action="store_true")
    sub.add_parser("refresh")
    w = sub.add_parser("watch"); w.add_argument("--live-interval", type=int, default=60)
    w.add_argument("--moneypuck-since", type=int, default=None,
                   help="also reload MoneyPuck daily for seasons >= this start year")
    m = sub.add_parser("moneypuck"); m.add_argument("--since", type=int, required=True)
    a = ap.parse_args(argv)

    con = connect(a.db)
    if a.cmd == "backfill":
        job_backfill(con, a.season, details=not a.no_details)
    elif a.cmd == "refresh":
        job_refresh(con)
    elif a.cmd == "watch":
        job_watch(con, live_interval=a.live_interval, mp_since=a.moneypuck_since)
    elif a.cmd == "moneypuck":
        log(con, "moneypuck", f"{load_moneypuck(con, a.since)} rows")


if __name__ == "__main__":
    main()
