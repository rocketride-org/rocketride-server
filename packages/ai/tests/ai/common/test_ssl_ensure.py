"""Unit tests for ai.common.ssl.ensure() and the entry points that call it.

Covers what the module's docstring promises:

- ensure() switches the ssl module to the OS trust store (truststore). A
  truststore that cannot be imported or injected falls back to certifi's
  bundle, says so in one debug line, and never stops the process from
  starting.
- The server's entry point (ai/eaas.py) switches before any import of its
  own, and only when it is the process's main script, never when a test
  imports it. (The task's entry point, ai/node.py, is pinned in
  tests/ai/test_node.py: the switch comes right after the run's packages are
  resolved and before anything else.)
- In a fresh process that switched as it started, a library that keeps its own
  reference to ssl.SSLContext (botocore) builds and configures a context, where
  imported before the switch it recursed until the process died.
- Under the switch, a context the outbound helpers build still trusts the
  operator's CA (RR_OUTBOUND_CA_FILE) in a real handshake.

Run from project root:
  PYTHONPATH=packages/ai/src python -m pytest \
    packages/ai/tests/ai/common/test_ssl_ensure.py -v
"""

import importlib.util
import inspect
import json
import os
import runpy
import socket
import ssl
import subprocess
import sys
import types
from pathlib import Path

import pytest

import ai.common.ssl as ssl_module

#: The server's entry point, run here as the engine runs it
_EAAS = Path(ssl_module.__file__).resolve().parents[2] / 'eaas.py'

#: The local TLS servers the transport tests use
_TLS_HELPER = Path(__file__).parent / 'utils' / 'tls_test_server.py'


@pytest.fixture(autouse=True)
def reset_fallback_env(monkeypatch):
    """Clear the env vars the fallback writes, and put them back after the test."""
    for name in ('SSL_CERT_FILE', 'REQUESTS_CA_BUNDLE'):
        # Set first: monkeypatch only undoes what it recorded, and it records nothing when it
        # deletes a variable that is not set. The fallback writes straight into os.environ, so
        # without this its fake bundle path stayed set for every test that ran afterwards.
        monkeypatch.setenv(name, '')
        monkeypatch.delenv(name)
    yield


@pytest.fixture
def debug_lines(monkeypatch):
    """The lines ensure() writes to the engine's debug log."""
    lines = []
    monkeypatch.setattr(ssl_module, 'debug', lines.append)
    return lines


@pytest.fixture
def fake_certifi(monkeypatch):
    """Install a certifi double pointing at a known bundle path."""
    certifi = types.ModuleType('certifi')
    certifi.where = lambda: '/fake/cacert.pem'
    monkeypatch.setitem(sys.modules, 'certifi', certifi)
    return certifi


@pytest.fixture
def fake_truststore(monkeypatch):
    """Install a truststore double that records injection calls."""
    calls = []
    truststore = types.ModuleType('truststore')
    truststore.inject_into_ssl = lambda: calls.append(1)
    monkeypatch.setitem(sys.modules, 'truststore', truststore)
    return calls


@pytest.fixture
def os_trust_store():
    """
    Switch this test process to the OS trust store, as an entry point does at its start, and switch it back after.

    For the tests of code that must work under the switch only, never autouse: a test process is not started
    through an entry point, so it runs on the original ssl.SSLContext unless a test asks for this.
    """
    truststore = pytest.importorskip('truststore')
    original = ssl.SSLContext
    truststore.inject_into_ssl()
    assert ssl.SSLContext is truststore.SSLContext
    yield
    truststore.extract_from_ssl()
    assert ssl.SSLContext is original


def _tls_test_server():
    """The transport tests' local TLS servers, loaded by path as their own tests load them."""
    spec = importlib.util.spec_from_file_location('ssl_ensure_tls_test_server', _TLS_HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# ensure()
# ---------------------------------------------------------------------------


def test_switches_to_the_os_trust_store(fake_truststore, debug_lines):
    ssl_module.ensure()

    assert fake_truststore == [1]
    assert debug_lines == []
    assert 'SSL_CERT_FILE' not in os.environ


def test_a_truststore_that_cannot_be_imported_falls_back_to_certifi(monkeypatch, fake_certifi, debug_lines):
    """No truststore at all: certifi's bundle, one debug line, and the ssl module as it was."""
    original = ssl.SSLContext
    monkeypatch.setitem(sys.modules, 'truststore', None)

    # No exception escapes: a trust store problem must not stop the process from starting.
    ssl_module.ensure()

    assert os.environ['SSL_CERT_FILE'] == '/fake/cacert.pem'
    assert os.environ['REQUESTS_CA_BUNDLE'] == '/fake/cacert.pem'
    assert ssl.SSLContext is original
    assert len(debug_lines) == 1 and "certifi's bundle" in debug_lines[0]


def test_failed_injection_falls_back_to_certifi(monkeypatch, fake_certifi, debug_lines):
    """An inject_into_ssl() failure takes the same fallback."""
    truststore = types.ModuleType('truststore')

    def boom():
        raise RuntimeError('unsupported platform')

    truststore.inject_into_ssl = boom
    monkeypatch.setitem(sys.modules, 'truststore', truststore)

    ssl_module.ensure()

    assert os.environ['SSL_CERT_FILE'] == '/fake/cacert.pem'
    assert len(debug_lines) == 1 and 'unsupported platform' in debug_lines[0]


def test_without_certifi_either_ensure_still_returns(monkeypatch, debug_lines):
    """When both paths fail, the ssl module is left as it was and the process goes on."""
    original = ssl.SSLContext
    monkeypatch.setitem(sys.modules, 'truststore', None)
    monkeypatch.setitem(sys.modules, 'certifi', None)

    ssl_module.ensure()

    assert ssl.SSLContext is original
    assert 'SSL_CERT_FILE' not in os.environ
    assert len(debug_lines) == 1 and 'certifi too' in debug_lines[0]


# ---------------------------------------------------------------------------
# The server's entry point
# ---------------------------------------------------------------------------


def _run_eaas(monkeypatch, run_name):
    """
    Run ai/eaas.py under ``run_name``, as the engine runs it, up to the point where it would serve.

    The server's coroutine is not run: ``asyncio.run`` records that it was reached and closes it. ``sys.path`` is
    the test's own copy, since the file drops a first entry that ends in ``ai`` as it starts.

    Returns:
        The calls, in order: ``('trust store', names the file had bound then)`` and ``'serve'``.
    """
    import asyncio

    calls = []

    def switch():
        # The file's own globals at the moment of the switch: the names its imports had bound by then
        calls.append(('trust store', set(inspect.currentframe().f_back.f_globals)))

    def serve(coroutine):
        coroutine.close()
        calls.append('serve')

    monkeypatch.setattr(ssl_module, 'ensure', switch)
    monkeypatch.setattr(asyncio, 'run', serve)
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.setattr(sys, 'argv', [str(_EAAS)])
    runpy.run_path(str(_EAAS), run_name=run_name)
    return calls


def test_the_server_switches_before_any_import_of_its_own(monkeypatch):
    calls = _run_eaas(monkeypatch, '__main__')

    assert [call if call == 'serve' else call[0] for call in calls] == ['trust store', 'serve']
    bound = calls[0][1]
    # None of the file's imports had run: no library it loads could hold the class the switch replaces
    assert not bound & {'argparse', 'asyncio', 'warning', 'check_server_environment', 'RUNTIMES', 'WebServer'}


def test_the_server_imported_as_a_module_switches_nothing(monkeypatch):
    """A test (or any importer) of ai.eaas leaves its process's ssl module alone, and starts no server."""
    assert _run_eaas(monkeypatch, 'eaas_imported') == []


def test_the_server_starts_when_the_trust_store_cannot_be_switched(monkeypatch, fake_certifi, debug_lines):
    """The real switch, with no truststore to switch to: the server still reaches the point where it serves."""
    import asyncio

    served = []
    monkeypatch.setitem(sys.modules, 'truststore', None)
    monkeypatch.setattr(asyncio, 'run', lambda coroutine: served.append(coroutine.close()))
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.setattr(sys, 'argv', [str(_EAAS)])

    runpy.run_path(str(_EAAS), run_name='__main__')

    assert served == [None]
    assert os.environ['SSL_CERT_FILE'] == '/fake/cacert.pem'
    assert len(debug_lines) == 1


# ---------------------------------------------------------------------------
# In a process that switched as it started
# ---------------------------------------------------------------------------

#: A fresh engine process: the start-up switch, then botocore, which keeps its own reference to ssl.SSLContext
_SWITCH_THEN_BOTOCORE = """
import json, ssl, sys
sys.path[:] = json.loads(sys.argv[1])
from ai.common.ssl import ensure
ensure()
import truststore
assert ssl.SSLContext is truststore.SSLContext, ssl.SSLContext
import botocore.httpsession
context = botocore.httpsession.create_urllib3_context()
context.options |= ssl.OP_NO_COMPRESSION
print(type(context).__module__)
"""


@pytest.mark.full
def test_a_library_imported_after_the_switch_configures_its_contexts():
    """
    The botocore library copies ssl.SSLContext as it is imported: after the start-up switch, it copies truststore's.

    Imported before, the same calls recursed in the original class's ``options`` setter until the process died of
    a stack overflow. A process of its own: this test process did not switch as it started, and may hold botocore
    already.
    """
    if importlib.util.find_spec('botocore') is None:
        pytest.skip('botocore is not installed')
    result = subprocess.run(
        [sys.executable, '-c', _SWITCH_THEN_BOTOCORE, json.dumps(sys.path)],
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().splitlines()[-1] == 'truststore._api'


@pytest.fixture
def operator_ca_server(tmp_path):
    """
    A local HTTPS server whose certificate is its own CA, standing for one the operator's CA file names.

    Listed before ``os_trust_store`` wherever both are used, so the server's context is built first: built under
    the switch, a server's context asks every client for a certificate chain and refuses it (truststore checks
    peers on both ends).

    Yields:
        ``(the CA's PEM text, the server's port)``.
    """
    tls = _tls_test_server()
    cert, key = tls.make_cert(tmp_path, 'RocketRide test operator CA')
    server, port = tls.serve_https(cert, key)
    yield Path(cert).read_text(encoding='ascii'), port
    server.shutdown()
    server.server_close()


@pytest.mark.full
def test_under_the_switch_the_operators_ca_is_trusted(operator_ca_server, os_trust_store, monkeypatch):
    """RR_OUTBOUND_CA_FILE still reaches a context built under the switch: a server it signs is reached."""
    from ai.common.utils import outbound

    pem, port = operator_ca_server

    monkeypatch.setattr(outbound, '_current', outbound.Outbound(ca_pem=pem))
    assert _handshake(outbound.ssl_context(system_store=True), port).startswith('TLS')

    # Without it, the OS store alone does not trust the server
    monkeypatch.setattr(outbound, '_current', None)
    with pytest.raises(ssl.SSLCertVerificationError):
        _handshake(outbound.ssl_context(system_store=True), port)


def _handshake(context, port):
    """Open TLS to 127.0.0.1:``port`` with ``context``; the protocol version agreed."""
    with socket.create_connection(('127.0.0.1', port), timeout=5) as raw:
        with context.wrap_socket(raw, server_hostname='127.0.0.1') as wrapped:
            return wrapped.version()
