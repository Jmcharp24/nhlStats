-- Top skaters by points over the last :days days
-- daily
-- param: days=14
-- param: top=20
SELECT p.first_name || ' ' || p.last_name AS player, s.team_abbrev AS team, s.position AS pos,
       COUNT(*) AS gp, SUM(s.goals) AS g, SUM(s.assists) AS a, SUM(s.points) AS pts,
       SUM(s.sog) AS sog, ROUND(SUM(s.toi_sec) / 60.0 / COUNT(*), 1) AS toi_pg
FROM skater_game_stats s
JOIN games g USING (game_id)
LEFT JOIN players p USING (player_id)
WHERE g.game_date >= date('now','-5 hours', '-' || :days || ' days')
GROUP BY s.player_id
ORDER BY pts DESC, g DESC
LIMIT :top;
