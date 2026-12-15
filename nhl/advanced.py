"""MoneyPuck advanced stats in the game model: matchup comparisons, PCA and clustering.

    pip install -r requirements-model.txt
    python -m nhl.features           # build/refresh the feature table first
    python -m nhl.advanced           # writes reports/advanced_report.md + charts

All inputs are pre-game: each team's MoneyPuck stats season-to-date (std_*) or over its last 5
games (l5_*), from games before this one. A "matchup gap" is home minus away for the same stat.

1. Which single gap relates to which outcome (false-discovery-rate corrected).
2. Prediction: does adding advanced stats beat the best earlier model (home + rest + travel +
   last-5 goals for/against)? Compared as team levels, as gaps, as principal components and as
   cluster membership; joint tests on all seasons and out-of-sample on the current season.
3. PCA: the few independent dimensions that matchups actually vary along.
4. Clustering: k-means on those dimensions groups games into matchup types; outcome rates per
   type, with a check that the pattern holds on the held-out season.
Scaler, PCA and k-means are fit on earlier seasons only, then applied to the held-out season.
"""
import argparse
import datetime as dt
import os
import warnings

import numpy as np
import pandas as pd
import statsmodels.api as sm
from scipy.stats import chi2_contingency, kruskal
from sklearn.cluster import KMeans
from sklearn.decomposition import PCA
from sklearn.metrics import silhouette_score
from sklearn.preprocessing import StandardScaler
from statsmodels.stats.multitest import multipletests

from .db import DEFAULT_DB, connect
from .features import ADV_STATS
from .model import (GAME_TARGETS, SCHEDULE, TEAM_TARGETS, averages, block_p, fit, fmt_p, load,
                    log_loss, oos_score, require_history, table)

warnings.filterwarnings("ignore")

NAMES = {
    "xgf_pg": "xG for / game", "xga_pg": "xG against / game", "xg_pct_5v5": "5v5 xG%",
    "cf_pct_5v5": "5v5 Corsi%", "ff_pct_5v5": "5v5 Fenwick%", "sa_cf_pct_5v5": "5v5 score-adj Corsi%",
    "hd_pct_5v5": "5v5 high-danger share", "pdo_5v5": "5v5 PDO", "pp_xgf60": "PP xG / 60",
    "pk_xga60": "PK xG against / 60", "gsax_pg": "goaltending (GSAx / game)",
    "gax_pg": "finishing (G − xG / game)",
    "pace": "combined pace (both teams' xGF+xGA)", "gk_sum": "both goalies (GSAx sum)",
    "fin_sum": "both teams' finishing (sum)",
}
SUMS = ["pace", "gk_sum", "fin_sum"]

# chart palette (reference palette, light mode)
BLUE, RED, GRAY, INK, INK2, GRID = "#257de0", "#ec4647", "#efefef", "#191919", "#666666", "#e6e6e6"


def gap_cols(window):
    return [f"gap_{window}_{s}" for s in ADV_STATS]


def add_matchup_cols(df, window):
    """Gaps (team − opponent) for each stat and a few 'both teams' sums."""
    for s in ADV_STATS:
        df[f"gap_{window}_{s}"] = df[f"{window}_{s}"] - df[f"opp_{window}_{s}"]
    df[f"{window}_pace"] = (df[f"{window}_xgf_pg"] + df[f"{window}_xga_pg"]
                            + df[f"opp_{window}_xgf_pg"] + df[f"opp_{window}_xga_pg"])
    df[f"{window}_gk_sum"] = df[f"{window}_gsax_pg"] + df[f"opp_{window}_gsax_pg"]
    df[f"{window}_fin_sum"] = df[f"{window}_gax_pg"] + df[f"opp_{window}_gax_pg"]
    return df


def matchup_cols(window):
    return gap_cols(window) + [f"{window}_{s}" for s in SUMS]


def pretty(col):
    for w in ("std", "l5"):
        col = col.replace(f"gap_{w}_", "gap: ").replace(f"{w}_", "")
    key = col.replace("gap: ", "")
    return ("gap: " if col.startswith("gap: ") else "") + NAMES.get(key, key)


def prep(con, upcoming=False):
    df = load(con, upcoming=upcoming)
    for w in ("std", "l5"):
        df = add_matchup_cols(df, w)
    need = [f"{p}{w}_{s}" for p in ("", "opp_") for w in ("std", "l5") for s in ADV_STATS]
    df = df.dropna(subset=need).reset_index(drop=True)
    return df, df[df.is_home == 1].reset_index(drop=True)


# ---------------------------------------------------------------- 1. single-gap screen

def gap_screen(team, game):
    rows = []
    for level, data, targets, cluster in (("team", team, TEAM_TARGETS, "game_id"),
                                          ("game", game, GAME_TARGETS, None)):
        for y, kind in targets.items():
            for w in ("std", "l5"):
                for c in matchup_cols(w):
                    xs = [c] + (["is_home"] if level == "team" else [])
                    z = data.copy()
                    z[c] = (z[c] - z[c].mean()) / z[c].std()   # effect per 1 SD
                    m = fit(z, y, xs, kind, cluster)
                    rows.append({"outcome": y, "window": w, "input": pretty(c), "col": c,
                                 "effect_per_sd": float(np.exp(m.params[c])), "p": float(m.pvalues[c])})
    s = pd.DataFrame(rows)
    s["q"] = multipletests(s["p"], method="fdr_bh")[1]
    return s.sort_values("p").reset_index(drop=True)


# ---------------------------------------------------------------- 3 + 4. PCA and clusters

def fit_structure(game, test_season, window="std", k_range=range(2, 9), pick_from=(4, 5, 6),
                  var_target=0.8):
    cols = matchup_cols(window)
    train = game[game.season < test_season]
    scaler = StandardScaler().fit(train[cols])
    pca_full = PCA().fit(scaler.transform(train[cols]))
    n_pc = int(np.searchsorted(np.cumsum(pca_full.explained_variance_ratio_), var_target) + 1)
    pca = PCA(n_components=n_pc).fit(scaler.transform(train[cols]))
    Z_train = pca.transform(scaler.transform(train[cols]))
    # cluster on whitened components (each dimension unit variance), so the types reflect pace,
    # luck and special-teams combinations too, not only PC1 (who is better), which holds ~36% of
    # the variance and would otherwise decide every split
    spread = Z_train.std(axis=0)
    Z_train = Z_train / spread
    sil = {}
    models = {}
    rng = np.random.RandomState(7)
    sample = rng.choice(len(Z_train), size=min(3000, len(Z_train)), replace=False)
    for k in k_range:
        km = KMeans(n_clusters=k, n_init=20, random_state=7).fit(Z_train)
        models[k] = km
        sil[k] = float(silhouette_score(Z_train[sample], km.labels_[sample]))
    # k = 2 or 3 usually scores best on silhouette for continuous data, but only re-draws the
    # "who is better" line; for scenario segments take the best-separated k among pick_from
    k = max(pick_from, key=sil.get)
    # orient PC1 so + = home team better, and name types A, B, ... from strongest home edge down
    load1 = pd.Series(pca.components_[0], index=cols)
    sign = 1 if load1[f"gap_{window}_xg_pct_5v5"] >= 0 else -1
    pca.components_[0] *= sign
    s = {"cols": cols, "scaler": scaler, "pca_full": pca_full, "pca": pca, "n_pc": n_pc, "sil": sil,
         "k": k, "km": models[k], "spread": spread, "sign": sign, "rename": None}
    raw = assign(s, game, labels_only=True)
    pc1 = pca.transform(scaler.transform(game[cols]))[:, 0]
    order = np.argsort([-pc1[raw == c].mean() for c in range(k)])
    s["rename"] = {c: "ABCDEFGH"[i] for i, c in enumerate(order)}
    s["data"] = assign(s, game)
    return s


def assign(s, df, labels_only=False):
    """Principal-component scores and matchup type for any games, using the fitted structure.
    Works for upcoming games too: only pre-game inputs are used."""
    Z = s["pca"].transform(s["scaler"].transform(df[s["cols"]]))
    Zk = Z.copy()
    Zk[:, 0] *= s["sign"]                     # k-means was fit before PC1 was re-oriented
    labels = s["km"].predict(Zk / s["spread"])
    if labels_only:
        return labels
    out = df.copy()
    for i in range(s["n_pc"]):
        out[f"pc{i + 1}"] = Z[:, i]
    out["cluster"] = [s["rename"][c] for c in labels]
    return out


def cluster_profiles(s, test_season):
    d = s["data"]
    cols = s["cols"]
    z = (d[cols] - d[cols].mean()) / d[cols].std()
    prof = z.groupby(d["cluster"]).mean().T
    prof.index = [pretty(c) for c in prof.index]
    rows = []
    for c, g in d.groupby("cluster"):
        for part, gg in (("train", g[g.season < test_season]), ("test", g[g.season == test_season])):
            n = len(gg)
            def rate(col):
                p = gg[col].mean()
                return p, 1.96 * np.sqrt(p * (1 - p) / n) if n else np.nan
            hw, hw_e = rate("win")
            o65, o65_e = rate("game_over_6_5")
            ot, ot_e = rate("went_to_ot")
            rows.append({"cluster": c, "part": part, "games": n,
                         "home_win": hw, "home_win_ci": hw_e,
                         "total_goals": gg.total_goals.mean(),
                         "total_ci": 1.96 * gg.total_goals.std() / np.sqrt(n) if n > 1 else np.nan,
                         "over_6_5": o65, "over_6_5_ci": o65_e, "went_to_ot": ot, "ot_ci": ot_e,
                         "home_gf": gg.goals_for.mean(), "away_gf": gg.goals_against.mean()})
    outc = pd.DataFrame(rows)
    tests = {}
    for col, label in (("win", "home win"), ("game_over_6_5", "over 6.5"), ("went_to_ot", "went to OT")):
        tab = pd.crosstab(d["cluster"], d[col])
        tests[label] = chi2_contingency(tab)[1]
    tests["total goals"] = kruskal(*[g.total_goals for _, g in d.groupby("cluster")]).pvalue
    return prof, outc, tests


# ---------------------------------------------------------------- 2. prediction comparison

def prediction(team, game, s, test_season):
    """Same rows for every model; adds PCs and cluster dummies at game level."""
    d = s["data"]
    pcs = [f"pc{i + 1}" for i in range(s["n_pc"])]
    for k in sorted(d.cluster.unique())[1:]:
        d[f"cl_{k}"] = (d.cluster == k).astype(int)
    cl = [c for c in d.columns if c.startswith("cl_")]
    blocks_game = {
        "+ advanced levels (std)": [f"{p}std_{x}" for p in ("", "opp_") for x in ADV_STATS],
        "+ advanced gaps (std)": gap_cols("std") + [f"std_{x}" for x in SUMS],
        "+ advanced gaps (last 5)": gap_cols("l5") + [f"l5_{x}" for x in SUMS],
        f"+ {len(pcs)} principal components": pcs,
        f"+ cluster ({s['k']} types)": cl,
    }
    blocks_team = {k: v for k, v in blocks_game.items() if not k.startswith("+ cluster")
                   and "principal" not in k}
    rows = []
    for level, data, targets, cluster, blocks in (
            ("team", team, TEAM_TARGETS, "game_id", blocks_team),
            ("game", d, GAME_TARGETS, None, blocks_game)):
        base = SCHEDULE + averages(5) + averages(5, "opp_") + (["is_home"] if level == "team" else [])
        train, test = data[data.season < test_season], data[data.season == test_season]
        for y, kind in targets.items():
            m0 = fit(data, y, base, kind, cluster)
            r = {"outcome": y, "metric": "log loss" if kind == "binary" else "MAE",
                 "base rate": (log_loss(test[y], np.full(len(test), train[y].mean())) if kind == "binary"
                               else float(np.mean(np.abs(test[y] - train[y].mean())))),
                 "earlier best": oos_score(fit(train, y, base, kind), test, y, base, kind)}
            for name, cols in blocks.items():
                m1 = fit(data, y, base + cols, kind, cluster)
                r[f"p {name}"] = block_p(m1, m0, cols, cluster is not None)
                r[name] = oos_score(fit(train, y, base + cols, kind), test, y, base + cols, kind)
            rows.append(r)
    return pd.DataFrame(rows), list(blocks_game)


# ---------------------------------------------------------------- charts

def _style(ax):
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    for sp in ("left", "bottom"):
        ax.spines[sp].set_color("#bdbdbd")
    ax.tick_params(colors=INK2, labelsize=9)
    ax.grid(axis="both", color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)


def charts(s, prof, outc, out_dir):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import LinearSegmentedColormap
    plt.rcParams.update({"font.size": 10, "text.color": INK, "axes.labelcolor": INK2,
                         "figure.facecolor": "white", "axes.facecolor": "white"})
    paths = {}

    # 1. loadings heatmap (diverging, blue = +, red = −, gray midpoint)
    pca = s["pca"]
    n = min(4, s["n_pc"])
    L = pd.DataFrame(pca.components_[:n].T, index=[pretty(c) for c in s["cols"]],
                     columns=[f"PC{i + 1}\n{100 * v:.0f}% of variance" for i, v in
                              enumerate(pca.explained_variance_ratio_[:n])])
    cmap = LinearSegmentedColormap.from_list("div", [RED, GRAY, BLUE])
    fig, ax = plt.subplots(figsize=(7.2, 6.4))
    im = ax.imshow(L.values, cmap=cmap, vmin=-0.6, vmax=0.6, aspect="auto")
    ax.set_xticks(range(n), L.columns, fontsize=9)
    ax.set_yticks(range(len(L)), L.index, fontsize=9)
    ax.tick_params(length=0, colors=INK2)
    for sp in ax.spines.values():
        sp.set_visible(False)
    for i in range(len(L)):
        for j in range(n):
            v = L.values[i, j]
            if abs(v) >= 0.2:
                ax.text(j, i, f"{v:+.2f}", ha="center", va="center", fontsize=8.5, color=INK)
    ax.set_xticks(np.arange(-.5, n, 1), minor=True)
    ax.set_yticks(np.arange(-.5, len(L), 1), minor=True)
    ax.grid(which="minor", color="white", linewidth=2)
    ax.tick_params(which="minor", length=0)
    cb = fig.colorbar(im, ax=ax, fraction=0.035, pad=0.02)
    cb.outline.set_visible(False)
    cb.ax.tick_params(labelsize=8, colors=INK2)
    fig.suptitle("PCA loadings: what each component measures (|value| ≥ 0.20 labeled)",
                 x=0.01, ha="left", fontsize=10.5, color=INK)
    fig.tight_layout()
    paths["loadings"] = os.path.join(out_dir, "adv_pca_loadings.png")
    fig.savefig(paths["loadings"], dpi=200)
    plt.close(fig)

    # 2. matchup map: small multiples, one panel per cluster, highlighted over the rest
    d = s["data"]
    ks = sorted(d.cluster.unique())
    cols_n = min(3, len(ks))
    rows_n = int(np.ceil(len(ks) / cols_n))
    fig, axes = plt.subplots(rows_n, cols_n, figsize=(3.4 * cols_n, 3.2 * rows_n), sharex=True, sharey=True,
                             squeeze=False)
    for ax, k in zip(axes.flat, ks):
        rest, this = d[d.cluster != k], d[d.cluster == k]
        ax.scatter(rest.pc1, rest.pc2, s=4, color="#d4d4d4", linewidths=0)
        ax.scatter(this.pc1, this.pc2, s=6, color=BLUE, linewidths=0, alpha=0.8)
        _style(ax)
        ax.set_title(f"Type {k} · {len(this):,} games", fontsize=9.5, loc="left", color=INK)
    for ax in axes.flat[len(ks):]:
        ax.set_visible(False)
    for ax in axes[-1]:
        ax.set_xlabel("PC1 →  home team stronger", fontsize=9)
    for ax in axes[:, 0]:
        ax.set_ylabel("PC2 →  home team running hotter", fontsize=9)
    fig.suptitle("Matchup types in PCA space (each dot is a game)", x=0.01, ha="left", fontsize=10.5)
    fig.tight_layout()
    paths["map"] = os.path.join(out_dir, "adv_cluster_map.png")
    fig.savefig(paths["map"], dpi=200)
    plt.close(fig)

    # 3. outcome rates by type, with 95% CIs (training seasons) and league average line
    tr = outc[outc.part == "train"].set_index("cluster").loc[ks]
    allg = d[d.season < d.season.max()]
    panels = [("home_win", "home_win_ci", "Home win rate", allg.win.mean(), True),
              ("total_goals", "total_ci", "Total goals per game", allg.total_goals.mean(), False),
              ("over_6_5", "over_6_5_ci", "Over 6.5 rate", allg.game_over_6_5.mean(), True),
              ("went_to_ot", "ot_ci", "Went to OT / shootout", allg.went_to_ot.mean(), True)]
    fig, axes = plt.subplots(1, 4, figsize=(12, 3.3), sharey=True)
    y = np.arange(len(ks))
    for ax, (col, ci, title, avg, pct) in zip(axes, panels):
        ax.axvline(avg, color=INK2, linewidth=1, linestyle=(0, (3, 3)))
        ax.errorbar(tr[col], y, xerr=tr[ci], fmt="o", color=BLUE, ecolor=BLUE, elinewidth=2,
                    capsize=0, markersize=6, markeredgecolor="white", markeredgewidth=1.5)
        _style(ax)
        ax.grid(axis="y", visible=False)
        ax.set_title(title, fontsize=10, loc="left", color=INK)
        if pct:
            ax.xaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0, decimals=0))
        ax.text(avg, -0.75, " league avg", fontsize=8, color=INK2, va="center")
    axes[0].set_yticks(y, [f"Type {k}" for k in ks])
    axes[0].set_ylim(len(ks) - 0.5, -1.1)   # inverted: Type A on top, room above for the label
    fig.suptitle("Outcomes by matchup type, training seasons (dot = rate, bar = 95% CI)",
                 x=0.01, ha="left", fontsize=10.5)
    fig.tight_layout()
    paths["outcomes"] = os.path.join(out_dir, "adv_cluster_outcomes.png")
    fig.savefig(paths["outcomes"], dpi=200)
    plt.close(fig)
    return paths


# ---------------------------------------------------------------- report

def season_label(s):
    return f"{str(s)[:4]}-{str(s)[6:]}"


def report(con, out_path):
    team, game = prep(con)
    require_history(con, game, need_moneypuck=True)
    test_season = int(game.season.max())
    out_dir = os.path.dirname(out_path)
    os.makedirs(out_dir, exist_ok=True)

    scr = gap_screen(team, game)
    s = fit_structure(game, test_season)
    prof, outc, tests = cluster_profiles(s, test_season)
    pred, block_names = prediction(team, game, s, test_season)
    paths = charts(s, prof, outc, out_dir)

    md = ["# Advanced stats, matchups and clustering",
          f"_Generated {dt.datetime.now():%Y-%m-%d %H:%M}._", "",
          "## Data",
          f"- {len(game):,} regular-season games ({len(team):,} team-game rows), seasons "
          f"{', '.join(season_label(x) for x in sorted(game.season.unique()))}; each team's first 5 games "
          "of a season are left out so every input is available.",
          "- Inputs are MoneyPuck stats from **before** each game: season to date (`std`) or the last 5 "
          "games (`l5`). A **gap** is home minus away (team minus opponent at team level).",
          f"- Held-out season for out-of-sample checks: {season_label(test_season)} "
          f"({int((game.season == test_season).sum())} games). PCA and clusters are fit without it.", ""]

    n_sig = int((scr.q < 0.05).sum())
    md += ["## 1. Which matchup gaps matter?",
           f"{len(scr)} single-input tests; **{n_sig}** pass the false-discovery-rate cut (q < 0.05). "
           "Effect = multiplier per 1 standard deviation of the input (odds for yes/no outcomes, "
           "expected goals for counts). Top 20:", ""]
    md.append(table(scr.head(20), ["outcome", "window", "input", lambda r: f"{r.effect_per_sd:.3f}",
                                   lambda r: fmt_p(r.p), lambda r: f"{r.q:.3f}"],
                    ["outcome", "window", "input", "effect / SD", "p", "q"]))
    best = (scr[scr.q < 0.05].groupby("outcome").head(1)[["outcome", "window", "input", "effect_per_sd"]])
    md += ["", "Strongest significant input per outcome:", "",
           table(best, ["outcome", "window", "input", lambda r: f"{r.effect_per_sd:.3f}"],
                 ["outcome", "window", "input", "effect / SD"]), ""]

    md += ["## 2. Do advanced stats improve the predictions?",
           "Starting point: the best earlier model (home ice, rest, travel, both teams' last-5 goals for "
           "and against). Each column adds one block. `p` = joint test of the block on all seasons; "
           "the scores are out-of-sample on the held-out season (lower is better, **bold** = best).", ""]
    score_cols = ["base rate", "earlier best"] + block_names
    for metric in pred.metric.unique():
        sub = pred[pred.metric == metric]
        cols = ["outcome"]
        heads = ["outcome"]
        for c in score_cols:
            if c in sub and sub[c].notna().any():
                cols.append((lambda c: lambda r: ("" if pd.isna(r[c]) else
                             (f"**{r[c]:.4f}**" if r[c] == min(r[x] for x in score_cols if x in r and not pd.isna(r[x]))
                              else f"{r[c]:.4f}")))(c))
                heads.append(c)
        md += [f"**Out-of-sample {metric}**", "", table(sub, cols, heads), ""]
    pcols = [c for c in pred.columns if c.startswith("p ")]
    md += ["**Joint tests (p) for each added block**", "",
           table(pred, ["outcome"] + [(lambda c: lambda r: "" if pd.isna(r[c]) else fmt_p(r[c]))(c) for c in pcols],
                 ["outcome"] + [c[2:] for c in pcols]), "",
           "_Team-level outcomes (team over x, goals for) are tested on team rows with clustered errors; "
           "PCs and clusters are matchup-level, so they are tested on game-level outcomes only._", ""]

    ev = s["pca_full"].explained_variance_ratio_
    md += ["## 3. Dimensions of a matchup (PCA)",
           f"{len(s['cols'])} matchup inputs (12 season-to-date gaps + 3 both-team sums), standardized. "
           f"Variance explained by component: "
           + ", ".join(f"PC{i + 1} {100 * v:.0f}%" for i, v in enumerate(ev[:6]))
           + f". The first **{s['n_pc']}** components reach 80% and are used below.", "",
           f"![PCA loadings]({os.path.basename(paths['loadings'])})", ""]
    load = pd.DataFrame(s["pca"].components_.T, index=[pretty(c) for c in s["cols"]],
                        columns=[f"PC{i + 1}" for i in range(s["n_pc"])])
    for i in range(min(4, s["n_pc"])):
        col = f"PC{i + 1}"
        top = load[col].abs().sort_values(ascending=False).head(4).index
        md.append(f"- **{col}**: " + ", ".join(f"{t} ({load.loc[t, col]:+.2f})" for t in top))
    md.append("")

    k = s["k"]
    md += ["## 4. Matchup types (k-means clustering)",
           f"Silhouette score by number of clusters (higher = better separated): "
           + ", ".join(f"k={kk}: {v:.3f}" for kk, v in s["sil"].items())
           + f". Used: **k = {k}** (best of 4–6). Clustering runs on the {s['n_pc']} components rescaled "
           "to equal weight, so types differ in pace, luck and special teams as well as in who is "
           "better. Scores this low mean matchups form a continuum rather than naturally separate "
           "groups: read the types as *segments* of that continuum, not distinct species.", "",
           f"![Matchup map]({os.path.basename(paths['map'])})", "",
           "**What each type looks like** (average z-score of each input; + = above league average; "
           "gaps are home minus away):", ""]
    pr = prof.copy()
    for c in pr.columns:
        top = pr[c].abs().sort_values(ascending=False).head(3).index
        md.append(f"- **Type {c}** ({int((s['data'].cluster == c).sum()):,} games): "
                  + "; ".join(f"{t} {'high' if pr.loc[t, c] > 0 else 'low'} ({pr.loc[t, c]:+.1f} SD)"
                              for t in top))
    md.append("")
    md.append(table(pr.reset_index(), ["index"] + [(lambda c: lambda r: f"{r[c]:+.2f}")(c) for c in pr.columns],
                    ["input"] + [f"Type {c}" for c in pr.columns]))
    md += ["", f"![Outcomes by type]({os.path.basename(paths['outcomes'])})", "",
           "**Outcomes by type**: training seasons vs the held-out season (does the pattern hold?)", ""]
    o = outc.copy()
    md.append(table(o, ["cluster", "part", "games", lambda r: f"{r.home_win:.1%}",
                        lambda r: f"{r.home_gf:.2f}", lambda r: f"{r.away_gf:.2f}",
                        lambda r: f"{r.total_goals:.2f}", lambda r: f"{r.over_6_5:.1%}",
                        lambda r: f"{r.went_to_ot:.1%}"],
                    ["type", "seasons", "games", "home win", "home goals", "away goals", "total goals",
                     "over 6.5", "OT/SO"]))
    md += ["", "Do outcomes differ across types? (all seasons) "
           + ", ".join(f"{k_}: p {fmt_p(v)}" for k_, v in tests.items()), ""]

    with open(out_path, "w") as f:
        f.write("\n".join(md) + "\n")
    scr.to_csv(out_path.replace(".md", "_screen.csv"), index=False)
    pred.to_csv(out_path.replace(".md", "_prediction.csv"), index=False)
    s["data"][["game_id", "season", "game_date", "team", "opp", "cluster"]
              + [f"pc{i + 1}" for i in range(s["n_pc"])]].to_csv(
        out_path.replace(".md", "_clusters.csv"), index=False)
    return scr, s, prof, outc, tests, pred


def main(argv=None):
    ap = argparse.ArgumentParser(prog="nhl.advanced")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "reports",
                                                  "advanced_report.md"))
    a = ap.parse_args(argv)
    out = os.path.abspath(a.out)
    scr, s, prof, outc, tests, pred = report(connect(a.db), out)
    print(f"{len(s['data'])} games; {int((scr.q < 0.05).sum())}/{len(scr)} gap tests significant; "
          f"{s['n_pc']} PCs; k = {s['k']}")
    print(f"report: {out}")


if __name__ == "__main__":
    main()
