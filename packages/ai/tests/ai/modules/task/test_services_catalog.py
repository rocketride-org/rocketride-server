"""
Unit tests for ai.modules.task.services_catalog.

The catalogue answers two questions: the list of the nodes a caller is
served, as summaries (the rail's rows, and the engine's own nodes of a
server started --nodes), with a deduplicated icon table (each summary's
``icon`` an opaque id into ``icons``); and one node's full entry, as the rail
serves it to the caller. The absolute icon path the engine resolves never
appears in either answer.
"""

from __future__ import annotations

import hashlib
import json
import re

import pytest

from ai.account import node_deploy
from ai.modules.task import services_catalog

INTERNAL = services_catalog.PROTOCOL_CAPS.INTERNAL


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """Every test starts with the engine's own nodes unread, and the rail serving nothing."""
    monkeypatch.setattr(services_catalog, '_engine_listing', None)
    rail = {}

    async def list_nodes(account_info):
        rail.setdefault('asked', []).append(account_info)
        return rail.get('nodes', {})

    monkeypatch.setattr(node_deploy, 'list_nodes', list_nodes)
    return rail


def _engine(monkeypatch, tmp_path, calls=None):
    """
    The engine's own nodes (a server started --nodes), exercising the icon corner cases:

    - ``ocr`` / ``ocr_twin``   — two services, same icon FILE (shared path)
    - ``copycat``              — different file, byte-identical CONTENT
    - ``clash``                — same FILENAME as ocr's, different content
    - ``noicon``               — icon path that does not exist on disk
    - ``hidden``               — an internal node
    """
    (tmp_path / 'a').mkdir()
    (tmp_path / 'b').mkdir()
    shared = tmp_path / 'a' / 'shared.svg'
    shared.write_text('<svg>shared</svg>', encoding='utf-8')
    copy = tmp_path / 'b' / 'copy.svg'
    copy.write_text('<svg>shared</svg>', encoding='utf-8')
    clash = tmp_path / 'b' / 'shared.svg'
    clash.write_text('<svg>different</svg>', encoding='utf-8')

    def entry(icon_path, **extra):
        return {'title': 'T', 'protocol': 'p', 'capabilities': 0, 'icon': str(icon_path), **extra}

    raw = {
        'services': {
            'ocr': entry(shared, properties=[{'name': 'language', 'path': 'language'}]),
            'ocr_twin': entry(shared),
            'copycat': entry(copy),
            'clash': entry(clash),
            'noicon': entry(tmp_path / 'missing.svg'),
            'hidden': entry(shared, capabilities=INTERNAL),
        },
        'version': 42,
    }

    def listing(custom, internal):
        assert custom == [] and internal is True
        if calls is not None:
            calls.append(1)
        return raw

    monkeypatch.setattr(services_catalog, 'getServiceDefinitions', listing)
    monkeypatch.setattr(
        services_catalog, 'getServiceDefinition', lambda name: {} if name.lower() in raw['services'] else None
    )
    return raw


# ==== The list ===========================================================================


@pytest.mark.asyncio
async def test_the_list_dedups_icons_by_content(monkeypatch, tmp_path):
    _engine(monkeypatch, tmp_path)

    summary = await services_catalog.get_summary(None)
    svcs, icons = summary['services'], summary['icons']

    assert summary['version'] == 42
    # Same file and byte-identical copy share ONE table entry
    assert svcs['ocr']['icon'] == svcs['ocr_twin']['icon'] == svcs['copycat']['icon']
    # Same filename, different content -> different id
    assert svcs['clash']['icon'] != svcs['ocr']['icon']
    # Exactly two distinct SVGs in the table
    assert len(icons) == 2
    assert icons[svcs['ocr']['icon']] == '<svg>shared</svg>'
    assert icons[svcs['clash']['icon']] == '<svg>different</svg>'


@pytest.mark.asyncio
async def test_the_list_drops_the_schema_the_paths_and_the_internal_nodes(monkeypatch, tmp_path):
    _engine(monkeypatch, tmp_path)

    summary = await services_catalog.get_summary(None)
    ocr = summary['services']['ocr']

    assert ocr['title'] == 'T'
    # No config schema in the summary
    assert 'properties' not in ocr
    # icon is an id into the table, never a filesystem path, and the SVG rides the table alone
    assert ocr['icon'] in summary['icons'] and 'iconSvg' not in ocr
    assert 'icon' not in summary['services']['noicon']
    assert 'hidden' not in summary['services']


@pytest.mark.asyncio
async def test_the_list_carries_a_sources_kind(monkeypatch, tmp_path):
    raw = _engine(monkeypatch, tmp_path)
    raw['services']['ocr']['sourceKind'] = 'request'

    services = (await services_catalog.get_summary(None))['services']

    assert services['ocr']['sourceKind'] == 'request'
    assert 'sourceKind' not in services['ocr_twin']


@pytest.mark.asyncio
async def test_the_rails_nodes_are_listed_for_the_caller_from_their_summaries(monkeypatch, tmp_path, fresh):
    _engine(monkeypatch, tmp_path)
    caller = object()
    fresh['nodes'] = {
        'llm_x': {
            'summary': {
                'title': 'X',
                'protocol': 'llm_x://',
                'capabilities': 0,
                'iconSvg': '<svg>shared</svg>',
                'credentials': {'type': 'xkey', 'label': 'X key'},
            }
        },
        'acme.echo': {
            'summary': {
                'title': 'Echo',
                'protocol': 'acme.echo://',
                'secrets': [{'path': 'apikey', 'title': 'API key', 'required': True}],
            }
        },
        'rail_hidden': {'summary': {'title': 'H', 'protocol': 'rail_hidden://', 'capabilities': INTERNAL}},
    }

    summary = await services_catalog.get_summary(caller)
    services = summary['services']

    assert fresh['asked'] == [caller]
    # The rail's icon shares the table entry of the engine's byte-identical one
    assert services['llm_x']['icon'] == services['ocr']['icon']
    assert services['llm_x']['credentials'] == {'type': 'xkey', 'label': 'X key'}
    assert services['acme.echo']['secrets'] == [{'path': 'apikey', 'title': 'API key', 'required': True}]
    assert 'icon' not in services['acme.echo'] and 'iconSvg' not in services['llm_x']
    assert 'rail_hidden' not in services


@pytest.mark.asyncio
async def test_an_engines_own_node_wins_over_the_rails_of_the_same_name(monkeypatch, tmp_path, fresh):
    _engine(monkeypatch, tmp_path)
    fresh['nodes'] = {'ocr': {'summary': {'title': 'Rail OCR', 'protocol': 'ocr://'}}}

    services = (await services_catalog.get_summary(None))['services']

    assert services['ocr']['title'] == 'T'


# ==== The digests ========================================================================


@pytest.mark.asyncio
async def test_a_rail_nodes_entry_carries_its_rows_digest(monkeypatch, tmp_path, fresh):
    _engine(monkeypatch, tmp_path)
    fresh['nodes'] = {'acme.echo': {'sha256': 'abc123', 'summary': {'title': 'Echo', 'protocol': 'acme.echo://'}}}

    services = (await services_catalog.get_summary(object()))['services']

    assert services['acme.echo'].get('sha256') == 'abc123'


async def _engine_digest(name):
    """An engine's own node's digest as the list gives it, read afresh (as a new process would)."""
    services_catalog._engine_listing = None
    return (await services_catalog.get_summary(None))['services'][name].get('sha256')


@pytest.mark.asyncio
async def test_an_engines_own_nodes_entry_carries_the_digest_of_what_get_service_answers(monkeypatch, tmp_path):
    _engine(monkeypatch, tmp_path)

    digest = (await services_catalog.get_summary(None))['services']['ocr'].get('sha256')

    assert re.fullmatch(r'[0-9a-f]{64}', digest or '')
    entry = await services_catalog.get_service('ocr', None)
    canonical = json.dumps(entry, sort_keys=True, separators=(',', ':'), ensure_ascii=False, default=str)
    assert digest == hashlib.sha256(canonical.encode('utf-8')).hexdigest()


@pytest.mark.asyncio
async def test_an_engines_own_nodes_digest_is_the_same_across_calls_and_reads(monkeypatch, tmp_path):
    _engine(monkeypatch, tmp_path)

    first = (await services_catalog.get_summary(None))['services']['ocr'].get('sha256')
    second = (await services_catalog.get_summary(None))['services']['ocr'].get('sha256')
    reread = await _engine_digest('ocr')

    assert re.fullmatch(r'[0-9a-f]{64}', first or '')
    assert first == second == reread


@pytest.mark.asyncio
async def test_an_engines_own_nodes_digest_changes_with_its_definition(monkeypatch, tmp_path):
    raw = _engine(monkeypatch, tmp_path)
    before, twin_before = await _engine_digest('ocr'), await _engine_digest('ocr_twin')

    # The same engine listing but for one property of one node
    raw['services']['ocr']['properties'] = [{'name': 'language', 'path': 'language', 'default': 'deu'}]
    after, twin_after = await _engine_digest('ocr'), await _engine_digest('ocr_twin')

    assert before is not None and after is not None and before != after
    assert twin_before == twin_after


@pytest.mark.asyncio
async def test_an_engines_own_node_that_wins_over_a_rail_node_carries_the_engines_digest(monkeypatch, tmp_path, fresh):
    _engine(monkeypatch, tmp_path)
    engines = await _engine_digest('ocr')
    fresh['nodes'] = {
        'ocr': {'sha256': 'rail-digest', 'summary': {'title': 'Rail OCR', 'protocol': 'ocr://'}},
        'acme.echo': {'sha256': 'echo-digest', 'summary': {'title': 'Echo', 'protocol': 'acme.echo://'}},
    }

    services = (await services_catalog.get_summary(None))['services']

    assert engines is not None
    assert (services['ocr'].get('sha256'), services['acme.echo'].get('sha256')) == (engines, 'echo-digest')


@pytest.mark.asyncio
async def test_two_callers_served_different_versions_of_one_node_get_different_digests(monkeypatch, tmp_path):
    _engine(monkeypatch, tmp_path)
    alice, bob = object(), object()
    versions = {id(alice): 'digest-v1', id(bob): 'digest-v2'}

    async def list_nodes(account_info):
        summary = {'title': 'Echo', 'protocol': 'acme.echo://'}
        return {'acme.echo': {'sha256': versions[id(account_info)], 'summary': summary}}

    monkeypatch.setattr(node_deploy, 'list_nodes', list_nodes)

    first = (await services_catalog.get_summary(alice))['services']['acme.echo']
    second = (await services_catalog.get_summary(bob))['services']['acme.echo']

    assert (first.get('sha256'), second.get('sha256')) == ('digest-v1', 'digest-v2')


@pytest.mark.asyncio
async def test_the_engines_own_nodes_are_read_once_per_process(monkeypatch, tmp_path):
    calls = []
    _engine(monkeypatch, tmp_path, calls)

    await services_catalog.get_summary(None)
    await services_catalog.get_service('ocr', None)
    await services_catalog.get_summary(None)

    assert calls == [1]


# ==== One node ===========================================================================


@pytest.mark.asyncio
async def test_an_engines_own_node_is_its_full_entry_without_icon(monkeypatch, tmp_path):
    _engine(monkeypatch, tmp_path)

    entry = await services_catalog.get_service('OCR', None)

    # The full entry keeps the config schema, and carries no icon at all (path or otherwise)
    assert entry['properties'] == [{'name': 'language', 'path': 'language'}]
    assert 'icon' not in entry and 'iconSvg' not in entry


@pytest.mark.asyncio
async def test_a_rail_node_is_resolved_for_the_caller_alone_and_answered_without_its_icon(monkeypatch, tmp_path):
    _engine(monkeypatch, tmp_path)
    caller = object()
    asked = []
    entry = {
        'title': 'X',
        'protocol': 'rocketride.llm_x://',
        'icon': 'data:image/svg+xml;base64,PHN2Zy8+',
        'properties': [],
    }

    async def resolve(account_info, pipeline, *, strict=True):
        asked.append((account_info, pipeline, strict))
        return {'rocketride.llm_x': {'definition': {}, 'entry': entry, 'schema': {}}}

    monkeypatch.setattr(services_catalog.node_store, 'resolve', resolve)

    found = await services_catalog.get_service('rocketride.llm_x', caller)

    assert found == {'title': 'X', 'protocol': 'rocketride.llm_x://', 'properties': []}
    # One node by name, the one the caller asked for, described as far as it can be
    assert asked == [(caller, {'component': {'provider': 'rocketride.llm_x'}}, False)]


@pytest.mark.asyncio
async def test_a_node_the_rail_does_not_serve_the_caller_is_none(monkeypatch, tmp_path):
    _engine(monkeypatch, tmp_path)

    async def resolve(account_info, pipeline, *, strict=True):
        return {}

    monkeypatch.setattr(services_catalog.node_store, 'resolve', resolve)

    assert await services_catalog.get_service('nope', None) is None
    assert await services_catalog.get_service('', None) is None


# ==== The single-node answer =============================================================


async def _answer(name, caller=None):
    """The body ``rrext_services`` answers for one node, as a client gets it."""
    from unittest.mock import MagicMock

    from ai.modules.task.commands.cmd_misc import MiscCommands

    conn = MiscCommands.__new__(MiscCommands)
    conn._account_info = caller
    conn.build_response = lambda request, body=None: {'body': body}
    conn.debug_message = MagicMock()
    return (await MiscCommands.on_rrext_services(conn, {'arguments': {'service': name}}))['body']


@pytest.mark.asyncio
async def test_the_answer_for_an_engines_own_node_carries_the_digest_the_list_gives_it(monkeypatch, tmp_path):
    _engine(monkeypatch, tmp_path)
    listed = (await services_catalog.get_summary(None))['services']['ocr'].get('sha256')

    answer = await _answer('OCR')

    assert listed is not None and answer.get('sha256') == listed
    # Beside the entry, never part of it: the entry kept and a lookup's answer are as they were
    lookup = await services_catalog.get_service('ocr', None)
    assert {key: value for key, value in answer.items() if key != 'sha256'} == lookup
    assert 'sha256' not in lookup
    assert 'sha256' not in services_catalog._engine_listing[0]['ocr']


@pytest.mark.asyncio
async def test_the_answer_for_a_rail_node_carries_the_digest_of_the_version_resolved(monkeypatch, tmp_path, fresh):
    _engine(monkeypatch, tmp_path)
    # The list read before a publish names the old version; the single node is resolved at the new one
    fresh['nodes'] = {'acme.echo': {'sha256': 'digest-v1', 'summary': {'title': 'Echo', 'protocol': 'acme.echo://'}}}
    entry = {'title': 'Echo', 'protocol': 'acme.echo://', 'properties': [{'name': 'v2'}]}
    kept = {'acme.echo': {'sha256': 'digest-v2', 'definition': {}, 'entry': entry, 'schema': {}}}

    async def resolve(account_info, pipeline, *, strict=True):
        return kept

    monkeypatch.setattr(services_catalog.node_store, 'resolve', resolve)

    answer = await _answer('acme.echo', object())

    assert answer == {**entry, 'sha256': 'digest-v2'}
    assert 'sha256' not in kept['acme.echo']['entry']
    assert 'sha256' not in await services_catalog.get_service('acme.echo', object())


@pytest.mark.asyncio
async def test_the_answer_for_a_version_with_no_digest_is_the_entry_alone(monkeypatch, tmp_path):
    _engine(monkeypatch, tmp_path)
    entry = {'title': 'Echo', 'protocol': 'acme.echo://'}

    async def resolve(account_info, pipeline, *, strict=True):
        return {'acme.echo': {'definition': {}, 'entry': entry, 'schema': {}}}

    monkeypatch.setattr(services_catalog.node_store, 'resolve', resolve)

    assert await _answer('acme.echo') == entry


@pytest.mark.asyncio
async def test_a_lookup_over_a_controls_own_nodes_reads_no_rail(monkeypatch, tmp_path):
    _engine(monkeypatch, tmp_path)

    async def resolve(account_info, pipeline, *, strict=True):
        raise AssertionError('a control answers from its own nodes')

    monkeypatch.setattr(services_catalog.node_store, 'resolve', resolve)
    lookup = services_catalog.lookup_in({'llm_x': {'entry': {'title': 'X', 'icon': 'data:,x'}}})

    assert await lookup('llm_x') == {'title': 'X'}
    assert (await lookup('ocr'))['title'] == 'T'
    assert await lookup('llm_y') is None


def test_an_inline_icon_that_is_not_base64_is_read_too():
    assert services_catalog._read_icon('data:image/svg+xml;utf8,%3Csvg%20id%3D%22x%22%2F%3E') == '<svg id="x"/>'


def test_an_icon_file_that_is_not_utf8_text_is_no_icon_and_never_raises(tmp_path):
    # Raised, it would fail the engine's whole listing, and every list after it
    broken = tmp_path / 'broken.svg'
    broken.write_bytes(b'<svg>\xff\xfe</svg>')

    assert services_catalog._read_icon(str(broken)) is None
