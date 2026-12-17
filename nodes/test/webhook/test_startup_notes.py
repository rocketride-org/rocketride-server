# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The readiness notes a source publishes: the node's button is an `open-tool` note.

Pins plan 3.6 / B2: a caller-driven source names the front end that talks to
it (`open-tool` = the app id) with its own node id beside it, so the host
opens that app's document bound to the running control; no page URL is
composed any more (the button's link and the page servers are gone). P4:
every caller-driven source carries the Playground's note, the webhook too,
beside the data door it keeps; the set of them is the services' own
`sourceKind` declarations -- `request` (its callers start it) and
`dispatched` (the start carries the work, so a schedule can be the caller).
"""

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

NODES_ROOT = Path(__file__).resolve().parents[2] / 'src/nodes'


@pytest.fixture
def source_module(monkeypatch):
    """Load the real source with only its native and server boundaries stubbed."""
    rocketlib = ModuleType('rocketlib')
    rocketlib.IEndpointBase = object
    rocketlib.monitorUser = Mock()
    rocketlib.monitorStatus = Mock()
    rocketlib.debug = Mock()
    rocketlib.isCancelled = Mock(return_value=False)
    depends = ModuleType('depends')
    depends.depends = Mock()
    ai = ModuleType('ai')
    ai.node = SimpleNamespace(require_shared_web_server=Mock())
    monkeypatch.setitem(sys.modules, 'rocketlib', rocketlib)
    monkeypatch.setitem(sys.modules, 'depends', depends)
    monkeypatch.setitem(sys.modules, 'ai', ai)
    path = NODES_ROOT / 'webhook/IEndpoint.py'
    spec = importlib.util.spec_from_file_location('_webhook_notes_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _usr_calls(source_module, logical_type):
    """Run `_startup` for one logical type and return the notes lists it published (monitorUser)."""
    endpoint = source_module.IEndpoint()
    endpoint.endpoint = SimpleNamespace(logicalType=logical_type)
    endpoint.target = None
    source_module.monitorUser.reset_mock()
    endpoint._startup()
    return [c for c in source_module.monitorUser.call_args_list if c.args]


def _notes_of(source_module, logical_type):
    """Run `_startup` for one logical type and return the notes it published."""
    calls = _usr_calls(source_module, logical_type)
    assert len(calls) == 1, 'one usr note per startup'
    return calls[0].args[0]


def _read_service(path):
    """Parse a services*.json as the engine reads it: `//` comments and trailing commas allowed."""
    text = path.read_text(encoding='utf-8')
    out = []
    in_string = escaped = False
    i = 0
    while i < len(text):
        ch = text[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
            out.append(ch)
        elif text.startswith('//', i):
            # A comment runs to the end of its line; the newline stays
            end = text.find('\n', i)
            i = len(text) if end < 0 else end
            continue
        else:
            out.append(ch)
        i += 1
    return json.loads(re.sub(r',\s*([}\]])', r'\1', ''.join(out)), strict=False)


#: The declared kinds whose work arrives WITH the start, so the Playground can
#: be the caller (``engine_key.CALLER_DRIVEN_SOURCE_KINDS``, declared there for
#: the server and here for the nodes, which do not import it).
CALLER_DRIVEN_KINDS = ('request', 'dispatched')


def _caller_driven_source_services():
    """Every source service under nodes/src/nodes whose `sourceKind` is caller-driven, by file."""
    pattern = re.compile(r'"sourceKind"\s*:\s*"(?:' + '|'.join(CALLER_DRIVEN_KINDS) + r')"')
    found = {}
    for path in sorted(NODES_ROOT.rglob('services*.json')):
        if not pattern.search(path.read_text(encoding='utf-8')):
            continue
        service = _read_service(path)
        if service.get('sourceKind') in CALLER_DRIVEN_KINDS and 'source' in service.get('classType', []):
            found[path.relative_to(NODES_ROOT).as_posix()] = service
    return found


@pytest.mark.parametrize(
    ('logical_type', 'app_id', 'label'),
    [
        ('chat', 'rocketride.playground', 'Open in Playground'),
        ('dropper', 'rocketride.playground', 'Open in Playground'),
        # The Agent source has no door of its own either: it is reached by
        # address, and its whole interaction is a prompt and an answer
        ('agent_source', 'rocketride.playground', 'Open in Playground'),
    ],
)
def test_door_less_caller_driven_sources_publish_the_open_tool_note(source_module, logical_type, app_id, label):
    """The note names the app and the node; the node id is the control's source placeholder."""
    notes = _notes_of(source_module, logical_type)
    assert len(notes) == 1
    info = notes[0]
    assert info['open-tool'] == app_id
    assert info['button-text'] == label
    # {source} is filled per control by the server (expand_note): the last
    # segment of the control's address is this source's component id.
    assert info['nodeId'] == '{source}'
    assert info['address'] == '{address}'
    # No page URL is composed at all (B2; the page servers are gone with
    # C.16a): the host opens the app's document from the note, never from a
    # link, and the SDK talks to the source by address.
    assert set(info) == {'button-text', 'open-tool', 'nodeId', 'address'}


def test_the_webhook_keeps_its_data_door_beside_its_button(source_module):
    """A webhook is a request source: its data door first, then the Playground's note (P4)."""
    notes = _notes_of(source_module, 'webhook')
    assert len(notes) == 2
    door, button = notes
    # The door is unchanged: no button rides on it, so the Endpoint Info
    # panel (which prefers the note with the door) shows what it showed.
    assert 'open-tool' not in door
    assert 'button-link' not in door
    assert 'button-text' not in door
    assert door['url-link'] == '{host}/webhook/{address}'
    assert door['address'] == '{address}'
    assert door['lanes'] == []
    # The button is the same note every request source publishes
    assert button == {
        'button-text': 'Open in Playground',
        'open-tool': 'rocketride.playground',
        'nodeId': '{source}',
        'address': '{address}',
    }


def test_a_source_entered_by_tool_calls_has_no_button_yet(source_module):
    """The Tools endpoint takes tool calls, which the Playground does not make yet (plan P1b): no note at all."""
    assert _usr_calls(source_module, 'tools') == []


def test_a_source_that_is_not_caller_driven_has_no_button(source_module):
    """The legacy toolchain door is not a caller-driven source: its door only."""
    notes = _notes_of(source_module, 'adtoolchain')
    assert len(notes) == 1
    assert 'open-tool' not in notes[0]
    assert notes[0]['url-text'] == 'RocketRide DataToolchain interface URL'


@pytest.mark.parametrize(
    ('logical_type', 'status'),
    [
        ('chat', 'Chat ready - system is ready to accept questions'),
        ('dropper', 'Dropper ready - system is ready to process files'),
        ('tools', 'Tools ready - system is ready to accept tool calls'),
        ('webhook', 'Webhook ready - system is ready to accept requests'),
        ('agent_source', 'Agent ready - system is ready to accept prompts'),
    ],
)
def test_each_source_reports_it_is_ready(source_module, logical_type, status):
    """Each source reports its own ready message, once."""
    source_module.monitorStatus.reset_mock()
    _usr_calls(source_module, logical_type)
    source_module.monitorStatus.assert_called_once_with(status)


def test_every_caller_driven_source_is_served_here_and_carries_the_button(source_module):
    """The caller-driven sources taking data are the services' own declarations: each one runs this endpoint and has its note."""
    services = _caller_driven_source_services()
    # Guard against a vacuous pass: a moved directory would check nothing
    assert services, f'no caller-driven source services found under {NODES_ROOT}'
    # And against a pattern that silently stops matching one of the kinds
    assert set(CALLER_DRIVEN_KINDS) == {service['sourceKind'] for service in services.values()}, (
        'every caller-driven kind must be declared by some service, or this test stops covering it'
    )
    served = set()
    for relpath, service in services.items():
        # A caller-driven source anywhere else would publish no button: it
        # must run this endpoint, or carry the note itself (and join this test)
        assert service.get('path') == 'nodes.webhook', (
            f'{relpath} declares a caller-driven source that IEndpoint.py does not serve'
        )
        # Entered by tool calls (a "tool" invoke channel, as the server's
        # interfaces() reads it): no button until the Playground makes them
        if 'tool' in (service.get('invoke') or {}):
            continue
        served.add(service['protocol'].split(':', 1)[0])
    assert served == source_module.CALLER_DRIVEN_SOURCES
    for logical_type in sorted(served):
        assert any(note.get('open-tool') == 'rocketride.playground' for note in _notes_of(source_module, logical_type))
