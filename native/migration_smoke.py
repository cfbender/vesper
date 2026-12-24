"""Run from the repository root after building native/native. No production data."""
import hashlib
import json
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread


HERE = Path(__file__).resolve().parent
STORE = (HERE.parent / 'crates/engine/src/store.rs').read_text()
DDL = re.findall(r'"(BEGIN;\s+CREATE TABLE IF NOT EXISTS .*?COMMIT;)"', STORE, re.S)
assert len(DDL) == 2
AT = '2025-01-01T00:00:00.123Z'
SEC = 1735689600


def convert(src, dst, *args, error=None):
    result = subprocess.run([sys.executable, HERE / 'migrate.py', src, dst, *args],
                            capture_output=True, text=True, timeout=10)
    if error:
        assert result.returncode != 0 and error in result.stderr, result
    else:
        assert not result.returncode, result
    assert not list(dst.parent.glob('.migrate-*'))


def exercise(root, url, messages):
    src = root / 'rust #1?.db'
    dst = root / 'new.db'
    keys = root / 'keys'
    old = 'hook:' + hashlib.sha256(url.encode()).hexdigest()[:16]
    new = 'hook:' + hashlib.sha256(f'webhook\nurl={url}'.encode()).hexdigest()
    keys.write_text(f'{old} {new}\n')
    with closing(sqlite3.connect(src)) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript(DDL[0])
        db.execute("INSERT INTO samples VALUES(5,'lab/api/http',?,0,7,'timeout')", (AT,))
        db.execute("INSERT INTO samples VALUES(6,'lab/job/beat',?,1,0,'Healthy heartbeat received')", (AT,))
        db.execute("INSERT INTO check_state VALUES('lab/api/http','down',4,0,?,7,'timeout',NULL)", (AT,))
        db.commit()
        convert(src, dst, error='sidecars')
        assert not dst.exists()
        with closing(sqlite3.connect(root / 'backup')) as backup:
            db.backup(backup)
        db.executescript(DDL[1])
        db.execute("INSERT INTO sample_hours VALUES('lab/api/http','2024-12-31T23:00:00.000Z',700,8,700,1400,1,3)")
        db.execute("INSERT INTO check_events VALUES(10,'lab/api/http',?,'down','timeout')", (AT,))
        db.execute("INSERT INTO check_events VALUES(11,'lab/job/beat',?,'down','No heartbeat by deadline ...')", (AT,))
        db.execute("INSERT INTO incidents VALUES(3,'lab/api','API',?,?,'healthy',NULL,'lab/router')", (AT, AT))
        db.execute("INSERT INTO incidents VALUES(4,'lab/gone','Gone',?,?,'removed',NULL,NULL)", (AT, AT))
        db.execute("INSERT INTO deliveries VALUES(4,'other:0123456789abcdef',?,?,NULL)", (AT, AT))
        db.execute("INSERT INTO deliveries VALUES(4,?,?,NULL,NULL)", (old, AT))
        db.execute("INSERT INTO incidents VALUES(7,'lab/api','API',?,NULL,NULL,?,NULL)", (AT, AT))
        db.execute("INSERT INTO incident_events VALUES(17,7,?,'Acknowledged')", (AT,))
        db.execute("INSERT INTO deliveries VALUES(3,?,?,?,NULL)", (old, AT, AT))
        db.execute("INSERT INTO deliveries VALUES(7,?,?,NULL,?)", (old, AT, AT))
        db.execute("INSERT INTO telegram_channel VALUES(?,?,?,3,NULL,'denied','sha256:old',NULL)", (old, AT, AT))
        db.execute("INSERT INTO silences VALUES('lab/job',?)", (AT,))
        db.execute("INSERT INTO audit VALUES(12,?,'service.silence','lab/job')", (AT,))
        db.commit()

    convert(root / 'backup', root / 'from-v1')
    with closing(sqlite3.connect(root / 'from-v1')) as db:
        assert db.execute('SELECT count(*) FROM check_events').fetchone() == (2,)
        assert db.execute('SELECT sum(passes),sum(failures),sum(latency_count) FROM sample_hours').fetchone() == (1, 1, 0)
    original = src.read_bytes()
    convert(src, src, error='already exists')
    convert(src, Path(str(src) + '-wal'), error='source sidecar')
    convert(src, dst, error='require --recipient-map')
    assert not dst.exists()
    sidecar = root / 'new.db-wal'
    sidecar.write_bytes(b'keep')
    convert(src, dst, error='already exists')
    assert not dst.exists() and sidecar.read_bytes() == b'keep'
    sidecar.unlink()
    convert(src, dst, '--recipient-map', keys)
    converted = dst.read_bytes()
    convert(src, dst, error='already exists')
    assert src.read_bytes() == original and dst.read_bytes() == converted
    assert not list(root.glob('rust*.db-*')) and dst.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(dst)) as db:
        def one(query):
            return db.execute(query).fetchone()
        assert one('SELECT at,nanos,ms,health,streak,down FROM samples WHERE id=5') == (SEC, 123000000, 7, 'Down', -4, 1)
        assert one('SELECT code FROM samples WHERE id=6') == (2,)
        assert one('SELECT code FROM check_events WHERE id=11') == (-3,)
        assert one('SELECT * FROM sample_hours ORDER BY hour') == ('lab/api/http', SEC - 3600, 700, 8, 700, 1400, 1, 3)
        assert one('SELECT sum(passes),sum(failures) FROM sample_hours') == (701, 9)
        assert one('SELECT * FROM acknowledgements') == (7,)
        assert one('SELECT * FROM acknowledgements_at') == (7, SEC)
        assert one('SELECT * FROM incident_events WHERE outage=7') == (17, 7, SEC, 'Acknowledged')
        assert one('SELECT * FROM silences') == ('lab/job', SEC + 1)
        assert one('SELECT * FROM audit') == (12, SEC, 'service.silence', 'lab/job')
        assert one('SELECT * FROM deliveries WHERE outage=7') == (7, new, SEC, SEC, None, None)
        assert one('SELECT recovered FROM deliveries WHERE outage=3') == (SEC,)
        assert one("SELECT accepted FROM alerts WHERE outage=3 AND event='Recovered'") == (1,)
        assert not one("SELECT accepted FROM alerts WHERE outage=4 AND event='Recovered'")
        assert one("SELECT message FROM incident_events WHERE outage=4") == ('Closed: service removed from configuration',)
        assert one('SELECT * FROM delivery_limits') == (new, SEC + 1, 'sha256:old')
        assert one('SELECT * FROM delivery_backoff') == (new, 20, SEC + 1)
        assert one('SELECT * FROM outages WHERE resolved IS NULL') == (7, 'lab/api', AT, None)
        assert one('SELECT * FROM rust_incident_details WHERE outage=3') == (3, 'API', 'healthy', 'lab/router')

    # A failing real probe must not resend Down. On recovery the same
    # recipient must get exactly one notification across process restarts.
    cfg = root / 'config.yaml'
    for status in ('fail', 'ok', 'ok'):
        cfg.write_text(f'''network: {{allowed_cidrs: [127.0.0.1/32]}}
defaults: {{failure_threshold: 1, recovery_threshold: 1}}
notifications:
  dashboard_url: https://example.invalid
  channels:
    hook: {{kind: webhook, url: '{url}'}}
machines:
  lab:
    services:
      api:
        checks:
          http: {{kind: http, url: '{url}/{status}'}}
''')
        run = subprocess.run([HERE / 'native', 'check', cfg, dst, '--local'], check=True,
                             capture_output=True, text=True, timeout=15)
        assert ('lab/api Down' if status == 'fail' else 'lab/api Healthy') in run.stdout, run
        assert [m['status'] for m in messages] == ([] if status == 'fail' else ['up']), messages
    with closing(sqlite3.connect(dst)) as db:
        assert db.execute('SELECT count(*) FROM samples').fetchone() == (5,)
        assert db.execute('SELECT recovered FROM deliveries WHERE outage=7').fetchone()[0] > SEC

    # The daemon must drain the imported pending recipient even though the
    # service is no longer configured. Leave the other recipient untouched.
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    with subprocess.Popen([HERE / 'native', 'daemon', cfg, dst, str(port), '--local']) as daemon:
        try:
            with closing(sqlite3.connect(dst)) as db:
                deadline = time.monotonic() + 10
                while not db.execute("SELECT 1 FROM alerts WHERE outage=4 AND event='Recovered' AND accepted=1").fetchone():
                    assert daemon.poll() is None and time.monotonic() < deadline, messages
                    time.sleep(0.1)
                assert db.execute('SELECT recovered FROM deliveries WHERE outage=4 AND recipient=?', (new,)).fetchone()[0] > SEC
                assert db.execute('SELECT recovered FROM deliveries WHERE outage=4 AND recipient<>?', (new,)).fetchone() == (SEC,)
            assert [m['status'] for m in messages] == ['up', 'up'], messages
            assert 'CLOSED (removed from configuration): lab/gone' in messages[1]['text'], messages
        finally:
            daemon.terminate()
            daemon.wait(timeout=5)
    assert src.read_bytes() == original

    bad = root / 'bad.db'
    bad.write_bytes(original)
    with closing(sqlite3.connect(bad)) as db:
        db.execute("UPDATE deliveries SET outage_sent_at='garbage'")
        db.commit()
    convert(bad, root / 'failed', '--recipient-map', keys, error='timestamp')
    with closing(sqlite3.connect(bad)) as db:
        db.execute('PRAGMA user_version=3')
    convert(bad, root / 'failed', error='Rust Vesper')
    convert(dst, root / 'failed', error='Rust Vesper')
    assert not (root / 'failed').exists()


def main():
    messages = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(503 if self.path.endswith('/fail') else 200)
            self.send_header('Content-Length', '0')
            self.end_headers()

        def do_POST(self):
            messages.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            self.do_GET()

    with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            exercise(Path(tmp), f'http://127.0.0.1:{server.server_port}/hook', messages)
        finally:
            server.shutdown()
    print('Rust → native migration smoke passed')


if __name__ == '__main__':
    main()
