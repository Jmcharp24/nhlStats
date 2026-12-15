"""Predict upcoming games: win probability, expected goals, over/under probabilities and matchup type.

    pip install -r requirements-model.txt
    python -m nhl.features        # (refresh also does this)
    python -m nhl.predict         # all scheduled games from today on
    python -m nhl.predict --days 3

How it works
1. Model choice: for each outcome, every candidate set of inputs from nhl.advanced (the earlier best
   model, + advanced levels, + season-to-date gaps, + last-5 gaps, + principal components,
   + matchup type) is fit on earlier seasons and scored on the current season. The best held-out
   score wins. That choice is stored in `prediction_models`.
2. The winning inputs are refit on every final game, then applied to upcoming games.
3. Matchup types come from the same PCA + k-means structure as the report (fit on earlier seasons).

Upcoming games use form and stats as of the last final game, and rest/travel from the schedule.
Results are written to `predictions` (latest run) and appended to `prediction_history`; the
`prediction_results` query grades past predictions once games are final.
"""
import argparse
import datetime as dt
import warnings

import numpy as np
import pandas as pd

from . import advanced as A
from .db import DEFAULT_DB, connect
from .features import ADV_STATS
from .model import GAME_TARGETS, SCHEDULE, TEAM_TARGETS, averages, fit, require_history

warnings.filterwarnings("ignore")

KEY = {  # interpretable profile inputs used to describe a matchup type in words
    "gap_std_xg_pct_5v5": ("home team better at 5v5", "away team better at 5v5"),
    "gap_std_pdo_5v5": ("home team running hotter", "away team running hotter"),
    "std_pace": ("high-event teams", "low-event teams"),
    "gap_std_pp_xgf60": ("home power-play edge", "away power-play edge"),
    "std_gk_sum": ("both goalies hot", "both goalies cold"),
}


def block_columns(s, name, level):
    pcs = [f"pc{i + 1}" for i in range(s["n_pc"])]
    cl = [f"cl_{k}" for k in sorted(s["rename"].values())[1:]]
    cols = {
        "earlier best": [],
        "+ advanced levels (std)": [f"{p}std_{x}" for p in ("", "opp_") for x in ADV_STATS],
        "+ advanced gaps (std)": A.gap_cols("std") + [f"std_{x}" for x in A.SUMS],
        "+ advanced gaps (last 5)": A.gap_cols("l5") + [f"l5_{x}" for x in A.SUMS],
    }
    if level == "game":
        cols[f"+ {len(pcs)} principal components"] = pcs
        cols[f"+ cluster ({s['k']} types)"] = cl
    base = SCHEDULE + averages(5) + averages(5, "opp_") + (["is_home"] if level == "team" else [])
    return base + cols[name]


def with_dummies(df, s):
    for k in sorted(s["rename"].values())[1:]:
        df[f"cl_{k}"] = (df["cluster"] == k).astype(int)
    return df


def describe_types(s):
    d = s["data"]
    z = (d[list(KEY)] - d[list(KEY)].mean()) / d[list(KEY)].std()
    prof = z.groupby(d["cluster"]).mean()
    out = {}
    for t, row in prof.iterrows():
        top = row.abs().sort_values(ascending=False).head(2).index
        words = [KEY[c][0] if row[c] > 0 else KEY[c][1] for c in top]
        out[t] = {"text": "; ".join(words), "home_win": float(d.loc[d.cluster == t, "win"].mean())}
    return out


def run(con, days=None, log=print):
    team, game = A.prep(con)
    require_history(con, game, need_moneypuck=True)
    test_season = int(game.season.max())
    s = A.fit_structure(game, test_season)
    game = with_dummies(s["data"], s)

    # 1. pick inputs per outcome by held-out score
    comp, _ = A.prediction(team, game, s, test_season)
    choices = []
    for _, r in comp.iterrows():
        level = "team" if r.outcome in TEAM_TARGETS else "game"
        cands = [c for c in comp.columns if (c == "earlier best" or c.startswith("+ ")) and not pd.isna(r[c])]
        best = min(cands, key=lambda c: r[c])
        choices.append({"outcome": r.outcome, "level": level, "inputs": best, "metric": r.metric,
                        "held_out_score": float(r[best]), "held_out_base_rate": float(r["base rate"]),
                        "held_out_earlier_best": float(r["earlier best"])})

    # 2. upcoming games, with the same derived columns
    team_u, game_u = A.prep(con, upcoming=True)
    if days:
        last = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)).date() + dt.timedelta(days=days - 1)
        team_u = team_u[team_u.game_date <= last.isoformat()]
        game_u = game_u[game_u.game_date <= last.isoformat()]
    if game_u.empty:
        log("no upcoming games with complete inputs")
        return pd.DataFrame(), pd.DataFrame(choices)
    game_u = with_dummies(A.assign(s, game_u), s)
    team_u = team_u.merge(game_u[["game_id", "cluster"]], on="game_id", how="left")

    # 3. refit each chosen model on all final games and predict
    preds = {}
    for c in choices:
        y, level = c["outcome"], c["level"]
        kind = (TEAM_TARGETS if level == "team" else GAME_TARGETS)[y]
        xs = block_columns(s, c["inputs"], level)
        data, new = (team, team_u) if level == "team" else (game, game_u)
        m = fit(data, y, xs, kind)
        import statsmodels.api as sm
        p = m.predict(sm.add_constant(new[xs].astype(float), has_constant="add"))
        preds[y] = pd.Series(np.asarray(p), index=new.set_index(["game_id", "is_home"]).index)

    types = describe_types(s)
    starts = dict(con.execute("SELECT game_id, start_utc FROM games").fetchall())
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    rows = []
    for _, g in game_u.sort_values(["game_date", "game_id"]).iterrows():
        gid = g.game_id
        tp = lambda y, home: float(preds[y][(gid, 1 if home else 0)])
        gp = lambda y: float(preds[y][(gid, 1)])
        rows.append({
            "game_id": int(gid), "game_date": g.game_date, "start_utc": starts.get(gid),
            "away": g.opp, "home": g.team, "matchup_type": g.cluster,
            "type_description": types[g.cluster]["text"],
            "type_home_win_hist": round(types[g.cluster]["home_win"], 3),
            "p_home_win": round(gp("win"), 3),
            "home_xg": round(tp("goals_for", True), 2), "away_xg": round(tp("goals_for", False), 2),
            "exp_total": round(gp("total_goals"), 2),
            **{f"p_{side}_over_{x}": round(tp(f"team_over_{x}", side == "home"), 3)
               for side in ("home", "away") for x in ("1_5", "2_5", "3_5")},
            **{f"p_over_{x}": round(gp(f"game_over_{x}"), 3) for x in ("5_5", "6_5", "7_5")},
            "predicted_at": now})
    out = pd.DataFrame(rows)

    # 4. store
    cols = list(out.columns)
    con.execute("DELETE FROM predictions")
    con.executemany(f"INSERT INTO predictions ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                    out.itertuples(index=False))
    con.executemany(f"INSERT OR REPLACE INTO prediction_history ({', '.join(cols)}) "
                    f"VALUES ({', '.join('?' * len(cols))})", out.itertuples(index=False))
    ch = pd.DataFrame(choices).assign(fitted_at=now)
    con.execute("DELETE FROM prediction_models")
    con.executemany(f"INSERT INTO prediction_models ({', '.join(ch.columns)}) "
                    f"VALUES ({', '.join('?' * len(ch.columns))})", ch.itertuples(index=False))
    con.commit()
    skipped = int(pd.read_sql("SELECT COUNT(*) n FROM model_games WHERE win IS NULL AND "
                              "game_date >= date('now','-5 hours')", con).n[0]) - len(out)
    log(f"{len(out)} games predicted ({out.game_date.min()} to {out.game_date.max()})"
        + (f"; {skipped} later games skipped (inputs incomplete or outside --days)" if skipped > 0 else ""))
    return out, ch


def main(argv=None):
    ap = argparse.ArgumentParser(prog="nhl.predict")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--days", type=int, help="only games in the next N days (default: all scheduled)")
    a = ap.parse_args(argv)
    out, ch = run(connect(a.db), days=a.days)
    if not ch.empty:
        print("\nModel per outcome (held-out score; lower is better):")
        for _, c in ch.iterrows():
            print(f"  {c.outcome:14} {c.inputs:28} {c.metric:8} {c.held_out_score:.4f} "
                  f"(base rate {c.held_out_base_rate:.4f})")
    if not out.empty:
        today = out[out.game_date == out.game_date.min()]
        print(f"\n{today.game_date.iloc[0]}:")
        for _, r in today.iterrows():
            fav, p = (r.home, r.p_home_win) if r.p_home_win >= .5 else (r.away, 1 - r.p_home_win)
            print(f"  {r.away} @ {r.home}: {fav} {p:.0%} · xG {r.away_xg:.2f}-{r.home_xg:.2f} · "
                  f"over 6.5 {r.p_over_6_5:.0%} · type {r.matchup_type} ({r.type_description})")


if __name__ == "__main__":
    main()
