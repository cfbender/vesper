BEGIN;
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS check_state (
    check_id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    failures INTEGER NOT NULL,
    successes INTEGER NOT NULL,
    last_checked TEXT,
    latency_ms INTEGER,
    message TEXT NOT NULL,
    last_heartbeat TEXT
);
CREATE TABLE IF NOT EXISTS samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id TEXT NOT NULL,
    at TEXT NOT NULL,
    healthy INTEGER NOT NULL,
    latency_ms INTEGER NOT NULL,
    message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS samples_check ON samples (check_id, id);
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    service_id TEXT NOT NULL,
    service_name TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    resolved_at TEXT,
    resolution TEXT,
    acknowledged_at TEXT,
    correlated_with TEXT
);
CREATE INDEX IF NOT EXISTS incidents_open ON incidents (resolved_at, service_id);
CREATE TABLE IF NOT EXISTS incident_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id INTEGER NOT NULL REFERENCES incidents (id),
    at TEXT NOT NULL,
    message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS incident_events_incident ON incident_events (incident_id, id);
CREATE TABLE IF NOT EXISTS deliveries (
    incident_id INTEGER NOT NULL REFERENCES incidents (id),
    recipient TEXT NOT NULL,
    outage_sent_at TEXT,
    recovery_sent_at TEXT,
    last_reminder_at TEXT,
    PRIMARY KEY (incident_id, recipient)
);
CREATE TABLE IF NOT EXISTS telegram_channel (
    recipient TEXT PRIMARY KEY,
    retry_after_until TEXT,
    backoff_until TEXT,
    failures INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    rejected TEXT,
    rejected_revision TEXT,
    last_success_at TEXT
);
CREATE TABLE IF NOT EXISTS silences (service_id TEXT PRIMARY KEY, until TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL
);
PRAGMA user_version = 1;
COMMIT;
