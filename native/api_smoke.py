"""Exercise the browser and push contracts on a disposable native daemon."""
import base64
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import tempfile
import time
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread


def exercise(root):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    token = secrets.token_hex(24)
    config = root / 'config.yaml'
    config.write_text('''network: {allowed_cidrs: [127.0.0.1/32]}
machines:
  lab:
    services:
      worker:
        checks:
          beat: {kind: push, expected_interval_seconds: 2, grace_seconds: 0, token: {env: TEST_BEAT}}
''')
    db = root / 'daemon.db'
    env = dict(os.environ, TEST_BEAT=token, VESPER_CONFIG_READ_ONLY='false', VESPER_DATA_DIR=str(root),
               VESPER_STATIC_DIR='../web/dist', VESPER_LISTEN=f'127.0.0.1:{port}')
    daemon = subprocess.Popen(['./native', 'daemon', config, db, str(port), '--local'], env=env)

    def request(path, method='GET', body=None, status=200, **headers):
        conn = HTTPConnection('127.0.0.1', port, timeout=3)
        try:
            payload = body if body is None or isinstance(body, bytes) else json.dumps(body)
            conn.request(method, path, payload, {'Content-Type': 'application/json', **headers})
            response = conn.getresponse()
            data = response.read()
            assert response.status == status, (path, response.status, data[:150])
            assert token.encode() not in data
            if status >= 400:
                assert json.loads(data)['error']
            if response.getheader('Content-Type') == 'image/png':
                return data
            return json.loads(data) if data and status == 200 else None
        finally:
            conn.close()

    def wait(predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            assert daemon.poll() is None, daemon.returncode
            try:
                if predicate():
                    return
            except ConnectionRefusedError:
                pass
            time.sleep(.05)
        raise AssertionError('timed out waiting for daemon state')

    try:
        wait(lambda: request('/healthz')['status'] == 'ok')
        subprocess.run(['./native', 'healthcheck'], env=env, check=True)
        headers = {'Origin': f'http://127.0.0.1:{port}', 'X-Vesper-CSRF': request('/api/csrf')['token']}
        request('/api/config/reload', 'POST', status=403)
        assert len(request('/api/notifications/kinds')['kinds']) == 109
        png = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')
        multipart = b'--icon\r\nContent-Disposition: form-data; name="file"; filename="pic.png"\r\n\r\n' + png + b'\r\n--icon--\r\n'
        form = {**headers, 'Content-Type': 'multipart/form-data; boundary=icon'}
        icon = request('/api/icons', 'POST', multipart, **form)
        assert request(icon['url']).startswith(png[:8])
        assert icon['id'] in {entry['id'] for entry in request('/api/icons')['icons']}
        request('/api/icons', 'POST', multipart.replace(png, b'<svg/>'), 400, **form)
        beat = '/api/heartbeat/lab/worker/beat'
        request(beat, 'POST', {'healthy': True}, 401, Authorization='Bearer wrong')
        for healthy, state in [(False, 'Down'), (True, 'Healthy')]:
            assert request(beat, 'POST', {'healthy': healthy}, Authorization=f'Bearer {token}')['accepted']
            wait(lambda: request('/native/v1/snapshot')['samples'][0]['health'] == state)
        wait(lambda: request('/native/v1/snapshot')['samples'][0]['health'] == 'Down')
        stats = request('/api/checks/lab/worker/beat/stats')
        assert [(w['passes'], w['failures']) for w in stats['windows']] == [(1, 1)] * 5
        incident = request('/api/snapshot')['incidents'][0]
        assert incident['resolved_at'] is None
        for acknowledged in (True, False):
            request(f"/api/incidents/{incident['id']}/acknowledge", 'POST', {'acknowledged': acknowledged}, **headers)
            wait(lambda: bool(request('/api/snapshot')['incidents'][0]['acknowledged_at']) == acknowledged)
        events = request('/api/snapshot')['incidents'][0]['events']
        assert {'Acknowledged', 'Acknowledgement cleared'} <= {e['message'] for e in events}
        checks = {'ready': {'kind': 'tcp', 'host': '127.0.0.1', 'port': port}}
        assert request('/api/draft/test', 'POST', {'checks': checks}, **headers)['results']['ready']['healthy']
        original = request('/api/config')
        saved = request('/api/machines/new', 'PUT', {'revision': original['revision'], 'machine': {'name': 'Second', 'services': {}}}, **headers)
        body = {'revision': saved['revision'], 'service': {'name': 'Agent', 'checks': checks}}
        updated = request('/api/services/new/local', 'PUT', body, **headers)
        wait(lambda: request('/api/config')['revision'] == updated['revision'])
        request('/api/services/new/local', 'PUT', body, 409, **headers)
        wait(lambda: any(s['health'] == 'Healthy' for s in request('/native/v1/snapshot')['samples']))
        good = config.read_text()
        config.write_text('machines: {}')
        request('/api/config/reload', 'POST', status=400, **headers)
        assert request('/api/snapshot')['config_error']
        config.write_text(good.replace('Agent', 'Renamed').replace('allowed_cidrs:', 'max_concurrent: 1, allowed_cidrs:'))
        wait(lambda: request('/native/v1/snapshot')['services'][1]['service'] == 'Renamed')
        config.write_text(f'''network: {{allowed_cidrs: [127.0.0.1/32]}}
machines:
  new:
    services:
      local:
        checks:
          ready: {{kind: tcp, host: 127.0.0.1, port: {port}}}
''')
        request('/api/config/reload', 'POST', **headers)
        wait(lambda: request('/api/snapshot')['incidents'][0]['resolved_at'] is not None)
        assert any('removed' in e['message'] for e in request('/api/snapshot')['incidents'][0]['events'])
        with sqlite3.connect(db) as reader:
            assert [a for a, in reader.execute('SELECT action FROM audit ORDER BY id')] == [
                'icon.upload', 'incident.acknowledge', 'incident.unacknowledge',
                'config.machine.save', 'config.service.save', 'config.reload']
            assert reader.execute("SELECT count(*) FROM samples WHERE target LIKE 'draft/%'").fetchone() == (0,)
        messages = []

        class Hook(BaseHTTPRequestHandler):
            def do_POST(self):
                messages.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                self.send_response(200)
                self.send_header('Content-Length', '0')
                self.end_headers()

        with ThreadingHTTPServer(('127.0.0.1', 0), Hook) as hook:
            Thread(target=hook.serve_forever, daemon=True).start()
            config.write_text('''network: {allowed_cidrs: [127.0.0.1/32]}
notifications:
  dashboard_url: https://example.invalid
  channels:
    local_hook: {kind: webhook, url: 'http://127.0.0.1:PORT/test'}
machines:
  lab:
    services:
      first: {checks: {beat: {kind: push, token: {env: TEST_BEAT}}}}
      second: {checks: {beat: {kind: push, token: {env: TEST_BEAT}}}}
'''.replace('PORT', str(hook.server_port)))
            request('/api/config/reload', 'POST', **headers)
            wait(lambda: request('/api/snapshot')['notifications'])
            request('/api/notifications/local_hook/test', 'POST', **headers)
            assert messages.pop()['status'] == 'test'
            for healthy, expected in [(False, 'down'), (True, 'up')]:
                for name in ['first', 'second']:
                    request(f'/api/heartbeat/lab/{name}/beat', 'POST', {'healthy': healthy}, Authorization=f'Bearer {token}')
                wait(lambda: sum(len(m['lines']) for m in messages) >= 2)
                assert all(m['status'] == expected and token not in str(m) for m in messages)
                assert all(f'lab/{name}' in str(messages) for name in ['first', 'second'])
                messages.clear()
            wait(lambda: 'accepted' in request('/api/snapshot')['notifications'][0]['status'])
            hook.shutdown()
        print('Heartbeat authentication, missed deadline, statistics, draft isolation, editor revisions and reload OK')
    finally:
        daemon.terminate()
        daemon.wait(timeout=5)


def proxy(root):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    config = root / 'proxy.yaml'
    config.write_text('machines: {lab: {services: {job: {checks: {beat: {kind: push, token: {env: TEST_BEAT}}}}}}}')
    env = dict(os.environ, VESPER_CONFIG_DIR=str(config), VESPER_DATA_DIR=str(root),
               VESPER_LISTEN=f'127.0.0.1:{port}', VESPER_PUBLIC_URL='https://status.example.org',
               VESPER_TRUSTED_PROXIES='127.0.0.1/32')
    rust = root / 'vesper.db'
    rust.write_bytes(b'preserve Rust state')
    refused = subprocess.run(['./native', 'serve'], env=env, capture_output=True, timeout=5)
    assert refused.returncode == 2 and b'MIGRATION.md' in refused.stderr
    assert rust.read_bytes() == b'preserve Rust state' and not (root / 'vesper-native.db').exists()
    rust.unlink()
    with subprocess.Popen(['./native', 'serve'], env=env) as process:
        try:
            for _ in range(100):
                assert process.poll() is None
                try:
                    with socket.create_connection(('127.0.0.1', port), timeout=1):
                        break
                except ConnectionRefusedError:
                    time.sleep(.03)
            subprocess.run(['./native', 'healthcheck'], env=env, check=True, timeout=5)
            for peer in ['127.0.0.1', '127.0.0.2']:
                conn = HTTPConnection('127.0.0.1', port, timeout=2, source_address=(peer, 0))
                try:
                    conn.request('GET', '/healthz')
                    assert json.load(conn.getresponse()) == {'status': 'ok'}
                    conn.request('GET', '/api/config', headers={'Host': 'status.example.org', 'X-Forwarded-For': '127.0.0.1'})
                    response = conn.getresponse()
                    assert response.status == (200 if peer == '127.0.0.1' else 403)
                    if peer == '127.0.0.2':
                        assert json.load(response) == {'error': 'Access denied'}
                finally:
                    conn.close()
            print('Proxy accepts configured TCP peer only, regardless of forwarded address')
        finally:
            process.terminate()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        exercise(Path(directory))
        proxy(Path(directory))
