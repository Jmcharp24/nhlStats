-- Model predictions for the next :days days (run python -m nhl.predict to update)
-- daily
-- param: days=2
SELECT game_date, time(start_utc, '-5 hours') AS et, away || ' @ ' || home AS matchup,
       CASE WHEN p_home_win >= 0.5 THEN home ELSE away END AS pick,
       ROUND(100 * MAX(p_home_win, 1 - p_home_win)) AS pick_pct,
       away_xg, home_xg, exp_total,
       ROUND(100 * p_over_5_5) AS o55_pct, ROUND(100 * p_over_6_5) AS o65_pct,
       ROUND(100 * p_away_over_2_5) AS away_o25_pct, ROUND(100 * p_home_over_2_5) AS home_o25_pct,
       matchup_type AS type, type_description,
       ROUND(100 * type_home_win_hist) AS type_home_win_pct
FROM predictions
WHERE game_date < date('now', '-5 hours', '+' || :days || ' days')
ORDER BY game_date, start_utc;
