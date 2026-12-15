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


def load(con):
    df = pd.read_sql("SELECT * FROM model_team_games WHERE win IS NOT NULL", con)
    for p in ("", "opp_"):
        df[p + "travel_k"] = df[p + "travel_miles"] / 1000.0
        df[p + "rest_days"] = df[p + "rest_days"].clip(upper=4)   # long breaks (all-star etc.) capped
        for n in WINDOWS:
            for c in rolling(n, p):
                df[c] = df[c] / n
    # common sample: both teams have rest info and a full 5-game window
    need = ["rest_days", "opp_rest_days", "l5_team_over_2_5", "opp_l5_team_over_2_5"]
    return df.dropna(subset=need).reset_index(drop=True)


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
    feats = SCHEDULE + [c for n in WINDOWS for p in ("", "opp_") for c in rolling(n, p)]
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


def recency(team, game, test_season):
    out = []
    for level, data, targets, cluster in (("team", team, TEAM_TARGETS, "game_id"),
                                          ("game", game, GAME_TARGETS, None)):
        base_x = SCHEDULE + (["is_home"] if level == "team" else [])
        train, test = data[data.season < test_season], data[data.season == test_season]
        for y, kind in targets.items():
            m0_full = fit(data, y, base_x, kind, cluster)
            m0 = fit(train, y, base_x, kind)
            Xt0 = sm.add_constant(test[base_x].astype(float), has_constant="add")
            if kind == "binary":
                naive = log_loss(test[y], np.full(len(test), train[y].mean()))
                sched = log_loss(test[y], m0.predict(Xt0))
            else:
                naive = float(np.mean(np.abs(test[y] - train[y].mean())))
                sched = float(np.mean(np.abs(test[y] - m0.predict(Xt0))))
            for n in WINDOWS:
                xs = base_x + rolling(n) + rolling(n, "opp_")
                m1_full = fit(data, y, xs, kind, cluster)
                # likelihood-ratio test of the rolling block (nested models, same rows)
                lr = 2 * (m1_full.llf - m0_full.llf)
                k = len(xs) - len(base_x)
                from scipy.stats import chi2
                p_lr = float(chi2.sf(lr, k))
                if level == "team":
                    # rows within a game are correlated: a Wald test with clustered SEs is the safer check
                    names = rolling(n) + rolling(n, "opp_")
                    R = np.zeros((k, len(m1_full.params)))
                    for i, nm in enumerate(names):
                        R[i, list(m1_full.params.index).index(nm)] = 1
                    p_lr = float(m1_full.wald_test(R, scalar=True).pvalue)
                m1 = fit(train, y, xs, kind)
                Xt1 = sm.add_constant(test[xs].astype(float), has_constant="add")
                if kind == "binary":
                    roll = log_loss(test[y], m1.predict(Xt1))
                else:
                    roll = float(np.mean(np.abs(test[y] - m1.predict(Xt1))))
                out.append({"level": level, "outcome": y, "metric": "log loss" if kind == "binary" else "MAE",
                            "n": n, "p_rolling_block": p_lr,
                            "pseudo_r2": 1 - m1_full.llf / m1_full.llnull,
                            "oos_naive": naive, "oos_schedule": sched, "oos_with_rolling": roll})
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
    md += ["## 3. Recency: does the last-n-games block add anything?",
           "Each model already has home ice, rest and travel; the test is whether the rolling "
           "over/under block (both teams, all lines) adds information. `p` is the joint test of the "
           "block; out-of-sample columns are on the held-out season (lower is better).", ""]
    md.append(table(rec, ["outcome", "n", lambda r: fmt_p(r.p_rolling_block), lambda r: f"{r.pseudo_r2:.4f}",
                          "metric", lambda r: f"{r.oos_naive:.4f}", lambda r: f"{r.oos_schedule:.4f}",
                          lambda r: f"{r.oos_with_rolling:.4f}"],
                    ["outcome", "n", "p (block)", "pseudo R²", "metric", "base rate", "schedule only",
                     "schedule + last n"]))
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
