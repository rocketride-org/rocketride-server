# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Gmail node's ``onComplete`` and ``onError`` are calls reached only through a delivery slot's connection, never tools.

Unlike ``test_gmail.py``, these tests need the REAL rocketlib dispatch
(``IInstanceBase.control`` -> ``invoke`` -> ``_dispatch_tool`` or an
``@invoke_function``) and the real decorators, because what they pin is
exactly what a model can list and call. So the node module is imported here
under the real rocketlib, in an import of its own: the copy ``test_gmail.py``
imported under its stubs is set aside for the import and put back after it,
so neither file sees the other's. The Gmail service is a recording fake, as in
``test_gmail.py``.

The control the Agent source sends is built by the source's own code
(``data_conn.delivery_control``), so the call tested here is the one a
delivery sends.
"""

from __future__ import annotations

import base64
import email
import importlib
import json
import sys
import types
from pathlib import Path

import pytest

_NODES_SRC = Path(__file__).resolve().parents[3] / 'src'
if str(_NODES_SRC) not in sys.path:
    sys.path.insert(0, str(_NODES_SRC))

_PACKAGE = 'nodes.tool_google_workspace'


def _ours(name: str) -> bool:
    return name == _PACKAGE or name.startswith(_PACKAGE + '.')


def _import_under_real_rocketlib():
    """Import the Gmail node module under the real rocketlib, leaving any other copy of it where it was."""
    from rocketlib.filters import IInstanceBase

    assert hasattr(IInstanceBase, '_dispatch_tool'), 'the real rocketlib is needed to witness the dispatch'
    saved = {name: sys.modules.pop(name) for name in list(sys.modules) if _ours(name)}
    try:
        return importlib.import_module(f'{_PACKAGE}.gmail.IInstance')
    finally:
        for name in [name for name in sys.modules if _ours(name)]:
            sys.modules.pop(name)
        sys.modules.update(saved)


gmail = _import_under_real_rocketlib()
ga = importlib.import_module('nodes.core.google_access')


class _Request:
    def __init__(self, result):
        self.result = result

    def execute(self):
        return self.result


class _Resource:
    """users() -> messages() -> send(...): every terminal call is recorded on the fake."""

    def __init__(self, fake):
        self._fake = fake

    def __getattr__(self, name):
        def method(**kwargs):
            if name in ('users', 'messages', 'threads'):
                return _Resource(self._fake)
            self._fake.calls.append((name, kwargs))
            return _Request({'id': 'sent-1', 'threadId': 't-1', 'labelIds': ['SENT']})

        return method


class _FakeGmail:
    def __init__(self):
        self.calls = []

    def users(self):
        return _Resource(self).users()


def _node(default_to='briefs@example.com'):
    """A Gmail node at the send tier, its Deliver to set as a caller's parameter would set it."""
    inst = gmail.IInstance()
    service = _FakeGmail()
    inst.IGlobal = types.SimpleNamespace(service=service, service_for=lambda tier: service)
    inst.__dict__['_google_access'] = ga.resolve_google_access({'access': 'send'}, ga.GMAIL)
    inst._settings = {'defaultTo': default_to}
    return inst, service


def _sent(service):
    """The one message the fake sent, parsed."""
    sends = [kwargs for name, kwargs in service.calls if name == 'send']
    assert len(sends) == 1, service.calls
    return email.message_from_bytes(base64.urlsafe_b64decode(sends[0]['body']['raw']))


#: The delivery slots of an Agent source, each the name of the call that serves it.
_SLOTS = ('onComplete', 'onError')


def test_gmail_declares_both_delivery_slots_among_its_classes():
    """The engine refuses a control link whose classType the target does not declare (checkControls)."""
    services = _NODES_SRC / 'nodes' / 'tool_google_workspace' / 'services.gmail.json'
    class_types = json.loads(services.read_text(encoding='utf-8'))['classType']

    assert 'tool' in class_types, 'Gmail is still a tool node for an agent'
    for slot in _SLOTS:
        assert slot in class_types, f'a pipeline wiring Gmail to {slot} would be refused: {class_types}'


def test_neither_delivery_call_is_in_the_tool_listing():
    """What tool.query returns is what a model can see: message_send is there, the slots' calls are not."""
    from rocketlib import IInvokeTool

    inst, _service = _node()
    query = IInvokeTool.Query()

    # Every tool node adds its descriptors and lets the chain go on (PreventDefault)
    with pytest.raises(Exception, match='continue chain'):
        inst.invoke(query)

    names = {tool['name'] for tool in query.tools}
    assert 'message_send' in names, sorted(names)
    for slot in _SLOTS:
        assert slot not in names, f'a model can see the {slot} call as a tool'


@pytest.mark.parametrize('slot', _SLOTS)
def test_a_tool_invoke_of_a_delivery_call_is_refused_as_a_tool_this_node_does_not_have(slot):
    """A model that names a slot's call anyway reaches no mail: the node owns no tool of that name."""
    from rocketlib import IInvokeTool

    inst, service = _node()

    with pytest.raises(Exception, match=f'{slot} not owned'):
        inst.invoke(IInvokeTool.Invoke(tool_name=slot, input={'params': {}, 'results': {'answers': ['x']}}))

    assert service.calls == [], f'a tool call of {slot} sent mail'


def test_an_on_complete_control_mails_the_results_to_the_configured_recipient():
    """The control the Agent source sends on onComplete, as data_conn builds it, ends in one sent mail."""
    from ai.modules.data.data_conn import delivery_control

    inst, service = _node()
    envelope = {'params': {'prompt': 'AI trends'}, 'results': {'answers': ['the brief']}}
    control = delivery_control('onComplete', envelope)

    inst.control(control)

    message = _sent(service)
    assert message['To'] == 'briefs@example.com'
    assert message['Subject'] == 'AI trends'
    assert 'the brief' in message.get_payload(decode=True).decode('utf-8')
    assert control.result['id'] == 'sent-1', 'the call answers with the sent message'


def test_an_on_error_control_mails_the_failure():
    from ai.modules.data.data_conn import delivery_control

    inst, service = _node()

    inst.control(delivery_control('onError', {'params': {'prompt': 'AI trends'}, 'error': {'message': 'a node threw'}}))

    message = _sent(service)
    assert message['To'] == 'briefs@example.com'
    assert message['Subject'] == 'FAILED: AI trends'
    assert 'a node threw' in message.get_payload(decode=True).decode('utf-8')


def test_a_delivery_with_no_recipient_names_the_slots_call():
    from ai.modules.data.data_conn import delivery_control

    inst, service = _node(default_to='')

    with pytest.raises(ValueError, match='onError has no recipient'):
        inst.control(delivery_control('onError', {'params': {}, 'error': {'message': 'x'}}))
    assert service.calls == []
