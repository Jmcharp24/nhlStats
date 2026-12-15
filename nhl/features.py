"""Build the modeling table by walking through the schedule one day at a time.

    python -m nhl.features              # rebuild model_team_games
    python -m nhl.features --csv out.csv

Every regular-season game gets two rows in `model_team_games`, one per team (`is_home` tells them
apart; `WHERE is_home = 1` gives one row per game). Each day's rows are built from the state left
by *earlier* days, then that day's results are added to the state, so every input is something
known before puck drop. Games not played yet get inputs but NULL outputs, so the same table serves
for predicting upcoming games: their rest, travel and game number follow the schedule (including
other games not played yet), while results-based inputs are as of the last final game.

Inputs (each team's own, then the opponent's with an `opp_` prefix):
  season_game_no   this team's game number in the season
  rest_days        full days off since the team's previous game (0 = back-to-back); NULL for game 1
  back_to_back     1 if rest_days = 0
  travel_miles     great-circle miles from the venue of the team's previous game (or its home arena
                   before game 1) to this game's venue
  l{n}_team_over_{x} / l{n}_team_under_{x}    over the team's last n games (n = 1..5), how many
                   times it scored over / under x goals (x = 1.5, 2.5, 3.5)
  l{n}_game_over_{x} / l{n}_game_under_{x}    same for total goals in those games (x = 5.5, 6.5, 7.5)
  l{n}_gf_per_game / l{n}_ga_per_game         the team's goals for / against per game over its
                   last n games
  Rolling inputs are NULL until the team has played n games that season.
  std_{stat} / l5_{stat}   MoneyPuck advanced stats, season to date / last 5 games, built from
                   summed counts (not averaged percentages). Stats: xgf_pg, xga_pg (expected
                   goals for/against per game, all situations), xg_pct_5v5, cf_pct_5v5 (Corsi),
                   ff_pct_5v5 (Fenwick), sa_cf_pct_5v5 (score-adjusted Corsi), hd_pct_5v5
                   (high-danger shot share), pdo_5v5 (shooting% + save%, x1000), pp_xgf60 /
                   pk_xga60 (xG per 60 on the 5v4 power play / 4v5 penalty kill), gsax_pg (expected
                   minus actual goals against per game: goaltending) and gax_pg (goals minus
                   expected goals for per game: finishing).

Outputs (this game; NULL until it is final):
  goals_for, goals_against, total_goals, win, went_to_ot,
  team_over/under_{1.5,2.5,3.5} and game_over/under_{5.5,6.5,7.5} as 0/1.
Final scores follow the NHL (and sportsbook) convention: a shootout counts as one goal for the
winner.
"""
import argparse
import collections
import csv
import datetime as dt
import itertools

from .db import DEFAULT_DB, connect
from .venues import VENUES, miles

TEAM_LINES = (1.5, 2.5, 3.5)
GAME_LINES = (5.5, 6.5, 7.5)
WINDOWS = (1, 2, 3, 4, 5)


def tag(x):
    return str(x).replace(".", "_")


ROLLING_COLS = [f"l{n}_{kind}_{side}_{tag(x)}"
                for n in WINDOWS
                for kind, lines in (("team", TEAM_LINES), ("game", GAME_LINES))
                for side in ("over", "under")
                for x in lines]
AVG_COLS = [f"l{n}_{k}_per_game" for n in WINDOWS for k in ("gf", "ga")]
ADV_STATS = ["xgf_pg", "xga_pg", "xg_pct_5v5", "cf_pct_5v5", "ff_pct_5v5", "sa_cf_pct_5v5",
             "hd_pct_5v5", "pdo_5v5", "pp_xgf60", "pk_xga60", "gsax_pg", "gax_pg"]
ADV_WINDOWS = {"std": None, "l5": 5}   # season to date, last 5 games
ADV_COLS = [f"{w}_{st}" for w in ADV_WINDOWS for st in ADV_STATS]
PRE_COLS = (["season_game_no", "rest_days", "back_to_back", "travel_miles"] + ROLLING_COLS + AVG_COLS
            + ADV_COLS)
OUT_COLS = (["goals_for", "goals_against", "total_goals", "win", "went_to_ot"]
            + [f"team_{side}_{tag(x)}" for side in ("over", "under") for x in TEAM_LINES]
            + [f"game_{side}_{tag(x)}" for side in ("over", "under") for x in GAME_LINES])
KEY_COLS = ["game_id", "season", "game_date", "team", "opp", "is_home", "venue"]
ALL_COLS = KEY_COLS + PRE_COLS + ["opp_" + c for c in PRE_COLS] + OUT_COLS


def outcomes(gf, ga):
    if gf is None or ga is None:
        return {c: None for c in OUT_COLS}
    total = gf + ga
    o = {"goals_for": gf, "goals_against": ga, "total_goals": total, "win": int(gf > ga)}
    for x in TEAM_LINES:
        o[f"team_over_{tag(x)}"], o[f"team_under_{tag(x)}"] = int(gf > x), int(gf < x)
    for x in GAME_LINES:
        o[f"game_over_{tag(x)}"], o[f"game_under_{tag(x)}"] = int(total > x), int(total < x)
    return o


def mp_components(con):
    """Per (game_id, team): the MoneyPuck counts the advanced stats are built from."""
    comp = collections.defaultdict(dict)
    for r in con.execute("""SELECT game_id, team_abbrev, situation, xg_for, xg_against, goals_for,
                                  goals_against, shot_att_for, shot_att_against, fenwick_for,
                                  fenwick_against, score_adjusted_shots_attempts_for sacf,
                                  score_adjusted_shots_attempts_against saca, hd_shots_for,
                                  hd_shots_against, sog_for, sog_against, ice_time
                           FROM mp_team_games WHERE situation IN ('all', '5on5', '5on4', '4on5')"""):
        comp[(r["game_id"], r["team_abbrev"])][r["situation"]] = dict(r)
    return comp


def _ratio(a, b, scale=1.0):
    return None if not b else round(scale * a / b, 3)


def adv_stats(games):
    """Advanced stats from a list of per-game MoneyPuck components (sums, then ratios)."""
    if not games:
        return {st: None for st in ADV_STATS}
    S = lambda sit, k: sum((g[sit][k] or 0) for g in games)
    n = len(games)
    return {
        "xgf_pg": _ratio(S("all", "xg_for"), n), "xga_pg": _ratio(S("all", "xg_against"), n),
        "xg_pct_5v5": _ratio(S("5on5", "xg_for"), S("5on5", "xg_for") + S("5on5", "xg_against"), 100),
        "cf_pct_5v5": _ratio(S("5on5", "shot_att_for"), S("5on5", "shot_att_for") + S("5on5", "shot_att_against"), 100),
        "ff_pct_5v5": _ratio(S("5on5", "fenwick_for"), S("5on5", "fenwick_for") + S("5on5", "fenwick_against"), 100),
        "sa_cf_pct_5v5": _ratio(S("5on5", "sacf"), S("5on5", "sacf") + S("5on5", "saca"), 100),
        "hd_pct_5v5": _ratio(S("5on5", "hd_shots_for"), S("5on5", "hd_shots_for") + S("5on5", "hd_shots_against"), 100),
        "pdo_5v5": (None if not S("5on5", "sog_for") or not S("5on5", "sog_against") else
                    round(1000 * (S("5on5", "goals_for") / S("5on5", "sog_for")
                                  + 1 - S("5on5", "goals_against") / S("5on5", "sog_against")), 1)),
        "pp_xgf60": _ratio(S("5on4", "xg_for"), S("5on4", "ice_time"), 3600),
        "pk_xga60": _ratio(S("4on5", "xg_against"), S("4on5", "ice_time"), 3600),
        "gsax_pg": _ratio(S("all", "xg_against") - S("all", "goals_against"), n),
        "gax_pg": _ratio(S("all", "goals_for") - S("all", "xg_for"), n),
    }


def pre_game(st, game_date, game_loc):
    """Inputs for one team from its state before this game."""
    rest = (game_date - st["last_date"]).days - 1 if st["last_date"] else None
    travel = miles(st["loc"], game_loc)
    f = {"season_game_no": st["gp"] + 1, "rest_days": rest,
         "back_to_back": None if rest is None else int(rest == 0),
         "travel_miles": None if travel is None else round(travel, 1)}
    hist = list(st["hist"])  # (goals_for, total_goals), oldest first
    for n in WINDOWS:
        last = hist[-n:] if len(hist) >= n else None
        for x in TEAM_LINES:
            f[f"l{n}_team_over_{tag(x)}"] = None if last is None else sum(gf > x for gf, _ in last)
            f[f"l{n}_team_under_{tag(x)}"] = None if last is None else sum(gf < x for gf, _ in last)
        for x in GAME_LINES:
            f[f"l{n}_game_over_{tag(x)}"] = None if last is None else sum(t > x for _, t in last)
            f[f"l{n}_game_under_{tag(x)}"] = None if last is None else sum(t < x for _, t in last)
        f[f"l{n}_gf_per_game"] = None if last is None else round(sum(gf for gf, _ in last) / n, 3)
        f[f"l{n}_ga_per_game"] = None if last is None else round(sum(t - gf for gf, t in last) / n, 3)
    for w, size in ADV_WINDOWS.items():
        window = st["adv"] if size is None else (st["adv"][-size:] if len(st["adv"]) >= size else [])
        for k, v in adv_stats(window).items():
            f[f"{w}_{k}"] = v
    return f


def build(con, log=print):
    games = con.execute(
        """SELECT game_id, season, game_date, venue, home_abbrev, away_abbrev,
                  home_score, away_score, game_state, last_period_type
           FROM games WHERE game_type = 2
           ORDER BY game_date, start_utc, game_id""").fetchall()

    # each team's usual home arena per season: the starting point for its first trip
    home_venue = {}
    for r in con.execute("""SELECT season, home_abbrev, venue, COUNT(*) n FROM games
                            WHERE game_type = 2 GROUP BY 1, 2, 3 ORDER BY n"""):
        home_venue[(r["season"], r["home_abbrev"])] = r["venue"]
        home_venue.setdefault(("any", r["home_abbrev"]), r["venue"])

    def home_loc(season, team):
        v = home_venue.get((season, team)) or home_venue.get(("any", team))
        return VENUES.get(v)

    mp = mp_components(con)
    today = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)).date()  # US Eastern date
    unknown = set()
    state = {}
    rows = []
    for date_str, day in itertools.groupby(games, key=lambda g: g["game_date"]):
        day = list(day)
        date = dt.date.fromisoformat(date_str)
        finished, scheduled = [], []
        # 1) inputs for every game today, from state built on earlier days only
        for g in day:
            loc = VENUES.get(g["venue"])
            if loc is None:
                unknown.add(g["venue"])
                loc = home_loc(g["season"], g["home_abbrev"])
            sides = {}
            for team in (g["home_abbrev"], g["away_abbrev"]):
                st = state.setdefault((g["season"], team), {
                    "last_date": None, "loc": home_loc(g["season"], team), "gp": 0,
                    "hist": collections.deque(maxlen=max(WINDOWS)), "adv": []})
                sides[team] = pre_game(st, date, loc)
            final = (g["game_state"] in ("OFF", "FINAL")
                     and g["home_score"] is not None and g["away_score"] is not None)
            for team, opp, is_home, gf, ga in (
                    (g["home_abbrev"], g["away_abbrev"], 1, g["home_score"], g["away_score"]),
                    (g["away_abbrev"], g["home_abbrev"], 0, g["away_score"], g["home_score"])):
                out = outcomes(gf, ga) if final else outcomes(None, None)
                if final:
                    out["went_to_ot"] = int(g["last_period_type"] in ("OT", "SO"))
                row = {"game_id": g["game_id"], "season": g["season"], "game_date": date_str,
                       "team": team, "opp": opp, "is_home": is_home, "venue": g["venue"],
                       **sides[team], **{"opp_" + k: v for k, v in sides[opp].items()}, **out}
                rows.append([row[c] for c in ALL_COLS])
            if final:
                finished.append((g, loc))
            elif date >= today:
                scheduled.append((g, loc))
        # 2) then fold today's results into each team's state
        for g, loc in finished:
            for team, gf, ga in ((g["home_abbrev"], g["home_score"], g["away_score"]),
                                 (g["away_abbrev"], g["away_score"], g["home_score"])):
                st = state[(g["season"], team)]
                st["last_date"], st["loc"] = date, loc
                st["gp"] += 1
                st["hist"].append((gf, gf + ga))
                c = mp.get((g["game_id"], team))
                if c and all(k in c for k in ("all", "5on5", "5on4", "4on5")):
                    st["adv"].append(c)   # MoneyPuck posts a day late: a missing game is skipped
        # games not played yet still move the schedule along (rest, travel, game number), so a
        # game two days out sees tomorrow's game; results-based inputs stay as of the last final
        for g, loc in scheduled:
            for team in (g["home_abbrev"], g["away_abbrev"]):
                st = state[(g["season"], team)]
                st["last_date"], st["loc"] = date, loc
                st["gp"] += 1

    con.execute("DROP VIEW IF EXISTS model_games")
    con.execute("DROP TABLE IF EXISTS model_team_games")
    types = {c: "INTEGER" for c in ALL_COLS}
    types.update({"game_date": "TEXT", "team": "TEXT", "opp": "TEXT", "venue": "TEXT",
                  "travel_miles": "REAL", "opp_travel_miles": "REAL"})
    types.update({p + c: "REAL" for c in AVG_COLS + ADV_COLS for p in ("", "opp_")})
    con.execute(f"CREATE TABLE model_team_games ({', '.join(f'{c} {types[c]}' for c in ALL_COLS)},"
                " PRIMARY KEY (game_id, team))")
    con.executemany(f"INSERT INTO model_team_games VALUES ({', '.join('?' * len(ALL_COLS))})", rows)
    con.execute("CREATE INDEX IF NOT EXISTS ix_mtg_date ON model_team_games(game_date)")
    con.execute("CREATE VIEW model_games AS SELECT * FROM model_team_games WHERE is_home = 1")
    con.commit()
    msg = f"{len(rows)} team-game rows ({len(rows) // 2} games), {len(ALL_COLS)} columns"
    if unknown:
        msg += f"; venues without coordinates (used home arena): {sorted(unknown)}"
    log(msg)
    return len(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="nhl.features")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--csv", help="also export the table to this CSV file")
    a = ap.parse_args(argv)
    con = connect(a.db)
    build(con)
    if a.csv:
        cur = con.execute("SELECT * FROM model_team_games ORDER BY game_date, game_id, is_home DESC")
        with open(a.csv, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow([d[0] for d in cur.description])
            w.writerows(cur)
        print(f"wrote {a.csv}")


if __name__ == "__main__":
    main()
