# Copyright 2026 Aparavi Software AG. MIT License.
import asyncio
import inspect

import pytest


def test_make_engine_client_requires_uri(monkeypatch):
    from ai.modules.mcp.engine import make_engine_client

    monkeypatch.delenv('RR_MCP_ENGINE_URI', raising=False)
    monkeypatch.setenv('RR_APIKEY', 'k')
    with pytest.raises(ValueError):
        make_engine_client({})


def test_make_engine_client_requires_auth(monkeypatch):
    from ai.modules.mcp.engine import make_engine_client

    monkeypatch.setenv('RR_MCP_ENGINE_URI', 'ws://localhost:5565')
    monkeypatch.delenv('RR_MCP_ENGINE_AUTH', raising=False)
    monkeypatch.delenv('RR_APIKEY', raising=False)
    with pytest.raises(ValueError):
        make_engine_client({})


def test_make_engine_client_never_reads_the_clients_names(monkeypatch):
    """ROCKETRIDE_URI / ROCKETRIDE_AUTH / ROCKETRIDE_APIKEY are what a CLIENT reads, not this server module."""
    from ai.modules.mcp.engine import make_engine_client

    for name in ('RR_MCP_ENGINE_URI', 'RR_MCP_ENGINE_AUTH', 'RR_APIKEY'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('ROCKETRIDE_URI', 'ws://localhost:5565')
    monkeypatch.setenv('ROCKETRIDE_AUTH', 'client-auth')
    monkeypatch.setenv('ROCKETRIDE_APIKEY', 'client-key')
    with pytest.raises(ValueError, match='RR_MCP_ENGINE_URI'):
        make_engine_client({})
    with pytest.raises(ValueError, match='RR_MCP_ENGINE_AUTH/RR_APIKEY'):
        make_engine_client({'rocketride_uri': 'ws://localhost:5565'})


def test_make_engine_client_falls_back_to_the_servers_own_key(monkeypatch):
    from ai.modules.mcp import engine

    monkeypatch.delenv('RR_MCP_ENGINE_AUTH', raising=False)
    monkeypatch.setenv('RR_APIKEY', 'server-key')
    built = {}
    monkeypatch.setattr(engine, 'WsEngineClient', lambda **kwargs: built.update(kwargs) or kwargs)
    engine.make_engine_client({'rocketride_uri': 'ws://localhost:5565'})
    assert built['auth'] == 'server-key'

    monkeypatch.setenv('RR_MCP_ENGINE_AUTH', 'mcp-key')
    engine.make_engine_client({'rocketride_uri': 'ws://localhost:5565'})
    assert built['auth'] == 'mcp-key'


@pytest.mark.parametrize('configured', ['server-key\n', 'server-key\r\n', '  server-key\t'])
def test_make_engine_client_sends_the_servers_key_as_the_server_reads_it(monkeypatch, configured):
    """The key comes without the whitespace around it, as the server compares it (``server_api_key``)."""
    from ai.modules.mcp import engine

    monkeypatch.delenv('RR_MCP_ENGINE_AUTH', raising=False)
    monkeypatch.setenv('RR_APIKEY', configured)
    built = {}
    monkeypatch.setattr(engine, 'WsEngineClient', lambda **kwargs: built.update(kwargs) or kwargs)
    engine.make_engine_client({'rocketride_uri': 'ws://localhost:5565'})
    assert built['auth'] == 'server-key'


def test_make_engine_client_treats_a_blank_server_key_as_none(monkeypatch):
    """An ``RR_APIKEY`` of whitespace alone is no key, so the missing-auth error names where to set one."""
    from ai.modules.mcp.engine import make_engine_client

    monkeypatch.delenv('RR_MCP_ENGINE_AUTH', raising=False)
    monkeypatch.setenv('RR_APIKEY', ' \n')
    with pytest.raises(ValueError, match='RR_MCP_ENGINE_AUTH/RR_APIKEY'):
        make_engine_client({'rocketride_uri': 'ws://localhost:5565'})


class _FakeDeployApi:
    """Stand-in for RocketRideClient.deploy (cached_property sub-API).

    Accepts ANY method name and records each call as ``(method, args,
    kwargs)`` without judging it -- the drift guard below checks every
    recorded call against the real ``rocketride.deploy.DeployApi``, so a
    fake with hand-written signatures cannot mask a seam/SDK mismatch.
    """

    def __init__(self) -> None:
        self.calls = []

    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)

        async def _call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return {'sdk': name}

        return _call


class _FakeEventSession:
    """Stand-in for the event stream session returned by log.open_event_stream()."""

    def __init__(self) -> None:
        self.seek_calls = []
        self.get_traces_calls = []
        self.get_trace_calls = []
        self.close_calls = 0
        self._get_trace_raises = None

    async def seek(self, position: str) -> None:
        self.seek_calls.append(position)

    async def get_traces(self, n: int) -> dict:
        self.get_traces_calls.append(n)
        return {'open': [{'seq': 1, 'kind': 'open-trace'}], 'closed': [{'seq': 2, 'kind': 'closed-trace'}]}

    async def get_trace(self, begin_seq: int) -> dict:
        self.get_trace_calls.append(begin_seq)
        if self._get_trace_raises:
            raise self._get_trace_raises
        return {'summary': {'beginSeq': begin_seq}, 'events': [{'seq': begin_seq, 'kind': 'trace'}]}

    def close_event_stream(self) -> None:
        self.close_calls += 1


class _FakeLogApi:
    """Stand-in for RocketRideClient.log (cached_property sub-API)."""

    def __init__(self) -> None:
        self.chapters_calls = []
        self.read_calls = []
        self.open_event_stream_calls = []
        self._session = _FakeEventSession()
        # Scriptable: override with {'chapters': [...]} before calling
        # log_traces(chapter_begin_seq=...) to control the lookup result.
        self.chapters_result = None

    # Signatures mirror the real SDK exactly (team_id is KEYWORD-ONLY there):
    # a positional third argument must fail here the same way it fails live.

    async def chapters(self, project_id: str, source: str, *, team_id: str = '') -> dict:
        self.chapters_calls.append({'project_id': project_id, 'source': source, 'team_id': team_id})
        if self.chapters_result is not None:
            return self.chapters_result
        return {'project_id': project_id, 'chapters': []}

    async def read(
        self,
        project_id: str,
        source: str,
        *,
        team_id: str = '',
        from_seq: int = None,
        cursor: int = None,
        max_events: int = None,
        max_bytes: int = None,
        types: list = None,
    ) -> dict:
        self.read_calls.append(
            {
                'project_id': project_id,
                'source': source,
                'team_id': team_id,
                'from_seq': from_seq,
                'cursor': cursor,
                'max_events': max_events,
                'max_bytes': max_bytes,
                'types': types,
            }
        )
        return {'project_id': project_id, 'events': []}

    def open_event_stream(self, project_id: str, source: str, *, team_id: str = '') -> _FakeEventSession:
        self.open_event_stream_calls.append({'project_id': project_id, 'source': source, 'team_id': team_id})
        return self._session


class _FakeAccountApi:
    """Stand-in for RocketRideClient.account (cached_property sub-API)."""

    def __init__(self) -> None:
        self.get_environment_keys_calls = 0

    async def get_environment_keys(self) -> list:
        self.get_environment_keys_calls += 1
        return ['ROCKETRIDE_FOO', 'ROCKETRIDE_BAR']


class _FakeCredentialsApi:
    """Stand-in for RocketRideClient.credentials (the rrext_credentials sub-API)."""

    def __init__(self) -> None:
        self.types_calls = 0
        self.list_calls = []
        self.context_calls = 0

    async def types(self) -> list:
        self.types_calls += 1
        return [{'type': 'openai', 'label': 'OpenAI', 'description': '', 'fields': []}]

    async def list(self, *, type=None, scope=None, status=None) -> list:
        self.list_calls.append({'type': type, 'scope': scope, 'status': status})
        return [{'id': 'c1', 'name': 'Mine', 'scope': 'user', 'type': 'openai', 'status': 'active'}]

    async def context(self) -> dict:
        self.context_calls += 1
        return {'user': {'id': 'u1', 'name': 'User'}, 'homeTeam': {'id': 't1', 'name': 'Home'}}


class _FakeUnderlyingClient:
    """Stand-in for RocketRideClient that records lifecycle calls without any I/O."""

    def __init__(self) -> None:
        self.connect_calls = 0
        self.connect_gate = None  # optional asyncio.Event: connect() suspends until set
        self.disconnect_calls = 0
        self.request_calls = 0
        self.get_services_calls = 0
        self.get_service_calls = []
        self.validate_calls = []
        self.use_calls = []
        self.send_calls = []
        self.terminate_calls = []
        self.send_files_calls = []
        self.fs_read_string_calls = []
        self.fs_list_dir_calls = []
        self.save_template_calls = []
        self.get_template_calls = []
        self.get_task_status_calls = []
        self.fs_stat_calls = []
        self.fs_get_url_calls = []
        self.deploy = _FakeDeployApi()
        self.log = _FakeLogApi()
        self.account = _FakeAccountApi()
        self.credentials = _FakeCredentialsApi()

    async def connect(self) -> None:
        self.connect_calls += 1
        if self.connect_gate is not None:
            await self.connect_gate.wait()

    async def disconnect(self) -> None:
        self.disconnect_calls += 1

    def build_request(self, command: str) -> dict:
        return {'command': command}

    async def request(self, req: dict) -> dict:
        self.request_calls += 1
        return {'body': {'tasks': []}}

    async def use(self, **kwargs) -> dict:
        self.use_calls.append(kwargs)
        return {'token': 'tok', **kwargs}

    async def send(
        self,
        token: str,
        data: bytes,
        objinfo: dict = None,
        mimetype: str = None,
        on_sse=None,
    ) -> dict:
        self.send_calls.append(
            {'token': token, 'data': data, 'objinfo': objinfo, 'mimetype': mimetype, 'on_sse': on_sse}
        )
        return {'ok': True}

    async def get_services(self) -> dict:
        self.get_services_calls += 1
        return {'services': {'ocr': {}}, 'version': 'x'}

    async def get_service(self, service: str) -> dict:
        self.get_service_calls.append(service)
        return {'name': service}

    async def validate(self, pipeline, *, source=None) -> dict:
        self.validate_calls.append({'pipeline': pipeline, 'source': source})
        return {'valid': True}

    async def terminate(self, token: str) -> None:
        self.terminate_calls.append(token)

    async def send_files(self, files, token: str) -> dict:
        self.send_files_calls.append({'files': files, 'token': token})
        return {'uploaded': len(files)}

    async def fs_read_string(self, path: str) -> str:
        self.fs_read_string_calls.append(path)
        return 'contents'

    async def fs_list_dir(self, path: str = '') -> dict:
        self.fs_list_dir_calls.append(path)
        return {'entries': []}

    async def save_template(self, template_id: str, pipeline: dict) -> None:
        self.save_template_calls.append({'template_id': template_id, 'pipeline': pipeline})

    async def get_template(self, template_id: str) -> dict:
        self.get_template_calls.append(template_id)
        return {'template_id': template_id}

    async def get_task_status(self, token: str) -> dict:
        self.get_task_status_calls.append(token)
        return {'state': 5, 'completed': True}

    async def fs_stat(self, path: str) -> dict:
        self.fs_stat_calls.append(path)
        return {'exists': True, 'type': 'file', 'size': 12, 'modified': 1700000000}

    async def fs_get_url(self, path: str, expires_in: int = 3600, download_name: str = None) -> str:
        self.fs_get_url_calls.append({'path': path, 'expires_in': expires_in, 'download_name': download_name})
        return 'https://signed.example/f?sig=abc'


def _make_client_with_fake():
    """Build a real WsEngineClient (no network) and swap in the fake underlying client."""
    from ai.modules.mcp.engine import WsEngineClient

    client = WsEngineClient(uri='ws://localhost:5565', auth='test-auth')
    fake = _FakeUnderlyingClient()
    client._client = fake
    return client, fake


async def test_ensure_connected_memoizes_across_sequential_calls():
    client, fake = _make_client_with_fake()

    await client.list_tasks()
    await client.list_tasks()

    assert fake.connect_calls == 1
    assert fake.request_calls == 2
    assert client._connected is True


async def test_ensure_connected_memoizes_under_concurrent_calls():
    """Both calls start while the first connect is genuinely suspended, so
    this pins the lock — an ungated fake could pass with no synchronization
    at all (first coroutine finishes connect before the second checks).
    """
    client, fake = _make_client_with_fake()
    fake.connect_gate = asyncio.Event()

    first = asyncio.create_task(client.list_tasks())
    await asyncio.sleep(0)
    second = asyncio.create_task(client.list_tasks())
    await asyncio.sleep(0)

    assert fake.connect_calls == 1  # second call waits on the lock, no second connect
    fake.connect_gate.set()
    await asyncio.gather(first, second)

    assert fake.connect_calls == 1
    assert client._connected is True


async def test_close_disconnects_when_connected():
    client, fake = _make_client_with_fake()

    await client.list_tasks()
    assert client._connected is True

    await client.close()

    assert fake.disconnect_calls == 1
    assert client._connected is False


async def test_close_is_noop_when_never_connected():
    client, fake = _make_client_with_fake()

    await client.close()

    assert fake.disconnect_calls == 0
    assert client._connected is False


async def test_close_is_idempotent_when_called_twice():
    client, fake = _make_client_with_fake()

    await client.list_tasks()
    await client.close()
    await client.close()

    assert fake.disconnect_calls == 1
    assert client._connected is False


async def test_get_services_calls_sdk():
    client, fake = _make_client_with_fake()

    result = await client.get_services()

    assert fake.get_services_calls == 1
    assert result == {'services': {'ocr': {}}, 'version': 'x'}


def test_get_services_takes_no_argument_on_the_seam_the_fake_and_the_sdk():
    """The services list is the only form ``get_services`` asks for: the bulk
    ``definitions`` form is gone from the seam, its protocol, the tool tests'
    fake and the SDK, so no caller can ask for it.
    """
    from ai.modules.mcp.engine import EngineClient, WsEngineClient
    from rocketride import RocketRideClient

    from .conftest import FakeEngineClient

    for owner in (EngineClient, WsEngineClient, FakeEngineClient, RocketRideClient):
        assert _param_shape(owner.get_services) == [], owner.__name__


async def test_get_environment_keys_calls_sdk():
    client, fake = _make_client_with_fake()

    result = await client.get_environment_keys()

    assert fake.account.get_environment_keys_calls == 1
    assert result == ['ROCKETRIDE_FOO', 'ROCKETRIDE_BAR']


async def test_credential_types_calls_sdk():
    client, fake = _make_client_with_fake()

    result = await client.credential_types()

    assert fake.credentials.types_calls == 1
    assert [entry['type'] for entry in result] == ['openai']


async def test_credential_list_calls_sdk_once_with_no_filter():
    # One unfiltered credentials.list serves every type a call needs; the
    # catalog groups by type and decides what is usable and whose
    client, fake = _make_client_with_fake()

    result = await client.credential_list()

    assert fake.credentials.list_calls == [{'type': None, 'scope': None, 'status': None}]
    assert [record['id'] for record in result] == ['c1']


async def test_credential_context_calls_sdk():
    client, fake = _make_client_with_fake()

    result = await client.credential_context()

    assert fake.credentials.context_calls == 1
    assert result['homeTeam'] == {'id': 't1', 'name': 'Home'}


async def test_get_service_calls_sdk_with_name():
    client, fake = _make_client_with_fake()

    result = await client.get_service('ocr')

    assert fake.get_service_calls == ['ocr']
    assert result == {'name': 'ocr'}


async def test_validate_calls_sdk_with_pipeline_and_source():
    client, fake = _make_client_with_fake()
    pipeline = {'schema': 2, 'components': []}

    result = await client.validate(pipeline, source='file.pipe')

    assert fake.validate_calls == [{'pipeline': pipeline, 'source': 'file.pipe'}]
    assert result == {'valid': True}


async def test_validate_defaults_source_to_none():
    client, fake = _make_client_with_fake()

    await client.validate({'schema': 2, 'components': []})

    assert fake.validate_calls == [{'pipeline': {'schema': 2, 'components': []}, 'source': None}]


async def test_use_passes_full_kwargs_and_returns_dict():
    client, fake = _make_client_with_fake()
    pipeline = {'schema': 2, 'source': 'a', 'components': []}

    result = await client.use(pipeline=pipeline, ttl=30, env={'X': '1'}, name='n')

    assert fake.use_calls == [{'pipeline': pipeline, 'ttl': 30, 'env': {'X': '1'}, 'name': 'n'}]
    assert result == {'token': 'tok', 'pipeline': pipeline, 'ttl': 30, 'env': {'X': '1'}, 'name': 'n'}


async def test_send_forwards_objinfo_mimetype():
    """The seam's `send` must forward `objinfo`/`mimetype`/`on_sse` through to
    the underlying SDK client unchanged, not just `token`/`data`.
    """
    client, fake = _make_client_with_fake()

    def _on_sse(_event):  # pragma: no cover - identity/passthrough check only
        pass

    result = await client.send('tok-1', 'payload', objinfo={'name': 'a.txt'}, mimetype='text/plain', on_sse=_on_sse)

    assert fake.send_calls == [
        {'token': 'tok-1', 'data': 'payload', 'objinfo': {'name': 'a.txt'}, 'mimetype': 'text/plain', 'on_sse': _on_sse}
    ]
    assert result == {'ok': True}


async def test_terminate_calls_sdk_with_token():
    client, fake = _make_client_with_fake()

    result = await client.terminate('tok-1')

    assert fake.terminate_calls == ['tok-1']
    assert result is None


async def test_send_files_passes_files_then_token():
    """Footgun: SDK arg order is (files, token) — token second, not first."""
    client, fake = _make_client_with_fake()
    files = ['/tmp/a.pdf', ('/tmp/b.pdf', {'name': 'b'})]

    result = await client.send_files(files, 'tok-2')

    assert fake.send_files_calls == [{'files': files, 'token': 'tok-2'}]
    assert result == {'uploaded': 2}


async def test_fs_read_string_calls_sdk_with_path():
    client, fake = _make_client_with_fake()

    result = await client.fs_read_string('/store/a.txt')

    assert fake.fs_read_string_calls == ['/store/a.txt']
    assert result == 'contents'


async def test_fs_list_dir_calls_sdk_not_fs_dir():
    """Footgun: real SDK method name is fs_list_dir, not fs_dir."""
    client, fake = _make_client_with_fake()

    result = await client.fs_list_dir('/store')

    assert fake.fs_list_dir_calls == ['/store']
    assert result == {'entries': []}


async def test_fs_list_dir_defaults_path_to_empty_string():
    client, fake = _make_client_with_fake()

    await client.fs_list_dir()

    assert fake.fs_list_dir_calls == ['']


async def test_save_template_calls_sdk_with_id_and_pipeline():
    client, fake = _make_client_with_fake()
    pipeline = {'schema': 2, 'components': []}

    result = await client.save_template('tpl-1', pipeline)

    assert fake.save_template_calls == [{'template_id': 'tpl-1', 'pipeline': pipeline}]
    assert result is None


async def test_get_template_calls_sdk_with_id():
    client, fake = _make_client_with_fake()

    result = await client.get_template('tpl-1')

    assert fake.get_template_calls == ['tpl-1']
    assert result == {'template_id': 'tpl-1'}


async def test_get_task_status_calls_sdk_with_token():
    client, fake = _make_client_with_fake()

    result = await client.get_task_status('tok-3')

    assert fake.get_task_status_calls == ['tok-3']
    assert result == {'state': 5, 'completed': True}


async def test_fs_stat_calls_sdk_with_path():
    client, fake = _make_client_with_fake()

    result = await client.fs_stat('a/b.txt')

    assert fake.fs_stat_calls == ['a/b.txt']
    assert result == {'exists': True, 'type': 'file', 'size': 12, 'modified': 1700000000}


async def test_fs_get_url_passes_expires_in_and_download_name():
    client, fake = _make_client_with_fake()

    result = await client.fs_get_url('a/b.txt', expires_in=60, download_name='x.txt')

    assert fake.fs_get_url_calls == [{'path': 'a/b.txt', 'expires_in': 60, 'download_name': 'x.txt'}]
    assert result == 'https://signed.example/f?sig=abc'


async def test_fs_get_url_defaults_expires_in_and_download_name():
    client, fake = _make_client_with_fake()

    await client.fs_get_url('a/b.txt')

    assert fake.fs_get_url_calls == [{'path': 'a/b.txt', 'expires_in': 3600, 'download_name': None}]


# --- deployments: seam -> SDK ---------------------------------------------------

_PIPE = {'schema': 2, 'name': 'demo', 'project_id': 'proj-1', 'components': []}


@pytest.mark.parametrize(
    ('call', 'expected'),
    [
        (
            lambda c: c.deploy_add(_PIPE, comment='note', deploy_to='team-1'),
            ('add', (), {'pipeline': _PIPE, 'comment': 'note', 'deploy_to': 'team-1'}),
        ),
        (
            lambda c: c.deploy_add(_PIPE),
            ('add', (), {'pipeline': _PIPE, 'comment': None, 'deploy_to': None}),
        ),
        (
            lambda c: c.deploy_list(team_id='team-1', page=2, page_size=10, search='demo', filters={'a': 1}, sort=[]),
            (
                'list',
                (),
                {'team_id': 'team-1', 'page': 2, 'page_size': 10, 'search': 'demo', 'filters': {'a': 1}, 'sort': []},
            ),
        ),
        (
            lambda c: c.deploy_list(),
            (
                'list',
                (),
                {'team_id': None, 'page': None, 'page_size': None, 'search': None, 'filters': None, 'sort': None},
            ),
        ),
        (
            lambda c: c.deploy_get('proj-1', 'team-1'),
            ('get', (), {'project_id': 'proj-1', 'team_id': 'team-1'}),
        ),
        (
            lambda c: c.deploy_versions('proj-1', page=1, page_size=5),
            ('versions', (), {'project_id': 'proj-1', 'page': 1, 'page_size': 5}),
        ),
        (
            lambda c: c.deploy_deploy('proj-1', 3, 'team-1'),
            ('deploy', (), {'project_id': 'proj-1', 'version': 3, 'team_id': 'team-1'}),
        ),
        (
            lambda c: c.deploy_set_schedule('proj-1', 'webhook_1', '0 * * * *', 'team-1', ttl=60),
            (
                'set_schedule',
                (),
                {
                    'project_id': 'proj-1',
                    'source_id': 'webhook_1',
                    'schedule': '0 * * * *',
                    'team_id': 'team-1',
                    'ttl': 60,
                },
            ),
        ),
        (
            lambda c: c.deploy_enable('proj-1', 'team-1'),
            ('enable', (), {'project_id': 'proj-1', 'team_id': 'team-1'}),
        ),
        (
            lambda c: c.deploy_disable('proj-1', 'team-1'),
            ('disable', (), {'project_id': 'proj-1', 'team_id': 'team-1'}),
        ),
        (
            lambda c: c.deploy_remove('proj-1', 'team-1'),
            ('remove', (), {'project_id': 'proj-1', 'team_id': 'team-1'}),
        ),
    ],
)
async def test_deploy_seam_forwards_to_the_sdk_namespace(call, expected):
    """Each seam method is one ``client.deploy.<method>`` call, arguments by
    keyword (a reordered SDK signature then fails loudly instead of swapping
    ids), result returned verbatim.
    """
    client, fake = _make_client_with_fake()

    result = await call(client)

    assert fake.deploy.calls == [expected]
    assert result == {'sdk': expected[0]}


# --- deployments: SDK drift guard -------------------------------------------------
#
# The MCP deploy tools were once written against a deploy API that deploy-2
# (#1764) had already removed: every call raised TypeError/AttributeError in
# production while the suite passed against fakes shaped like the old API.
# These guards pin the seam to the REAL SDK and the conftest fake to the seam.

# One sample per seam parameter name; seam parameters share the SDK's names.
_DEPLOY_SEAM_SAMPLES = {
    'pipeline': _PIPE,
    'comment': 'note',
    'deploy_to': 'team-1',
    'project_id': 'proj-1',
    'team_id': 'team-1',
    'version': 3,
    'source_id': 'webhook_1',
    'schedule': '*/15 * * * *',
    'ttl': 600,
    'page': 2,
    'page_size': 10,
    'search': 'demo',
    'filters': {'state': 'enabled'},
    'sort': [{'field': 'updatedAt', 'dir': 'desc'}],
}


def _deploy_seam_methods():
    from ai.modules.mcp.engine import WsEngineClient

    return sorted(
        name for name, fn in inspect.getmembers(WsEngineClient, inspect.isfunction) if name.startswith('deploy_')
    )


def _param_shape(fn):
    """Parameter names, kinds and defaults, ignoring annotations."""
    return [(p.name, p.kind, p.default) for p in inspect.signature(fn).parameters.values() if p.name != 'self']


def test_deploy_seam_methods_are_discovered():
    assert len(_deploy_seam_methods()) >= 9


@pytest.mark.parametrize('seam_method', _deploy_seam_methods())
async def test_deploy_seam_calls_exist_on_the_real_sdk(seam_method):
    """Drift guard: every SDK call a deploy seam method makes must name a real
    ``rocketride.deploy.DeployApi`` method and bind to its signature, with
    every seam argument arriving under the same parameter name.
    """
    from ai.modules.mcp.engine import WsEngineClient
    from rocketride.deploy import DeployApi

    params = [name for name, _, _ in _param_shape(getattr(WsEngineClient, seam_method))]
    unknown = [name for name in params if name not in _DEPLOY_SEAM_SAMPLES]
    assert not unknown, f'add sample values for new {seam_method} parameters: {unknown}'
    client, fake = _make_client_with_fake()

    await getattr(client, seam_method)(**{name: _DEPLOY_SEAM_SAMPLES[name] for name in params})

    assert len(fake.deploy.calls) == 1, f'{seam_method} must make exactly one SDK deploy call'
    method, args, kwargs = fake.deploy.calls[0]
    sdk_fn = getattr(DeployApi, method, None)
    assert not method.startswith('_') and inspect.iscoroutinefunction(sdk_fn), (
        f'{seam_method} calls client.deploy.{method}(), which rocketride.deploy.DeployApi does not have'
    )
    try:
        bound = inspect.signature(sdk_fn).bind(None, *args, **kwargs)
    except TypeError as exc:
        pytest.fail(
            f'{seam_method} calls client.deploy.{method}(*{args!r}, **{kwargs!r}), which does not bind to '
            f'DeployApi.{method}{inspect.signature(sdk_fn)}: {exc}'
        )
    for name in params:
        assert bound.arguments.get(name) == _DEPLOY_SEAM_SAMPLES[name], (
            f'{seam_method} does not pass {name!r} through to DeployApi.{method}'
        )


def test_deploy_seam_protocol_and_fake_match_the_implementation():
    """The ``EngineClient`` protocol and the conftest ``FakeEngineClient`` must
    declare exactly the deploy methods ``WsEngineClient`` implements, with the
    same parameters -- tool tests run against the fake, so a stale fake is how
    the old API survived.
    """
    from ai.modules.mcp.engine import EngineClient, WsEngineClient

    from .conftest import FakeEngineClient

    seam = _deploy_seam_methods()
    for other in (EngineClient, FakeEngineClient):
        declared = sorted(
            name for name, fn in inspect.getmembers(other, inspect.isfunction) if name.startswith('deploy_')
        )
        assert declared == seam, other.__name__
        for name in seam:
            assert _param_shape(getattr(other, name)) == _param_shape(getattr(WsEngineClient, name)), (
                f'{other.__name__}.{name}'
            )


def test_base_url_normalizes_scheme_and_strips_trailing_slash():
    from ai.modules.mcp.engine import WsEngineClient

    assert WsEngineClient(uri='ws://localhost:5565/', auth='k').base_url == 'http://localhost:5565'
    assert WsEngineClient(uri='wss://host/', auth='k').base_url == 'https://host'
    assert WsEngineClient(uri='http://localhost:5565', auth='k').base_url == 'http://localhost:5565'


@pytest.mark.parametrize(
    ('uri', 'base_url'),
    [
        ('WSS://host/', 'https://host'),
        ('Ws://localhost:5565', 'http://localhost:5565'),
        ('HTTPS://host:8443', 'https://host:8443'),
        ('localhost:5565', 'http://localhost:5565'),  # no scheme: the client prepends http://
        ('tcp://localhost:5565', 'http://localhost:5565'),  # unknown scheme: the client connects plain
        ('5590', 'http://localhost:5590'),  # a bare port names this host
        ('wss://operator:s3cret@host:8443/', 'https://host:8443'),  # userinfo never leaves in a link
        ('operator:s3cret@localhost:5565', 'http://localhost:5565'),  # nor without a scheme
    ],
)
def test_base_url_reads_the_scheme_as_the_client_does(uri, base_url):
    """The REST base is https only for wss/https in any case; a missing scheme or a bare port reads as in the client."""
    from ai.modules.mcp.engine import WsEngineClient

    assert WsEngineClient(uri=uri, auth='k').base_url == base_url


async def test_log_chapters_calls_sdk_with_args():
    """log_chapters forwards project_id, source, team_id and returns the SDK dict."""
    client, fake = _make_client_with_fake()

    result = await client.log_chapters('proj-1', 'source-a', 'team-prod')

    assert fake.log.chapters_calls == [{'project_id': 'proj-1', 'source': 'source-a', 'team_id': 'team-prod'}]
    assert result == {'project_id': 'proj-1', 'chapters': []}


async def test_log_chapters_defaults_team_id_to_own_dev_stream():
    client, fake = _make_client_with_fake()

    await client.log_chapters('proj-1', 'source-a')

    assert fake.log.chapters_calls == [{'project_id': 'proj-1', 'source': 'source-a', 'team_id': ''}]


async def test_log_read_forwards_keyword_args():
    """log_read forwards all keyword args through to the SDK."""
    client, fake = _make_client_with_fake()

    result = await client.log_read(
        'proj-1', 'source-a', 'team-prod', from_seq=10, cursor=20, max_events=50, max_bytes=1024, types=['task_start']
    )

    assert fake.log.read_calls == [
        {
            'project_id': 'proj-1',
            'source': 'source-a',
            'team_id': 'team-prod',
            'from_seq': 10,
            'cursor': 20,
            'max_events': 50,
            'max_bytes': 1024,
            'types': ['task_start'],
        }
    ]
    assert result == {'project_id': 'proj-1', 'events': []}


async def test_log_traces_seeks_live_calls_get_traces_closes_finally():
    """log_traces seeks 'live', calls get_traces(n), and ALWAYS closes the session.

    The seam is a faithful transport: it returns the SDK's raw nested
    ``{'open': [...], 'closed': [...]}`` shape verbatim, no flattening.
    """
    client, fake = _make_client_with_fake()

    result = await client.log_traces('proj-1', 'source-a', 'team-prod', n=10)

    assert fake.log.open_event_stream_calls == [{'project_id': 'proj-1', 'source': 'source-a', 'team_id': 'team-prod'}]
    assert fake.log._session.seek_calls == ['live']
    assert fake.log._session.get_traces_calls == [10]
    assert fake.log._session.close_calls == 1
    assert result == {'open': [{'seq': 1, 'kind': 'open-trace'}], 'closed': [{'seq': 2, 'kind': 'closed-trace'}]}


async def test_log_traces_with_chapter_begin_seq_seeks_chapter_end_time():
    """Finding 1: chapter_begin_seq looks up the matching chapter via
    log.chapters() and seeks its endTime (a closed chapter) rather than
    'live'.
    """
    client, fake = _make_client_with_fake()
    fake.log.chapters_result = {
        'chapters': [
            {'beginTime': 1.0, 'beginSeq': 10, 'endTime': 20.0, 'outcome': 'ok'},
            {'beginTime': 21.0, 'beginSeq': 30, 'endTime': 40.0, 'outcome': 'ok'},
        ]
    }

    result = await client.log_traces('proj-1', 'source-a', 'team-prod', n=10, chapter_begin_seq=30)

    assert fake.log.chapters_calls == [{'project_id': 'proj-1', 'source': 'source-a', 'team_id': 'team-prod'}]
    assert fake.log._session.seek_calls == [40.0]
    assert fake.log._session.get_traces_calls == [10]
    assert fake.log._session.close_calls == 1
    assert result == {'open': [{'seq': 1, 'kind': 'open-trace'}], 'closed': [{'seq': 2, 'kind': 'closed-trace'}]}


async def test_log_traces_with_chapter_begin_seq_seeks_live_when_chapter_open():
    """A chapter with no endTime is still open/live -- seek 'live', not None."""
    client, fake = _make_client_with_fake()
    fake.log.chapters_result = {'chapters': [{'beginTime': 1.0, 'beginSeq': 10, 'endTime': None, 'outcome': None}]}

    await client.log_traces('proj-1', 'source-a', 'team-prod', n=10, chapter_begin_seq=10)

    assert fake.log._session.seek_calls == ['live']


async def test_log_traces_with_unknown_chapter_begin_seq_raises_keyerror():
    """No chapter matches chapter_begin_seq -> KeyError(chapter_begin_seq), and
    the session is still closed in the finally block.
    """
    client, fake = _make_client_with_fake()
    fake.log.chapters_result = {'chapters': [{'beginTime': 1.0, 'beginSeq': 10, 'endTime': 20.0, 'outcome': 'ok'}]}

    with pytest.raises(KeyError, match='999'):
        await client.log_traces('proj-1', 'source-a', 'team-prod', n=10, chapter_begin_seq=999)

    assert fake.log._session.seek_calls == []
    assert fake.log._session.get_traces_calls == []
    assert fake.log._session.close_calls == 1


async def test_log_traces_defaults_chapter_begin_seq_to_none_seeks_live():
    """chapter_begin_seq is optional; omitting it keeps today's seek('live')
    behavior and never calls log.chapters().
    """
    client, fake = _make_client_with_fake()

    await client.log_traces('proj-1', 'source-a', 'team-prod', n=10)

    assert fake.log.chapters_calls == []
    assert fake.log._session.seek_calls == ['live']


async def test_log_trace_seeks_live_calls_get_trace_closes_in_finally():
    """log_trace seeks 'live', calls get_trace(begin_seq), and closes in finally.

    The seam is a faithful transport: it returns the SDK's raw
    ``{'summary': {...}, 'events': [...]}`` shape verbatim, no unwrapping.
    """
    client, fake = _make_client_with_fake()

    result = await client.log_trace('proj-1', 'source-a', 'team-prod', begin_seq=5)

    assert fake.log.open_event_stream_calls == [{'project_id': 'proj-1', 'source': 'source-a', 'team_id': 'team-prod'}]
    assert fake.log._session.seek_calls == ['live']
    assert fake.log._session.get_trace_calls == [5]
    assert fake.log._session.close_calls == 1
    assert result == {'summary': {'beginSeq': 5}, 'events': [{'seq': 5, 'kind': 'trace'}]}


async def test_log_trace_wraps_keyerror_and_closes_session():
    """log_trace narrows the SDK's plain KeyError to LogNotFound and still
    closes the session in the finally block.
    """
    from ai.modules.mcp.engine import LogNotFound

    client, fake = _make_client_with_fake()
    fake.log._session._get_trace_raises = KeyError('not_found')

    with pytest.raises(LogNotFound):
        await client.log_trace('proj-1', 'source-a', 'team-prod', begin_seq=5)

    assert fake.log._session.close_calls == 1


async def test_transport_drop_unlatches_connected_so_next_call_reconnects():
    """A 'Server is not connected' RuntimeError from the SDK clears the
    cached flag: the singleton must reconnect on the next call instead of
    failing for the life of the process. An unrelated RuntimeError must NOT
    clear it (a spurious re-connect() on a live SDK client is unsafe).
    """
    client, fake = _make_client_with_fake()
    await client.get_services()
    assert client._connected is True

    async def _raise_dropped(**_kwargs):
        raise RuntimeError('Server is not connected')

    fake.get_services = _raise_dropped
    with pytest.raises(RuntimeError):
        await client.get_services()
    assert client._connected is False  # unlatched -> next call reconnects

    # restore, reconnect, then an unrelated RuntimeError keeps the flag set
    fake.get_services = lambda **_kwargs: _async_value({'services': {}})
    await client.get_services()
    assert client._connected is True and fake.connect_calls == 2

    async def _raise_unrelated(**_kwargs):
        raise RuntimeError('bad argument')

    fake.get_services = _raise_unrelated
    with pytest.raises(RuntimeError):
        await client.get_services()
    assert client._connected is True


def _async_value(value):
    async def _coro():
        return value

    return _coro()


class _UnauthedGuard:
    """The engine's per-address guard on connections that have not authenticated yet.

    Modelled on ``TaskServer.listen`` and ``TaskConn``'s login: a socket from
    an address that already holds ``CONST_MAX_UNAUTHED_CONNS_PER_IP``
    unauthenticated connections is closed (1008) before it counts; one that is
    let in holds its slot until its login is answered.
    """

    def __init__(self) -> None:
        self.unauthed = 0
        self.peak = 0

    async def connect(self) -> None:
        """Open a socket and log in, holding the address's slot across a few loop turns."""
        from ai.constants import CONST_MAX_UNAUTHED_CONNS_PER_IP

        # The engine closes a socket past the address's allowance before it counts
        if self.unauthed >= CONST_MAX_UNAUTHED_CONNS_PER_IP:
            raise ConnectionError('closed by the engine: 1008 policy violation (too many unauthenticated)')
        self.unauthed += 1
        self.peak = max(self.peak, self.unauthed)
        try:
            # The login is answered a few loop turns later; the slot is held until then
            for _ in range(5):
                await asyncio.sleep(0)
        finally:
            self.unauthed -= 1


async def test_a_burst_of_per_caller_clients_never_trips_the_engines_unauthenticated_guard():
    """One more concurrent tool call than the engine admits unauthenticated sockets from one address.

    Every per-caller client connects from this server's address and is
    unauthenticated until its login is answered; a burst of calls must queue
    their handshakes rather than have the engine close the surplus sockets.
    """
    from ai.constants import CONST_MAX_UNAUTHED_CONNS_PER_IP

    guard = _UnauthedGuard()
    clients = []
    for _ in range(CONST_MAX_UNAUTHED_CONNS_PER_IP + 1):
        client, fake = _make_client_with_fake()
        fake.connect = guard.connect
        clients.append(client)

    results = await asyncio.gather(*(client.list_tasks() for client in clients), return_exceptions=True)

    assert [r for r in results if isinstance(r, BaseException)] == []
    assert guard.peak < CONST_MAX_UNAUTHED_CONNS_PER_IP
