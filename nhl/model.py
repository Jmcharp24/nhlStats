"""Statistical tests and models on the game feature table (model_team_games).

    pip install -r requirements-model.txt
    python -m nhl.features          # build/refresh the feature table first
    python -m nhl.model             # writes reports/model_report.md

Regular-season games only. Three questions:

1. Screen: which single input is related to which outcome? One regression per (input, outcome)
   pair, with p-values corrected for the number of tests (Benjamini-Hochberg false discovery
   rate). "Under" counts are left out: for a fixed n, under = n - over, so they carry exactly the
   same information with the sign flipped.
2. Recency: for each window n = 1..5, does the block of rolling over/under inputs improve a model
   that already knows home ice, rest and travel? (likelihood-ratio test, same rows for every n)
3. Out of sample: fit on earlier seasons, predict the current season, and compare log loss (or
   mean absolute error) with simply predicting the base rate.

Team-level outcomes use two rows per game with standard errors clustered by game (the two rows of
a game are not independent). Game-level outcomes (totals, home win) use one row per game.
"""
import argparse
import datetime as dt
import os
import warnings

import numpy as np
import pandas as pd
import statsmodels.api as sm
from scipy.stats import chi2
from statsmodels.stats.multitest import multipletests

from .db import DEFAULT_DB, connect
from .features import GAME_LINES, TEAM_LINES, WINDOWS, tag

warnings.filterwarnings("ignore")

TEAM_TARGETS = {f"team_over_{tag(x)}": "binary" for x in TEAM_LINES} | {"goals_for": "count"}
GAME_TARGETS = ({f"game_over_{tag(x)}": "binary" for x in GAME_LINES}
                | {"total_goals": "count", "win": "binary"})
SCHEDULE = ["rest_days", "back_to_back", "travel_k", "opp_rest_days", "opp_back_to_back", "opp_travel_k"]


def rolling(n, prefix=""):
    """Rolling 'over' inputs for window n, as rates (count / n) so effects compare across n."""
    return ([f"{prefix}l{n}_team_over_{tag(x)}" for x in TEAM_LINES]
            + [f"{prefix}l{n}_game_over_{tag(x)}" for x in GAME_LINES])


def averages(n, prefix=""):
    """Goals for / against per game over the last n games (already per-game, not divided again)."""
    return [f"{prefix}l{n}_gf_per_game", f"{prefix}l{n}_ga_per_game"]


BLOCKS = {  # the three versions of the last-n inputs compared for every window
    "counts": lambda n: rolling(n) + rolling(n, "opp_"),
    "averages": lambda n: averages(n) + averages(n, "opp_"),
    "both": lambda n: rolling(n) + rolling(n, "opp_") + averages(n) + averages(n, "opp_"),
}


def load(con, upcoming=False):
    """Final games (default), or games not yet played from today on (US Eastern) for predictions."""
    where = ("win IS NULL AND game_date >= date('now', '-5 hours')" if upcoming
             else "win IS NOT NULL")
    df = pd.read_sql(f"SELECT * FROM model_team_games WHERE {where}", con)
    for p in ("", "opp_"):
        df[p + "travel_k"] = df[p + "travel_miles"] / 1000.0
        df[p + "rest_days"] = df[p + "rest_days"].clip(upper=4)   # long breaks (all-star etc.) capped
        for n in WINDOWS:
            for c in rolling(n, p):
                df[c] = df[c] / n
    # common sample: both teams have rest info and a full 5-game window
    need = ["rest_days", "opp_rest_days", "l5_team_over_2_5", "opp_l5_team_over_2_5"]
    return df.dropna(subset=need).reset_index(drop=True)


def require_history(con, usable, need_moneypuck=False, seasons_back=3):
    """Stop with a clear fix-it message unless `usable` (final games with complete inputs) spans at
    least two seasons: models train on earlier seasons and are checked on the current one."""
    found = sorted(int(x) for x in pd.unique(usable["season"])) if len(usable) else []
    if len(found) >= 2:
        return
    cur = con.execute("SELECT MAX(season) FROM games WHERE game_type = 2").fetchone()[0]
    if cur is None:
        raise SystemExit("No games loaded yet. Run: python3 -m nhl.ingest backfill --season 20262027")
    start = cur // 10000
    lines, fixes = [], []
    for y in range(start - seasons_back, start + 1):
        sid = y * 10000 + y + 1
        n_games = con.execute("SELECT COUNT(*) FROM games WHERE season=? AND game_type=2 AND "
                              "game_state IN ('OFF','FINAL')", (sid,)).fetchone()[0]
        n_mp = con.execute("SELECT COUNT(*) FROM mp_team_games WHERE season=? AND situation='all'",
                           (y,)).fetchone()[0]
        n_feat = con.execute("SELECT COUNT(*) FROM model_games WHERE season=? AND win IS NOT NULL",
                             (sid,)).fetchone()[0]
        n_use = int((usable["season"] == sid).sum()) if len(usable) else 0
        lines.append(f"  {y}-{str(y + 1)[2:]}: {n_games} final games, {n_mp} MoneyPuck team-games, "
                     f"{n_feat} in feature table, {n_use} usable")
        if n_games < 100 and y < start:
            fixes.append(f"python3 -m nhl.ingest backfill --season {sid} --no-details")
        elif need_moneypuck and n_mp == 0:
            fixes.append(f"python3 -m nhl.ingest moneypuck --since {y}")
    fixes = list(dict.fromkeys(fixes))
    if any("moneypuck" in f for f in fixes):   # one MoneyPuck load covers every season after it
        first = min(int(f.split()[-1]) for f in fixes if "moneypuck" in f)
        fixes = [f for f in fixes if "moneypuck" not in f] + [f"python3 -m nhl.ingest moneypuck --since {first}"]
    fixes.append("python3 -m nhl.features")
    raise SystemExit(
        "Not enough history to train on: models learn from earlier seasons and are checked on the "
        f"current one, but usable games were found only in {found or 'no season'}.\n"
        + "\n".join(lines) + "\n\nTo fix, run these from the project folder, then try again:\n  "
        + "\n  ".join(fixes))


def fit(df, y, xs, kind, cluster=None):
    X = sm.add_constant(df[xs].astype(float), has_constant="add")
    fam = sm.families.Binomial() if kind == "binary" else sm.families.Poisson()
    kw = {"cov_type": "cluster", "cov_kwds": {"groups": df[cluster]}} if cluster else {}
    return sm.GLM(df[y].astype(float), X, family=fam).fit(**kw)


def label(feature, level):
    """Readable name: at game level the row's team is the home team and opp_ is the away team."""
    if level == "game":
        return feature.replace("opp_", "away: ", 1) if feature.startswith("opp_") else "home: " + feature
    return feature.replace("opp_", "opponent: ", 1) if feature.startswith("opp_") else feature


# ---------------------------------------------------------------- 1. screen

def screen(team, game):
    rows = []
    feats = SCHEDULE + [c for n in WINDOWS for p in ("", "opp_") for c in rolling(n, p) + averages(n, p)]
    for level, data, targets, cluster in (("team", team, TEAM_TARGETS, "game_id"),
                                          ("game", game, GAME_TARGETS, None)):
        for y, kind in targets.items():
            for f in feats:
                xs = [f] + (["is_home"] if level == "team" else [])
                m = fit(data, y, xs, kind, cluster)
                rows.append({"level": level, "outcome": y, "input": f, "label": label(f, level),
                             "coef": m.params[f], "p": m.pvalues[f]})
        if level == "team":  # home ice itself, for reference
            for y, kind in targets.items():
                m = fit(data, y, ["is_home"], kind, cluster)
                rows.append({"level": level, "outcome": y, "input": "is_home", "label": "is_home",
                             "coef": m.params["is_home"], "p": m.pvalues["is_home"]})
    s = pd.DataFrame(rows)
    s["q"] = multipletests(s["p"], method="fdr_bh")[1]
    return s.sort_values("p").reset_index(drop=True)


# ---------------------------------------------------------------- 2 + 3. recency and out of sample

def log_loss(y, p):
    p = np.clip(p, 1e-9, 1 - 1e-9)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def block_p(full, reduced, names, clustered):
    """Joint test that the `names` coefficients are all zero. Clustered team-level fits use a
    Wald test (the two rows of a game are correlated); game-level fits use a likelihood ratio."""
    if clustered:
        idx = list(full.params.index)
        R = np.zeros((len(names), len(idx)))
        for i, nm in enumerate(names):
            R[i, idx.index(nm)] = 1
        return float(full.wald_test(R, scalar=True).pvalue)
    return float(chi2.sf(2 * (full.llf - reduced.llf), len(names)))


def oos_score(model, test, y, xs, kind):
    pred = model.predict(sm.add_constant(test[xs].astype(float), has_constant="add"))
    return log_loss(test[y], pred) if kind == "binary" else float(np.mean(np.abs(test[y] - pred)))


def recency(team, game, test_season):
    """For each outcome and window n: does each version of the last-n block improve on home + rest
    + travel, do the goal averages add anything beyond the over/under counts, and how does each
    version score on the held-out season?"""
    out = []
    for level, data, targets, cluster in (("team", team, TEAM_TARGETS, "game_id"),
                                          ("game", game, GAME_TARGETS, None)):
        base_x = SCHEDULE + (["is_home"] if level == "team" else [])
        train, test = data[data.season < test_season], data[data.season == test_season]
        for y, kind in targets.items():
            m0 = fit(data, y, base_x, kind, cluster)
            naive = (log_loss(test[y], np.full(len(test), train[y].mean())) if kind == "binary"
                     else float(np.mean(np.abs(test[y] - train[y].mean()))))
            sched = oos_score(fit(train, y, base_x, kind), test, y, base_x, kind)
            for n in WINDOWS:
                row = {"level": level, "outcome": y, "metric": "log loss" if kind == "binary" else "MAE",
                       "n": n, "oos_naive": naive, "oos_schedule": sched}
                fits = {}
                for name, cols in BLOCKS.items():
                    xs = base_x + cols(n)
                    fits[name] = fit(data, y, xs, kind, cluster)
                    row[f"p_{name}"] = block_p(fits[name], m0, cols(n), cluster is not None)
                    row[f"r2_{name}"] = 1 - fits[name].llf / fits[name].llnull
                    row[f"oos_{name}"] = oos_score(fit(train, y, xs, kind), test, y, xs, kind)
                # do the averages add anything once the counts are in?
                row["p_avg_beyond_counts"] = block_p(fits["both"], fits["counts"],
                                                     BLOCKS["averages"](n), cluster is not None)
                out.append(row)
    return pd.DataFrame(out)


def schedule_effects(team, game):
    """Full multivariable schedule model for the main outcomes, for the coefficient table."""
    out = []
    for level, data, y, kind, cluster in (("team", team, "goals_for", "count", "game_id"),
                                          ("team", team, "team_over_2_5", "binary", "game_id"),
                                          ("game", game, "win", "binary", None),
                                          ("game", game, "total_goals", "count", None)):
        xs = SCHEDULE + (["is_home"] if level == "team" else [])
        m = fit(data, y, xs, kind, cluster)
        ci = m.conf_int()
        for f in xs:
            out.append({"outcome": y, "input": label(f, level), "effect": np.exp(m.params[f]),
                        "lo": np.exp(ci.loc[f, 0]), "hi": np.exp(ci.loc[f, 1]), "p": m.pvalues[f],
                        "kind": kind})
    return pd.DataFrame(out)


# ---------------------------------------------------------------- report

def fmt_p(p):
    return "<0.001" if p < 0.001 else f"{p:.3f}"


def table(df, cols, heads):
    lines = ["| " + " | ".join(heads) + " |", "|" + "|".join("---" for _ in heads) + "|"]
    for _, r in df.iterrows():
        lines.append("| " + " | ".join(str(c(r)) if callable(c) else str(r[c]) for c in cols) + " |")
    return "\n".join(lines)


def report(con, out_path):
    df = load(con)
    require_history(con, df)
    team = df
    game = df[df.is_home == 1].reset_index(drop=True)
    seasons = sorted(df.season.unique())
    test_season = seasons[-1]
    scr = screen(team, game)
    rec = recency(team, game, test_season)
    sch = schedule_effects(team, game)

    n_tests, n_sig = len(scr), int((scr.q < 0.05).sum())
    md = [f"# NHL game model report",
          f"_Generated {dt.datetime.now():%Y-%m-%d %H:%M} from `model_team_games`._", "",
          "## Data",
          f"- Regular-season games: **{len(game):,}** ({len(team):,} team-game rows) from seasons "
          f"{', '.join(str(s)[:4] + '-' + str(s)[6:] for s in seasons)}.",
          "- Rows where either team lacks a previous game or a full 5-game window are dropped (each "
          "team's first 5 games of a season), so every window n is compared on the same games.",
          f"- Out-of-sample check: models are fit on earlier seasons and tested on "
          f"{str(test_season)[:4]}-{str(test_season)[6:]} ({int((game.season == test_season).sum())} games so far).",
          "- Base rates: " + ", ".join(f"{k} {v:.1%}" for k, v in {
              "home win": game.win.mean(), "team over 2.5": team.team_over_2_5.mean(),
              "game over 5.5": game.game_over_5_5.mean(), "game over 6.5": game.game_over_6_5.mean()}.items()), "",
          "## 1. Single-input screen",
          f"{n_tests} tests (each input × each outcome). With that many tests, about {n_tests // 20} would "
          f"pass p < 0.05 by chance alone, so significance is judged by the **q-value** (false discovery "
          f"rate). **{n_sig}** tests have q < 0.05.", ""]
    top = scr.head(25)
    md.append(table(top, ["outcome", "label",
                          lambda r: f"{'+' if r.coef > 0 else '−'}",
                          lambda r: fmt_p(r.p), lambda r: f"{r.q:.3f}"],
                    ["outcome", "input", "direction", "p", "q (FDR)"]))
    md += ["", "_Rolling inputs are rates (count ÷ n). Team-level tests control for home ice._", "",
           "## 2. Schedule effects (multivariable)",
           "Multiplicative effects: for goals, the factor on expected goals; for win / over 2.5, the "
           "odds ratio. 1.00 = no effect.", ""]
    for y in sch.outcome.unique():
        s = sch[sch.outcome == y]
        md += [f"**{y}**", "", table(s, ["input", lambda r: f"{r.effect:.3f}",
                                           lambda r: f"{r.lo:.3f}–{r.hi:.3f}", lambda r: fmt_p(r.p)],
                                     ["input", "effect", "95% CI", "p"]), ""]
    md += ["## 3. Recency: what do the last-n inputs add?",
           "Every model already has home ice, rest and travel. Three versions of the last-n block "
           "(both teams) are compared for each window:",
           "- **counts**: the over/under counts (all team and game lines)",
           "- **averages**: goals for and against per game",
           "- **both**: counts + averages", "",
           "`p` columns are joint tests of each block; `avg | counts` tests whether the averages add "
           "anything once the counts are in. Out-of-sample columns score the held-out season (lower is "
           "better); **bold** marks the best of the five for that row.", ""]
    for y in rec.outcome.unique():
        r = rec[rec.outcome == y]
        md += [f"**{y}** ({r.metric.iloc[0]})", ""]
        def best(row, col):
            cands = ["oos_naive", "oos_schedule", "oos_counts", "oos_averages", "oos_both"]
            v = f"{row[col]:.4f}"
            return f"**{v}**" if row[col] == min(row[c] for c in cands) else v
        md.append(table(r, ["n", lambda x: fmt_p(x.p_counts), lambda x: fmt_p(x.p_averages),
                            lambda x: fmt_p(x.p_both), lambda x: fmt_p(x.p_avg_beyond_counts),
                            lambda x: best(x, "oos_naive"), lambda x: best(x, "oos_schedule"),
                            lambda x: best(x, "oos_counts"), lambda x: best(x, "oos_averages"),
                            lambda x: best(x, "oos_both")],
                        ["n", "p counts", "p averages", "p both", "p avg \\| counts", "OOS base rate",
                         "OOS schedule", "OOS + counts", "OOS + averages", "OOS + both"]))
        md.append("")
    md.append("")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w") as f:
        f.write("\n".join(md) + "\n")
    scr.to_csv(out_path.replace(".md", "_screen.csv"), index=False)
    rec.to_csv(out_path.replace(".md", "_recency.csv"), index=False)
    return scr, rec, sch, game, team


def main(argv=None):
    ap = argparse.ArgumentParser(prog="nhl.model")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "reports", "model_report.md"))
    a = ap.parse_args(argv)
    con = connect(a.db)
    scr, rec, sch, game, team = report(con, os.path.abspath(a.out))
    print(f"{len(game)} games; {int((scr.q < 0.05).sum())}/{len(scr)} screen tests significant at FDR 5%")
    print(f"report: {os.path.abspath(a.out)}")


if __name__ == "__main__":
    main()
