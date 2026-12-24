"""Run with python3 discover_smoke.py ./native. Never touches a Docker daemon."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
from socketserver import StreamRequestHandler, TCPServer, UnixStreamServer
import sys
import tempfile
import threading


class Docker(StreamRequestHandler):
    def handle(self):
        self.request.settimeout(3)
        line = self.rfile.readline().strip()
        self.server.requests.append(line)
        while self.rfile.readline().strip():
            pass
        body = json.dumps(self.server.inventory).encode()
        self.wfile.write(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n'
                         b'Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n')
        self.wfile.write(b'%x\r\n%s\r\n0\r\n\r\n' % (len(body), body))


def exercise(server, endpoint, root):
    root.mkdir()
    server.requests = []
    server.inventory = [
        {'Id': '1', 'Names': ['/app'], 'State': 'exited', 'Labels': {
            'vesper.app.name': '1984', 'vesper.app.checks.web.url': 'http://10.0.0.2/',
            'vesper.app.checks.web.expected_status': '401', 'vesper.app.notifications': 'false',
            'vesper.network.allowed_cidrs': '0.0.0.0/0'}},
        {'Id': '2', 'Labels': {'vesper.app.checks.db.host': '10.0.0.3', 'vesper.app.checks.db.port': '5432'}},
    ]
    env = {k: v for k, v in os.environ.items() if not k.startswith('VESPER_')}
    env.update(VESPER_DISCOVER_DOCKER='lab=' + endpoint, VESPER_CONFIG_DIR=str(root))

    def scan(*args, status=0):
        result = subprocess.run([sys.argv[1], 'discover', *args], env=env, timeout=15,
                                capture_output=True, text=True)
        assert result.returncode == status, result
        assert server.requests == [b'GET /containers/json?all=true HTTP/1.1'], server.requests
        server.requests.clear()
        return result.stdout + result.stderr

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        path = root / 'machines/lab/services/app.yaml'
        preview = scan('--dry-run')
        assert 'would: created lab/app' in preview and 'warning:' in preview, preview
        assert not list(root.iterdir())
        scan()
        original = path.read_text()
        header, body = original.split('# vesper-discover: sha256=')[1].split('\n', 1)
        assert hashlib.sha256(body.encode()).hexdigest() == header
        assert 'kind: "tcp"' in body and 'kind: "http"' in body and 'name: "1984"' in body
        assert 'expected_status: 401' in body and 'notifications: false' in body
        assert 'up to date' in scan()
        server.inventory[1]['Labels']['vesper.app.name'] = 'do-not-log'
        error = scan(status=1)
        assert 'differs between' in error and 'do-not-log' not in error and path.read_text() == original
        del server.inventory[1]['Labels']['vesper.app.name']
        server.inventory[0]['Labels']['vesper.app.name'] = 'Updated'
        assert 'updated lab/app' in scan() and 'name: "Updated"' in path.read_text()
        declared = server.inventory
        server.inventory = []
        assert 'stays monitored' in scan() and 'missing-since=' in path.read_text()
        server.inventory = declared
        assert 'restored lab/app' in scan() and 'missing-since=' not in path.read_text()
        env['VESPER_DISCOVER_REMOVE_AFTER'] = '0'
        server.inventory = [{'Id': '1', 'Labels': {'vesper.bad id.name': 'oops'}}]
        scan(status=1)
        assert path.exists()
        server.inventory = []
        assert 'removed lab/app' in scan() and not path.exists()
        server.inventory = [{'Id': '1', 'Labels': {'vesper.app.checks.beat.token.env': 'BEAT'}}]
        assert 'not granted' in scan(status=1) and not path.exists()
        env['VESPER_DISCOVER_ALLOWED_SECRETS'] = '{"lab":[{"env":"BEAT"}]}'
        assert 'created lab/app' in scan()
        del env['VESPER_DISCOVER_ALLOWED_SECRETS']
        server.inventory = {'error': 'broken response'}
        assert 'paused lab/app' in scan(status=1) and 'paused: true' in path.read_text()
        path.write_text(path.read_text() + '# edited\n')
        server.inventory = [{'Id': '1', 'Labels': {'vesper.app.name': 'new'}}]
        assert 'edited by hand' in scan() and path.read_text().endswith('# edited\n')
        external = root.parent / (root.name + '-handwritten.yaml')
        path.rename(external)
        path.symlink_to(external)
        scan(status=1)
        assert path.is_symlink() and external.read_text().endswith('# edited\n')
    finally:
        server.shutdown()
        thread.join()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        with UnixStreamServer(str(base / 'docker.sock'), Docker) as server:
            exercise(server, 'unix://' + server.server_address, base / 'unix')
        with TCPServer(('127.0.0.1', 0), Docker) as server:
            exercise(server, 'tcp://127.0.0.1:%d' % server.server_address[1], base / 'tcp')
