# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
CLI parity: the Python CLI and the TypeScript CLI must behave the same.

Every case in the ``*.json`` files beside this file runs through both real CLIs, each as a subprocess
in an empty folder with a clean environment: ``test_case[py-<name>]`` and ``test_case[ts-<name>]``.
A case has a ``name``, a one-line ``why``, ``argv``, and optionally ``env``, ``files`` (name -> text)
and ``server``. Its ``expect`` names what it is about, and only that is compared: ``exit``,
``stdout``, ``stderr``, ``json`` (stdout parsed), ``sent`` (the requests, without sign-in and
sign-out) and ``authorization`` (each connection's handshake ``Authorization`` header, or null).

``{URI}`` in argv, env, files or expect is the fake engine below (``{PORT}`` its port) and ``{DEAD}`` a closed port. ``server`` holds
the fake's replies by ``"<command>:<subcommand>"``, then ``"<command>"``: a response body, or
``{"$error": "text"}`` to refuse the request. Anything not listed gets an empty body.

``ROCKETRIDE_URI`` is the closed port unless the case sets it, so a CLI that ignores its flags never
reaches a real server. With ``"no_connect": true`` it is the fake, and the case fails if anything
reaches it.
"""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from websockets.sync.server import serve

HERE = Path(__file__).resolve().parent
PACKAGES = HERE.parents[3]
PY_ROOTS = [str(PACKAGES / 'client-python' / 'src'), str(PACKAGES / 'client-common' / 'python' / 'src')]
TS_CLI = (
    PACKAGES / 'client-typescript' / 'dist' / 'cli' / 'packages' / 'client-typescript' / 'src' / 'cli' / 'rocketride.js'
)

DEAD = 'http://127.0.0.1:9'
CASE_KEYS = {'name', 'why', 'argv', 'env', 'files', 'server', 'no_connect', 'expect'}
# Variables a child process needs to start at all on Windows; copied when present.
PASS_THROUGH = ('PATH', 'SystemRoot', 'SYSTEMROOT', 'TEMP', 'TMP', 'PATHEXT', 'COMSPEC', 'WINDIR')
CASES = [case for path in sorted(HERE.glob('*.json')) for case in json.loads(path.read_text(encoding='utf-8'))]
assert CASES, 'no CLI parity cases found'


class FakeEngine:
    """A WebSocket server on a free loopback port: records each request and answers from ``replies``."""

    def __init__(self):
        """Start listening on a background thread."""
        self.replies, self.requests, self.handshakes = {}, [], []
        self._server = serve(self._handle, '127.0.0.1', 0)
        self.port = self._server.socket.getsockname()[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self):
        """Stop listening."""
        self._server.shutdown()

    def _handle(self, ws):
        self.handshakes.append(ws.request.headers.get('Authorization'))
        for raw in ws:
            # A binary frame is the JSON message, then a newline and a payload (a file being sent)
            msg = json.loads(raw.split(b'\n', 1)[0] if isinstance(raw, bytes) else raw)
            command, arguments = msg.get('command'), msg.get('arguments') or {}
            self.requests.append({'command': command, 'arguments': arguments})
            body = self.replies.get(f'{command}:{arguments.get("subcommand")}', self.replies.get(command, {}))
            if '$error' in body:
                reply = {'success': False, 'message': body['$error']}
            else:
                reply = {'success': True, 'body': body}
            ws.send(json.dumps({'type': 'response', 'request_seq': msg.get('seq'), 'command': command, **reply}))


@pytest.fixture(scope='module')
def fake():
    engine = FakeEngine()
    yield engine
    engine.stop()


def _command(side, argv, tmp):
    if side == 'ts':
        assert TS_CLI.is_file(), f'{TS_CLI} is missing: run `builder client-typescript:build` first'
        return ['node', str(TS_CLI), *argv]
    # The child pins its own import roots (the engine's embedded interpreter ignores PYTHONPATH). The
    # arguments travel inside the boot code: that interpreter takes its own options (`--pipeline` is
    # one) from its command line, so nothing may follow `-c`.
    # Its stdio is ASCII whatever PYTHONIOENCODING says, so the boot code sets UTF-8, as a normal Python takes from the env
    boot = (
        f'import sys; sys.path[:0] = {PY_ROOTS!r}; sys.argv = ["rocketride", *{argv!r}]; '
        '[s.reconfigure(encoding="utf-8") for s in (sys.stdout, sys.stderr)]; '
        'from rocketride.cli.main import main; main()'
    )
    # The engine's interpreter (how the build runs this suite) writes its own log to stdout; cases
    # compare stdout exactly, so the log goes to a file, as in client-python's test_cli_integration.py
    under_engine = Path(sys.executable).stem.lower() == 'engine'
    return [sys.executable, *([f'--log.file={tmp / "engine.log"}'] if under_engine else []), '-c', boot]


@pytest.mark.parametrize(
    ('case', 'side'),
    [pytest.param(case, side, id=f'{side}-{case["name"]}') for case in CASES for side in ('py', 'ts')],
)
def test_case(case, side, fake, tmp_path):
    """One CLI does what the case's `expect` says."""
    assert set(case) <= CASE_KEYS, f'unknown keys {sorted(set(case) - CASE_KEYS)}'
    assert case.get('expect'), 'a case must expect something'
    fake.replies, fake.requests, fake.handshakes = case.get('server', {}), [], []
    uri = f'http://127.0.0.1:{fake.port}'

    def sub(text):
        return text.replace('{URI}', uri).replace('{PORT}', str(fake.port)).replace('{DEAD}', DEAD)

    cwd, home = tmp_path / 'work', tmp_path / 'home'
    cwd.mkdir()
    home.mkdir()
    for name, text in case.get('files', {}).items():
        (cwd / name).parent.mkdir(parents=True, exist_ok=True)
        (cwd / name).write_text(sub(text), encoding='utf-8', newline='\n')

    env = {k: os.environ[k] for k in PASS_THROUGH if k in os.environ}
    env.update(
        HOME=str(home), USERPROFILE=str(home), TZ='UTC', LANG='C.UTF-8', LC_ALL='C.UTF-8', PYTHONIOENCODING='utf-8'
    )
    env['ROCKETRIDE_URI'] = uri if case.get('no_connect') else DEAD
    env.update({k: sub(v) for k, v in case.get('env', {}).items()})

    proc = subprocess.run(
        _command(side, [sub(a) for a in case['argv']], tmp_path),
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=120,
    )
    stdout, stderr = (b.decode('utf-8', errors='replace').replace('\r\n', '\n') for b in (proc.stdout, proc.stderr))
    try:
        parsed = json.loads(stdout)
    except ValueError:
        parsed = None
    got = {
        'exit': proc.returncode,
        'stdout': stdout,
        'stderr': stderr,
        'json': parsed,
        'sent': [r for r in fake.requests if r['command'] not in ('auth', 'deauth')],
        'authorization': fake.handshakes,
    }
    if case.get('no_connect'):
        assert not fake.requests, f'"no_connect" case, but the CLI sent {json.dumps(fake.requests)}'
    for field, want in json.loads(sub(json.dumps(case['expect']))).items():
        assert json.dumps(got[field], sort_keys=True) == json.dumps(want, sort_keys=True), (
            f'{field}\n    want: {json.dumps(want)}\n    got:  {json.dumps(got[field])}'
        )
