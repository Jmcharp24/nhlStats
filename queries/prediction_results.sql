-- How past predictions did: last prediction made before puck drop vs the final result (Brier: lower is better)
WITH last_pred AS (
  SELECT h.* FROM prediction_history h
  WHERE h.predicted_at = (SELECT MAX(predicted_at) FROM prediction_history x
                          WHERE x.game_id = h.game_id
                            AND substr(x.predicted_at, 1, 19) < substr(h.start_utc, 1, 19))
), graded AS (
  SELECT p.*, (g.home_score > g.away_score) AS home_won, (g.home_score + g.away_score) AS total
  FROM last_pred p JOIN games g USING (game_id)
  WHERE g.game_state IN ('OFF', 'FINAL')
)
SELECT COUNT(*) AS games,
       ROUND(100.0 * AVG((p_home_win >= 0.5) = home_won), 1) AS pick_accuracy_pct,
       ROUND(100.0 * AVG(home_won), 1) AS home_won_pct,
       ROUND(AVG((p_home_win - home_won) * (p_home_win - home_won)), 4) AS win_brier,
       ROUND(AVG((AVG_HW.r - home_won) * (AVG_HW.r - home_won)), 4) AS win_brier_base_rate,
       ROUND(AVG((p_over_6_5 - (total > 6.5)) * (p_over_6_5 - (total > 6.5))), 4) AS o65_brier,
       ROUND(AVG((AVG_O.r - (total > 6.5)) * (AVG_O.r - (total > 6.5))), 4) AS o65_brier_base_rate,
       ROUND(AVG(ABS(exp_total - total)), 2) AS total_mae
FROM graded,
     (SELECT AVG(win) AS r FROM model_games WHERE win IS NOT NULL) AVG_HW,
     (SELECT AVG(game_over_6_5) AS r FROM model_games WHERE win IS NOT NULL) AVG_O;
