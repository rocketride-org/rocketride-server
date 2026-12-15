# Copyright 2026 Aparavi Software AG. MIT License.
import copy
import pathlib
import sys
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[4] / 'src'))

import pytest

# The MCP protocol revision this surface pins its tests against.
PINNED_PROTOCOL_VERSION = '2026-07-28'

# The five tools every engine lists, in registration order (tools.register_all).
EXPECTED_TOOL_NAMES = ('search', 'execute_read', 'execute_write', 'execute_destructive', 'upload_file')

# Deploy records in the shapes rocketride.types.deploy declares.
FAKE_ARTIFACT = {'version': 3, 'pipelineName': 'demo', 'sha256': 'abc'}
FAKE_DEPLOYMENT = {'projectId': 'proj-1', 'teamId': 'team-1', 'version': 3, 'state': 'enabled', 'schedules': {}}

# The task address use() answers beside the control id in its token slot (C.22):
# stable across runs, where the control id names ONE run.
FAKE_ADDRESS = 'acme.proj-fake.src-fake'


class FakeRuns:
    """The engine's runs and the callers' store files, shared by every client a test builds.

    A run one request starts is the one a later request lists or terminates. ``files`` maps a
    store path to ``{'data', 'auth'}``: the committed bytes and the credential that wrote them.
    """

    def __init__(self):
        self.live = {}
        self.ended = set()
        self.files = {}
        self.writes = {}


class FakeSDK:
    """The caller's Python SDK client, as far as the tool layer and resources call it."""

    def __init__(self, engine):
        self._engine = engine
        self.deploy = SimpleNamespace(list=self._deploy_list)
        self.account = SimpleNamespace(get_environment_keys=self._get_environment_keys)

    def get_account_info(self):
        return {'userId': 'user-1', 'devTeam': 'team-home', 'organization': {'id': 'org-1'}}

    def get_connection_info(self):
        return {'uri': self._engine.base_url.replace('http', 'ws', 1) + '/task/service'}

    async def use(self, **kwargs):
        return await self._engine.use(**kwargs)

    async def terminate(self, token):
        return await self._engine.terminate(token)

    async def get_tasks(self):
        self._engine.list_tasks_calls += 1
        return [*self._engine._tasks, *self._engine.runs.live.values()]

    async def fs_open(self, path, mode='r'):
        handle = f'h{len(self._engine.runs.writes)}'
        self._engine.runs.writes[handle] = {'path': path, 'data': bytearray()}
        return {'handle': handle}

    async def fs_write(self, handle, data):
        self._engine.runs.writes[handle]['data'] += data
        return len(data)

    async def fs_close(self, handle, mode='r', *, discard=False):
        write = self._engine.runs.writes.pop(handle)
        if not discard:
            self._engine.runs.files[write['path']] = {'data': bytes(write['data']), 'auth': self._engine.auth}

    async def fs_stat(self, path):
        stored = self._engine.runs.files.get(path)
        return {'exists': True, 'type': 'file', 'size': len(stored['data'])} if stored else {'exists': False}

    async def _deploy_list(self, **kwargs):
        engine = self._engine
        engine.deploy_calls.append({'op': 'list', **kwargs})
        result = engine.deploy_results['list']
        if isinstance(result, BaseException):
            raise result
        return copy.deepcopy(result)

    async def _get_environment_keys(self):
        self._engine.get_environment_keys_calls += 1
        if isinstance(self._engine._env_keys, Exception):
            raise self._engine._env_keys
        return list(self._engine._env_keys)


class FakeEngineClient:
    """The ``EngineClient`` seam: the caller's SDK client (``with_sdk``)."""

    def __init__(
        self,
        tasks=None,
        token='tok-1',
        base_url='http://localhost:5565',
        env_keys=None,
        auth=None,
        runs=None,
    ):
        self._tasks = (
            tasks
            if tasks is not None
            else [
                {'name': 'my_pipeline', 'description': 'A running pipeline', 'token': 'live-tok'},
            ]
        )
        self._token = token
        self.base_url = base_url
        self.runs = runs if runs is not None else FakeRuns()
        self.used = []
        self.terminated = []
        self.list_tasks_calls = 0
        self.sdk_calls = 0
        self.deploy_calls = []
        self.deploy_results = {'list': {'rows': [dict(FAKE_DEPLOYMENT)], 'total': 1, 'page': 1, 'pageSize': 50}}
        # The credential this instance was built with, for tests asserting engine_factory()
        # built a per-caller client from the ContextVar-carried value.
        self.auth = auth
        self._env_keys = env_keys if env_keys is not None else []
        self.get_environment_keys_calls = 0
        self.closed = False
        self.close_calls = 0

    @property
    def deploy_list_calls(self):
        return sum(1 for call in self.deploy_calls if call['op'] == 'list')

    async def use(self, **kwargs):
        """Start a run. A test may replace this on the instance to script the answer."""
        self.used.append(kwargs)
        token = self._token
        self.runs.live[token] = {'token': token, 'controlId': token, 'address': FAKE_ADDRESS, 'audience': ''}
        return {'token': token, 'address': FAKE_ADDRESS, 'projectId': 'proj-fake', 'source': 'src-fake'}

    async def terminate(self, token):
        self.terminated.append(token)
        self.runs.live.pop(token, None)
        self.runs.ended.add(token)

    async def with_sdk(self, call):
        self.sdk_calls += 1
        return await call(FakeSDK(self))

    async def close(self):
        self.close_calls += 1
        self.closed = True


@pytest.fixture
def fake_engine():
    return FakeEngineClient()


class FakeWebServer:
    """Double for ai.web.server.WebServer as consumed by mcp.initModule —
    single copy for the suite (was duplicated per-test).
    """

    def __init__(self):
        from fastapi import FastAPI

        self.app = FastAPI()
        self.public = set()

    def add_route(self, path, handler, methods, public=False):
        self.app.add_api_route(path, handler, methods=methods)
        if public:
            self.public.add(path)

    def add_raw_route(self, route):
        self.app.router.routes.append(route)

    def is_public_route(self, path):
        return path in self.public


@pytest.fixture
def fake_web_server():
    return FakeWebServer()
