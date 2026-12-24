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


def test_retries_timeout_then_succeeds(monkeypatch):
    calls = {'n': 0}
    ok = _FakeResp(200, {})

    def fake_post(*a, **k):
        calls['n'] += 1
        if calls['n'] == 1:
            raise requests.exceptions.Timeout()
        return ok

    _patch_post(monkeypatch, fake_post)
    assert post_with_retry('https://api.example.com', base_delay=0) is ok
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


@pytest.mark.parametrize('kind', ['raw', 'multipart', 'items'])
def test_post_retries_from_the_original_upload_offset(monkeypatch, kind):
    import io

    stream = io.BytesIO(b'skip-payload')
    stream.seek(5)
    bodies = []

    def send(self, request, **kwargs):
        body = request.body
        bodies.append(body.read() if kind == 'raw' else body)
        return _FakeResp(503 if len(bodies) < 3 else 200)

    monkeypatch.setattr(requests.Session, 'send', send)
    parts = {'doc': ('file.txt', stream, 'text/plain')}.items()
    upload = {'data': stream} if kind == 'raw' else {'files': parts if kind == 'items' else list(parts)}
    post_with_retry('https://api.example.com', base_delay=0, **upload)

    assert len(bodies) == 3
    for body in bodies:
        assert b'payload' in body
        assert b'skip-' not in body


@pytest.mark.parametrize('multipart', [False, True])
def test_post_does_not_retry_a_one_shot_upload(monkeypatch, multipart):
    import io

    class Pipe(io.BytesIO):
        def tell(self):
            raise io.UnsupportedOperation('not seekable')

    stream = Pipe(b'payload')
    attempts = []

    def send(self, request, **kwargs):
        body = request.body
        attempts.append(body if multipart else body.read())
        return _FakeResp(429)

    monkeypatch.setattr(requests.Session, 'send', send)
    upload = {'files': {'doc': stream}} if multipart else {'data': stream}
    with pytest.raises(requests.exceptions.HTTPError) as exc:
        post_with_retry('https://api.example.com', base_delay=0, **upload)
    assert exc.value.response.status_code == 429
    assert len(attempts) == 1
    assert b'payload' in attempts[0]


@pytest.mark.parametrize('kind', ['mapping', 'pairs', 'file_entry'])
def test_post_sends_one_shot_form_entries_once(monkeypatch, kind):
    bodies = []

    def send(self, request, **kwargs):
        bodies.append(request.body)
        return _FakeResp(503)

    monkeypatch.setattr(requests.Session, 'send', send)
    values = iter(['a', 'b'])
    if kind == 'file_entry':
        upload = {'files': [iter(('doc', ('a.txt', b'payload')))]}
    else:
        upload = {'data': {'field': values} if kind == 'mapping' else [('field', values)]}
    with pytest.raises(requests.exceptions.HTTPError) as exc:
        post_with_retry('https://api.example.com', base_delay=0, **upload)
    assert exc.value.response.status_code == 503
    assert len(bodies) == 1
    if kind == 'file_entry':
        assert b'payload' in bodies[0]
    else:
        assert bodies[0] == 'field=a&field=b'


@pytest.mark.parametrize('retained', [True, False])
def test_post_retries_only_reusable_form_values(monkeypatch, retained):
    class Values:
        def __init__(self):
            self.values = iter(['a', 'b']) if retained else ['a', 'b']

        def __iter__(self):
            return iter(self.values)

    bodies = []

    def send(self, request, **kwargs):
        bodies.append(request.body)
        return _FakeResp(503 if len(bodies) == 1 else 200)

    monkeypatch.setattr(requests.Session, 'send', send)
    data = {'field': Values()}
    if retained:
        with pytest.raises(requests.exceptions.HTTPError):
            post_with_retry('https://api.example.com', data=data, base_delay=0)
    else:
        post_with_retry('https://api.example.com', data=data, base_delay=0)
    assert bodies == ['field=a&field=b'] * (1 if retained else 2)


def test_post_preserves_the_response_if_rewind_fails(monkeypatch):
    import io

    class BrokenRewind(io.BytesIO):
        def seek(self, offset, whence=0):
            raise io.UnsupportedOperation('cannot rewind')

    responses = []

    def send(self, request, **kwargs):
        responses.append(_FakeResp(503))
        return responses[-1]

    monkeypatch.setattr(requests.Session, 'send', send)
    with pytest.raises(requests.exceptions.HTTPError) as exc:
        post_with_retry('https://api.example.com', files={'doc': BrokenRewind(b'payload')}, base_delay=0)
    assert len(responses) == 1
    assert exc.value.response is responses[0]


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
