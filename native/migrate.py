#!/usr/bin/env python3
"""Convert a stopped Rust Vesper SQLite database to a new native database."""
import argparse
import os
import re
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


# Keep standalone: the migration image needs neither source tree nor runtime.
# store.blood and stats.blood use positional inserts, so column order matters.
SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE samples(id INTEGER PRIMARY KEY, target TEXT, at INTEGER, code INTEGER, pass INTEGER,
  ms INTEGER, streak INTEGER, down INTEGER, health TEXT, message TEXT, changed INTEGER, definition TEXT, nanos INTEGER DEFAULT 0);
CREATE INDEX samples_target ON samples(target,id);
CREATE INDEX samples_window ON samples(target,at,pass);
CREATE TABLE outages(id INTEGER PRIMARY KEY, target TEXT, opened TEXT, resolved TEXT);
CREATE TABLE alerts(outage INTEGER, port INTEGER, event TEXT, accepted INTEGER, PRIMARY KEY(outage,event));
CREATE TABLE deliveries(outage INTEGER, recipient TEXT, sent INTEGER, reminded INTEGER, recovered INTEGER,
  failed TEXT, PRIMARY KEY(outage,recipient));
CREATE INDEX deliveries_pending ON deliveries(recipient,recovered,outage);
CREATE TABLE delivery_backoff(recipient TEXT PRIMARY KEY, delay INTEGER, until_at INTEGER);
CREATE TABLE delivery_limits(recipient TEXT PRIMARY KEY, retry_until INTEGER, rejected_revision TEXT);
CREATE TABLE suspect_services(target TEXT PRIMARY KEY);
CREATE TABLE stale_checks(target TEXT PRIMARY KEY);
CREATE TABLE silences(target TEXT PRIMARY KEY, until_at INTEGER);
CREATE TABLE acknowledgements(outage INTEGER PRIMARY KEY);
CREATE TABLE acknowledgements_at(outage INTEGER PRIMARY KEY, at INTEGER);
CREATE TABLE incident_events(id INTEGER PRIMARY KEY, outage INTEGER, at INTEGER, message TEXT);
CREATE INDEX incident_history ON incident_events(outage,id);
CREATE TABLE audit(id INTEGER PRIMARY KEY, at INTEGER, action TEXT, target TEXT);
CREATE TABLE sample_hours(target TEXT, hour INTEGER, passes INTEGER, failures INTEGER,
  latency_count INTEGER, latency_sum INTEGER, latency_min INTEGER, latency_max INTEGER, PRIMARY KEY(target,hour));
CREATE TABLE check_events(id INTEGER PRIMARY KEY, target TEXT, at INTEGER, health TEXT, message TEXT, code INTEGER);
CREATE INDEX check_events_target ON check_events(target,id);
CREATE TABLE rust_incident_details(outage INTEGER PRIMARY KEY, service_name TEXT, resolution TEXT, correlated_with TEXT);
"""

RUST = {
    'meta': 'key value',
    'check_state': 'check_id state failures successes last_checked latency_ms message last_heartbeat',
    'samples': 'id check_id at healthy latency_ms message',
    'incidents': 'id service_id service_name opened_at resolved_at resolution acknowledged_at correlated_with',
    'incident_events': 'id incident_id at message',
    'deliveries': 'incident_id recipient outage_sent_at recovery_sent_at last_reminder_at',
    'telegram_channel': 'recipient retry_after_until backoff_until failures last_error rejected rejected_revision last_success_at',
    'silences': 'service_id until',
    'audit': 'id at action target',
    'sample_hours': 'check_id hour passes failures latency_count latency_sum latency_min latency_max',
    'check_events': 'id check_id at state message',
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def integrity(db):
    require(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)], 'SQLite integrity check failed')
    require(not db.execute('PRAGMA foreign_key_check').fetchone(), 'broken foreign key')


def validate(db):
    version = db.execute('PRAGMA user_version').fetchone()[0]
    require(version in (1, 2), 'expected a Rust Vesper v1 or v2 database')
    tables = set(RUST)
    if version == 1:
        tables -= {'sample_hours', 'check_events'}
    actual = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    require(actual - {'sqlite_sequence', 'sqlite_stat1', 'sqlite_stat4'} == tables, 'unexpected Rust tables')
    for table in tables:
        columns = [row[1] for row in db.execute(f'PRAGMA table_info({table})')]
        require(columns == RUST[table].split(), f'unexpected Rust {table} schema')
    for table in ('deliveries', 'incident_events'):
        require(not db.execute(f'''SELECT 1 FROM {table} LEFT JOIN incidents ON incidents.id=incident_id
                                   WHERE incidents.id IS NULL LIMIT 1''').fetchone(), 'orphan incident reference')
    integrity(db)
    return version


def timestamp(value):
    # store.rs fmt_time always writes UTC milliseconds. Do not silently drop
    # an unparseable timestamp, especially one marking an accepted delivery.
    require(isinstance(value, str) and re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{3})?Z', value),
            'expected UTC Rust timestamp')
    try:
        instant = datetime.fromisoformat(value[:-1]).replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValueError('invalid calendar timestamp') from None
    seconds = int(instant.timestamp())
    require(0 <= seconds < 9223372036, 'timestamp outside native range')
    return seconds, instant.microsecond * 1000


def epoch(value, *, deadline=False):
    seconds, nanos = timestamp(value)
    return seconds + int(deadline and nanos != 0)


def health(state):
    require(state in ('unknown', 'healthy', 'suspect', 'down', 'recovering'), 'invalid check state')
    return state.capitalize()


def code(message):
    require(isinstance(message, str), 'invalid check message')
    if message == 'Healthy heartbeat received':
        return 2
    if message == 'Producer reported unhealthy':
        return -2
    if message.startswith('No heartbeat by deadline '):
        return -3
    return 0


def history(src, out, version):
    if version == 2:
        for key, at, passed, failed, count, total, low, high in src.execute('SELECT * FROM sample_hours'):
            hour, ns = timestamp(at)
            require(hour % 3600 == ns == 0, 'misaligned sample hour')
            require(all(type(n) is int and n >= 0 for n in (passed, failed, count, total))
                    and count <= passed, 'invalid sample hour counts')
            if count:
                require(type(low) is int and type(high) is int and 0 <= low * count <= total <= high * count,
                        'invalid hourly latency')
            else:
                require(low is high is None and total == 0, 'unexpected hourly latency')
            out.execute('INSERT INTO sample_hours VALUES(?,?,?,?,?,?,?,?)',
                        (key, hour, passed, failed, count, total, low, high))
        for ident, key, at, state, message in src.execute('SELECT * FROM check_events'):
            out.execute('INSERT INTO check_events VALUES(?,?,?,?,?,?)',
                        (ident, key, epoch(at), health(state), message, code(message)))

    # Rust keeps transitions separately and only stores the latest streak.
    # Use the transition at/before each sample where retained, then override
    # the final reading from check_state when it describes that observation.
    for key, last in src.execute('SELECT check_id,max(id) FROM samples GROUP BY check_id'):
        current = src.execute('SELECT state,failures,successes,last_checked,message FROM check_state WHERE check_id=?',
                              (key,)).fetchone()
        events = []
        if version == 2:
            events = list(src.execute('SELECT at,state FROM check_events WHERE check_id=? ORDER BY at DESC,id DESC', (key,)))
        state = previous = None
        streak = 0
        for ident, _, at, ok, ms, message in src.execute('SELECT * FROM samples WHERE check_id=? ORDER BY id', (key,)):
            require(ok in (0, 1) and type(ms) is int and ms >= 0, 'invalid sample')
            seconds, nanos = timestamp(at)
            changed = False
            while events and events[-1][0] <= at:
                when, state = events.pop()
                changed = when == at
            label = health(state) if state else ('Healthy' if ok else 'Down')
            streak = max(0, streak) + 1 if ok else min(0, streak) - 1
            if ident == last and current and current[3:] == (at, message):
                label = health(current[0])
                streak = current[2] - current[1]
            if version == 1 and label != previous:
                changed = True
                out.execute('INSERT INTO check_events VALUES(?,?,?,?,?,?)',
                            (ident, key, seconds, label, message, code(message)))
            previous = label
            out.execute('INSERT INTO samples VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (ident, key, seconds, code(message), ok, ms, streak, label in ('Down', 'Recovering'),
                         label, message, changed, '', nanos))
    if version == 1:
        out.execute('''INSERT INTO sample_hours SELECT target,at/3600*3600,sum(pass),sum(1-pass),
                       count(latency),coalesce(sum(latency),0),min(latency),max(latency)
                       FROM (SELECT *,CASE WHEN pass AND code<>2 THEN ms END AS latency FROM samples)
                       GROUP BY target,at/3600*3600''')
    out.execute('INSERT INTO stale_checks SELECT target FROM samples UNION SELECT target FROM check_events')


def incidents(src, out):
    for ident, target, name, opened, resolved, reason, ack, parent in src.execute('SELECT * FROM incidents'):
        epoch(opened)
        if resolved is not None:
            epoch(resolved)
        out.execute('INSERT INTO outages VALUES(?,?,?,?)', (ident, target, opened, resolved))
        out.execute('INSERT INTO rust_incident_details VALUES(?,?,?,?)', (ident, name, reason, parent))
        if ack is not None:
            out.execute('INSERT INTO acknowledgements VALUES(?)', (ident,))
            out.execute('INSERT INTO acknowledgements_at VALUES(?,?)', (ident, epoch(ack)))
    require(not out.execute('''SELECT target FROM outages GROUP BY target
        HAVING sum(resolved IS NULL)>1 OR max(CASE WHEN resolved IS NULL THEN id END)<max(id)''').fetchone(),
        'ambiguous open incident')
    for ident, outage, at, message in src.execute('SELECT * FROM incident_events'):
        out.execute('INSERT INTO incident_events VALUES(?,?,?,?)', (ident, outage, epoch(at), message))
    # Native summaries use the closure event even after the service is re-added.
    # Preserve Rust's reason when the corresponding history row is missing.
    for reason, message in [('removed', 'Closed: service removed from configuration'),
                            ('no_checks', 'Closed: service has no enabled checks')]:
        for outage, at in out.execute('''SELECT o.id,o.resolved FROM outages o
                JOIN rust_incident_details d ON d.outage=o.id
                WHERE d.resolution=? AND o.resolved IS NOT NULL AND NOT EXISTS
                (SELECT 1 FROM incident_events WHERE outage=o.id AND message=?)''', (reason, message)):
            out.execute('INSERT INTO incident_events(outage,at,message) VALUES(?,?,?)', (outage, epoch(at), message))
    for ident, at, action, target in src.execute('SELECT * FROM audit'):
        out.execute('INSERT INTO audit VALUES(?,?,?,?)', (ident, epoch(at), action, target))
    for target, until in src.execute('SELECT * FROM silences'):
        require(target, 'missing silence target')
        out.execute('INSERT INTO silences VALUES(?,?)', (target, epoch(until, deadline=True)))


def recipient_map(path):
    mapping = {}
    if path:
        for line in path.read_text(encoding='utf-8').splitlines():
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            fields = line.split()
            require(len(fields) == 2, 'expected Rust and native recipient keys per line')
            old, new = fields
            require(re.fullmatch(r'[^:]+:[0-9a-f]{16}', old) and re.fullmatch(r'[^:]+:[0-9a-f]{64}', new),
                    'invalid recipient key format')
            require(old not in mapping and new not in mapping.values(), 'ambiguous recipient mapping')
            mapping[old] = new
    return mapping


def delivery(src, out, mapping):
    seen = set()
    missing = set()
    for outage, old, sent, recovered, reminded in src.execute('SELECT * FROM deliveries'):
        require(old and sent is not None, 'invalid Rust delivery mark')
        seen.add(old)
        if recovered is None and old not in mapping:
            missing.add(old)
        if recovered is not None:
            require(out.execute('SELECT resolved FROM outages WHERE id=?', (outage,)).fetchone()[0] is not None,
                    'recovery mark on open incident')
        out.execute('INSERT INTO deliveries VALUES(?,?,?,?,?,NULL)',
                    (outage, mapping.get(old, old), epoch(sent),
                     epoch(reminded) if reminded is not None else None,
                     epoch(recovered) if recovered is not None else None))
    for column, event in [('sent', 'Down'), ('reminded', 'Reminder')]:
        out.execute(f'''INSERT INTO alerts SELECT DISTINCT outage,0,?,1 FROM deliveries
                        WHERE {column} IS NOT NULL''', (event,))
    out.execute('''INSERT INTO alerts SELECT outage,0,'Recovered',1 FROM deliveries
                   GROUP BY outage HAVING count(recovered)=count(*)''')
    for old, retry, backoff, failures, _, _, revision, _ in src.execute('SELECT * FROM telegram_channel'):
        require(old and type(failures) is int and failures >= 0, 'invalid channel state')
        seen.add(old)
        recipient = mapping.get(old, old)
        retry = epoch(retry, deadline=True) if retry is not None else None
        backoff = epoch(backoff, deadline=True) if backoff is not None else None
        if max(retry or 0, backoff or 0) > time.time() and old not in mapping:
            missing.add(old)
        if retry is not None or revision is not None:
            out.execute('INSERT INTO delivery_limits VALUES(?,?,?)', (recipient, retry, revision))
        if backoff is not None:
            delay = min(600, 5 << min(7, max(0, failures - 1)))
            out.execute('INSERT INTO delivery_backoff VALUES(?,?,?)', (recipient, delay, backoff))
    require(not missing, f'{len(missing)} live recipient(s) require --recipient-map; see MIGRATION.md')
    require(not mapping.keys() - seen, 'unknown Rust recipient in map')


SIDECARS = ('-wal', '-shm', '-journal')


def clear_path(path, *, source=False):
    for suffix in (SIDECARS if source else ('', *SIDECARS)):
        try:
            Path(str(path) + suffix).lstat()
        except FileNotFoundError:
            continue
        raise ValueError('source has SQLite sidecars; use a SQLite backup' if source else
                         'destination or SQLite sidecar already exists')


def migrate(source, destination, mapping):
    source = source.resolve(strict=True)
    require(source.is_file(), 'expected regular source file')
    clear_path(destination)
    clear_path(source, source=True)
    require(destination.resolve() not in {Path(str(source) + suffix) for suffix in SIDECARS},
            'destination would create a source sidecar')
    before = source.stat()
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.migrate-') as tmp:
        staged = Path(tmp) / 'new.db'
        staged.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro&immutable=1', uri=True)) as src, \
                closing(sqlite3.connect(staged)) as out:
            src.execute('PRAGMA trusted_schema=OFF')
            version = validate(src)
            out.execute('PRAGMA synchronous=FULL')
            out.executescript(SCHEMA)
            history(src, out, version)
            incidents(src, out)
            delivery(src, out, mapping)
            out.commit()
            integrity(out)
        clear_path(source, source=True)
        after = source.stat()
        require(os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns,
                'source changed during migration')
        clear_path(destination)
        # Hard-link publication is atomic and cannot clobber a concurrent creator.
        os.link(staged, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, metavar='SOURCE')
    parser.add_argument('destination', type=Path, metavar='DESTINATION')
    parser.add_argument('--recipient-map', type=Path, help='verified Rust/native key pairs (see MIGRATION.md)')
    args = parser.parse_args()
    try:
        migrate(args.source, args.destination, recipient_map(args.recipient_map))
    except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError) as error:
        sys.exit(f'migration failed: {error}')
    print('Migrated. Verify recipient identities and rejected channels before enabling notifications.')


if __name__ == '__main__':
    main()
