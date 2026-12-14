-- League standings from the latest daily snapshot
-- daily
SELECT league_rank AS rk, team_abbrev AS team, division AS div, games_played AS gp,
       wins AS w, losses AS l, ot_losses AS otl, points AS pts, round(point_pct,3) AS pt_pct,
       goals_for - goals_against AS gd,
       l10_wins || '-' || l10_losses || '-' || l10_ot_losses AS l10, streak
FROM standings_snapshots
WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM standings_snapshots)
ORDER BY league_rank;
