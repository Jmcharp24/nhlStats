-- Skaters this season: goals vs expected goals, on-ice xG% and Corsi%, game score
-- param: situation=all
-- param: min_gp=10
-- param: top=25
SELECT name AS player, team, position AS pos, games_played AS gp,
       ROUND(icetime / 60.0 / games_played, 1) AS toi_pg,
       i_f_goals AS g, ROUND(i_f_xg, 1) AS xg, ROUND(i_f_goals - i_f_xg, 1) AS g_minus_xg,
       i_f_points AS pts, i_f_shots_on_goal AS sog,
       ROUND(100 * on_ice_xg_percentage, 1) AS on_ice_xg_pct,
       ROUND(100 * on_ice_corsi_percentage, 1) AS on_ice_cf_pct,
       ROUND(100 * on_ice_fenwick_percentage, 1) AS on_ice_ff_pct,
       ROUND(game_score, 1) AS game_score
FROM mp_skater_seasons
WHERE situation = :situation AND season_type = 'regular'
  AND season = (SELECT MAX(season) FROM mp_skater_seasons)
  AND games_played >= :min_gp
ORDER BY xg DESC
LIMIT :top;
