"""Exercise the real executable with local HTTPS, implicit TLS and STARTTLS peers."""
import base64
import json
import os
from pathlib import Path
import socketserver
import ssl
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def certificate(root, name, san):
    cert = root / name
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with os.fdopen(os.memfd_create('test-key'), 'wb') as key:
        path = f'/proc/self/fd/{key.fileno()}'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
                        '-nodes', '-days', '1', '-subj', '/CN=127.0.0.1', '-addext', f'subjectAltName={san}',
                        '-keyout', path, '-out', cert], pass_fds=(key.fileno(),), check=True, capture_output=True)
        context.load_cert_chain(cert, path)
    return context


class Web(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def do_GET(self):
        self.server.paths.append(self.path)
        if self.path == '/slow':
            time.sleep(2)
            return
        if self.path == '/redirect':
            self.send_response(302)
            self.send_header('Location', '/chunked')
            self.send_header('Content-Length', '99999999')
            self.end_headers()
            return
        self.send_response(503 if self.path == '/fail' else 200)
        if self.path in ('/stall', '/fail'):
            self.send_header('Content-Length', '2')
            self.end_headers()
            time.sleep(2)
            return
        if self.path == '/chunked':
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            self.wfile.write(b'2\r\no')
            self.wfile.write(b'k\r\n0\r\n\r\n')
        else:
            self.send_header('Content-Length', '9' if self.path == '/short' else '2')
            self.end_headers()
            self.wfile.write(b'ok')

    def do_POST(self):
        self.server.messages.append((self.headers.get_content_type(), json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
        self.send_response(204)
        self.end_headers()


class Mail(socketserver.BaseRequestHandler):
    def handle(self):
        sock = self.request
        sock.settimeout(4)
        if self.server.mode == 'starttls':
            sock.sendall(b'220 local\r\n')
            with sock.makefile('rb') as reader:
                assert reader.readline().startswith(b'EHLO ')
                sock.sendall(b'250-test\r\n250 STARTTLS\r\n')
                assert reader.readline() == b'STARTTLS\r\n'
                sock.sendall(b'220 ready\r\n')
        try:
            secure = self.server.context.wrap_socket(sock, server_side=True)
        except ssl.SSLError:
            return
        with secure, secure.makefile('rb') as reader:
            if self.server.mode == 'tls':
                secure.sendall(b'220 local\r\n')
            assert reader.readline().startswith(b'EHLO ')
            secure.sendall(b'250-test\r\n')
            secure.sendall(b'250 AUTH PLAIN\r\n')
            assert reader.readline() == b'AUTH PLAIN ' + base64.b64encode(b'\x00test\x00fixture') + b'\r\n'
            secure.sendall(b'235 accepted\r\n')
            for line in [b'MAIL FROM:<from@example.invalid>', b'RCPT TO:<to@example.invalid>']:
                assert reader.readline() == line + b'\r\n'
                secure.sendall(b'250 ok\r\n')
            assert reader.readline() == b'DATA\r\n'
            secure.sendall(b'354 send\r\n')
            lines = []
            while line := reader.readline():
                if line == b'.\r\n':
                    self.server.messages.append(b''.join(lines))
                    secure.sendall(b'250 delivered\r\n')
                    return
                lines.append(line)


@contextmanager
def fixture(context, mode='https'):
    web = mode == 'https'
    cls = ThreadingHTTPServer if web else socketserver.ThreadingTCPServer
    with cls(('127.0.0.1', 0), Web if web else Mail) as server:
        server.mode, server.context = mode, context
        server.messages, server.paths = [], []
        if web:
            server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, args=(.03,), daemon=True).start()
        try:
            yield server
        finally:
            server.shutdown()


def check(root, url, ca='trusted.pem', channels='', limit=4096, body=True, preload=None):
    extra = f', private_ca_file: {ca}' if ca else ''
    target = f"url: '{url}', follow_redirects: true" if url else 'kind: tcp, host: slow.invalid, port: 80'
    if url and body:
        target += ', body_contains: ok'
    cfg = root / 'config.yaml'
    cfg.write_text(f'''network: {{allowed_cidrs: [127.0.0.1/32], max_response_bytes: {limit}{extra}}}
defaults: {{failure_threshold: 1, timeout_seconds: 1}}
machines:
  lab:
    services:
      api:
        checks:
          health: {{{target}}}
{channels}''')
    with tempfile.TemporaryDirectory(dir=root) as data:
        env = dict(os.environ, VESPER_SECRETS_DIR=str(root), TEST_PASSWORD='fixture')
        if preload:
            env['LD_PRELOAD'] = str(preload)
        result = subprocess.run(['./native', 'check', cfg, Path(data) / 'test.db', '--local'],
                                env=env, timeout=6, text=True, capture_output=True)
        assert not result.returncode, result
        return result.stdout


def main(root):
    # Stall libc locally instead of relying on DNS servers or resolver retries.
    shim = root / 'slow.so'
    subprocess.run(['cc', '-shared', '-fPIC', '-x', 'c', '-', '-o', shim], check=True, text=True, input='''
        #include <netdb.h>
        #include <unistd.h>
        int getaddrinfo(const char *name, const char *service, const struct addrinfo *h, struct addrinfo **out) {
            sleep(3);
            return EAI_AGAIN;
        }
    ''')
    for target in ['http://slow.invalid/', None]:
        before = time.monotonic()
        output = check(root, target, preload=shim)
        elapsed = time.monotonic() - before
        assert 'Down' in output and .9 <= elapsed < 1.9, (output, elapsed)
    trusted = certificate(root, 'trusted.pem', 'IP:127.0.0.1')
    wrong = certificate(root, 'wrong.pem', 'DNS:wrong.invalid')
    (root / 'broken.pem').write_text((root / 'trusted.pem').read_text() + 'invalid')
    with fixture(wrong) as other:
        assert 'Down HTTP=0' in check(root, f'https://127.0.0.1:{other.server_port}/', 'wrong.pem')
        assert not other.paths
    with fixture(trusted) as web:
        url = f'https://127.0.0.1:{web.server_port}'
        for ca in ['', 'wrong.pem', 'broken.pem']:
            assert 'Down HTTP=0' in check(root, url, ca)
        assert not web.paths
        assert 'Healthy HTTP=200' in check(root, url + '/redirect')
        assert web.paths == ['/redirect', '/chunked']
        assert 'Healthy HTTP=200' in check(root, url + '/stall', body=False)
        assert 'Down HTTP=503' in check(root, url + '/fail')
        assert 'Down HTTP=0' in check(root, url + '/stall')
        assert 'Down HTTP=0' in check(root, url + '/short')
        assert 'Down HTTP=0' in check(root, url + '/chunked', limit=1)
        before = time.monotonic()
        assert 'Down HTTP=0' in check(root, url + '/slow') and time.monotonic() - before < 1.9
        for mode in ['tls', 'starttls']:
            with fixture(trusted, mode) as mail:
                channels = f'''notifications:
  dashboard_url: https://example.invalid
  channels:
    hook: {{kind: webhook, url: '{url}/hook'}}
    mail:
      kind: smtp
      host: 127.0.0.1
      port: {mail.server_address[1]}
      security: {mode}
      username: test
      password: {{env: TEST_PASSWORD}}
      from: from@example.invalid
      to: [to@example.invalid]
'''
                output = check(root, url + '/fail', channels=channels)
                assert 'Down HTTP=503 Delivered' in output, output
                assert len(mail.messages) == 1 and b'Subject: Vesper: Down' in mail.messages[0]
                assert 'Delivery failed' in check(root, url, ca='', channels=channels)
                assert len(mail.messages) == 1
        assert len(web.messages) == 2
        assert all(t == 'application/json' and m['status'] == 'down' for t, m in web.messages)
    print('OpenSSL HTTPS, trust rejection, framing, deadlines, webhook, SMTP TLS and STARTTLS passed')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        main(Path(tmp))
