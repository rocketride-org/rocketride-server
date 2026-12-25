# Copyright 2026 Aparavi Software AG. MIT License.
"""Uploads: ``upload_file``, its single-use links and ``PUT /mcp/upload/{nonce}`` (plan 4.4).

The real ``/mcp`` and upload route are mounted on a FakeWebServer whose engine clients share one
in-memory store (``conftest.FakeRuns.files``), so each test drives a route the way an app does and
reads what landed in the store, and as whom.
"""

import asyncio
import contextlib
import json
from urllib.parse import urlsplit

import httpx
import pytest

from ai.modules.mcp import apps as apps_mod
from ai.modules.mcp import registry as registry_mod
from ai.modules.mcp.tools import upload as upload_mod

FILES = {'extensions': {'io.modelcontextprotocol/files': {'upload': {}}}}
ASKS = {'elicitation': {'form': {}}}


def _headers(key='rr_alice'):
    return {
        'content-type': 'application/json',
        'accept': 'application/json, text/event-stream',
        'authorization': f'Bearer {key}',
        'MCP-Protocol-Version': '2026-07-28',
        'Mcp-Method': 'tools/call',
        'Mcp-Name': 'upload_file',
    }


@contextlib.asynccontextmanager
async def _mcp_app(monkeypatch):
    """Mount the real `/mcp` and upload route; yield the HTTP client and the shared store."""
    import ai.modules.mcp as mcp_module

    from .conftest import FakeEngineClient, FakeRuns, FakeWebServer

    runs = FakeRuns()
    monkeypatch.setattr(
        mcp_module,
        'make_engine_client',
        lambda config, on_event=None: FakeEngineClient(auth=config.get('rocketride_auth'), runs=runs),
    )
    srv = FakeWebServer()
    mcp_module.initModule(srv, {'mcp_dev_no_auth': True})
    try:
        for handler in srv.app.router.on_startup:
            await handler()
        transport = httpx.ASGITransport(app=srv.app)
        async with httpx.AsyncClient(transport=transport, base_url='http://127.0.0.1:5565') as client:
            yield client, runs.files
    finally:
        for handler in srv.app.router.on_shutdown:
            await handler()


async def _call(app, arguments, capabilities=None, key='rr_alice', **retry):
    """One 2026-07-28 ``tools/call`` of upload_file; return the JSON-RPC result."""
    body = {
        'jsonrpc': '2.0',
        'id': 1,
        'method': 'tools/call',
        'params': {
            'name': 'upload_file',
            'arguments': arguments,
            **retry,
            '_meta': {
                'io.modelcontextprotocol/protocolVersion': '2026-07-28',
                'io.modelcontextprotocol/clientCapabilities': capabilities or {},
            },
        },
    }
    resp = await app.post('/mcp', json=body, headers=_headers(key))
    assert resp.status_code == 200, resp.text[:300]
    lines = resp.text.splitlines() if resp.headers['content-type'].startswith('text/event-stream') else []
    messages = [json.loads(line[5:]) for line in lines if line.startswith('data:')] or [resp.json()]
    return next(m for m in messages if 'result' in m)['result']


async def _link(app, path='up/a.bin', key='rr_alice'):
    result = (await _call(app, {'path': path}, key=key))['structuredContent']
    assert result['ok'] is True, result
    return result


def _put(app, url, data=b'hello', **kwargs):
    return app.put(
        urlsplit(url).path + (f'?{urlsplit(url).query}' if urlsplit(url).query else ''), content=data, **kwargs
    )


@pytest.mark.asyncio
async def test_a_link_stores_one_file_at_its_one_path_as_its_caller_and_works_once(monkeypatch):
    async with _mcp_app(monkeypatch) as (app, files):
        link = await _link(app)
        overridden = await _put(app, link['upload_url'] + '?path=up/other.bin')
        stored = await _put(app, link['upload_url'], b'hello')
        again = await _put(app, link['upload_url'], b'again')

    assert overridden.status_code == 400
    assert stored.status_code == 200 and stored.json()['data'] == {'path': 'up/a.bin', 'bytes': 5}
    assert files == {'up/a.bin': {'data': b'hello', 'auth': 'rr_alice'}}
    assert again.status_code == 404
    assert link['max_bytes'] == registry_mod.MAX_UPLOAD_BYTES == 500_000_000
    assert link['curl'] == f'curl -T <file> "{link["upload_url"]}"'


@pytest.mark.asyncio
async def test_a_stalled_close_does_not_hold_the_upload_answer(monkeypatch):
    from .conftest import FakeEngineClient

    release, finished = asyncio.Event(), asyncio.Event()

    async def _slow_close(self):
        await release.wait()
        finished.set()

    async with _mcp_app(monkeypatch) as (app, files):
        link = await _link(app)
        monkeypatch.setattr(apps_mod, 'CLOSE_TIMEOUT_SECONDS', 0.01)
        monkeypatch.setattr(FakeEngineClient, 'close', _slow_close)
        stored = await asyncio.wait_for(_put(app, link['upload_url']), 5)
        held = finished.is_set()
        release.set()
        await asyncio.wait_for(finished.wait(), 5)

    assert stored.status_code == 200 and files['up/a.bin']['data'] == b'hello'
    assert held is False


@pytest.mark.asyncio
async def test_a_link_expires_after_an_hour(monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(registry_mod, '_now', lambda: clock[0])
    async with _mcp_app(monkeypatch) as (app, files):
        link = await _link(app)
        clock[0] += 3600
        late = await _put(app, link['upload_url'])

    assert late.status_code == 404 and files == {}
    monkeypatch.setenv('MCP_UPLOAD_LINK_SECONDS', '5')
    assert registry_mod.upload_link_seconds() == 5
    monkeypatch.setenv('MCP_UPLOAD_LINK_SECONDS', '99999')
    assert registry_mod.upload_link_seconds() == 3600


@pytest.mark.asyncio
async def test_more_than_the_cap_is_refused_and_nothing_is_saved(monkeypatch):
    async def body():
        for _ in range(4):
            yield b'x' * 10

    async with _mcp_app(monkeypatch) as (app, files):
        link = await _link(app)
        declared = await _put(app, link['upload_url'], headers={'content-length': str(500_000_001)})
        monkeypatch.setattr(registry_mod, 'MAX_UPLOAD_BYTES', 32)
        small = await _link(app, 'up/b.bin')
        streamed = await _put(app, small['upload_url'], body())
        after = await _put(app, link['upload_url'], b'fits')

    assert declared.status_code == 413
    assert streamed.status_code == 413
    assert after.status_code == 200
    assert files == {'up/a.bin': {'data': b'fits', 'auth': 'rr_alice'}}


@pytest.mark.asyncio
async def test_an_app_that_sends_the_file_itself_gets_a_target_then_the_saved_path(monkeypatch):
    file = {'id': 'file-1', 'name': 'report.pdf', 'mimeType': 'application/pdf', 'size': 7}
    async with _mcp_app(monkeypatch) as (app, files):
        asked = await _call(app, {'path': 'up/report.pdf', 'file': file}, FILES)
        target = asked['uploads'][0]
        sent = await _put(app, target['url'], b'pdfdata', headers=target['headers'])
        done = await _call(app, {'path': 'up/report.pdf', 'file': file}, FILES, requestState=asked['requestState'])
        unready = await _call(app, {'path': 'up/report.pdf', 'file': file})

    assert asked['resultType'] == 'upload_required' and target['fileId'] == 'file-1'
    assert (target['method'], target['credentials']) == ('PUT', 'omit')
    assert sent.status_code == 200
    assert done['structuredContent'] == {'ok': True, 'saved': True, 'path': 'up/report.pdf', 'bytes': 7}
    assert files['up/report.pdf']['data'] == b'pdfdata'
    assert unready['structuredContent']['error_type'] == 'InvalidArguments'


@pytest.mark.asyncio
@pytest.mark.parametrize(('proxied', 'local'), [({}, True), ({'X-Forwarded-For': '203.0.113.5'}, False)])
async def test_a_chatgpt_file_is_downloaded_into_the_store(monkeypatch, proxied, local):
    class Response:
        def iter_content(self, size):
            return iter([b'chat', b'gpt'])

        def close(self):
            pass

    seen = []
    monkeypatch.setattr(upload_mod, '_get', lambda url, local: seen.append((url, local)) or (Response(), Response()))
    attached = {'download_url': 'https://files.example/f', 'file_id': 'file-9'}
    async with _mcp_app(monkeypatch) as (app, files):
        app.headers.update(proxied)
        result = (await _call(app, {'path': 'up/chat.txt', 'chatgpt_file': attached}))['structuredContent']

    assert result == {'ok': True, 'saved': True, 'path': 'up/chat.txt', 'bytes': 7}
    assert files['up/chat.txt']['data'] == b'chatgpt'
    assert seen == [('https://files.example/f', local)]


@pytest.mark.asyncio
async def test_a_download_that_drops_part_way_is_a_download_failure_and_saves_nothing(monkeypatch):
    import requests

    class Response:
        def iter_content(self, size):
            yield b'part'
            raise requests.ConnectionError('Read timed out.')

        def close(self):
            pass

    monkeypatch.setattr(upload_mod, '_get', lambda url, local: (Response(), Response()))
    attached = {'download_url': 'https://files.example/f', 'file_id': 'file-9'}
    async with _mcp_app(monkeypatch) as (app, files):
        result = (await _call(app, {'path': 'up/chat.txt', 'chatgpt_file': attached}))['structuredContent']

    assert result['error_type'] == 'DownloadFailed'
    assert files == {}


def test_off_a_laptop_engine_a_download_link_must_be_https_to_a_public_address():
    with pytest.raises(ValueError, match='https'):
        upload_mod._get('http://files.example/f', False)
    with pytest.raises(ValueError, match='non-public'):
        upload_mod._get('https://127.0.0.1/f', False)


@pytest.mark.asyncio
async def test_saving_into_org_asks_first_and_declining_stops_it(monkeypatch):
    async with _mcp_app(monkeypatch) as (app, files):
        asked = await _call(app, {'path': '@org/up/a.bin'}, ASKS)
        no = await _call(
            app,
            {'path': '@org/up/a.bin'},
            ASKS,
            requestState=asked['requestState'],
            inputResponses={'confirm': {'action': 'decline'}},
        )

    assert asked['resultType'] == 'input_required' and '@org/up/a.bin' in json.dumps(asked['inputRequests'])
    assert no['structuredContent']['error_type'] == 'Declined'
    assert files == {}


def test_a_callers_33rd_live_link_drops_their_oldest_and_no_one_elses(monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(registry_mod, '_now', lambda: clock[0])
    tasks = registry_mod.TaskRegistry()
    cap = registry_mod.MAX_UPLOAD_LINKS_PER_CALLER
    assert cap == 32
    bobs = tasks.issue_upload_link('up/bob.bin', 'rr_bob')
    alices = [tasks.issue_upload_link(f'up/{i}.bin', 'rr_alice') for i in range(cap)]
    assert all(tasks.upload_link(link.nonce) == link for link in alices)

    newest = tasks.issue_upload_link('up/newest.bin', 'rr_alice')

    assert tasks.upload_link(alices[0].nonce) is None and tasks.redeem_upload_link(alices[0].nonce) is None
    assert [tasks.upload_link(link.nonce) for link in alices[1:]] == alices[1:]
    assert tasks.upload_link(newest.nonce) == newest
    assert tasks.upload_link(bobs.nonce) == bobs
