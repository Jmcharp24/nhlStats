-- Today's games with each side's season form (the seed for a prediction model)
-- daily
WITH ts AS (
  SELECT team_abbrev, COUNT(*) AS gp,
         ROUND(1.0 * SUM(goals_for) / COUNT(*), 2) AS gf_pg,
         ROUND(1.0 * SUM(goals_against) / COUNT(*), 2) AS ga_pg,
         ROUND(100 * SUM(xg_for) / SUM(xg_for + xg_against), 1) AS xg_pct
  FROM mp_team_games
  WHERE situation = 'all' AND season = (SELECT MAX(season) FROM mp_team_games)
  GROUP BY team_abbrev
), st AS (
  SELECT team_abbrev, points, point_pct, streak FROM standings_snapshots
  WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM standings_snapshots)
)
SELECT time(g.start_utc, '-5 hours') AS et, g.away_abbrev AS away, g.home_abbrev AS home,
       sa.points AS away_pts, sh.points AS home_pts,
       a.gf_pg AS away_gf, a.ga_pg AS away_ga, h.gf_pg AS home_gf, h.ga_pg AS home_ga,
       a.xg_pct AS away_xg_pct, h.xg_pct AS home_xg_pct, sa.streak AS away_strk, sh.streak AS home_strk
FROM games g
LEFT JOIN ts a ON a.team_abbrev = g.away_abbrev
LEFT JOIN ts h ON h.team_abbrev = g.home_abbrev
LEFT JOIN st sa ON sa.team_abbrev = g.away_abbrev
LEFT JOIN st sh ON sh.team_abbrev = g.home_abbrev
WHERE g.game_date = date('now','-5 hours') AND g.game_type IN (2,3)
ORDER BY g.start_utc;
