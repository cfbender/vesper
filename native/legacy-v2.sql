BEGIN;
CREATE TABLE IF NOT EXISTS sample_hours (
    check_id TEXT NOT NULL,
    hour TEXT NOT NULL,
    passes INTEGER NOT NULL,
    failures INTEGER NOT NULL,
    latency_count INTEGER NOT NULL,
    latency_sum INTEGER NOT NULL,
    latency_min INTEGER,
    latency_max INTEGER,
    PRIMARY KEY (check_id, hour)
);
INSERT OR IGNORE INTO sample_hours
SELECT check_id, substr(at, 1, 13) || ':00:00.000Z',
    SUM(healthy), SUM(1 - healthy),
    SUM(timed), SUM(CASE WHEN timed THEN latency_ms ELSE 0 END),
    MIN(CASE WHEN timed THEN latency_ms END), MAX(CASE WHEN timed THEN latency_ms END)
FROM (SELECT *, healthy AND message <> 'Healthy heartbeat received' AS timed FROM samples)
GROUP BY 1, 2;
CREATE TABLE IF NOT EXISTS check_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id TEXT NOT NULL,
    at TEXT NOT NULL,
    state TEXT NOT NULL,
    message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS check_events_check ON check_events (check_id, id);
PRAGMA user_version = 2;
COMMIT;
