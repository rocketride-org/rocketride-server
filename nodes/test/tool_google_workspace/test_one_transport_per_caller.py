# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Google Workspace keeps its per-thread transports on the caller's IGlobal, and endGlobal closes them.

The IGlobal builds one discovery service per access tier and adopts it into
its own per-thread transports: every request a thread sends on it reuses that
thread's one transport, which reads no proxy or trust roots from the
environment. endGlobal closes the service and every transport. Nothing of a
caller's is kept at module scope. The Google libraries are stand-ins, so
nothing reaches Google. Nothing from the engine is imported at module scope.
"""

from __future__ import annotations

import importlib
import sys
import threading
from types import SimpleNamespace


class _Recorder:
    """What the stand-ins built and closed."""

    def __init__(self):
        self.services = []
        self.transports = []
        self.closed = []


def _stand_ins(monkeypatch, rec: _Recorder) -> None:
    """The transport libraries as stand-ins that record what they build and close."""

    class Http:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def close(self):
            rec.closed.append(self)

    class AuthorizedHttp:
        def __init__(self, credentials, http=None):
            self.credentials = credentials
            self.http = http
            rec.transports.append(self)

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_args, **_kwargs: None))
    monkeypatch.setitem(sys.modules, 'httplib2', SimpleNamespace(Http=Http))
    monkeypatch.setitem(sys.modules, 'google_auth_httplib2', SimpleNamespace(AuthorizedHttp=AuthorizedHttp))


def _service(rec: _Recorder, cfg, scopes):
    """A discovery service as build_service returns one: its own transport, and close()."""

    class Service:
        def __init__(self):
            self._http = SimpleNamespace(credentials=object(), http=SimpleNamespace(timeout=60))
            self.closed = False

        def close(self):
            self.closed = True

    service = Service()
    rec.services.append(service)
    return service


def test_transports_are_the_callers_and_end_global_closes_them(monkeypatch):
    rec = _Recorder()
    _stand_ins(monkeypatch, rec)
    lifecycle = importlib.import_module('nodes.tool_google_workspace.IGlobal')
    google_client = importlib.import_module('nodes.tool_google_workspace.google_client')
    sheets = importlib.import_module('nodes.tool_google_workspace.sheets.IGlobal')
    monkeypatch.setattr(lifecycle, 'build_service', lambda svc, auth, cfg, scopes: _service(rec, cfg, scopes))

    class _Global(sheets.IGlobal):
        """The Sheets IGlobal with the control's config the engine would give it."""

        config = {'authType': 'service'}

    glb = _Global()
    glb.beginGlobal()

    # One service per tier, built once however many calls ask for it
    service = glb.service_for('write')
    assert glb.service_for('write') is service and len(rec.services) == 1

    def send(seen):
        request = SimpleNamespace(method='GET', http=service._http, execute=lambda http=None: seen.append(http) or {})
        google_client.execute(sheets.IGlobal.SERVICE, request)

    # Two calls on this thread reuse its one transport; another thread gets its own
    here, there = [], []
    send(here)
    send(here)
    worker = threading.Thread(target=lambda: (send(there), send(there)))
    worker.start()
    worker.join()
    assert here[0] is here[1] and there[0] is there[1] and here[0] is not there[0]
    assert rec.transports == [here[0], there[0]]

    # They read nothing from the environment: no proxy, and their own trust roots
    for transport in rec.transports:
        assert transport.http.kwargs['proxy_info'] is None
        assert transport.http.kwargs['ca_certs']
        assert transport.http.kwargs['timeout'] == 60

    # Nothing of the caller's at module scope
    assert not hasattr(google_client, '_thread_transport')
    assert rec.closed == [] and not service.closed

    glb.endGlobal()
    assert service.closed
    assert sorted(map(id, rec.closed)) == sorted(id(transport.http) for transport in rec.transports)
