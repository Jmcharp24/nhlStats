-- Yesterday's results and today's slate (dates in US Eastern)
-- daily
SELECT game_date, away_abbrev || ' @ ' || home_abbrev AS matchup,
       CASE WHEN game_state IN ('OFF','FINAL','LIVE','CRIT')
            THEN away_score || '-' || home_score ELSE '' END AS score,
       CASE WHEN last_period_type IN ('OT','SO') THEN last_period_type ELSE '' END AS ot,
       game_state,
       CASE WHEN game_state IN ('FUT','PRE') THEN time(start_utc, '-5 hours') || ' ET' ELSE '' END AS puck_drop
FROM games
WHERE game_date BETWEEN date('now','-5 hours','-1 day') AND date('now','-5 hours')
  AND game_type IN (2,3)
ORDER BY game_date, start_utc;
