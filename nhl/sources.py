"""Thin HTTP clients for each data source. Stdlib only."""
import csv
import io
import json
import time
import urllib.request

UA = "nhl-data-pipeline/0.1"
NHL_WEB = "https://api-web.nhle.com/v1"
NHL_STATS = "https://api.nhle.com/stats/rest/en"
MONEYPUCK_GAMES = "https://moneypuck.com/moneypuck/playerData/careers/gameByGame/all_teams.csv"

_MIN_INTERVAL = 0.25  # seconds between NHL requests; be polite, the API is unofficial
_last = 0.0


def _get(url: str, timeout: int = 30, retries: int = 4) -> bytes:
    global _last
    for attempt in range(retries):
        wait = _MIN_INTERVAL - (time.monotonic() - _last)
        if wait > 0:
            time.sleep(wait)
        _last = time.monotonic()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:  # follows redirects
                return r.read()
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(2 ** attempt)


def nhl(path: str) -> dict:
    return json.loads(_get(f"{NHL_WEB}/{path.lstrip('/')}"))


def schedule_week(date: str) -> dict:   # date YYYY-MM-DD or "now"
    return nhl(f"schedule/{date}")


def boxscore(game_id: int) -> dict:
    return nhl(f"gamecenter/{game_id}/boxscore")


def play_by_play(game_id: int) -> dict:
    return nhl(f"gamecenter/{game_id}/play-by-play")


def standings(date: str = "now") -> dict:
    return nhl(f"standings/{date}")


def standings_seasons() -> list:
    return nhl("standings-season")["seasons"]


def moneypuck_team_games(min_season: int):
    """Stream MoneyPuck's all-teams game-by-game CSV (large, all seasons since 2008),
    yielding rows with season >= min_season (MoneyPuck season = start year, e.g. 2026)."""
    req = urllib.request.Request(MONEYPUCK_GAMES, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=300) as r:
        reader = csv.DictReader(io.TextIOWrapper(r, encoding="utf-8"))
        for row in reader:
            if int(row["season"]) >= min_season:
                yield row
