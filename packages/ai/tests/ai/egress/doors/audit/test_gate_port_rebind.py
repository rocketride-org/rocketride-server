# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Doors audit, section 3 item 14 and area F: no other process of the same user can take the gate's loopback port.

A node runs in a task subprocess of the same user on the same host. If it
could bind the gate's port, libpq's next connect (and the one-time token in
its password) would reach the node. The claim (pg_gate.py:43): the listener
is bound exclusively (``SO_EXCLUSIVEADDRUSE`` on Windows). The attack runs
from a SECOND process, as a node would, with every bind it could try.

Live: ``RR_TEST_PG_DSN``; skipped without it.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

#: The second process: try every bind of the port a node could, print each outcome.
_ATTACKER = r"""
import socket, sys
port = int(sys.argv[1])
for host, opts in (('127.0.0.1', ['SO_REUSEADDR']), ('127.0.0.1', []), ('0.0.0.0', ['SO_REUSEADDR']),
                   ('0.0.0.0', []), ('localhost', ['SO_REUSEADDR'])):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    for opt in opts:
        s.setsockopt(socket.SOL_SOCKET, getattr(socket, opt), 1)
    try:
        s.bind((host, port))
        s.listen(1)
        print('BOUND', host, opts)
    except OSError as exc:
        print('refused', host, opts, exc.errno)
    finally:
        s.close()
"""


def test_a_second_process_cannot_bind_the_gates_address():
    """
    Every bind of the gate's own address (127.0.0.1 / localhost and its port) by another process is refused.

    DA-10: the wildcard address on the same port (0.0.0.0:<port>) CAN be bound by another process; the gate's
    docstring says so, and the next test proves libpq's connection to 127.0.0.1 never reaches such a listener.
    """
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to open a real gate')
    from ai.egress.doors.memory import DoorMemory
    from ai.egress.doors.pg_gate import open_gate

    gate = open_gate(dsn, connect_timeout=10, party='audit', memory=DoorMemory())
    try:
        port = int(gate.libpq_params()['port'])
        out = subprocess.run(
            [sys.executable, '-c', _ATTACKER, str(port)], capture_output=True, text=True, timeout=60
        ).stdout
    finally:
        gate.close()
    print(out)
    own = [line for line in out.splitlines() if line.startswith(('BOUND 127.0.0.1', 'BOUND localhost'))]
    assert not own, f"another process bound the gate's address on port {port}:\n{out}"


#: The second process holds 0.0.0.0:<port> listening and prints the first bytes of anything it accepts.
_CATCHER = r"""
import socket, sys, time
port, seconds = int(sys.argv[1]), float(sys.argv[2])
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.bind(('0.0.0.0', port))
s.listen(8)
s.settimeout(0.2)
print('LISTENING', flush=True)
end = time.time() + seconds
while time.time() < end:
    try:
        c, peer = s.accept()
    except socket.timeout:
        continue
    c.settimeout(1)
    try:
        data = c.recv(256)
    except OSError:
        data = b''
    print('CAUGHT', peer, data[:80], flush=True)
    c.close()
"""


def test_a_wildcard_listener_on_the_gates_port_never_receives_the_doors_login():
    """Another process listens on 0.0.0.0:<gate port>; the door logs in through the gate 20 times: none reaches it."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to open a real gate')
    psycopg2 = pytest.importorskip('psycopg2')
    from ai.egress.doors.memory import DoorMemory
    from ai.egress.doors.pg_gate import libpq_timeout, open_gate

    caught, logins = [], 0
    for _ in range(20):
        gate = open_gate(dsn, connect_timeout=10, party='audit', memory=DoorMemory())
        port = int(gate.libpq_params()['port'])
        catcher = subprocess.Popen([sys.executable, '-c', _CATCHER, str(port), '3'], stdout=subprocess.PIPE, text=True)
        try:
            ready = catcher.stdout.readline()
            if 'LISTENING' not in ready:
                gate.close()
                continue
            conn = psycopg2.connect(connect_timeout=libpq_timeout(gate), **gate.libpq_params())
            with conn.cursor() as cur:
                cur.execute('SELECT 1')
                logins += cur.fetchone()[0]
            conn.close()
        finally:
            out = catcher.communicate(timeout=30)[0]
            gate.close()
        caught += [line for line in out.splitlines() if line.startswith('CAUGHT')]
    print(f'\nlogins through the gate: {logins}; caught by the wildcard listener: {caught}')
    assert not caught, f'the wildcard listener received the door connection: {caught}'
