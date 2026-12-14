"""Local query workbench: browse, edit, save and run SQL against the NHL database in a browser.

    python -m nhl.web               # http://127.0.0.1:8050
    python -m nhl.web --port 9000 --open

Queries run on a read-only connection, so nothing typed in the UI can change the data. Saved
queries are the same queries/*.sql files that `python -m nhl.query` uses.
"""
import argparse
import json
import os
import re
import sqlite3
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote

from .db import DEFAULT_DB, connect
from .query import QDIR, _num, defaults, saved

STATIC = os.path.join(os.path.dirname(__file__), "static")
MAX_ROWS = 5000
TIMEOUT_S = 15
NAME_RE = re.compile(r"^[a-z0-9_]{1,64}$")
PARAM_RE = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")


def strip_sql_noise(sql):
    """Drop comments and string literals so we only find real :params."""
    sql = re.sub(r"--[^\n]*", "", sql)
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


def params_in(sql):
    seen = []
    for p in PARAM_RE.findall(strip_sql_noise(sql)):
        if p not in seen:
            seen.append(p)
    return seen


def split_header(text):
    """A saved file is: '-- description', optional '-- daily', '-- param: k=v' lines, then SQL."""
    lines = text.splitlines()
    desc = lines[0][2:].strip() if lines and lines[0].startswith("--") else ""
    i = 1 if desc else 0
    while i < len(lines) and (lines[i].strip() == "-- daily" or lines[i].startswith("-- param:")):
        i += 1
    return desc, "\n".join(lines[i:]).strip()


def describe(name, text):
    desc, body = split_header(text)
    d = defaults(text)
    return {"name": name, "description": desc, "daily": "-- daily" in text, "sql": body,
            "params": [{"name": p, "default": d.get(p, "")} for p in params_in(body)]}


def compose(description, daily, params, body):
    head = [f"-- {description.strip() or 'Untitled query'}"]
    if daily:
        head.append("-- daily")
    head += [f"-- param: {k}={v}" for k, v in params.items() if k in params_in(body) and str(v) != ""]
    return "\n".join(head) + "\n" + body.strip() + "\n"


class Handler(BaseHTTPRequestHandler):
    db_path = DEFAULT_DB

    # ------------------------------------------------------------ plumbing
    def log_message(self, fmt, *args):
        pass

    def send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def ro(self):
        con = sqlite3.connect(f"file:{os.path.abspath(self.db_path)}?mode=ro", uri=True, timeout=30)
        deadline = time.monotonic() + TIMEOUT_S
        con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
        return con

    # ------------------------------------------------------------ routes
    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            with open(os.path.join(STATIC, "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if path == "/api/queries":
            return self.send(200, [describe(n, v[0]) for n, v in saved().items()])
        if path == "/api/schema":
            con = self.ro()
            tables = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            out = [{"table": t, "columns": [{"name": c[1], "type": c[2]}
                                            for c in con.execute(f'PRAGMA table_info("{t}")')]}
                   for t in tables]
            return self.send(200, out)
        if path == "/api/status":
            con = self.ro()
            last = con.execute("SELECT run_at, job, detail FROM ingest_log ORDER BY run_at DESC LIMIT 1").fetchone()
            games = con.execute("SELECT COUNT(*), MAX(game_date) FROM games WHERE game_state IN ('OFF','FINAL')").fetchone()
            live = con.execute("SELECT COUNT(*) FROM games WHERE game_state IN ('LIVE','CRIT')").fetchone()[0]
            return self.send(200, {"last_run": last, "final_games": games[0], "latest_game": games[1], "live": live})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/run":
            b = self.body()
            sql = (b.get("sql") or "").strip()
            if not sql:
                return self.send(400, {"error": "empty query"})
            given = b.get("params") or {}
            binds = {p: _num(str(given.get(p, ""))) for p in params_in(sql)}
            t0 = time.monotonic()
            try:
                con = self.ro()
                cur = con.execute(sql, binds)
                cols = [c[0] for c in cur.description] if cur.description else []
                rows = cur.fetchmany(MAX_ROWS + 1)
            except sqlite3.OperationalError as ex:
                msg = str(ex)
                if msg == "interrupted":
                    msg = f"query took longer than {TIMEOUT_S}s and was stopped"
                if "readonly" in msg:
                    msg = "the workbench is read-only: only SELECT queries can run here"
                return self.send(400, {"error": msg})
            except (sqlite3.Error, ValueError) as ex:
                return self.send(400, {"error": str(ex)})
            return self.send(200, {"columns": cols, "rows": rows[:MAX_ROWS],
                                   "truncated": len(rows) > MAX_ROWS,
                                   "ms": round((time.monotonic() - t0) * 1000)})
        if path == "/api/queries":
            b = self.body()
            name = (b.get("name") or "").strip().lower()
            if not NAME_RE.match(name):
                return self.send(400, {"error": "name must be lowercase letters, digits or _"})
            sql = compose(b.get("description") or "", bool(b.get("daily")),
                          b.get("params") or {}, b.get("sql") or "")
            with open(os.path.join(QDIR, name + ".sql"), "w") as f:
                f.write(sql)
            return self.send(200, describe(name, sql))
        self.send(404, {"error": "not found"})

    def do_DELETE(self):
        path = urlparse(self.path).path
        if path.startswith("/api/queries/"):
            name = unquote(path.rsplit("/", 1)[1])
            fp = os.path.join(QDIR, name + ".sql")
            if not NAME_RE.match(name) or not os.path.exists(fp):
                return self.send(404, {"error": "no such query"})
            os.remove(fp)
            return self.send(200, {"deleted": name})
        self.send(404, {"error": "not found"})


def main(argv=None):
    ap = argparse.ArgumentParser(prog="nhl.web")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--port", type=int, default=8050)
    ap.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to reach it from other devices")
    ap.add_argument("--open", action="store_true", help="open a browser tab")
    a = ap.parse_args(argv)
    connect(a.db).close()  # make sure the DB and schema exist
    Handler.db_path = a.db
    url = f"http://{'127.0.0.1' if a.host == '0.0.0.0' else a.host}:{a.port}"
    print(f"NHL query workbench running at {url}  (Ctrl+C to stop)")
    if a.open:
        webbrowser.open(url)
    try:
        ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
