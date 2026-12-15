-- Goalies this season ranked by goals saved above expected (GSAx), from MoneyPuck
-- daily
-- param: min_gp=5
SELECT name AS goalie, team, games_played AS gp,
       ROUND(icetime / 60.0) AS minutes,
       ROUND(1 - 1.0 * goals / NULLIF(ongoal, 0), 3) AS sv_pct,
       ROUND(xg - goals, 1) AS gsax,
       ROUND(3600.0 * (xg - goals) / icetime, 2) AS gsax_per60,
       ROUND(high_danger_xg - high_danger_goals, 1) AS hd_gsax,
       goals AS ga, ROUND(xg, 1) AS xga
FROM mp_goalie_seasons
WHERE situation = 'all' AND season_type = 'regular'
  AND season = (SELECT MAX(season) FROM mp_goalie_seasons)
  AND games_played >= :min_gp
ORDER BY gsax DESC;
