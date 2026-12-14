"""Run a saved query (queries/<name>.sql) or ad-hoc SQL and print a table.

    python -m nhl.query                       # list saved queries
    python -m nhl.query standings
    python -m nhl.query hot_players --param days=14
    python -m nhl.query --sql "select count(*) from games"
    python -m nhl.query daily                 # run every query tagged '-- daily'
    python -m nhl.query standings --csv out.csv
"""
import argparse
import csv
import glob
import os
import sys

from .db import DEFAULT_DB, connect

QDIR = os.path.join(os.path.dirname(__file__), "..", "queries")


def saved():
    out = {}
    for p in sorted(glob.glob(os.path.join(QDIR, "*.sql"))):
        text = open(p).read()
        first = text.splitlines()[0].lstrip("- ").strip() if text else ""
        out[os.path.basename(p)[:-4]] = (text, first, "-- daily" in text)
    return out


def defaults(sql):
    """Lines like '-- param: days=14' give default bind values."""
    d = {}
    for line in sql.splitlines():
        if line.strip().startswith("-- param:"):
            k, v = line.split(":", 1)[1].strip().split("=", 1)
            d[k.strip()] = v.strip()
    return d


def _num(v):
    try:
        return int(v)
    except ValueError:
        try:
            return float(v)
        except ValueError:
            return v


def _fmt(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.3f}".rstrip("0").rstrip(".")
    return str(v)


def show(rows, cols, out=sys.stdout, max_width=28):
    cells = [[_fmt(v)[:max_width]
              for v in r] for r in rows]
    w = [max([len(c)] + [len(r[i]) for r in cells]) for i, c in enumerate(cols)]
    print("  ".join(c.ljust(w[i]) for i, c in enumerate(cols)), file=out)
    print("  ".join("-" * w[i] for i in range(len(cols))), file=out)
    for r in cells:
        print("  ".join(v.rjust(w[i]) if v.replace('.', '').replace('-', '').isdigit() else v.ljust(w[i])
                        for i, v in enumerate(r)), file=out)


def run(con, sql, params, csv_path=None):
    cur = con.execute(sql, params)
    cols = [c[0] for c in cur.description]
    rows = cur.fetchall()
    if csv_path:
        with open(csv_path, "w", newline="") as f:
            wr = csv.writer(f); wr.writerow(cols); wr.writerows(rows)
        print(f"wrote {len(rows)} rows to {csv_path}")
    else:
        show(rows, cols)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="nhl.query")
    ap.add_argument("name", nargs="?")
    ap.add_argument("--sql")
    ap.add_argument("--param", action="append", default=[], help="key=value")
    ap.add_argument("--csv")
    ap.add_argument("--db", default=DEFAULT_DB)
    a = ap.parse_args(argv)
    con = connect(a.db)
    q = saved()
    if a.sql:
        return run(con, a.sql, {}, a.csv)
    if not a.name:
        for k, (_, desc, daily) in q.items():
            print(f"{k:24} {'[daily] ' if daily else ''}{desc}")
        return
    names = [k for k, v in q.items() if v[2]] if a.name == "daily" else [a.name]
    for n in names:
        sql = q[n][0]
        params = defaults(sql)
        params.update(dict(p.split("=", 1) for p in a.param))
        params = {k: _num(v) for k, v in params.items()}
        if len(names) > 1:
            print(f"\n=== {n}: {q[n][1]} ===")
        run(con, sql, params, a.csv)


if __name__ == "__main__":
    main()
