"""
Unit tests for the small "thin" modules under ``ai.modules``.

These modules are mostly registry / CLI / facade glue:

- ``ai.modules.pipe.pipe_validate`` — source-resolution wrapper around
  ``validatePipeline``
- ``ai.modules.services.services`` — list / lookup a service definition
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


def _fixture_conversion(monkeypatch):
    """Convert with the real converter over one fixture node (a secret ``apikey``, a plain ``region``)."""
    from ai.modules.task import task_convert

    schema = {
        'capabilities': 0,
        'params': [],
        'properties': [
            {'name': 'apikey', 'path': 'apikey', 'type': 'string', 'secret': True},
            {'name': 'region', 'path': 'region', 'type': 'string'},
        ],
    }
    lookup = lambda provider: (schema, {'title': 'Fixture'}) if provider == 'fixture' else (None, None)  # noqa: E731
    real = task_convert.convert_pipeline
    monkeypatch.setattr(task_convert, 'convert_pipeline', lambda pipeline: real(pipeline, lookup))


@pytest.mark.asyncio
@pytest.mark.parametrize('form', ['pipeline', 'component'])
async def test_pipe_validate_answers_what_was_sent_never_the_engines_sealed_echo(monkeypatch, form):
    """The reply carries the secret where the caller wrote it: a stored reply never loses it to a sealed block."""
    _fixture_conversion(monkeypatch)
    monkeypatch.setattr(pipe_validate_mod, 'validatePipeline', _sealing_validate)
    component = {'id': 'f1', 'provider': 'fixture', 'name': 'F', 'config': {'apikey': 'sk-plain', 'region': 'eu'}}
    pipeline = (
        {'schema': 2, 'name': 'P', 'components': [component]}
        if form == 'pipeline'
        else {'version': 1, 'component': component}
    )

    result = await pipe_validate_mod.pipe_Validate(MagicMock(), pipeline)

    body = result.body.decode()
    assert 'secureParameters' not in body
    assert 'sk-plain' in body
    # A current-shape config the conversion leaves as it is: nothing about it in the reply
    assert '"converted"' not in body and '"conversion"' not in body


@pytest.mark.asyncio
@pytest.mark.parametrize('form', ['pipeline', 'component'])
async def test_pipe_validate_keeps_the_errors_of_a_component_the_converter_refuses_unchanged(monkeypatch, form):
    """Nothing changed, but the converter refuses it, as a start would: the reply says so, on both forms."""
    import json

    from ai.common import node_config

    if node_config.node_schema('weaviate') is None:
        pytest.skip('weaviate service definition is not loaded')
    monkeypatch.setattr(
        pipe_validate_mod, 'validatePipeline', lambda payload, custom: {'errors': [], 'warnings': [], **payload}
    )
    # An old-shape profile the node never had: the conversion refuses it and changes nothing
    component = {
        'id': 'w1',
        'provider': 'weaviate',
        'name': 'W',
        'config': {'profile': 'no-such-profile', 'cloud': {'host': 'h'}},
    }
    pipeline = (
        {'name': 'P', 'components': [component]} if form == 'pipeline' else {'version': 1, 'component': component}
    )

    body = json.loads((await pipe_validate_mod.pipe_Validate(MagicMock(), pipeline)).body.decode())['data']

    assert [e['id'] for e in body['errors']] == ['w1'], body['errors']
    assert 'no-such-profile' in body['errors'][0]['message']


@pytest.mark.asyncio
@pytest.mark.parametrize('form', ['pipeline', 'component'])
async def test_pipe_validate_converts_as_a_start_does_and_says_what_a_sealed_block_lost(monkeypatch, form):
    """A stale sealed block is removed before validation, as at start: the notice names it; the component stays as sent."""
    import json

    from ai.modules.task import task_convert

    _fixture_conversion(monkeypatch)
    seen = []

    def validator(payload, custom):
        seen.append(payload)
        return {'errors': [], 'warnings': [], **payload}

    monkeypatch.setattr(pipe_validate_mod, 'validatePipeline', validator)
    config = {'region': 'eu', 'secureParameters': {'secure': ['apikey'], 'token': 'c2VhbGVk'}}  # gitleaks:allow
    component = {'id': 'f1', 'provider': 'fixture', 'name': 'F', 'config': config}
    pipeline = (
        {'name': 'P', 'components': [component]} if form == 'pipeline' else {'version': 1, 'component': component}
    )

    body = json.loads((await pipe_validate_mod.pipe_Validate(MagicMock(), pipeline)).body.decode())['data']

    # The engine validated the converted config, with no block
    assert 'secureParameters' not in json.dumps(seen)
    converted = body['converted'] if form == 'component' else body['converted']['components'][0]
    assert converted['config'] == {'region': 'eu'}
    # Exactly the sealed notice: no pipeline-level notice for a pipeline the single form never sent
    assert body['conversion'] == [
        {'id': 'f1', 'message': task_convert.SEALED_REMOVED.format(component='F', settings='optional: apikey')}
    ]
    if form == 'component':
        # The drawer's own form values are never swapped under it
        assert body['component'] == component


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

    component = {'id': 'llm_openai_1', 'provider': 'llm_openai', 'config': {}}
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


# ---------------------------------------------------------------------------
# services_get
# ---------------------------------------------------------------------------


import ai.modules.services.services as services_mod


@pytest.mark.asyncio
async def test_services_get_returns_all_when_no_filter(monkeypatch):
    """No ``service`` query param -> getServiceDefinitions() is called for the full list."""
    all_defs = {'svc-a': {'name': 'A'}, 'svc-b': {'name': 'B'}}
    monkeypatch.setattr(services_mod, 'getServiceDefinitions', lambda custom: all_defs)

    # Pass service=None explicitly — outside FastAPI, the Query(None) default
    # is the Query *object*, which is truthy. Inside FastAPI the resolver
    # extracts the None default.
    result = await services_mod.services_get(service=None)
    body = result.body.decode() if hasattr(result, 'body') else str(result)
    assert 'OK' in body
    assert 'svc-a' in body


@pytest.mark.asyncio
async def test_services_get_returns_one_when_filter_matches(monkeypatch):
    """A specific service name returns just that schema."""
    monkeypatch.setattr(services_mod, 'getServiceDefinition', lambda name: {'name': name})

    result = await services_mod.services_get(service='svc-x')
    body = result.body.decode() if hasattr(result, 'body') else str(result)
    assert 'OK' in body
    assert 'svc-x' in body


@pytest.mark.asyncio
async def test_services_get_returns_error_when_filter_misses(monkeypatch):
    """If the requested service is unknown, the function returns an error envelope."""
    monkeypatch.setattr(services_mod, 'getServiceDefinition', lambda name: None)

    result = await services_mod.services_get(service='ghost')
    body = result.body.decode() if hasattr(result, 'body') else str(result)
    assert 'Error' in body
    assert 'ghost' in body


@pytest.mark.asyncio
async def test_services_get_answers_a_node_that_only_eaas_serves(monkeypatch):
    """A node EaaS serves is not in the engine's registry; its definition still answers."""
    from ai.modules.task import node_store

    monkeypatch.setattr(services_mod, 'getServiceDefinition', lambda name: None)
    monkeypatch.setattr(node_store, '_definitions', {'svc-served': {'protocol': 'svc-served://'}})

    result = await services_mod.services_get(service='svc-served')
    body = result.body.decode() if hasattr(result, 'body') else str(result)
    assert 'OK' in body
    assert 'svc-served://' in body


# ---------------------------------------------------------------------------
# clients._find_latest_file (pure logic)
# ---------------------------------------------------------------------------


import ai.modules.clients.clients as clients_mod


def test_find_latest_file_returns_none_when_no_match(tmp_path):
    """An empty directory yields None."""
    result = clients_mod._find_latest_file(tmp_path, '*.whl')
    assert result is None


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


def test_find_latest_file_glob_filters_extension(tmp_path):
    """Only files matching the glob pattern are considered."""
    (tmp_path / 'a.whl').write_text('w')
    (tmp_path / 'a.tgz').write_text('t')
    picked = clients_mod._find_latest_file(tmp_path, '*.tgz')
    assert picked.name == 'a.tgz'


def test_get_static_clients_root_returns_path():
    """_get_static_clients_root points at static/clients beside the binary."""
    root = clients_mod._get_static_clients_root()
    assert isinstance(root, Path)
    assert root.name == 'clients'
    assert root.parent.name == 'static'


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
async def test_client_docs_returns_404_when_missing(monkeypatch, tmp_path):
    """No staged docs bundle -> 404 JSONResponse."""
    monkeypatch.setattr(clients_mod, '_get_static_clients_root', lambda: tmp_path)
    result = await clients_mod.client_docs(MagicMock())
    assert result.status_code == 404


@pytest.mark.asyncio
async def test_client_docs_serves_stable_named_bundle(monkeypatch, tmp_path):
    """The staged docs.zip is served via FileResponse under its stable name."""
    staged = tmp_path / 'docs'
    staged.mkdir(parents=True)
    bundle = staged / 'docs.zip'
    bundle.write_bytes(b'zip-bytes')
    monkeypatch.setattr(clients_mod, '_get_static_clients_root', lambda: tmp_path)

    result = await clients_mod.client_docs(MagicMock())
    assert Path(getattr(result, 'path', '')) == bundle


@pytest.mark.asyncio
async def test_client_typescript_init_returns_404_when_missing(monkeypatch, tmp_path):
    """No staged bootstrap shim -> 404 JSONResponse."""
    monkeypatch.setattr(clients_mod, '_get_static_clients_root', lambda: tmp_path)
    result = await clients_mod.client_typescript_init(MagicMock())
    assert result.status_code == 404


@pytest.mark.asyncio
async def test_client_typescript_init_serves_stable_named_shim(monkeypatch, tmp_path):
    """The staged shim is served via FileResponse under its stable name."""
    staged = tmp_path / 'init'
    staged.mkdir(parents=True)
    shim = staged / 'typescript-init.tgz'
    shim.write_bytes(b'tgz-bytes')
    monkeypatch.setattr(clients_mod, '_get_static_clients_root', lambda: tmp_path)

    result = await clients_mod.client_typescript_init(MagicMock())
    assert Path(getattr(result, 'path', '')) == shim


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
async def test_client_typescript_returns_404_when_no_package(monkeypatch, tmp_path):
    """No tgz files -> 404 JSONResponse."""
    monkeypatch.setattr(clients_mod, '_get_static_clients_root', lambda: tmp_path)
    result = await clients_mod.client_typescript(MagicMock())
    assert result.status_code == 404


@pytest.mark.asyncio
async def test_client_typescript_serves_latest_package(monkeypatch, tmp_path):
    """An existing tgz is served by FileResponse."""
    staged = tmp_path / 'typescript'
    staged.mkdir(parents=True)
    pkg = staged / 'rocketride-1.3.0.tgz'
    pkg.write_text('payload')
    monkeypatch.setattr(clients_mod, '_get_static_clients_root', lambda: tmp_path)

    result = await clients_mod.client_typescript(MagicMock())
    assert Path(getattr(result, 'path', '')) == pkg


@pytest.mark.asyncio
async def test_client_vscode_returns_404_when_no_extension(monkeypatch, tmp_path):
    """No vsix files -> 404."""
    monkeypatch.setattr(clients_mod, '_get_static_clients_root', lambda: tmp_path)
    result = await clients_mod.client_vscode(MagicMock())
    assert result.status_code == 404


@pytest.mark.asyncio
async def test_client_vscode_serves_latest_extension(monkeypatch, tmp_path):
    """An existing vsix is served by FileResponse."""
    staged = tmp_path / 'vscode'
    staged.mkdir(parents=True)
    ext = staged / 'rocketride-1.2.3.vsix'
    ext.write_text('payload')
    monkeypatch.setattr(clients_mod, '_get_static_clients_root', lambda: tmp_path)

    result = await clients_mod.client_vscode(MagicMock())
    assert Path(getattr(result, 'path', '')) == ext
