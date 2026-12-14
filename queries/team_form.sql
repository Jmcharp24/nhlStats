-- Team form over each team's last :n games: results, goals, and MoneyPuck 5v5 xG/Corsi/PDO
-- daily
-- param: n=10
WITH recent AS (
  SELECT m.*, ROW_NUMBER() OVER (PARTITION BY team_abbrev ORDER BY game_date DESC) AS rn
  FROM mp_team_games m
  WHERE situation = 'all' AND season = (SELECT MAX(season) FROM mp_team_games)
), r5 AS (
  SELECT m.* FROM mp_team_games m
  JOIN recent r ON r.game_id = m.game_id AND r.team_abbrev = m.team_abbrev
  WHERE r.rn <= :n AND m.situation = '5on5'
)
SELECT r.team_abbrev AS team, COUNT(*) AS gp,
       SUM(r.goals_for > r.goals_against) AS w,
       SUM(r.goals_for) AS gf, SUM(r.goals_against) AS ga,
       ROUND(SUM(r.xg_for), 1) AS xgf, ROUND(SUM(r.xg_against), 1) AS xga,
       ROUND(100.0 * (SELECT SUM(xg_for) / SUM(xg_for + xg_against) FROM r5 WHERE r5.team_abbrev = r.team_abbrev), 1) AS xg_pct_5v5,
       ROUND(100.0 * (SELECT 1.0*SUM(shot_att_for) / SUM(shot_att_for + shot_att_against) FROM r5 WHERE r5.team_abbrev = r.team_abbrev), 1) AS cf_pct_5v5,
       ROUND(1000 * (SELECT 1.0*SUM(goals_for)/SUM(sog_for) + 1 - 1.0*SUM(goals_against)/SUM(sog_against) FROM r5 WHERE r5.team_abbrev = r.team_abbrev)) AS pdo_5v5
FROM recent r
WHERE r.rn <= :n
GROUP BY r.team_abbrev
ORDER BY xg_pct_5v5 DESC;
