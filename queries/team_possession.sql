-- Team possession this season: Corsi, Fenwick, xG and PDO (sums, not per-game averages)
-- param: situation=5on5
SELECT team_abbrev AS team, COUNT(*) AS gp,
       ROUND(100.0 * SUM(shot_att_for) / SUM(shot_att_for + shot_att_against), 1) AS cf_pct,
       ROUND(100.0 * SUM(score_adjusted_shots_attempts_for)
             / SUM(score_adjusted_shots_attempts_for + score_adjusted_shots_attempts_against), 1) AS cf_pct_adj,
       ROUND(100.0 * SUM(fenwick_for) / SUM(fenwick_for + fenwick_against), 1) AS ff_pct,
       ROUND(100.0 * SUM(xg_for) / SUM(xg_for + xg_against), 1) AS xg_pct,
       ROUND(100.0 * SUM(goals_for) / SUM(goals_for + goals_against), 1) AS gf_pct,
       ROUND(100.0 * SUM(goals_for) / SUM(sog_for), 1) AS sh_pct,
       ROUND(100.0 - 100.0 * SUM(goals_against) / SUM(sog_against), 1) AS sv_pct,
       ROUND(1000.0 * SUM(goals_for) / SUM(sog_for) + 1000 - 1000.0 * SUM(goals_against) / SUM(sog_against)) AS pdo
FROM mp_team_games
WHERE situation = :situation AND season = (SELECT MAX(season) FROM mp_team_games)
GROUP BY team_abbrev
ORDER BY xg_pct DESC;
