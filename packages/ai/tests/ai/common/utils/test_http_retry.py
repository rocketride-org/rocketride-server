# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Unit tests for ``ai.common.utils.http_retry.post_with_retry`` — the shared
tenacity-based POST-with-retry helper used by tool nodes.

Run with::

    pytest packages/ai/tests/ai/common/utils/test_http_retry.py -v
"""

from __future__ import annotations

import socket
import threading

import pytest
import requests

from ai.common.utils import get_with_retry, post_with_retry


class _FakeResp:
    def __init__(self, status_code: int, payload=None):
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self):
        if self.status_code >= 400:
            err = requests.exceptions.HTTPError(f'HTTP {self.status_code}')
            err.response = self
            raise err

    def json(self):
        return self._payload


def _patch_post(monkeypatch, fn):
    """Stand in for the POST the helper sends.

    With no ``client`` passed the helper sends on a session of its own now, built through
    ``no_cookie_session`` so it reads nothing from the environment and keeps no cookie through a
    redirect. So the place to stand in is the class's method rather than the module function --
    and the bound session is dropped here, so every fake below keeps the signature it had.
    """
    monkeypatch.setattr(requests.Session, 'post', lambda _self, *a, **k: fn(*a, **k))


def test_returns_response_on_success(monkeypatch):
    ok = _FakeResp(200, {'ok': True})
    _patch_post(monkeypatch, lambda *a, **k: ok)
    assert post_with_retry('https://api.example.com', base_delay=0) is ok


def test_retries_connect_timeout_then_succeeds(monkeypatch):
    calls = {'n': 0}
    ok = _FakeResp(200, {})

    def fake_post(*a, **k):
        calls['n'] += 1
        if calls['n'] == 1:
            raise requests.exceptions.ConnectTimeout()
        return ok

    _patch_post(monkeypatch, fake_post)
    assert post_with_retry('https://api.example.com', base_delay=0) is ok
    assert calls['n'] == 2


def test_post_read_timeout_is_raised_without_sending_the_post_again(monkeypatch):
    # The server may already be acting on the POST (a paid generation): sent again it would run twice
    calls = {'n': 0}

    def fake_post(*a, **k):
        calls['n'] += 1
        raise requests.exceptions.ReadTimeout()

    _patch_post(monkeypatch, fake_post)
    with pytest.raises(requests.exceptions.ReadTimeout):
        post_with_retry('https://api.example.com', base_delay=0)
    assert calls['n'] == 1


def test_post_body_read_timeout_is_raised_without_sending_the_post_again(monkeypatch):
    # requests wraps a read timeout on the answer's body in a ConnectionError
    from urllib3.exceptions import ReadTimeoutError

    calls = {'n': 0}

    def fake_post(*a, **k):
        calls['n'] += 1
        raise requests.exceptions.ConnectionError(ReadTimeoutError(None, None, 'Read timed out.'))

    _patch_post(monkeypatch, fake_post)
    with pytest.raises(requests.exceptions.ConnectionError):
        post_with_retry('https://api.example.com', base_delay=0)
    assert calls['n'] == 1


@pytest.mark.full
def test_post_whose_body_stalls_is_raised_without_sending_the_post_again():
    # requests raises a stalled body's read timeout as a ConnectionError: a real server answers headers, then waits
    received = []
    release = threading.Event()

    def serve(listener):
        while not release.is_set():
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            received.append(conn.recv(65536))
            conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n{')
            release.wait(5)
            conn.close()

    with socket.create_server(('127.0.0.1', 0)) as listener:
        listener.settimeout(5)
        thread = threading.Thread(target=serve, args=(listener,), daemon=True)
        thread.start()
        try:
            with pytest.raises(requests.exceptions.ConnectionError, match='Read timed out'):
                post_with_retry(f'http://127.0.0.1:{listener.getsockname()[1]}/', timeout=0.2, base_delay=0)
        finally:
            release.set()
            thread.join(5)
    assert len(received) == 1


@pytest.mark.parametrize('status', [504, 524])
def test_post_gateway_timeout_is_raised_without_sending_the_post_again(monkeypatch, status):
    # A proxy stopped waiting; the provider may still be acting on the POST, as after a read timeout
    calls = {'n': 0}

    def fake_post(*a, **k):
        calls['n'] += 1
        return _FakeResp(status)

    _patch_post(monkeypatch, fake_post)
    with pytest.raises(requests.exceptions.HTTPError):
        post_with_retry('https://api.example.com', base_delay=0)
    assert calls['n'] == 1


@pytest.mark.parametrize('status', [504, 524])
def test_get_retries_a_gateway_timeout_then_succeeds(monkeypatch, status):
    calls = {'n': 0}
    ok = _FakeResp(200, {})

    def fake_get(*a, **k):
        calls['n'] += 1
        return _FakeResp(status) if calls['n'] == 1 else ok

    _patch_get(monkeypatch, fake_get)
    assert get_with_retry('https://api.example.com', base_delay=0) is ok
    assert calls['n'] == 2


def test_retries_429_then_succeeds(monkeypatch):
    calls = {'n': 0}
    ok = _FakeResp(200, {})

    def fake_post(*a, **k):
        calls['n'] += 1
        return _FakeResp(429) if calls['n'] == 1 else ok

    _patch_post(monkeypatch, fake_post)
    assert post_with_retry('https://api.example.com', base_delay=0) is ok
    assert calls['n'] == 2


def test_retries_5xx_then_succeeds(monkeypatch):
    calls = {'n': 0}
    ok = _FakeResp(200, {})

    def fake_post(*a, **k):
        calls['n'] += 1
        return _FakeResp(500) if calls['n'] == 1 else ok

    _patch_post(monkeypatch, fake_post)
    assert post_with_retry('https://api.example.com', base_delay=0) is ok
    assert calls['n'] == 2


def test_does_not_retry_4xx(monkeypatch):
    calls = {'n': 0}

    def fake_post(*a, **k):
        calls['n'] += 1
        return _FakeResp(404)

    _patch_post(monkeypatch, fake_post)
    with pytest.raises(requests.exceptions.HTTPError):
        post_with_retry('https://api.example.com', base_delay=0)
    assert calls['n'] == 1  # no retry on a non-429 4xx


def test_post_forwards_files_for_multipart(monkeypatch):
    seen = {}

    def fake_post(url, **kwargs):
        seen.update(kwargs)
        return _FakeResp(200, {})

    _patch_post(monkeypatch, fake_post)
    post_with_retry('https://api.example.com', files={'field': (None, 'value')}, base_delay=0)
    assert seen['files'] == {'field': (None, 'value')}
    assert seen['json'] is None  # json and files are independent passthroughs


def test_reraises_after_exhausting_attempts(monkeypatch):
    calls = {'n': 0}

    def fake_post(*a, **k):
        calls['n'] += 1
        raise requests.exceptions.ConnectionError('refused')

    _patch_post(monkeypatch, fake_post)
    with pytest.raises(requests.exceptions.ConnectionError):
        post_with_retry('https://api.example.com', max_attempts=3, base_delay=0)
    assert calls['n'] == 3


# --- get_with_retry (shares _retrying / _is_retryable with post_with_retry) ---


def _patch_get(monkeypatch, fn):
    """Stand in for the GET the helper sends; see :func:`_patch_post` for why it is the class."""
    monkeypatch.setattr(requests.Session, 'get', lambda _self, *a, **k: fn(*a, **k))


def test_get_returns_response_on_success(monkeypatch):
    ok = _FakeResp(200, {'ok': True})
    _patch_get(monkeypatch, lambda *a, **k: ok)
    assert get_with_retry('https://api.example.com', base_delay=0) is ok


def test_get_retries_read_timeout_then_succeeds(monkeypatch):
    calls = {'n': 0}
    ok = _FakeResp(200, {})

    def fake_get(*a, **k):
        calls['n'] += 1
        if calls['n'] == 1:
            raise requests.exceptions.ReadTimeout()
        return ok

    _patch_get(monkeypatch, fake_get)
    assert get_with_retry('https://api.example.com', base_delay=0) is ok
    assert calls['n'] == 2


def test_get_retries_429_then_succeeds(monkeypatch):
    calls = {'n': 0}
    ok = _FakeResp(200, {})

    def fake_get(*a, **k):
        calls['n'] += 1
        return _FakeResp(429) if calls['n'] == 1 else ok

    _patch_get(monkeypatch, fake_get)
    assert get_with_retry('https://api.example.com', base_delay=0) is ok
    assert calls['n'] == 2


def test_get_retries_5xx_then_succeeds(monkeypatch):
    calls = {'n': 0}
    ok = _FakeResp(200, {})

    def fake_get(*a, **k):
        calls['n'] += 1
        return _FakeResp(503) if calls['n'] == 1 else ok

    _patch_get(monkeypatch, fake_get)
    assert get_with_retry('https://api.example.com', base_delay=0) is ok
    assert calls['n'] == 2


def test_get_does_not_retry_4xx(monkeypatch):
    calls = {'n': 0}

    def fake_get(*a, **k):
        calls['n'] += 1
        return _FakeResp(404)

    _patch_get(monkeypatch, fake_get)
    with pytest.raises(requests.exceptions.HTTPError):
        get_with_retry('https://api.example.com', base_delay=0)
    assert calls['n'] == 1  # no retry on a non-429 4xx
