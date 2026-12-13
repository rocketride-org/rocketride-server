"""Isolated engine integration with a local synthetic TLS FGA proxy.

Requires AUTH0_TEST_ENGINE to name a disposable runtime; never points to Auth0.
"""

import asyncio
import json
import os
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from test_example_model import certificate


class FakeFga(BaseHTTPRequestHandler):
    tls = None
    paths = []
    unavailable = False

    def log_message(self, *args):
        pass

    def do_CONNECT(self):
        if self.path not in ('auth.fga.dev:443', 'api.us1.fga.dev:443'):
            self.send_error(403)
            return
        self.send_response(200)
        self.end_headers()
        self.connection = self.tls.wrap_socket(self.connection, server_side=True)
        self.rfile = self.connection.makefile('rb')
        self.wfile = self.connection.makefile('wb')
        self.close_connection = False

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.paths.append(self.path)
        if self.unavailable and self.path != '/oauth/token':
            self.send_error(503)
            return
        if self.path == '/oauth/token':
            result = {'access_token': 'synthetic-fga-token', 'expires_in': 300}
        elif self.path == '/stores/Store123/check':
            result = {'allowed': payload['tuple_key']['user'] == 'user:manager'}
        elif self.path == '/stores/Store123/batch-check':
            result = {
                'result': {
                    item['correlation_id']: {'allowed': item['tuple_key']['user'] == 'user:manager'}
                    for item in payload['checks']
                }
            }
        else:
            self.send_error(404)
            return
        raw = json.dumps(result).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def test_packaged_fga_tool_discovery():
    """Exercise the engine's actual descriptor collector on the packaged node."""
    executable = os.environ.get('AUTH0_TEST_ENGINE')
    if not executable:
        pytest.skip('requires a disposable engine runtime')
    script = """
from nodes.tool_auth0.fga import IInstance
node = object.__new__(IInstance)
node._tool_config_description = lambda: ''
descriptors = {item['name']: item for item in node._build_tool_descriptors(node._collect_tool_methods())}
expected = {
    'fga_batch_check': {'results'},
    'fga_list_objects': {'objects'},
    'fga_list_users': {'users'},
    'fga_read_tuples': {'tuples', 'continuation_token'},
    'fga_get_model': {'model'},
    'fga_list_models': {'authorization_models', 'continuation_token'},
}
for name, fields in expected.items():
    assert fields <= set(descriptors[name]['outputSchema']['properties'])
assert descriptors['fga_check']['outputSchema']['properties']['allowed']['type'] == 'boolean'
"""
    subprocess.run(
        [executable, '-c', script],
        cwd=Path(executable).parent,
        env={**os.environ, 'UV_OFFLINE': '1'},
        check=True,
        timeout=120,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )


def test_packaged_fga_sequential_and_native_batch(tmp_path):
    executable = os.environ.get('AUTH0_TEST_ENGINE')
    if not executable:
        pytest.skip('requires a disposable engine runtime')
    from rocketride import RocketRideClient

    cert, key = certificate(tmp_path, ('auth.fga.dev', 'api.us1.fga.dev'))
    FakeFga.paths = []
    FakeFga.unavailable = False
    FakeFga.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    FakeFga.tls.load_cert_chain(cert, key)
    proxy = ThreadingHTTPServer(('127.0.0.1', 0), FakeFga)
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env = dict(
        os.environ,
        HTTPS_PROXY=f'http://127.0.0.1:{proxy.server_port}',
        REQUESTS_CA_BUNDLE=str(cert),
        NO_PROXY='127.0.0.1,localhost',
        ROCKETRIDE_APIKEY='synthetic-key',
        UV_OFFLINE='1',
    )
    env['https_proxy'] = env['HTTPS_PROXY']
    env['no_proxy'] = env['NO_PROXY']
    env.pop('ROCKETRIDE_MOCK', None)
    log = (tmp_path / 'engine.log').open('w+', encoding='utf-8')
    process = subprocess.Popen(
        [
            executable,
            '--autoterm',
            'ai/eaas.py',
            '--host=127.0.0.1',
            f'--port={port}',
            '--base_port=41000',
            '--verbose',
        ],
        cwd=Path(executable).parent,
        env=env,
        stdin=subprocess.PIPE,
        stdout=log,
        stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    pipe = json.loads((Path(__file__).parent / 'live-test.pipe').read_text(encoding='utf-8'))
    values = {
        'ROCKETRIDE_FGA_API_URL': 'https://api.us1.fga.dev',
        'ROCKETRIDE_FGA_STORE_ID': 'Store123',
        'ROCKETRIDE_FGA_MODEL_ID': 'Model123',
        'ROCKETRIDE_FGA_CLIENT_ID': 'synthetic-client',
        'ROCKETRIDE_FGA_CLIENT_SECRET': 'synthetic-secret',
    }

    async def run():
        client = RocketRideClient(uri=f'http://127.0.0.1:{port}', auth='synthetic-key', env=values)
        await asyncio.wait_for(client.connect(timeout=10000), 15)
        token = None
        try:
            token = (await asyncio.wait_for(client.use(pipeline=pipe, ttl=120), 120))['token']
            checks = [
                {'subject': 'user:manager', 'relation': 'viewer', 'resource': 'document:one'},
                {'subject': 'user:intern', 'relation': 'viewer', 'resource': 'document:one'},
            ]
            for native in (False, True):
                result = await asyncio.wait_for(
                    client.tool(
                        token=token,
                        tool='fga_batch_check',
                        node_id='tool_auth0_fga_1',
                        input={'checks': checks, 'native': native},
                        timeout=15000,
                    ),
                    20,
                )
                assert result['success'] is True
                assert [item['allowed'] for item in result['results']] == [True, False]
            FakeFga.unavailable = True
            result = await asyncio.wait_for(
                client.tool(
                    token=token,
                    tool='fga_batch_check',
                    node_id='tool_auth0_fga_1',
                    input={'checks': checks, 'native': True},
                    timeout=15000,
                ),
                20,
            )
            assert result['success'] is False
            assert 'results' not in result
        finally:
            if token:
                await asyncio.wait_for(client.terminate(token), 10)
            await asyncio.wait_for(client.disconnect(), 10)

    try:
        startup_deadline = time.monotonic() + int(os.environ.get('AUTH0_TEST_STARTUP_TIMEOUT', '180'))
        while time.monotonic() < startup_deadline:
            if process.poll() is not None:
                pytest.fail('isolated engine exited before startup; inspect retained engine.log')
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.5)
        else:
            pytest.fail('isolated engine did not start; inspect retained engine.log')
        asyncio.run(asyncio.wait_for(run(), timeout=200))
        assert '/stores/Store123/check' in FakeFga.paths
        assert '/stores/Store123/batch-check' in FakeFga.paths
    finally:
        process.terminate()
        process.wait(timeout=30)
        log.close()
        proxy.shutdown()
        proxy.server_close()
