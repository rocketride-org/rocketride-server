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
A binding's end closes its doors.

The claim: TaskEngine._release_binding is defined twice (task_engine.py), the
second definition wins, and it never calls the doors service's end_binding, so
a binding that ends through the engine leaves its door handles, transactions and
pooled connections open until the engine itself ends.

Through the real path: a real DoorsService listener installed as the running
service (service.install), a binding that opens a database handle and begins a
transaction, then the real ``TaskEngine.end_binding`` (the method the server's
end of a binding calls) on a TaskEngine carrying only what that method reads;
node_doors' file-handle release is stubbed (no file store here). After the end:
the binding's handles are gone from the service, its transaction is rolled back
(no backend of the role idle in a transaction), and the handle answers no more.

Live: ``RR_TEST_PG_DSN``, ``RR_AUDIT_PG_ADMIN_DSN``. The role must be the test's alone on its database.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time

import pytest

from ai.account.models import AccountInfo
from tests.ai.egress.doors.audit.test_memory_error_in_listener import _Client, _OneDatabase
from tests.ai.egress.doors.test_service import FakeAccount, FakeEngine, FakeIdentity, _control


def _idle_in_transaction(admin: str, role: str) -> int:
    import psycopg2

    conn = psycopg2.connect(admin)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE state LIKE 'idle in transaction%%' "
                'AND usename = %s',
                (role,),
            )
            return cur.fetchone()[0]
    finally:
        conn.close()


def test_a_binding_ended_through_the_task_engine_closes_its_door_handles_and_rolls_back(monkeypatch):
    """TaskEngine.end_binding: the binding's handle is gone, its transaction rolled back, the handle answers no more."""
    dsn, admin = os.environ.get('RR_TEST_PG_DSN'), os.environ.get('RR_AUDIT_PG_ADMIN_DSN')
    if not dsn or not admin:
        pytest.skip('Set RR_TEST_PG_DSN and RR_AUDIT_PG_ADMIN_DSN')
    from sqlalchemy.engine import make_url

    from ai.egress.doors import service as service_module
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.service import DoorsService
    from ai.modules.task import node_doors
    from ai.modules.task.task_engine import TaskEngine

    role = make_url(dsn).username
    engine = FakeEngine()
    caller = AccountInfo(userId='u0', organization={'id': 'org-b', 'name': 'org-b', 'permissions': [], 'teams': []})
    engine.admit('b0', _control(control_id='=control/b0', key='=control/b0', userId='u0', orgId='org-b'), caller)
    loop = asyncio.new_event_loop()
    ready, box = threading.Event(), {}

    def run_loop():
        asyncio.set_event_loop(loop)
        service = DoorsService(
            identity=FakeIdentity(),
            engine_of={'e1': engine}.get,
            account=FakeAccount(limits={}),
            resolver=_OneDatabase(dsn),
            backends={'database': DatabaseBackend},
        )
        server = loop.run_until_complete(asyncio.start_server(service.serve, '127.0.0.1', 0))
        service_module.install(service, loop)
        box.update(service=service, port=server.sockets[0].getsockname()[1])
        ready.set()
        loop.run_forever()
        loop.run_until_complete(service.aclose())
        server.close()

    thread = threading.Thread(target=run_loop, daemon=True)
    thread.start()
    assert ready.wait(30)
    service = box['service']
    client = _Client(box['port'], 'token-1')
    try:
        baseline = _idle_in_transaction(admin, role)
        handle = client.ask('gw.open', {'instance': 'i1', 'correlationId': 'b0', 'door': 'database'})['body']['handle']
        begun = client.ask('gw.db.begin', {'correlationId': 'b0', 'handle': handle})
        read = client.ask('gw.db.read', {'correlationId': 'b0', 'handle': handle, 'sql': 'SELECT 1 AS one'})
        assert begun.get('success') and read.get('success'), (begun, read)
        time.sleep(0.3)
        open_before = _idle_in_transaction(admin, role) - baseline
        held_before = [h for h in list(service._handles.values()) if h.correlation_id == 'b0']

        # The engine's end of the binding, on the real method; only the file-handle release is stubbed
        async def no_files(*_args, **_kwargs):
            return None

        monkeypatch.setattr(node_doors, 'release_binding', no_files)
        task_engine = TaskEngine.__new__(TaskEngine)
        task_engine.engine_id = 'e1'
        task_engine._bindings = {}
        task_engine._task_metrics = None
        task_engine.debug_message = lambda *_args, **_kwargs: None

        async def end():
            task_engine.end_binding('b0')
            await asyncio.sleep(1.0)  # the release it schedules, and the service's end on its own loop

        asyncio.run(end())
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and _idle_in_transaction(admin, role) - baseline > 0:
            time.sleep(0.2)
        open_after = _idle_in_transaction(admin, role) - baseline
        held_after = [h for h in list(service._handles.values()) if h.correlation_id == 'b0']
        again = client.ask('gw.db.read', {'correlationId': 'b0', 'handle': handle, 'sql': 'SELECT 1 AS one'})
    finally:
        client.close()
        service_module.install(None)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(60)
    print(
        f'\nbefore the end: {len(held_before)} handle(s), {open_before} transaction(s) open; after TaskEngine.end_binding: '
        f'{len(held_after)} handle(s), {open_after} transaction(s) open; the handle then answered {again.get("success")}: '
        f'{str(again.get("body"))[:160]}'
    )
    assert held_before and open_before == 1, 'the setup did not open a handle in a transaction'
    assert not held_after, f'{len(held_after)} handle(s) of the ended binding are still open in the doors service'
    assert open_after == 0, f'{open_after} transaction(s) of the ended binding are still open in the database'
    assert not again.get('success'), "the ended binding's handle still answers"
