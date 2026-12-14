-- Goalie form over the last :days days (min :min_gp starts)
-- daily
-- param: days=21
-- param: min_gp=3
SELECT p.first_name || ' ' || p.last_name AS goalie, gg.team_abbrev AS team,
       COUNT(*) AS gp, SUM(gg.starter) AS gs,
       SUM(gg.decision='W') || '-' || SUM(gg.decision='L') || '-' || SUM(gg.decision='O') AS rec,
       ROUND(1.0 * SUM(gg.saves) / NULLIF(SUM(gg.shots_against),0), 3) AS sv_pct,
       ROUND(60.0 * SUM(gg.goals_against) / (SUM(gg.toi_sec) / 60.0), 2) AS gaa
FROM goalie_game_stats gg
JOIN games g USING (game_id)
LEFT JOIN players p USING (player_id)
WHERE g.game_date >= date('now','-5 hours', '-' || :days || ' days')
GROUP BY gg.player_id
HAVING SUM(gg.starter) >= :min_gp
ORDER BY sv_pct DESC;
