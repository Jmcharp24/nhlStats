-- Today's games with the model inputs: rest, back-to-backs, travel and last-5 scoring form
-- daily
SELECT a.game_date, a.opp AS away, a.team AS home,
       a.opp_rest_days AS away_rest, a.rest_days AS home_rest,
       CASE WHEN a.opp_back_to_back = 1 THEN 'away' ELSE '' END ||
       CASE WHEN a.back_to_back = 1 THEN ' home' ELSE '' END AS back_to_back,
       ROUND(a.opp_travel_miles) AS away_miles, ROUND(a.travel_miles) AS home_miles,
       a.opp_l5_team_over_2_5 AS away_l5_over_2_5, a.l5_team_over_2_5 AS home_l5_over_2_5,
       a.opp_l5_game_over_6_5 AS away_l5_games_over_6_5, a.l5_game_over_6_5 AS home_l5_games_over_6_5
FROM model_games a
WHERE a.game_date = date('now', '-5 hours')
ORDER BY a.game_id;
