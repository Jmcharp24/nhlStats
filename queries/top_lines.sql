-- Best 5v5 forward lines or defense pairs this season by xG share (position = line or pairing)
-- param: position=line
-- param: min_minutes=60
-- param: top=25
SELECT name AS combo, team, games_played AS gp, ROUND(icetime / 60.0) AS minutes,
       ROUND(100 * xg_percentage, 1) AS xg_pct,
       ROUND(100 * corsi_percentage, 1) AS cf_pct,
       ROUND(100 * fenwick_percentage, 1) AS ff_pct,
       goals_for AS gf, goals_against AS ga,
       ROUND(xg_for, 1) AS xgf, ROUND(xg_against, 1) AS xga
FROM mp_line_seasons
WHERE situation = '5on5' AND season_type = 'regular' AND position = :position
  AND season = (SELECT MAX(season) FROM mp_line_seasons)
  AND icetime >= 60 * :min_minutes
ORDER BY xg_pct DESC
LIMIT :top;
