# Copyright 2026 Aparavi Software AG. MIT License.
"""The dropper widget's upload door: ``POST /mcp/upload/{nonce}`` (plan 3.7).

``run_dropper_pipe`` mints a one-time nonce bound to the task it started and
to the caller identity the tool call ran under; the route redeems it once and
forwards the bytes into the task over the CALLER's engine client, with no
credential on the widget's request. These tests drive the real ASGI mount
end to end (the same ``FakeWebServer`` harness as test_identity.py) and, for
the public-path decision, the real ``WebServer`` + ``AuthMiddleware`` (the
harness of test_route_reservation.py).
"""

import contextlib
import json
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest

from ai.modules.mcp import apps, registry as registry_mod
from ai.modules.mcp.registry import TaskRegistry

PIPE = {'schema': 2, 'components': [], 'source': 'x'}

_HEADERS = {
    'content-type': 'application/json',
    'accept': 'application/json, text/event-stream',
    'authorization': 'Bearer rr_e2e_key',
    'MCP-Protocol-Version': '2026-07-28',
}


def _tools_call(name, arguments):
    return {
        'jsonrpc': '2.0',
        'id': 1,
        'method': 'tools/call',
        'params': {
            'name': name,
            'arguments': arguments,
            '_meta': {
                'io.modelcontextprotocol/protocolVersion': '2026-07-28',
                'io.modelcontextprotocol/clientCapabilities': {},
            },
        },
    }


def _tool_result(resp):
    """The tool's JSON result out of a Streamable-HTTP response (SSE or JSON)."""
    assert resp.status_code == 200, resp.text[:300]
    if resp.headers.get('content-type', '').startswith('text/event-stream'):
        messages = [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith('data:')]
    else:
        messages = [resp.json()]
    message = next(m for m in messages if 'result' in m)
    return message['result']['structuredContent']


def _recording_factory(built):
    from .conftest import FakeEngineClient

    def _make(config, on_event=None):
        client = FakeEngineClient(auth=config.get('rocketride_auth'))
        built.append(client)
        return client

    return _make


@contextlib.asynccontextmanager
async def _mcp_app(monkeypatch, built):
    """Mount the real `/mcp` on a FakeWebServer; record every engine client built."""
    import ai.modules.mcp as mcp_module

    from .conftest import FakeWebServer

    monkeypatch.setattr(mcp_module, 'make_engine_client', _recording_factory(built))
    srv = FakeWebServer()
    mcp_module.initModule(srv, {'mcp_dev_no_auth': True})
    try:
        for handler in srv.app.router.on_startup:
            await handler()
        transport = httpx.ASGITransport(app=srv.app)
        async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as client:
            yield client
    finally:
        for handler in srv.app.router.on_shutdown:
            await handler()


async def _start_dropper(app, headers=_HEADERS):
    headers = {**headers, 'Mcp-Method': 'tools/call', 'Mcp-Name': 'run_dropper_pipe'}
    result = _tool_result(
        await app.post('/mcp', json=_tools_call('run_dropper_pipe', {'pipeline': PIPE}), headers=headers)
    )
    assert result['ok'] is True, result
    return result


async def _upload(app, upload_url, **kwargs):
    """POST the widget's multipart body to the route: no header, no query credential."""
    files = kwargs.pop('files', {'file_0': ('a.txt', b'hello', 'text/plain')})
    return await app.post(urlsplit(upload_url).path, files=files, **kwargs)


# --- the registry: nonces live and die with the RUN (its control id) -------

ADDRESS = 'acme.proj.src'


def test_registry_issues_a_nonce_only_for_a_tracked_task():
    tasks = TaskRegistry()
    with pytest.raises(KeyError):
        tasks.issue_upload_nonce(ADDRESS, 'rr_x')
    tasks.add(ADDRESS, instance='c1', pipeline_ref='<inline>')
    nonce = tasks.issue_upload_nonce(ADDRESS, 'rr_x')
    assert nonce and '/' not in nonce and '?' not in nonce
    # the control id names the same entry: every MCP verb hands the registry a control id
    assert tasks.get('c1') == tasks.get(ADDRESS) == {'token': ADDRESS, 'instance': 'c1', 'pipeline_ref': '<inline>'}
    assert tasks.instance_of(ADDRESS) == tasks.instance_of('c1') == 'c1'
    assert tasks.issue_upload_nonce('c1', 'rr_x')


def test_registry_nonce_is_redeemed_exactly_once():
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    nonce = tasks.issue_upload_nonce(ADDRESS, None)
    assert tasks.consume_upload_nonce(nonce) == {'token': ADDRESS, 'instance': 'c1', 'caller_auth': None}
    assert tasks.consume_upload_nonce(nonce) is None
    assert tasks.consume_upload_nonce('never-issued') is None


def test_registry_remove_by_either_handle_drops_the_tasks_nonces_and_keeps_the_others():
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    tasks.add('other.proj.src', instance='c2')
    gone = tasks.issue_upload_nonce(ADDRESS, 'rr_a')
    kept = tasks.issue_upload_nonce('other.proj.src', 'rr_b')
    tasks.remove('c1')  # terminate names the control id
    assert tasks.get(ADDRESS) is None and tasks.instance_of('c1') is None
    assert tasks.consume_upload_nonce(gone) is None
    assert tasks.consume_upload_nonce(kept) == {'token': 'other.proj.src', 'instance': 'c2', 'caller_auth': 'rr_b'}


def test_registry_eviction_drops_the_evicted_tasks_nonces(monkeypatch):
    """A link left unused past a run's default idle ttl no longer holds its run: evicted, its nonce dies with it."""
    monkeypatch.setattr(registry_mod, 'MAX_TASKS', 2)
    clock = [1000.0]
    monkeypatch.setattr(registry_mod, '_now', lambda: clock[0])
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    nonce = tasks.issue_upload_nonce(ADDRESS, None)
    tasks.add('b.proj.src', instance='c2')
    clock[0] += registry_mod.UPLOAD_LINK_IDLE_SECONDS + 1
    tasks.add('c.proj.src', instance='c3')  # the lapsed link's run is the oldest: it goes
    assert tasks.get(ADDRESS) is None
    assert tasks.consume_upload_nonce(nonce) is None


def test_registry_re_add_of_the_same_run_keeps_the_tasks_nonces():
    """`use_existing` attached to the LIVE run: use() answers the same control id, the nonce stays valid."""
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    nonce = tasks.issue_upload_nonce(ADDRESS, None)
    tasks.add(ADDRESS, instance='c1', pipeline_ref='<inline>')
    assert tasks.consume_upload_nonce(nonce) == {'token': ADDRESS, 'instance': 'c1', 'caller_auth': None}


def test_registry_new_run_at_the_same_address_drops_the_earlier_runs_nonces():
    """The address is reused by the next run of the same project/source and the
    engine never calls remove on expiry: a different control id at the address
    is a new run, so the earlier run's nonce must not redeem into it.
    """
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    stale = tasks.issue_upload_nonce(ADDRESS, 'rr_first_caller')
    tasks.add(ADDRESS, instance='c2', pipeline_ref='<inline>')
    assert tasks.consume_upload_nonce(stale) is None
    assert tasks.instance_of(ADDRESS) == 'c2' and tasks.get('c1') is None


def test_registry_refuses_a_replacement_link_for_a_superseded_run():
    """The replacement link a redeemed nonce buys must name the run that nonce
    was minted for: after a fresh launch took the address over, the old control
    id is refused; a same-run re-add keeps it current.
    """
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    bound = tasks.consume_upload_nonce(tasks.issue_upload_nonce(ADDRESS, 'rr_a'))
    assert bound == {'token': ADDRESS, 'instance': 'c1', 'caller_auth': 'rr_a'}
    tasks.add(ADDRESS, instance='c1')
    assert tasks.issue_upload_nonce(ADDRESS, 'rr_a', instance=bound['instance'])
    tasks.add(ADDRESS, instance='c2')  # a fresh launch at the same address
    with pytest.raises(KeyError):
        tasks.issue_upload_nonce(ADDRESS, 'rr_a', instance=bound['instance'])
    assert tasks.issue_upload_nonce(ADDRESS, 'rr_b')  # unqualified minting (run_dropper_pipe) is unaffected


def test_allocate_keys_never_shadows_a_submitted_key():
    assert apps._allocate_keys(['file', 'file', 'file_0']) == ['file_1', 'file_2', 'file_0']
    assert apps._allocate_keys(['file_0', 'file', 'file']) == ['file_0', 'file_1', 'file_2']
    assert apps._allocate_keys(['a', 'b', 'a', 'c']) == ['a_0', 'b', 'a_1', 'c']
    assert apps._allocate_keys(['only']) == ['only']
    assert apps._allocate_keys([]) == []


def test_dropper_csp_admits_the_mcp_origin_next_to_the_engine_origin(tmp_path):
    (tmp_path / 'dropper.html').write_text('<!doctype html>', encoding='utf-8')
    [two] = apps.list_ui_resources(tmp_path, 'https://engine.example', 'https://mcp.example')
    assert two.meta == _csp('https://engine.example', 'https://mcp.example')
    # one engine mounting its own MCP module: one origin, listed once, however each is written
    [one] = apps.list_ui_resources(tmp_path, 'https://api.example', 'https://API.example:443/')
    assert one.meta == _csp('https://api.example')


def _csp(*connect):
    """The CSP every widget declares: where it may connect, and no outside resources."""
    return {'ui': {'csp': {'connectDomains': list(connect), 'resourceDomains': []}}}


@pytest.mark.asyncio
async def test_the_read_result_names_both_origins_as_the_list_entry_does(tmp_path):
    """Hosts read a widget's CSP from resources/read: the dropper's must admit this server's origin there too."""
    from mcp.client import Client

    from ai.modules.mcp.handlers import build_mcp_server

    (tmp_path / 'dropper.html').write_text('<!doctype html>', encoding='utf-8')
    server = build_mcp_server(
        lambda: None,
        apps_dir=tmp_path,
        engine_origin=lambda: 'https://engine.example',
        mcp_origin=lambda: 'https://mcp.example',
    )
    async with Client(server) as client:
        [listed] = [r for r in (await client.list_resources()).resources if str(r.uri) == apps.DROPPER_URI]
        [content] = (await client.read_resource(apps.DROPPER_URI)).contents
    assert content.meta == _csp('https://engine.example', 'https://mcp.example')
    assert listed.meta == content.meta


def test_registry_caps_live_nonces_per_task_oldest_first(monkeypatch):
    monkeypatch.setattr(registry_mod, 'MAX_UPLOAD_NONCES_PER_TASK', 2)
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    first = tasks.issue_upload_nonce(ADDRESS, None)
    second = tasks.issue_upload_nonce(ADDRESS, None)
    third = tasks.issue_upload_nonce(ADDRESS, None)
    assert tasks.consume_upload_nonce(first) is None
    assert tasks.consume_upload_nonce(second) is not None
    assert tasks.consume_upload_nonce(third) is not None


def test_registry_eviction_spares_a_run_whose_upload_link_is_live(monkeypatch):
    """A full tracker makes room from runs holding no live link: one more run never kills a caller's link."""
    monkeypatch.setattr(registry_mod, 'MAX_TASKS', 2)
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    nonce = tasks.issue_upload_nonce(ADDRESS, 'rr_a')
    tasks.add('b.proj.src', instance='c2')
    tasks.add('c.proj.src', instance='c3')  # the oldest run WITHOUT a link goes
    assert tasks.get('b.proj.src') is None
    assert tasks.consume_upload_nonce(nonce) == {'token': ADDRESS, 'instance': 'c1', 'caller_auth': 'rr_a'}


def test_registry_eviction_spares_a_run_whose_link_is_being_redeemed(monkeypatch):
    """An upload under way holds no unspent nonce, yet its run must still be tracked to get the next link."""
    monkeypatch.setattr(registry_mod, 'MAX_TASKS', 2)
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    bound = tasks.consume_upload_nonce(tasks.issue_upload_nonce(ADDRESS, 'rr_a'))
    tasks.add('b.proj.src', instance='c2')
    tasks.add('c.proj.src', instance='c3')
    assert tasks.get(ADDRESS) is not None
    assert tasks.issue_upload_nonce(ADDRESS, 'rr_a', instance=bound['instance'])


def test_registry_refuses_a_new_link_when_every_link_slot_is_live(monkeypatch):
    """Past the cap on runs holding live links the NEW link is refused; the live ones keep working."""
    monkeypatch.setattr(registry_mod, 'MAX_TASKS', 4)
    monkeypatch.setattr(registry_mod, 'MAX_UPLOAD_LINK_RUNS', 2)
    tasks = TaskRegistry()
    for address, instance in ((ADDRESS, 'c1'), ('b.proj.src', 'c2'), ('c.proj.src', 'c3')):
        tasks.add(address, instance=instance)
    first = tasks.issue_upload_nonce(ADDRESS, None)
    second = tasks.issue_upload_nonce('b.proj.src', None)
    with pytest.raises(registry_mod.UploadLinksFull, match='upload links'):
        tasks.issue_upload_nonce('c.proj.src', None)
    # the upload route answers such a refusal with no next link, never an error of its own
    assert apps._replacement_nonce(tasks, 'c.proj.src', None, 'c3') is None
    # a run already holding a link still gets its next one, and both live links still redeem
    assert tasks.issue_upload_nonce(ADDRESS, None)
    assert tasks.consume_upload_nonce(first) is not None
    assert tasks.consume_upload_nonce(second) is not None


def test_registry_refuses_one_caller_past_its_own_share_of_the_link_slots(monkeypatch):
    """One caller holds at most its share of the slots: its next run is refused, another caller's is not."""
    monkeypatch.setattr(registry_mod, 'MAX_UPLOAD_LINK_RUNS_PER_CALLER', 2, raising=False)
    tasks = TaskRegistry()
    for address, instance in ((ADDRESS, 'c1'), ('b.proj.src', 'c2'), ('c.proj.src', 'c3'), ('d.proj.src', 'c4')):
        tasks.add(address, instance=instance)

    # The caller fills its own share; a third run of its is refused with the limit named
    first = tasks.issue_upload_nonce(ADDRESS, 'rr_greedy')
    assert tasks.issue_upload_nonce('b.proj.src', 'rr_greedy')
    with pytest.raises(registry_mod.UploadLinksFull, match='2 runs'):
        tasks.issue_upload_nonce('c.proj.src', 'rr_greedy')

    # Another caller is unaffected, and the greedy caller's held runs still renew
    assert tasks.issue_upload_nonce('d.proj.src', 'rr_other')
    assert tasks.issue_upload_nonce(ADDRESS, 'rr_greedy')
    assert tasks.consume_upload_nonce(first) is not None


def test_registry_an_upload_accepted_while_its_link_holds_a_slot_keeps_the_slot_for_its_next_link(monkeypatch):
    """An upload redeemed just before its link window closes still gets the next link, the slot kept meanwhile."""
    monkeypatch.setattr(registry_mod, 'MAX_UPLOAD_LINK_RUNS_PER_CALLER', 1, raising=False)
    clock = [1000.0]
    monkeypatch.setattr(registry_mod, '_now', lambda: clock[0])
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    tasks.add('b.proj.src', instance='c2')
    nonce = tasks.issue_upload_nonce(ADDRESS, 'rr_a')

    # The upload is redeemed one second before the window closes and is still forwarding when it does
    clock[0] += registry_mod.UPLOAD_LINK_IDLE_SECONDS - 1
    bound = tasks.consume_upload_nonce(nonce)
    clock[0] += 2

    # The caller's other run cannot take the slot meanwhile, and the upload's next link is issued
    with pytest.raises(registry_mod.UploadLinksFull):
        tasks.issue_upload_nonce('b.proj.src', 'rr_a')
    assert tasks.issue_upload_nonce(ADDRESS, 'rr_a', instance=bound['instance'])


def test_registry_a_link_redeemed_after_its_window_takes_no_slot_past_the_cap(monkeypatch):
    """A lapsed link still redeems, but its upload takes no slot: a full server refuses its next link."""
    monkeypatch.setattr(registry_mod, 'MAX_UPLOAD_LINK_RUNS', 1)
    clock = [1000.0]
    monkeypatch.setattr(registry_mod, '_now', lambda: clock[0])
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    tasks.add('b.proj.src', instance='c2')
    nonce = tasks.issue_upload_nonce(ADDRESS, 'rr_a')

    # The link lapses and another run takes the one slot; the lapsed link then redeems
    clock[0] += registry_mod.UPLOAD_LINK_IDLE_SECONDS + 1
    assert tasks.issue_upload_nonce('b.proj.src', 'rr_b')
    assert tasks.consume_upload_nonce(nonce) is not None

    # The redeemed upload holds no slot, so its next link is refused rather than taken past the cap
    assert apps._replacement_nonce(tasks, ADDRESS, 'rr_a', 'c1') is None


def test_registry_a_link_stops_holding_its_slot_once_its_runs_own_ttl_has_passed(monkeypatch):
    """A run started with an idle ttl shorter than the link window has ended by then: its slot frees at that ttl."""
    monkeypatch.setattr(registry_mod, 'MAX_UPLOAD_LINK_RUNS', 1)
    clock = [1000.0]
    monkeypatch.setattr(registry_mod, '_now', lambda: clock[0])
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1', ttl=5)
    tasks.add('b.proj.src', instance='c2')
    tasks.issue_upload_nonce(ADDRESS, 'rr_a')

    # Within the run's ttl its link holds the one slot
    clock[0] += 4
    with pytest.raises(registry_mod.UploadLinksFull):
        tasks.issue_upload_nonce('b.proj.src', 'rr_b')

    # Past it the run has ended on its own, and the slot is free for another run
    clock[0] += 2
    assert tasks.issue_upload_nonce('b.proj.src', 'rr_b')


def test_registry_an_attach_to_the_same_run_keeps_the_ttl_it_was_started_with(monkeypatch):
    """A use_existing attach does not restart the run: the ttl it was started with still bounds its link."""
    monkeypatch.setattr(registry_mod, 'MAX_UPLOAD_LINK_RUNS', 1)
    clock = [1000.0]
    monkeypatch.setattr(registry_mod, '_now', lambda: clock[0])
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1', ttl=5)
    tasks.add(ADDRESS, instance='c1', pipeline_ref='<inline>')  # the attach passes no ttl of its own
    tasks.add('b.proj.src', instance='c2')
    tasks.issue_upload_nonce(ADDRESS, 'rr_a')

    clock[0] += 6
    assert tasks.issue_upload_nonce('b.proj.src', 'rr_b')


@pytest.mark.parametrize('ttl', [0, None, registry_mod.UPLOAD_LINK_IDLE_SECONDS * 2])
def test_registry_a_run_with_no_shorter_ttl_holds_its_slot_for_the_whole_link_window(monkeypatch, ttl):
    """No ttl, ttl 0 (no timeout) or a ttl past the window: the link holds its slot for the full window."""
    monkeypatch.setattr(registry_mod, 'MAX_UPLOAD_LINK_RUNS', 1)
    clock = [1000.0]
    monkeypatch.setattr(registry_mod, '_now', lambda: clock[0])
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1', ttl=ttl)
    tasks.add('b.proj.src', instance='c2')
    tasks.issue_upload_nonce(ADDRESS, 'rr_a')

    clock[0] += registry_mod.UPLOAD_LINK_IDLE_SECONDS - 1
    with pytest.raises(registry_mod.UploadLinksFull):
        tasks.issue_upload_nonce('b.proj.src', 'rr_b')


# --- the route, end to end on the real /mcp mount -------------------------


@pytest.mark.asyncio
async def test_nonce_upload_is_accepted_once_and_the_bytes_land_in_the_task_as_the_caller(monkeypatch):
    built = []
    async with _mcp_app(monkeypatch, built) as app:
        started = await _start_dropper(app)
        # No credential inside either URL: the nonce is the only URL-carried
        # value and the address does not ride the upload link either.
        assert 'rr_e2e_key' not in started['upload_url'] and 'rr_e2e_key' not in started['dropper_url']
        assert '?' not in started['upload_url'] and 'auth=' not in started['dropper_url']
        assert urlsplit(started['upload_url']).path.startswith('/mcp/upload/')
        assert len(built) == 1  # the tool call's per-caller client, already closed
        assert built[0].close_calls == 1

        resp = await _upload(app, started['upload_url'], files={'file_0': ('a.txt', b'hello', 'text/plain')})

    assert resp.status_code == 200, resp.text
    envelope = resp.json()
    assert envelope['status'] == 'OK'
    data = envelope['data']
    assert data['objectsRequested'] == 1 and data['objectsCompleted'] == 1
    assert data['objects']['file_0']['status'] == 'OK'
    # The route built the CALLER's engine client (the credential the nonce was
    # minted under), sent open -> write -> close on the caller's control --
    # the SDK's send -- and closed that client when the request ended.
    assert len(built) == 2
    uploader = built[1]
    assert uploader.auth == 'rr_e2e_key'
    assert uploader.sent == [
        {
            'token': started['address'],
            'data': b'hello',
            'objinfo': {'name': 'a.txt', 'size': 5},
            'mimetype': 'text/plain',
        }
    ]
    assert uploader.close_calls == 1


@pytest.mark.asyncio
async def test_nonce_reuse_is_refused_and_the_response_carried_the_next_one(monkeypatch):
    built = []
    async with _mcp_app(monkeypatch, built) as app:
        started = await _start_dropper(app)
        first = await _upload(app, started['upload_url'])
        assert first.status_code == 200
        # one nonce, one upload
        again = await _upload(app, started['upload_url'])
        assert again.status_code == 404
        assert again.json()['status'] == 'Error'
        # the accepted upload handed the widget the next link; it works exactly once too
        next_url = first.json()['upload_url']
        assert next_url != started['upload_url'] and 'rr_e2e_key' not in next_url
        second = await _upload(app, next_url, files={'file_0': ('b.txt', b'again', 'text/plain')})
        assert second.status_code == 200
        assert (await _upload(app, next_url)).status_code == 404

    assert [c.sent[0]['data'] for c in built if c.sent] == [b'hello', b'again']


@pytest.mark.asyncio
async def test_a_nonce_from_another_session_is_refused(monkeypatch):
    """A nonce is bound to the tracker that minted it: another MCP server
    (another session's tracker) does not know it and answers 404.
    """
    # One recording list: the monkeypatched factory is module-level, so the
    # second mount records every client built for either server.
    built = []
    async with _mcp_app(monkeypatch, built) as app_a, _mcp_app(monkeypatch, built) as app_b:
        started = await _start_dropper(app_a)
        resp = await _upload(app_b, started['upload_url'])
        assert resp.status_code == 404
        assert not any(c.sent for c in built)
        # ...and the right session still accepts it
        assert (await _upload(app_a, started['upload_url'])).status_code == 200

    assert [c.sent[0]['token'] for c in built if c.sent] == [started['address']]


@pytest.mark.asyncio
async def test_a_nonce_is_refused_after_terminate(monkeypatch):
    built = []
    async with _mcp_app(monkeypatch, built) as app:
        started = await _start_dropper(app)
        headers = {**_HEADERS, 'Mcp-Method': 'tools/call', 'Mcp-Name': 'terminate'}
        result = _tool_result(
            await app.post('/mcp', json=_tools_call('terminate', {'address': started['address']}), headers=headers)
        )
        assert result == {'ok': True, 'terminated': started['address']}

        resp = await _upload(app, started['upload_url'])

    assert resp.status_code == 404
    assert not any(c.sent for c in built)


@pytest.mark.asyncio
async def test_unknown_nonce_is_refused_without_building_a_client(monkeypatch):
    built = []
    async with _mcp_app(monkeypatch, built) as app:
        resp = await app.post('/mcp/upload/not-a-nonce', files={'file_0': ('a.txt', b'x', 'text/plain')})
    assert resp.status_code == 404
    assert built == []


@pytest.mark.asyncio
async def test_a_query_credential_is_refused_before_the_nonce_is_spent(monkeypatch):
    built = []
    async with _mcp_app(monkeypatch, built) as app:
        started = await _start_dropper(app)
        refused = await _upload(app, started['upload_url'], params={'auth': 'rr_leaked'})
        assert refused.status_code == 400
        assert 'auth' in refused.json()['error']['error']
        # the nonce was not consumed by the refused request
        assert (await _upload(app, started['upload_url'])).status_code == 200


@pytest.mark.asyncio
async def test_a_failed_part_is_reported_per_object_and_the_rest_still_land(monkeypatch):
    from .conftest import FakeEngineClient

    built = []

    def _make(config, on_event=None):
        client = FakeEngineClient(auth=config.get('rocketride_auth'))

        async def _send(token, data, objinfo=None, mimetype=None, on_sse=None):
            if data == b'bad':
                raise RuntimeError('engine refused the object')
            client.sent.append({'token': token, 'data': data, 'objinfo': objinfo, 'mimetype': mimetype})
            return {'text': data.decode(), 'result_types': {'text': 'text'}}

        client.send = _send
        built.append(client)
        return client

    import ai.modules.mcp as mcp_module

    from .conftest import FakeWebServer

    monkeypatch.setattr(mcp_module, 'make_engine_client', _make)
    srv = FakeWebServer()
    mcp_module.initModule(srv, {'mcp_dev_no_auth': True})
    for handler in srv.app.router.on_startup:
        await handler()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=srv.app), base_url='http://testserver') as app:
            started = await _start_dropper(app)
            resp = await app.post(
                urlsplit(started['upload_url']).path,
                files=[('file', ('ok.txt', b'fine', 'text/plain')), ('file', ('bad.txt', b'bad', 'text/plain'))],
                data={'question': 'what is this'},
            )
    finally:
        for handler in srv.app.router.on_shutdown:
            await handler()

    assert resp.status_code == 200, resp.text
    data = resp.json()['data']
    assert data['objectsRequested'] == 3 and data['objectsCompleted'] == 2
    assert data['objects']['file_0'] == {'text': 'fine', 'status': 'OK'}
    assert data['objects']['file_1']['status'] == 'Error'
    assert data['objects']['question'] == {'text': 'what is this', 'status': 'OK'}
    assert data['resultTypes'] == {'text': 'text'}
    # the string field went in as text/plain under a generated name
    string_part = next(s for s in built[-1].sent if s['data'] == b'what is this')
    assert string_part['mimetype'] == 'text/plain' and string_part['objinfo']['name'].startswith('question-')


@pytest.mark.asyncio
async def test_raw_body_upload_is_one_object_named_by_content_disposition(monkeypatch):
    built = []
    async with _mcp_app(monkeypatch, built) as app:
        started = await _start_dropper(app)
        resp = await app.post(
            urlsplit(started['upload_url']).path,
            content=b'%PDF-1.4',
            headers={'content-type': 'application/pdf', 'content-disposition': 'attachment; filename="doc.pdf"'},
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()['data']['objects']['content']['status'] == 'OK'
    assert built[-1].sent == [
        {
            'token': started['address'],
            'data': b'%PDF-1.4',
            'objinfo': {'name': 'doc.pdf', 'size': 8},
            'mimetype': 'application/pdf',
        }
    ]


def test_upload_url_composes_on_the_engine_origin():
    assert apps.upload_url('http://localhost:5565/', 'n0nce') == 'http://localhost:5565/mcp/upload/n0nce'
    assert apps.UPLOAD_PATH == '/mcp/upload/{nonce}'


# --- the public-path decision on the real WebServer + AuthMiddleware -------


def _web_server(monkeypatch, tmp_path, built):
    """The test_route_reservation.py harness: real WebServer, any credential accepted."""
    pytest.importorskip('rocketlib')
    import ai.modules.mcp as mcp_module
    import ai.modules.shell.shell as shell_mod
    from ai.web.server import WebServer

    (tmp_path / 'index.html').write_text('<!doctype html><title>shell</title>')
    monkeypatch.setattr(shell_mod, '_shell_root', str(tmp_path))
    monkeypatch.setattr(mcp_module, 'make_engine_client', _recording_factory(built))

    server = WebServer()
    for name in ('RR_MCP_ENGINE_URI', 'MCP_RESOURCE_IDENTIFIER', 'MCP_DEV_NO_AUTH'):
        monkeypatch.delenv(name, raising=False)

    async def _accept_any(authorization):
        return SimpleNamespace(auth=authorization)

    monkeypatch.setattr(server, '_authenticate_credential_inner', _accept_any)
    server.use('shell', {})
    server.use('mcp', {})
    return server


@contextlib.asynccontextmanager
async def _serve(server):
    await server._user_startup()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url='http://testserver') as c:
            yield c
    finally:
        await server._user_shutdown()


def test_only_the_upload_route_is_public_under_mcp(monkeypatch, tmp_path):
    server = _web_server(monkeypatch, tmp_path, [])
    assert server.is_public_route('/mcp/upload/some-nonce') is True
    for path in ('/mcp', '/mcp/', '/mcp/anything', '/mcp/upload', '/mcp/upload/a/b'):
        assert server.is_public_route(path) is False, path


@pytest.mark.asyncio
async def test_credential_less_upload_passes_auth_middleware_and_lands_as_the_caller(monkeypatch, tmp_path):
    """The widget's POST carries no credential, so AuthMiddleware must let it
    through to the route (404 for a bad nonce, never 401) -- and a real nonce
    minted through the authenticated /mcp door forwards as that caller.
    """
    built = []
    server = _web_server(monkeypatch, tmp_path, built)
    async with _serve(server) as app:
        unknown = await app.post('/mcp/upload/not-a-nonce', files={'file_0': ('a.txt', b'x', 'text/plain')})
        assert unknown.status_code == 404, unknown.text[:200]

        started = await _start_dropper(app)
        resp = await _upload(app, started['upload_url'])

    assert resp.status_code == 200, resp.text[:300]
    assert resp.json()['status'] == 'OK'
    assert built[-1].auth == 'rr_e2e_key'
    assert built[-1].sent[0]['token'] == started['address'] and built[-1].sent[0]['data'] == b'hello'


# --- CodeRabbit round 1: origin, byte cap, key collisions, task instance ---


@pytest.mark.asyncio
async def test_links_point_at_the_mcp_server_not_the_engine(monkeypatch):
    """With rocketride_uri on another host, the engine origin differs from this
    server's: upload_url (initial AND rotated) must name THIS server, the only
    holder of the nonce; dropper_url stays the engine's shell app.
    """
    built = []
    async with _mcp_app(monkeypatch, built) as app:
        started = await _start_dropper(app)
        # The fake engine client answers base_url 'http://localhost:5565' whatever
        # the configured URI; this server's own origin resolves to 127.0.0.1.
        engine_origin = built[0].base_url
        assert started['dropper_url'].startswith(f'{engine_origin}/')
        assert started['upload_url'].startswith('http://127.0.0.1:')
        assert not started['upload_url'].startswith(engine_origin)
        first = await _upload(app, started['upload_url'])
        assert first.status_code == 200
        rotated = first.json()['upload_url']
        assert rotated.startswith('http://127.0.0.1:') and not rotated.startswith(engine_origin)


@pytest.mark.asyncio
async def test_a_port_0_server_hands_out_links_and_engine_clients_on_the_bound_port(monkeypatch):
    """--port=0: the module is initialized before the bind; links and engine clients name the bound port."""
    import ai.modules.mcp as mcp_module

    from .conftest import FakeEngineClient, FakeWebServer

    # Every engine client built, with the URI it was built for
    built, uris = [], []

    def _make(config, on_event=None):
        uris.append(config['rocketride_uri'])
        client = FakeEngineClient(auth=config.get('rocketride_auth'))
        built.append(client)
        return client

    monkeypatch.setattr(mcp_module, 'make_engine_client', _make)

    # A server configured with port 0 answers get_port() with 0 until uvicorn has bound
    srv = FakeWebServer()
    srv.config = {'host': '127.0.0.1', 'port': 0}
    bound = {'port': 0}
    srv.get_port = lambda: bound['port']
    mcp_module.initModule(srv, {'mcp_dev_no_auth': True})
    for handler in srv.app.router.on_startup:
        await handler()
    bound['port'] = 54321
    try:
        transport = httpx.ASGITransport(app=srv.app)
        async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as app:
            started = await _start_dropper(app)
            first = await _upload(app, started['upload_url'])
    finally:
        for handler in srv.app.router.on_shutdown:
            await handler()

    # The first link, the rotated one and every engine client name the bound port
    assert started['upload_url'].startswith('http://127.0.0.1:54321/mcp/upload/')
    assert first.status_code == 200, first.text
    assert first.json()['upload_url'].startswith('http://127.0.0.1:54321/mcp/upload/')
    assert uris and set(uris) == {'ws://127.0.0.1:54321'}


@pytest.mark.asyncio
async def test_declared_oversize_is_refused_before_the_nonce_is_spent(monkeypatch):
    monkeypatch.setattr(apps, 'MAX_UPLOAD_BYTES', 16)
    built = []
    async with _mcp_app(monkeypatch, built) as app:
        started = await _start_dropper(app)
        refused = await app.post(urlsplit(started['upload_url']).path, content=b'x' * 64)
        assert refused.status_code == 413
        body = refused.json()
        assert body['status'] == 'Error' and '16 byte limit' in body['error']['error']
        # the same link is still good: the nonce was not spent
        assert body['upload_url'] == started['upload_url']
        assert (await app.post(urlsplit(started['upload_url']).path, content=b'small')).status_code == 200

    assert [c.sent[0]['data'] for c in built if c.sent] == [b'small']


@pytest.mark.asyncio
async def test_streaming_oversize_is_cut_off_before_buffering_and_nothing_is_forwarded(monkeypatch):
    """A body that declares no length is counted as it arrives and refused the
    moment it passes the cap -- on the raw path and on the multipart path --
    with no part forwarded; the spent nonce is replaced in the 413 answer.
    """
    import json as _json

    from starlette.requests import Request

    from .conftest import FakeEngineClient

    monkeypatch.setattr(apps, 'MAX_UPLOAD_BYTES', 16)
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    clients = []

    def factory():
        # as the module's own factory does: bucket the per-request client so the
        # route closes it when the request ends
        from ai.modules.mcp import identity

        client = FakeEngineClient()
        clients.append(client)
        identity.REQUEST_CLIENTS.get().append(client)
        return client

    async def drive(content_type, chunks):
        nonce = tasks.issue_upload_nonce(ADDRESS, 'rr_x')
        pending = [{'type': 'http.request', 'body': chunk, 'more_body': True} for chunk in chunks]
        pending.append({'type': 'http.request', 'body': b'', 'more_body': False})

        async def receive():
            return pending.pop(0)

        scope = {
            'type': 'http',
            'method': 'POST',
            'path': f'/mcp/upload/{nonce}',
            'headers': [(b'content-type', content_type)],
            'query_string': b'',
            'path_params': {'nonce': nonce},
        }
        response = await apps.handle_upload(Request(scope, receive), factory, tasks, 'http://mcp.test')
        return nonce, response, _json.loads(response.body)

    nonce, response, body = await drive(b'application/octet-stream', [b'x' * 10, b'y' * 10, b'z' * 10])
    assert response.status_code == 413 and 'limit' in body['error']['error']
    assert tasks.consume_upload_nonce(nonce) is None  # the request spent it...
    assert body['upload_url'].startswith('http://mcp.test/mcp/upload/')  # ...and was handed the next one

    boundary = b'----b'
    part = b'--' + boundary + b'\r\nContent-Disposition: form-data; name="f"; filename="a.bin"\r\n\r\n'
    nonce, response, body = await drive(
        b'multipart/form-data; boundary=' + boundary, [part, b'x' * 10, b'y' * 10, b'\r\n--' + boundary + b'--\r\n']
    )
    assert response.status_code == 413
    assert not any(c.sent for c in clients)
    assert all(c.close_calls == 1 for c in clients)


@pytest.mark.asyncio
async def test_colliding_field_names_all_land_in_the_result_map(monkeypatch):
    built = []
    async with _mcp_app(monkeypatch, built) as app:
        started = await _start_dropper(app)
        resp = await app.post(
            urlsplit(started['upload_url']).path,
            files=[
                ('file', ('one.txt', b'1', 'text/plain')),
                ('file', ('two.txt', b'2', 'text/plain')),
                ('file_0', ('zero.txt', b'0', 'text/plain')),
            ],
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()['data']
    assert data['objectsRequested'] == 3 and data['objectsCompleted'] == 3
    assert set(data['objects']) == {'file_1', 'file_2', 'file_0'}
    assert [s['objinfo']['name'] for s in built[-1].sent] == ['one.txt', 'two.txt', 'zero.txt']


@pytest.mark.asyncio
async def test_a_new_run_at_the_same_address_refuses_the_old_nonce_and_use_existing_keeps_it(monkeypatch):
    """use() answers the run's control id in its token slot: the same id when
    use_existing attached to the live run, a new one for a fresh launch at the
    same address -- and the earlier run's nonce must not upload into that.
    """
    import ai.modules.mcp as mcp_module

    from .conftest import FakeEngineClient, FakeWebServer

    built = []
    runs = {'live': None, 'count': 0}

    def _make(config, on_event=None):
        client = FakeEngineClient(auth=config.get('rocketride_auth'))

        async def _use(**kwargs):
            if not (kwargs.get('use_existing') and runs['live']):
                runs['count'] += 1
                runs['live'] = f'c{runs["count"]}'
            return {'token': runs['live'], 'address': ADDRESS, 'projectId': 'p', 'source': 's'}

        client.use = _use
        built.append(client)
        return client

    monkeypatch.setattr(mcp_module, 'make_engine_client', _make)
    srv = FakeWebServer()
    mcp_module.initModule(srv, {'mcp_dev_no_auth': True})
    for handler in srv.app.router.on_startup:
        await handler()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=srv.app), base_url='http://testserver') as app:
            headers = {**_HEADERS, 'Mcp-Method': 'tools/call', 'Mcp-Name': 'run_dropper_pipe'}

            async def start(**extra):
                args = {'pipeline': PIPE, **extra}
                result = _tool_result(
                    await app.post('/mcp', json=_tools_call('run_dropper_pipe', args), headers=headers)
                )
                assert result['ok'] is True and result['address'] == runs['live']
                return result['upload_url']

            first = await start()
            attached = await start(use_existing=True)  # the same live run (same control id): both links stay good
            assert (await _upload(app, first)).status_code == 200
            relaunched = await start()  # a fresh launch at the same address: a new control id
            assert (await _upload(app, attached)).status_code == 404
            assert (await _upload(app, relaunched)).status_code == 200
            # every forwarded upload named the RUN it was minted for, never the address
            assert [c.sent[0]['token'] for c in built if c.sent] == ['c1', 'c2']
    finally:
        for handler in srv.app.router.on_shutdown:
            await handler()


# --- CodeRabbit round 2: replacement links bind to the redeemed instance -----


async def _drive_renewal(monkeypatch, between, *, oversize=False, body=None, content_type=b'application/octet-stream'):
    """Redeem a nonce, run `between(tasks)` while the body is being read (the
    window a fresh launch can land in), and return the parsed answer.
    """
    import json as _json

    from starlette.requests import Request

    from ai.modules.mcp import identity

    from .conftest import FakeEngineClient

    monkeypatch.setattr(apps, 'MAX_UPLOAD_BYTES', 16)
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    nonce = tasks.issue_upload_nonce(ADDRESS, 'rr_x')

    def factory():
        client = FakeEngineClient()
        identity.REQUEST_CLIENTS.get().append(client)
        return client

    body = body if body is not None else b'x' * (64 if oversize else 4)
    pending = [{'type': 'http.request', 'body': body, 'more_body': False}]

    async def receive():
        between(tasks)  # the body arrives after the nonce was redeemed
        return pending.pop(0)

    scope = {
        'type': 'http',
        'method': 'POST',
        'path': f'/mcp/upload/{nonce}',
        'headers': [(b'content-type', content_type)],
        'query_string': b'',
        'path_params': {'nonce': nonce},
    }
    response = await apps.handle_upload(Request(scope, receive), factory, tasks, 'http://mcp.test')
    return response.status_code, _json.loads(response.body)


@pytest.mark.asyncio
async def test_a_fresh_launch_between_redeem_and_renewal_gets_no_replacement_link(monkeypatch):
    status, body = await _drive_renewal(monkeypatch, lambda tasks: tasks.add(ADDRESS, instance='c2'))
    assert status == 200 and body['status'] == 'OK'
    assert 'upload_url' not in body

    status, body = await _drive_renewal(monkeypatch, lambda tasks: tasks.add(ADDRESS, instance='c2'), oversize=True)
    assert status == 413
    assert 'upload_url' not in body


@pytest.mark.asyncio
async def test_a_same_instance_re_add_between_redeem_and_renewal_keeps_the_replacement_link(monkeypatch):
    status, body = await _drive_renewal(monkeypatch, lambda tasks: tasks.add(ADDRESS, instance='c1'))
    assert status == 200
    assert body['upload_url'].startswith('http://mcp.test/mcp/upload/')

    status, body = await _drive_renewal(monkeypatch, lambda tasks: tasks.add(ADDRESS, instance='c1'), oversize=True)
    assert status == 413
    assert body['upload_url'].startswith('http://mcp.test/mcp/upload/')


# --- CodeRabbit round 3: a dead nonce is 404 first; a body-read failure keeps the retry ---


def test_registry_has_upload_nonce_peeks_without_redeeming():
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    nonce = tasks.issue_upload_nonce(ADDRESS, None)
    assert tasks.has_upload_nonce(nonce) is True
    assert tasks.has_upload_nonce(nonce) is True  # a peek spends nothing
    assert tasks.has_upload_nonce('never-issued') is False
    assert tasks.consume_upload_nonce(nonce) is not None
    assert tasks.has_upload_nonce(nonce) is False


@pytest.mark.asyncio
async def test_a_dead_nonce_with_an_oversize_declaration_is_404_and_echoes_no_link(monkeypatch):
    monkeypatch.setattr(apps, 'MAX_UPLOAD_BYTES', 16)
    built = []
    async with _mcp_app(monkeypatch, built) as app:
        unknown = await app.post('/mcp/upload/not-a-nonce', content=b'x' * 64)
        assert unknown.status_code == 404
        assert 'upload_url' not in unknown.json()

        started = await _start_dropper(app)
        assert (await app.post(urlsplit(started['upload_url']).path, content=b'ok')).status_code == 200  # spends it
        spent = await app.post(urlsplit(started['upload_url']).path, content=b'x' * 64)
        assert spent.status_code == 404
        assert 'upload_url' not in spent.json()

        # a LIVE nonce over the cap keeps its contract: 413, the same link, unspent
        again = await _start_dropper(app)
        refused = await app.post(urlsplit(again['upload_url']).path, content=b'x' * 64)
        assert refused.status_code == 413 and refused.json()['upload_url'] == again['upload_url']
        assert (await app.post(urlsplit(again['upload_url']).path, content=b'ok')).status_code == 200


_BROKEN_MULTIPART = (b'multipart/form-data; boundary=----b', b'not multipart')  # under the 16-byte test cap


@pytest.mark.asyncio
async def test_a_body_read_failure_answers_400_with_a_replacement_link_for_the_same_run(monkeypatch):
    content_type, body = _BROKEN_MULTIPART
    status, answer = await _drive_renewal(monkeypatch, lambda tasks: None, body=body, content_type=content_type)
    assert status == 400 and answer['status'] == 'Error'
    assert answer['upload_url'].startswith('http://mcp.test/mcp/upload/')


@pytest.mark.asyncio
async def test_a_body_read_failure_after_a_fresh_launch_or_removal_carries_no_link(monkeypatch):
    content_type, body = _BROKEN_MULTIPART
    status, answer = await _drive_renewal(
        monkeypatch, lambda tasks: tasks.add(ADDRESS, instance='c2'), body=body, content_type=content_type
    )
    assert status == 400 and 'upload_url' not in answer

    status, answer = await _drive_renewal(
        monkeypatch, lambda tasks: tasks.remove(ADDRESS), body=body, content_type=content_type
    )
    assert status == 400 and 'upload_url' not in answer


# --- the run's liveness at upload time: one status lookup on the control id ---


def _refused(message, code=None):
    """The exception the SDK raises for an engine refusal: its message, and the server's code when it sent one."""
    from rocketride.core.exceptions import CommandException

    return CommandException({'success': False, 'message': message, **({'code': code} if code else {})})


# The SDK's form of permission_denied: the server's message, with the code TASK_PERMISSION_DENIED
_GONE = _refused('Access denied: not your control, or it no longer exists', 'TASK_PERMISSION_DENIED')


async def _drive_liveness(status, *, tasks=None, nonce=None, between=None, lookup=None, send=None, close=None):
    """Redeem a nonce for run c1 against a caller whose status lookup answers ``status``.

    ``status`` is a scripted ``FakeEngineClient`` status (a body, or an
    exception to raise); ``lookup`` replaces the lookup outright;
    ``between(tasks)`` runs inside the lookup (the window a fresh launch or a
    terminate can land in). Returns ``(code, body, client, tasks, nonce)``.
    """
    import json as _json

    from starlette.requests import Request

    from ai.modules.mcp import identity

    from .conftest import FakeEngineClient

    if tasks is None:
        tasks = TaskRegistry()
        tasks.add(ADDRESS, instance='c1')
    nonce = nonce or tasks.issue_upload_nonce(ADDRESS, 'rr_x')
    client = FakeEngineClient(task_statuses=[status])
    scripted = lookup or client.get_task_status

    async def _status(token):
        if between is not None:
            between(tasks)
        return await scripted(token)

    client.get_task_status = _status
    if send is not None:
        client.send = send
    if close is not None:
        client.close = close

    def factory():
        identity.REQUEST_CLIENTS.get().append(client)
        return client

    pending = [{'type': 'http.request', 'body': b'hello', 'more_body': False}]

    async def receive():
        return pending.pop(0)

    scope = {
        'type': 'http',
        'method': 'POST',
        'path': f'/mcp/upload/{nonce}',
        'headers': [(b'content-type', b'text/plain')],
        'query_string': b'',
        'path_params': {'nonce': nonce},
    }
    response = await apps.handle_upload(Request(scope, receive), factory, tasks, 'http://mcp.test')
    return response.status_code, _json.loads(response.body), client, tasks, nonce


def test_registry_restores_a_redeemed_nonce_only_for_the_run_still_tracked():
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    nonce = tasks.issue_upload_nonce(ADDRESS, 'rr_a')
    bound = tasks.consume_upload_nonce(nonce)
    assert tasks.restore_upload_nonce(nonce, bound) is True
    assert tasks.consume_upload_nonce(nonce) == bound  # the same link, redeemable again

    tasks.add(ADDRESS, instance='c2')  # a fresh launch took the address over
    assert tasks.restore_upload_nonce(nonce, bound) is False
    tasks.remove(ADDRESS)
    assert tasks.restore_upload_nonce(nonce, bound) is False
    assert tasks.has_upload_nonce(nonce) is False


def test_registry_drops_only_the_refused_runs_nonces():
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    tasks.add('other.proj.src', instance='c9')
    mine = tasks.issue_upload_nonce(ADDRESS, None)
    other = tasks.issue_upload_nonce('other.proj.src', None)
    tasks.drop_run_upload_nonces(ADDRESS, 'c0')  # not the tracked run: nothing goes
    assert tasks.has_upload_nonce(mine)
    tasks.drop_run_upload_nonces(ADDRESS, 'c1')
    assert not tasks.has_upload_nonce(mine) and tasks.has_upload_nonce(other)
    assert tasks.get(ADDRESS) is not None  # the advisory entry stays


@pytest.mark.asyncio
async def test_a_live_control_is_forwarded_after_one_status_lookup():
    code, body, client, _, _ = await _drive_liveness({'state': 3, 'controlId': 'c1'})
    assert code == 200 and body['status'] == 'OK'
    assert client.get_task_status_calls == ['c1']  # ONE lookup, on the control id, never the address
    assert [s['token'] for s in client.sent] == ['c1']
    assert body['upload_url'].startswith('http://mcp.test/mcp/upload/')
    assert client.close_calls == 1


@pytest.mark.asyncio
async def test_a_control_gone_outside_mcp_is_404_drops_the_runs_nonces_and_forwards_nothing():
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    tasks.add('other.proj.src', instance='c9')
    sibling = tasks.issue_upload_nonce(ADDRESS, 'rr_x')  # an unused link for the same run
    other = tasks.issue_upload_nonce('other.proj.src', 'rr_y')

    code, body, client, tasks, nonce = await _drive_liveness(_GONE, tasks=tasks)

    assert code == 404 and body['status'] == 'Error'
    assert 'upload_url' not in body
    assert 'ended or was restarted' in body['error']['error']
    assert client.get_task_status_calls == ['c1'] and client.sent == []
    assert not tasks.has_upload_nonce(nonce) and not tasks.has_upload_nonce(sibling)
    assert tasks.has_upload_nonce(other)
    assert client.close_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'failure',
    [
        ConnectionError('Connection closed'),
        RuntimeError('Server is not connected'),
        TimeoutError('Connection time out'),
    ],
    ids=['connection', 'not-connected', 'timeout'],
)
async def test_a_status_call_that_gets_no_answer_is_503_and_keeps_the_nonce(failure):
    code, body, client, tasks, nonce = await _drive_liveness(failure)
    assert code == 503 and body['status'] == 'Error'
    assert 'retry the same upload_url' in body['error']['error']
    assert body['upload_url'] == f'http://mcp.test/mcp/upload/{nonce}'  # the SAME link: nothing spent
    assert client.sent == []
    assert tasks.has_upload_nonce(nonce)

    # the retry, with the engine answering, lands
    code, body, client, tasks, _ = await _drive_liveness({'state': 3}, tasks=tasks, nonce=nonce)
    assert code == 200 and [s['token'] for s in client.sent] == ['c1']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'failure',
    [
        RuntimeError('engine error: the status could not be read'),
        _refused('Internal error reading the task', 'TASK_INTERNAL'),
        _refused('Access denied: not your control, or it no longer exists'),
    ],
    ids=['uncoded-runtime-error', 'other-code', 'refusal-without-code'],
)
async def test_an_engine_error_other_than_the_coded_permission_refusal_keeps_the_runs_links(failure):
    """
    Only TASK_PERMISSION_DENIED says the run is gone; any other engine error leaves its liveness unknown.

    The answer is 503 with the same link, and the run's other links stay.
    """
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')
    sibling = tasks.issue_upload_nonce(ADDRESS, 'rr_x')  # an unused link for the same run

    code, body, client, tasks, nonce = await _drive_liveness(failure, tasks=tasks)

    assert code == 503 and body['status'] == 'Error', body
    assert 'retry the same upload_url' in body['error']['error']
    assert body['upload_url'] == f'http://mcp.test/mcp/upload/{nonce}'  # the SAME link: nothing spent
    assert client.sent == []
    assert tasks.has_upload_nonce(nonce) and tasks.has_upload_nonce(sibling)


@pytest.mark.asyncio
async def test_a_hung_status_call_is_cut_off_as_no_answer(monkeypatch):
    import asyncio

    monkeypatch.setattr(apps, 'LIVENESS_TIMEOUT_SECONDS', 0.01)

    async def _hang(token):
        await asyncio.sleep(5)

    code, body, client, tasks, nonce = await _drive_liveness({'state': 3}, lookup=_hang)
    assert code == 503 and body['upload_url'] == f'http://mcp.test/mcp/upload/{nonce}'
    assert client.sent == [] and tasks.has_upload_nonce(nonce)


@pytest.mark.asyncio
async def test_no_answer_after_the_tracker_let_the_run_go_is_404_with_no_link():
    failure = ConnectionError('Connection closed')
    code, body, _, tasks, nonce = await _drive_liveness(failure, between=lambda tasks: tasks.remove(ADDRESS))
    assert code == 404 and 'upload_url' not in body
    assert not tasks.has_upload_nonce(nonce)


@pytest.mark.asyncio
async def test_a_refusal_after_a_fresh_launch_keeps_the_new_runs_nonces():
    """The engine refused c1, but a fresh launch (c2) took the address over
    during the lookup: c2's links are not the refused run's and survive.
    """
    fresh = {}

    def _relaunch(tasks):
        tasks.add(ADDRESS, instance='c2')
        fresh['nonce'] = tasks.issue_upload_nonce(ADDRESS, 'rr_new')

    code, body, _, tasks, _ = await _drive_liveness(_GONE, between=_relaunch)
    assert code == 404 and 'upload_url' not in body
    assert tasks.has_upload_nonce(fresh['nonce'])


@pytest.mark.asyncio
async def test_the_route_looks_up_the_runs_control_id_end_to_end(monkeypatch):
    built = []
    async with _mcp_app(monkeypatch, built) as app:
        started = await _start_dropper(app)
        resp = await _upload(app, started['upload_url'])
    assert resp.status_code == 200, resp.text
    assert built[-1].get_task_status_calls == [started['address']]


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['timeout', 'connection'])
async def test_an_unanswered_forward_is_503_and_does_not_restore_the_nonce(monkeypatch, mode):
    """A stalled or dropped forward returns 503 without restoring the nonce because processing may have occurred."""
    import asyncio

    monkeypatch.setattr(apps, 'FORWARD_TIMEOUT_SECONDS', 0.01)

    async def _send(*args, **kwargs):
        if mode == 'timeout':
            await asyncio.sleep(5)
        raise ConnectionError('Connection closed')

    code, body, _, tasks, nonce = await _drive_liveness({'state': 3}, send=_send)
    assert code == 503 and body['status'] == 'Error'
    assert 'upload_url' not in body
    assert 'may have already occurred' in body['error']['error']
    assert not tasks.has_upload_nonce(nonce)

    # Replaying the same nonce is rejected (404) and does not resend the upload.
    code2, body2, client2, _, _ = await _drive_liveness({'state': 3}, tasks=tasks, nonce=nonce)
    assert code2 == 404 and 'upload_url' not in body2
    assert client2.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize('message', ['Vector store not connected', 'Request failed: 400'])
async def test_a_pipe_exception_with_unanswered_wording_is_200_per_object_error(message):
    """Server-answered ``PipeException`` subclasses ``RuntimeError`` and must not be turned into 503."""
    from rocketride.core.exceptions import PipeException

    async def _send(*args, **kwargs):
        raise PipeException({'success': False, 'message': message})

    code, body, _, tasks, nonce = await _drive_liveness({'state': 3}, send=_send)
    assert code == 200 and body['status'] == 'OK'
    assert body['data']['objectsRequested'] == 1 and body['data']['objectsCompleted'] == 0
    assert body['data']['objects']['content']['status'] == 'Error'
    assert message in str(body['data']['objects']['content'])
    assert not tasks.has_upload_nonce(nonce)
    assert body['upload_url'] != f'http://mcp.test/mcp/upload/{nonce}'


@pytest.mark.asyncio
async def test_an_unanswered_forward_after_run_removal_is_503_with_no_link():
    tasks = TaskRegistry()
    tasks.add(ADDRESS, instance='c1')

    async def _send(*args, **kwargs):
        tasks.remove(ADDRESS)
        raise ConnectionError('Connection closed')

    code, body, _, tasks, nonce = await _drive_liveness({'state': 3}, tasks=tasks, send=_send)
    assert code == 503 and 'upload_url' not in body
    assert 'may have already occurred' in body['error']['error']
    assert not tasks.has_upload_nonce(nonce)


@pytest.mark.asyncio
async def test_a_hung_close_does_not_block_the_upload_response(monkeypatch):
    """A stalled client close finishes in the background once ``CLOSE_TIMEOUT_SECONDS`` elapses."""
    import asyncio

    monkeypatch.setattr(apps, 'CLOSE_TIMEOUT_SECONDS', 0.01)
    release = asyncio.Event()
    finished = asyncio.Event()

    async def _slow_close():
        await release.wait()
        finished.set()

    code, body, _, _, _ = await _drive_liveness({'state': 3}, close=_slow_close)
    assert code == 200 and body['status'] == 'OK'
    assert not finished.is_set()

    release.set()
    await asyncio.wait_for(finished.wait(), timeout=1.0)
