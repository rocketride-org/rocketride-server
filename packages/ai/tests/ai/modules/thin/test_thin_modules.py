"""
Unit tests for the small "thin" modules under ``ai.modules``.

These modules are mostly registry / CLI / facade glue:

- ``ai.modules.pipe.pipe_validate`` — source-resolution wrapper around
  ``validatePipeline``
- ``ai.modules.clients.clients`` — find-latest-file helper + download
  endpoints (Python wheel, TypeScript tgz, VSCode vsix)

Each file is small (9–34 statements), so the tests focus on the public
function bodies and the error / fallback paths, not on import-time wiring.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest


# ---------------------------------------------------------------------------
# pipe_Validate
# ---------------------------------------------------------------------------


import ai.modules.pipe.pipe_validate as pipe_validate_mod


@pytest.fixture(autouse=True)
def rail(monkeypatch):
    """The rail serves no node to the route's validations; each resolution is recorded."""
    from ai.modules.task import node_store

    asked = []

    async def resolve(account_info, pipeline, *, strict=True):
        asked.append((account_info, pipeline, strict))
        return {}

    monkeypatch.setattr(node_store, 'resolve', resolve)
    return asked


@pytest.mark.asyncio
async def test_pipe_validate_resolves_the_nodes_the_rail_serves_with_no_caller(monkeypatch, rail):
    """The route authenticates no caller: it validates with the nodes the rail serves no one in particular."""
    from ai.modules.task import node_store

    served = [{'protocol': 'rocketride.provider_x://'}]
    seen = []
    monkeypatch.setattr(node_store, 'custom', lambda: served)
    monkeypatch.setattr(pipe_validate_mod, 'validatePipeline', lambda payload, custom: seen.append(custom) or {})

    pipeline = {
        'schema': 2,
        'components': [{'id': 'a', 'provider': 'rocketride.provider_x', 'config': {}}],
        'source': 'a',
    }
    await pipe_validate_mod.pipe_Validate(MagicMock(), pipeline)

    assert rail == [(None, pipeline, False)]
    assert seen == [served]


@pytest.mark.asyncio
async def test_pipe_validate_hands_the_engine_a_pipeline_without_its_notes(monkeypatch, rail):
    """A sticky note the canvas keeps among the components is no node: the engine is never handed it."""
    handed = []
    monkeypatch.setattr(pipe_validate_mod, 'validatePipeline', lambda payload, custom: handed.append(payload) or {})

    hook = {'id': 'a', 'provider': 'rocketride.webhook', 'config': {}}
    note = {'id': 'annotation_1', 'provider': 'annotation', 'config': {}, 'ui': {'nodeType': 'annotation'}}
    await pipe_validate_mod.pipe_Validate(MagicMock(), {'schema': 2, 'components': [hook, note], 'source': 'a'})

    assert [component['id'] for component in handed[0]['pipeline']['components']] == ['a']


@pytest.mark.asyncio
async def test_pipe_validate_uses_explicit_source_param(monkeypatch):
    """An explicit ``source`` param wins over both the field and the implied source."""
    captured = {}

    def fake_validate(payload, custom):
        """Record the payload that the C++ binding receives."""
        captured['payload'] = payload
        return {'ok': True}

    monkeypatch.setattr(pipe_validate_mod, 'validatePipeline', fake_validate)

    pipeline = {'schema': 2, 'components': [{'id': 'a', 'config': {'mode': 'Source'}}], 'source': 'field-src'}
    result = await pipe_validate_mod.pipe_Validate(MagicMock(), pipeline, source='explicit-src')

    body = result.body.decode() if hasattr(result, 'body') else str(result)
    assert 'OK' in body
    assert captured['payload']['pipeline']['source'] == 'explicit-src'
    assert captured['payload']['pipeline']['version'] == 1


def _sealing_validate(payload, custom):
    """Stand in for the engine's validator: its echo moves each non-empty apikey into a sealed root block."""
    import copy

    echo = copy.deepcopy(payload)
    configs = (
        [c['config'] for c in echo['pipeline']['components']] if 'pipeline' in echo else [echo['component']['config']]
    )
    for config in configs:
        if config.get('apikey'):
            config.pop('apikey')
            config['secureParameters'] = {'secure': ['apikey'], 'token': 'sealed'}
    return {'errors': [], 'warnings': [], **echo}


@pytest.mark.asyncio
@pytest.mark.parametrize('form', ['pipeline', 'component'])
async def test_pipe_validate_answers_what_was_sent_never_the_engines_sealed_echo(monkeypatch, form):
    """The reply carries the secret where the caller wrote it: a stored reply never loses it to a sealed block."""
    monkeypatch.setattr(pipe_validate_mod, 'validatePipeline', _sealing_validate)
    component = {
        'id': 'f1',
        'provider': 'rocketride.fixture',
        'name': 'F',
        'config': {'apikey': 'sk-plain', 'region': 'eu'},
    }
    pipeline = (
        {'schema': 2, 'name': 'P', 'components': [component]}
        if form == 'pipeline'
        else {'version': 1, 'component': component}
    )

    result = await pipe_validate_mod.pipe_Validate(MagicMock(), pipeline)

    body = result.body.decode()
    assert 'secureParameters' not in body
    assert 'sk-plain' in body


@pytest.mark.asyncio
async def test_pipe_validate_refuses_a_whole_pipeline_without_its_format_marker(monkeypatch):
    """A whole pipeline with no root ``schema: 2`` is refused with the format sentence before the engine sees it."""
    import json

    from ai.modules.task.pipeline import FORMAT_MARKER_MISSING

    seen = []
    monkeypatch.setattr(pipe_validate_mod, 'validatePipeline', lambda payload, custom: seen.append(payload) or {})

    pipeline = {'source': 'a', 'components': [{'id': 'a', 'config': {'mode': 'Source'}}]}
    result = await pipe_validate_mod.pipe_Validate(MagicMock(), pipeline)

    body = json.loads(result.body.decode())
    assert body['status'] == 'Error'
    assert body['error']['message'] == FORMAT_MARKER_MISSING
    assert seen == []


@pytest.mark.asyncio
async def test_pipe_validate_reads_a_pipeline_in_its_file_form_inside_the_wrapper(monkeypatch):
    """``{"pipeline": {...}}`` is read inside the wrapper, as the DAP validate reads it: its marker is found."""
    seen = []
    monkeypatch.setattr(pipe_validate_mod, 'validatePipeline', lambda payload, custom: seen.append(payload) or {})

    pipeline = {'schema': 2, 'source': 'a', 'components': [{'id': 'a', 'config': {'mode': 'Source'}}]}
    await pipe_validate_mod.pipe_Validate(MagicMock(), {'pipeline': pipeline})

    # The engine is handed the pipeline once wrapped, never the wrapper wrapped again
    assert seen == [{'pipeline': {**pipeline, 'version': 1}}]


@pytest.mark.asyncio
async def test_pipe_validate_uses_pipeline_field_source(monkeypatch):
    """If no explicit param, the ``source`` field on the pipeline is used."""
    captured = {}
    monkeypatch.setattr(
        pipe_validate_mod,
        'validatePipeline',
        lambda payload, custom: captured.setdefault('payload', payload) or {'ok': True},
    )

    pipeline = {'schema': 2, 'source': 'field-src', 'components': []}
    await pipe_validate_mod.pipe_Validate(MagicMock(), pipeline)
    assert captured['payload']['pipeline']['source'] == 'field-src'


@pytest.mark.asyncio
async def test_pipe_validate_resolves_implied_source(monkeypatch):
    """A single component with ``config.mode == 'Source'`` becomes the implied source."""
    captured = {}
    monkeypatch.setattr(
        pipe_validate_mod,
        'validatePipeline',
        lambda payload, custom: captured.setdefault('payload', payload) or {'ok': True},
    )

    pipeline = {
        'schema': 2,
        'components': [
            {'id': 'src', 'config': {'mode': 'Source'}},
            {'id': 'sink', 'config': {'mode': 'Sink'}},
        ],
    }
    await pipe_validate_mod.pipe_Validate(MagicMock(), pipeline)
    assert captured['payload']['pipeline']['source'] == 'src'


@pytest.mark.asyncio
async def test_pipe_validate_rejects_multiple_implied_sources(monkeypatch):
    """Two Source-mode components without an explicit choice raise ValueError."""
    monkeypatch.setattr(pipe_validate_mod, 'validatePipeline', lambda payload, custom: {'ok': True})

    pipeline = {
        'schema': 2,
        'components': [
            {'id': 'src1', 'config': {'mode': 'Source'}},
            {'id': 'src2', 'config': {'mode': 'Source'}},
        ],
    }
    result = await pipe_validate_mod.pipe_Validate(MagicMock(), pipeline)
    body = result.body.decode() if hasattr(result, 'body') else str(result)
    # Must be the specific multi-source error — a generic 'Error' envelope
    # could come from an unrelated failure inside validatePipeline.
    assert 'multiple source' in body.lower()


@pytest.mark.asyncio
async def test_pipe_validate_reads_a_null_config_as_empty(monkeypatch):
    """``"config": null`` reaches the engine's validate (which names the component) instead of a raw AttributeError."""
    captured = {}
    monkeypatch.setattr(
        pipe_validate_mod,
        'validatePipeline',
        lambda payload, custom: captured.setdefault('payload', payload) or {'ok': True},
    )

    pipeline = {
        'schema': 2,
        'components': [{'id': 'blank', 'config': None}, {'id': 'src', 'config': {'mode': 'Source'}}],
    }
    result = await pipe_validate_mod.pipe_Validate(MagicMock(), pipeline)
    body = result.body.decode() if hasattr(result, 'body') else str(result)
    assert 'OK' in body and 'AttributeError' not in body
    assert captured['payload']['pipeline']['source'] == 'src'


@pytest.mark.asyncio
async def test_pipe_validate_refuses_a_component_that_is_not_an_object_naming_it(monkeypatch):
    """A component that is a string is refused with the resolver's sentence, never a raw AttributeError."""
    monkeypatch.setattr(pipe_validate_mod, 'validatePipeline', lambda payload, custom: {'ok': True})

    result = await pipe_validate_mod.pipe_Validate(MagicMock(), {'schema': 2, 'components': ['reader']})
    body = result.body.decode() if hasattr(result, 'body') else str(result)
    assert 'Pipeline component 1 must be an object, not a string' in body
    assert 'AttributeError' not in body


@pytest.mark.asyncio
async def test_pipe_validate_preserves_explicit_version(monkeypatch):
    """An explicit ``version`` on the pipeline is preserved unchanged."""
    captured = {}
    monkeypatch.setattr(
        pipe_validate_mod,
        'validatePipeline',
        lambda payload, custom: captured.setdefault('payload', payload) or {'ok': True},
    )

    pipeline = {'schema': 2, 'version': 3, 'components': [], 'source': 'src'}
    await pipe_validate_mod.pipe_Validate(MagicMock(), pipeline)
    assert captured['payload']['pipeline']['version'] == 3


@pytest.mark.asyncio
async def test_pipe_validate_does_not_wrap_single_component_payload(monkeypatch):
    """A {version, component} payload reaches validatePipeline unwrapped.

    The engine dispatches on a root-level ``component`` (#2263); wrapping it
    as {'pipeline': ...} hides that key.
    """
    captured = {}
    monkeypatch.setattr(
        pipe_validate_mod,
        'validatePipeline',
        lambda payload, custom: captured.setdefault('payload', payload) or {'ok': True},
    )

    component = {'id': 'llm_openai_1', 'provider': 'rocketride.llm_openai', 'config': {}}
    await pipe_validate_mod.pipe_Validate(MagicMock(), {'version': 1, 'component': component})

    assert set(captured['payload'].keys()) == {'version', 'component'}
    assert captured['payload']['component'] is component
    assert 'pipeline' not in captured['payload']


@pytest.mark.asyncio
async def test_pipe_validate_wraps_validate_pipeline_errors(monkeypatch):
    """A validatePipeline RuntimeError comes back as an error envelope."""

    def boom(payload, custom):
        """Always raise — exercises the except branch in pipe_Validate."""
        raise RuntimeError('bad config')

    monkeypatch.setattr(pipe_validate_mod, 'validatePipeline', boom)
    pipeline = {'schema': 2, 'components': [], 'source': 'x'}
    result = await pipe_validate_mod.pipe_Validate(MagicMock(), pipeline)
    body = result.body.decode() if hasattr(result, 'body') else str(result)
    assert 'Error' in body
    assert 'bad config' in body


@pytest.mark.asyncio
async def test_pipe_validate_names_a_lifecycle_region_error_as_the_dap_validate_does(monkeypatch):
    """A pipe from examples/incorrect passes the engine's echo but is named on /pipe/validate's errors, as rrext_validate names it."""
    import json

    monkeypatch.setattr(pipe_validate_mod, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': []})
    pipe_path = (
        Path(__file__).resolve().parents[6] / 'examples' / 'incorrect' / 'incorrect-subpipe-merges-into-main.pipe'
    )
    pipeline = json.loads(pipe_path.read_text(encoding='utf-8'))

    result = await pipe_validate_mod.pipe_Validate(MagicMock(), pipeline)

    errors = json.loads(result.body.decode())['data']['errors']
    assert any('(main_node) that the main flow owns' in str(e.get('message')) for e in errors), errors


# ---------------------------------------------------------------------------
# clients._find_latest_file (pure logic)
# ---------------------------------------------------------------------------


import ai.modules.clients.clients as clients_mod


def test_find_latest_file_picks_newest_by_mtime(tmp_path):
    """Among multiple matches, the one with the newest mtime wins."""
    older = tmp_path / 'older.whl'
    older.write_text('old')
    newer = tmp_path / 'newer.whl'
    newer.write_text('new')
    # Force ordering — make `newer` strictly newer than `older`.
    import os
    import time

    past = time.time() - 100
    os.utime(older, (past, past))

    picked = clients_mod._find_latest_file(tmp_path, '*.whl')
    assert picked == newer


# ---------------------------------------------------------------------------
# clients.client_python_file / client_typescript / client_vscode
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_client_python_file_returns_404_for_missing_specific_version(monkeypatch, tmp_path):
    """Asking for a specific wheel that doesn't exist returns a 404 JSONResponse."""
    monkeypatch.setattr(clients_mod, '_get_static_clients_root', lambda: tmp_path)
    # tmp_path/python does not exist — file.exists() is False
    result = await clients_mod.client_python_file(MagicMock(), 'missing-1.0.whl')
    assert result.status_code == 404


@pytest.mark.asyncio
async def test_client_python_file_serves_specific_version(monkeypatch, tmp_path):
    """An existing wheel file is served via FileResponse."""
    staged = tmp_path / 'python'
    staged.mkdir(parents=True)
    wheel = staged / 'rocketride-1.3.0-py3-none-any.whl'
    wheel.write_text('binary-content')
    monkeypatch.setattr(clients_mod, '_get_static_clients_root', lambda: tmp_path)

    result = await clients_mod.client_python_file(MagicMock(), wheel.name)
    # FileResponse exposes .path; JSONResponse does not. Compare as Path
    # because the attribute is a PathLib object on some Starlette versions.
    assert Path(getattr(result, 'path', '')) == wheel


@pytest.mark.asyncio
async def test_client_python_file_resolves_latest(monkeypatch, tmp_path):
    """'latest' in the filename triggers the find-latest path."""
    staged = tmp_path / 'python'
    staged.mkdir(parents=True)
    wheel = staged / 'rocketride-2.0-py3-none-any.whl'
    wheel.write_text('content')
    monkeypatch.setattr(clients_mod, '_get_static_clients_root', lambda: tmp_path)

    result = await clients_mod.client_python_file(MagicMock(), 'latest')
    assert Path(getattr(result, 'path', '')) == wheel


@pytest.mark.asyncio
async def test_client_python_file_latest_returns_404_when_none(monkeypatch, tmp_path):
    """'latest' requested but no wheels exist -> 404."""
    monkeypatch.setattr(clients_mod, '_get_static_clients_root', lambda: tmp_path)
    result = await clients_mod.client_python_file(MagicMock(), 'anything-latest.whl')
    assert result.status_code == 404


@pytest.mark.asyncio
async def test_client_python_file_refuses_traversal(monkeypatch, tmp_path):
    """Separators and parent segments in the filename 404 before the join —
    a backslash in a URL path segment traverses on Windows.
    """
    staged = tmp_path / 'python'
    staged.mkdir(parents=True)
    (tmp_path / 'secret.whl').write_text('outside-the-python-dir')
    monkeypatch.setattr(clients_mod, '_get_static_clients_root', lambda: tmp_path)

    # 'C:secret.whl' carries no separator at all: joining a drive-qualified
    # name onto clients_root DISCARDS the root on Windows.
    for name in ('..\\secret.whl', '../secret.whl', 'a/../secret.whl', 'C:secret.whl'):
        result = await clients_mod.client_python_file(MagicMock(), name)
        assert result.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'endpoint, staged',
    [
        ('client_docs', 'docs/docs.zip'),
        ('client_typescript_init', 'init/typescript-init.tgz'),
        ('client_typescript', 'typescript/rocketride-1.3.0.tgz'),
        ('client_vscode', 'vscode/rocketride-1.2.3.vsix'),
    ],
)
async def test_a_client_download_is_404_until_staged_then_served_from_its_folder(
    monkeypatch, tmp_path, endpoint, staged
):
    """Nothing staged -> a 404 JSONResponse; the staged file -> a FileResponse of that file."""
    monkeypatch.setattr(clients_mod, '_get_static_clients_root', lambda: tmp_path)
    handler = getattr(clients_mod, endpoint)
    assert (await handler(MagicMock())).status_code == 404

    path = tmp_path / staged
    path.parent.mkdir(parents=True)
    path.write_bytes(b'payload')
    assert Path(getattr(await handler(MagicMock()), 'path', '')) == path
