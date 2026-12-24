"""Black-box checks against a real HTTP fixture and independent SQLite reader."""
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import StreamRequestHandler, TCPServer


class Capture(StreamRequestHandler):
    def handle(self):
        self.request.settimeout(3)
        self.wfile.write(b'220 capture.invalid\r\n')
        for command, reply in [
            (b'EHLO vesper.invalid', b'250-capture.invalid\r\n250 OK'),
            (b'MAIL FROM:<monitor@vesper.invalid>', b'250 OK'),
            (b'RCPT TO:<inbox@vesper.invalid>', b'250 OK'),
            (b'DATA', b'354 Continue'),
        ]:
            if self.rfile.readline(512) != command + b'\r\n':
                return
            self.wfile.write(reply + b'\r\n')
        lines = []
        for _ in range(12):
            line = self.rfile.readline(512)
            if line == b'.\r\n':
                print(lines[2].decode().strip(), flush=True)
                self.server.messages.append(lines)
                self.wfile.write(b'550 Refused\r\n' if self.server.reject else b'250 Accepted\r\n')
                return
            if not line.endswith(b'\r\n'):
                return
            lines.append(line)


def capture(port):
    server = TCPServer(('127.0.0.1', port), Capture)
    server.reject = False
    server.messages = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/health' and getattr(self.server, 'gate', None):
            self.server.started.set()
            self.server.gate.wait(4)
        status = self.server.status
        if status is None:
            status = 503 if time.time() % 60 < 22 else 200
        self.send_response({'/health': status, '/photos': 200, '/backup': 200}.get(self.path, 404))
        self.end_headers()
        self.wfile.write(b'Healthy')


def split_config(directory, port):
    root = directory / 'config'
    checks = root / 'machines' / 'lab' / 'services' / 'api' / 'checks'
    checks.mkdir(parents=True)
    (root / '_index.yaml').write_text('network: {allowed_cidrs: [127.0.0.1/32]}\n')
    (checks.parent / '_index.yaml').write_text('name: API\nnotifications: false\n')
    url = f'http://127.0.0.1:{port}'
    (checks / 'live.yaml').write_text(f"url: '{url}/photos'\nbody_contains: Healthy\n")
    (checks / 'missing.yaml').write_text(f"url: '{url}/absent'\nexpected_status: 404\n")
    (checks / 'wrong.yaml').write_text(f"url: '{url}/photos'\nbody_contains: Wrong\nfailure_threshold: 1\n")
    (checks / 'off.yaml').write_text(f"url: '{url}/health'\nenabled: false\n")
    (checks.parent.parent / 'storage.yaml').write_text(f'paused: true\nchecks: {{ssh: {{kind: tcp, host: 127.0.0.1, port: {port}}}}}\n')
    validate = ['./native', 'validate', str(root), '--local']
    assert '2 services, 5 checks' in subprocess.check_output(validate, text=True)
    db = directory / 'split.db'
    output = subprocess.check_output(['./native', 'check', str(root), str(db), '--local'], text=True, timeout=10)
    assert 'lab/api/live Healthy HTTP 200 · text matched' in output, output
    assert 'lab/api/missing Healthy HTTP 404' in output, output
    assert 'lab/api/wrong Down HTTP 200 · required text missing' in output, output
    assert 'lab/api/off Paused' in output and 'lab/storage Paused' in output, output
    with sqlite3.connect(f'file:{db}?mode=ro', uri=True) as reader:
        assert reader.execute('SELECT count(*),sum(pass) FROM samples').fetchone() == (3, 2)
        assert reader.execute('SELECT target FROM outages').fetchall() == [('lab/api',)]
    (checks.parent / '_index.yaml').write_text('checks: {}\n')
    assert subprocess.run(validate).returncode == 2


def monitor(directory, port, mail):
    config = directory / 'monitor.yaml'
    db = directory / 'scheduled.db'
    config.write_text(f'''network: {{allowed_cidrs: [127.0.0.1/32]}}
machines:
  lab:
    services:
      api:
        maintenance:
          - start: 2020-01-01T00:00:00Z
            end: 2100-01-01T00:00:00Z
        checks:
          fast: {{url: 'http://127.0.0.1:{port}/absent', interval_seconds: 1, timeout_seconds: 1, failure_threshold: 1}}
          slow: {{kind: tcp, host: 127.0.0.1, port: {port}}}
''')
    command = ['./native', 'monitor', str(config), str(db), '--local', '--smtp-demo', str(mail.server_address[1])]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as process:
        try:
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline and process.poll() is None:
                time.sleep(.1)
                if db.exists():
                    with sqlite3.connect(f'file:{db}?mode=ro', uri=True) as reader:
                        if reader.execute("SELECT 1 FROM sqlite_master WHERE name='samples'").fetchone():
                            counts = dict(reader.execute('SELECT target,count(*) FROM samples GROUP BY target'))
                            if counts.get('lab/api/fast', 0) >= 3:
                                assert counts['lab/api/slow'] == 1, counts
                                assert reader.execute('SELECT count(*) FROM outages').fetchone() == (1,)
                                break
            else:
                raise AssertionError('Headless scheduler did not repeat checks')
        finally:
            process.terminate()
            output, _ = process.communicate(timeout=5)
    assert output.count('lab/api Down') >= 3, output
    assert len(mail.messages) == 3, 'Maintenance must suppress alerts without stopping probes'


def daemon(directory, server):
    config = directory / 'daemon.yaml'
    db = directory / 'daemon.db'
    config.write_text(Path('demo.yaml').read_text().replace('18765', str(server.server_port))
                      .replace('failure_threshold: 3', 'failure_threshold: 1')
                      .replace('          health: {kind: http, name: HTTP, url:',
                               '          beat: {kind: push, token: {env: TEST_BEAT}}\n          health: {kind: http, name: HTTP, url:', 1))
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]

    def api(path, status=200, method='GET', body=None, **headers):
        conn = HTTPConnection('127.0.0.1', port, timeout=1)
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            assert response.status == status, (path, response.status)
            return response.read()
        finally:
            conn.close()

    def wait_for(predicate):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            state = json.loads(api('/native/v1/snapshot'))
            if predicate(state['samples'][0]):
                return state
            time.sleep(.05)
        raise AssertionError(state)

    server.status = 503
    server.started.clear()
    server.gate.clear()
    command = ['./native', 'daemon', str(config), str(db), str(port), '--local']
    root = '/native/v1/services/lab/media/'
    client = {'X-Vesper-Client': 'native'}
    token = secrets.token_hex(24)
    with subprocess.Popen(command, env=dict(os.environ, TEST_BEAT=token)) as process:
        try:
            assert server.started.wait(2)
            assert json.loads(api('/healthz')) == {'status': 'ok'}
            api('/healthz', 403, Host='example.invalid')
            api(root + 'silence', 403, 'POST')
            api(root + 'silence', 403, 'POST', Origin='https://example.invalid', **client)
            api(root + 'unknown', 404, 'POST', **client)
            api(root + 'acknowledge', 409, 'POST', **client)
            state = wait_for(lambda s: s['health'] == 'Pending')
            assert state['busy'][0] and 'body' not in state['services'][0]['checks'][0]
            # A successful push must already be durable while the HTTP check is blocked.
            receipt = api('/api/heartbeat/lab/media/beat', 200, 'POST', '{"healthy":true}',
                          Authorization=f'Bearer {token}', **{'Content-Type': 'application/json'})
            assert json.loads(receipt)['accepted']
            with sqlite3.connect(f'file:{db}?mode=ro', uri=True) as reader:
                assert reader.execute("SELECT pass FROM samples WHERE target='lab/media/beat'").fetchall() == [(1,)]
            api(root + 'silence', 202, 'POST', **client)
            server.gate.set()
            wait_for(lambda s: s['open'] and s['silence'] > time.time())
            for action, field, value in [('acknowledge', 'acknowledged', True),
                                         ('unacknowledge', 'acknowledged', False), ('resume', 'silence', 0)]:
                api(root + action, 202, 'POST', **client)
                wait_for(lambda s: s[field] == value)
            server.status = 200
            api(root + 'recheck', 202, 'POST', **client)
            wait_for(lambda s: s['health'] == 'Recovering')
            api(root + 'recheck', 202, 'POST', **client)
            wait_for(lambda s: s['health'] == 'Healthy' and not s['open'])
        finally:
            server.gate.set()
            process.terminate()
            process.wait(timeout=5)
    with sqlite3.connect(f'file:{db}?mode=ro', uri=True) as reader:
        assert reader.execute('SELECT count(resolved) FROM outages').fetchone() == (1,)
        assert reader.execute('SELECT count(*) FROM silences').fetchone() == (0,)
        assert reader.execute('SELECT count(*) FROM acknowledgements').fetchone() == (0,)
    print('Daemon responded during blocked probe, applied queued controls and recovered')


def exercise(directory):
    path = directory / 'demo.yaml'
    db = directory / 'demo.db'
    command = ['./native', 'check', str(path), str(db)]
    with ThreadingHTTPServer(('127.0.0.1', 0), Fixture) as server, capture(0) as mail:
        config = Path('demo.yaml').read_text().replace('18765', str(server.server_port))
        path.write_text(config)
        assert subprocess.run(command).returncode == 2
        command.append('--local')
        for invalid in [
            config.replace('/32', '/24'),
            config.replace('http://127.0.0.1', 'http://user@localhost'),
            config.replace('127.0.0.1', '169.254.169.254'),
            config.replace('kind: http', 'kind: http, follow_redirects: sometimes'),
            config + '\nmachines: {}\n',
        ]:
            path.write_text(invalid)
            assert subprocess.run(command).returncode == 2
        assert not db.exists()
        path.write_text(config)
        command.extend(['--smtp-demo', str(mail.server_address[1])])
        threading.Thread(target=server.serve_forever, daemon=True).start()
        # Hold the first response until the other two services commit independently.
        server.status = 200
        server.gate = threading.Event()
        server.started = threading.Event()
        with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as process:
            try:
                assert server.started.wait(2), 'Media request never started'
                deadline = time.monotonic() + 2.5
                while time.monotonic() < deadline:
                    if db.exists():
                        with sqlite3.connect(f'file:{db}?mode=ro', uri=True) as reader:
                            if reader.execute("SELECT 1 FROM sqlite_master WHERE name='samples'").fetchone():
                                if {row[0] for row in reader.execute('SELECT target FROM samples')} == {
                                    'lab/photos/health', 'lab/photos/port', 'nas/backup/health', 'nas/backup/port'
                                }:
                                    break
                    time.sleep(.02)
                else:
                    raise AssertionError('Fast services blocked on media')
            finally:
                server.gate.set()
            output, _ = process.communicate(timeout=5)
            assert process.returncode == 0 and output.startswith('lab/media Healthy'), output
        for status, expected in [(200, 'Healthy'), (503, 'Suspect'), (503, 'Suspect'), (503, 'Down'),
                                 (200, 'Recovering'), (503, 'Down'), (200, 'Recovering'), (200, 'Healthy')]:
            server.status = status
            result = subprocess.check_output(command, text=True, timeout=10)
            assert f'lab/media {expected} HTTP={status} TCP=true' in result, result
            for service in ('lab/photos', 'nas/backup'):
                assert f'{service} Healthy HTTP=200 TCP=true' in result, result
        assert [msg[2] for msg in mail.messages] == [
            b'Subject: [Vesper] Down: lab/media\r\n', b'Subject: [Vesper] Recovered: lab/media\r\n']
        mail.reject = True
        for status in (503, 503, 503, 200, 200):
            server.status = status
            result = subprocess.check_output(command, text=True, timeout=10)
        assert 'lab/media Healthy HTTP=200 TCP=true SMTP failed' in result, result
        assert len(mail.messages) == 3, 'Recovery must not follow a rejected outage'
        split_config(directory, server.server_port)
        monitor(directory, server.server_port, mail)
        daemon(directory, server)
        mail.shutdown()
        server.shutdown()
    assert 'Suspect HTTP=0 TCP=false' in subprocess.check_output(command, text=True)
    with sqlite3.connect(f'file:{db}?mode=ro', uri=True) as reader:
        assert reader.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert reader.execute('SELECT count(*) FROM samples WHERE ms >= 0').fetchone() == (90,)
        assert reader.execute("SELECT count(*) FROM samples WHERE target='lab/media/health' AND health='Down' AND changed=1").fetchone() == (3,)
        assert reader.execute('SELECT count(*), count(resolved) FROM outages').fetchone() == (2, 2)
        assert reader.execute('SELECT event, accepted FROM alerts ORDER BY rowid').fetchall() == [
            ('Down', 1), ('Recovered', 1), ('Down', 0)]
    print('15 rounds, 3 concurrent services, 2 resolved incidents, SMTP acceptance and rejection, SQLite integrity OK')


if __name__ == '__main__':
    if sys.argv[1:] == ['--serve']:
        with ThreadingHTTPServer(('127.0.0.1', 18765), Fixture) as server, capture(18766):
            server.status = None
            server.serve_forever()
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(tmp))
