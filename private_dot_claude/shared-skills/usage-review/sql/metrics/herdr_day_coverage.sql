-- Share of busy days (over 100 Claude hook events) on which the herdr logger wrote a real event
-- (not only `panes`, `logger_connected` or `logger_error`). Below 1 means the logger was down. NULL with no busy day.
WITH c AS (SELECT ts::DATE AS d FROM claude_events WHERE in_window(ts) GROUP BY d HAVING count(*) > 100),
h AS (SELECT DISTINCT ts::DATE AS d FROM herdr_events WHERE in_window(ts) AND ev NOT IN ('panes', 'logger_connected', 'logger_error'))
SELECT CASE WHEN count(*) = 0 THEN NULL ELSE round(count(h.d) / count(*), 2) END AS value FROM c LEFT JOIN h USING (d);
