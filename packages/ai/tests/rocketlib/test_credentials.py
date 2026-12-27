# =============================================================================
# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""``self.server.credentials(type)``: one request, one answer, kept by the node on its IGlobal."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from rocketlib import Credential, CredentialRefused
from rocketlib import doors as doors_module
from rocketlib.credentials import CREDENTIAL_GET, BindingServer, CredentialUnavailable
from rocketlib.filters import IEndpointBase, IGlobalBase, IInstanceBase, freeze_caller
from rocketlib.testing.credentials import StandInServer

FIELDS = {'url': 'postgres://db.example/app', 'password': 'not-a-real-password', 'apikey': 'sk-not-real'}


class _Built:
    """An owner as the ENGINE leaves it while a node global is being built.

    The engine writes the node and the building binding on the IGlobal for the
    length of beginGlobal, and clears the binding after. Nothing here is a
    request builder: rocketlib reads these two and builds the request.
    """

    def __init__(self, node='store_1', binding='cid-1'):
        self._rr_node = node
        self._rr_binding = binding


class _Global:
    account = {'node': 'work'}

    def http(self, account=None, **kwargs):
        return 'client'


@pytest.fixture
def channel(monkeypatch):
    """Answer the channel in place, so nothing here dials a server."""
    calls = []

    def send(command, arguments):
        calls.append((command, arguments))
        return {'type': arguments['type'], 'fields': FIELDS}, None

    monkeypatch.setattr(doors_module, '_send', send)
    return calls


def _server(owner=None):
    return BindingServer(_Global(), _Built() if owner is None else owner)


# ---------------------------------------------------------------------------
# The call
# ---------------------------------------------------------------------------


def test_the_node_asks_with_a_type_and_the_engine_fills_in_the_rest(channel):
    """The node passes a type; the node id and the binding are the ENGINE's."""
    served = _server(_Built(node='db_7', binding='cid-9')).credentials('postgres')

    command, arguments = channel[0]
    assert command == CREDENTIAL_GET
    assert arguments == {
        'type': 'postgres',
        'node': 'db_7',
        'correlationId': 'cid-9',
    }
    assert served['type'] == 'postgres'
    assert served['fields']['url'] == FIELDS['url']


def test_engine_level_work_sends_no_binding(channel):
    """A self-driven source's beginEndpoint, a scan, a listener: absent, not empty."""
    _server(_Built(binding='')).credentials('postgres')

    assert 'correlationId' not in channel[0][1]
    assert channel[0][1]['node'] == 'store_1', 'the node is still named'


def test_the_node_cannot_name_another_node_or_another_request():
    """The surface takes a type and nothing else."""
    import inspect

    assert list(inspect.signature(BindingServer.credentials).parameters) == ['self', 'type']


# ---------------------------------------------------------------------------
# What the connection allows, and the one check a node makes with it
# ---------------------------------------------------------------------------


def _allowing(scopes, name='Sales DB', level='team'):
    """What the server serves for a connection that allows ``scopes``."""
    return Credential({'type': 'postgres', 'fields': FIELDS, 'scopes': scopes, 'name': name, 'level': level})


def test_the_credential_carries_what_its_connection_allows_its_name_and_whose_it_is():
    served = _allowing({'database': ['sales']})

    assert dict(served.scopes) == {'database': ('sales',)}
    assert (served.name, served.level) == ('Sales DB', 'team')
    with pytest.raises(TypeError):
        served['scopes']['database'] = '*'


@pytest.mark.parametrize(
    ('scopes', 'setting', 'value', 'allowed'),
    [
        ({'model': '*'}, 'model', 'claude-opus-4-6', True),
        ({'model': ['claude-haiku-4-5']}, 'model', 'claude-haiku-4-5', True),
        ({'model': ['claude-haiku-4-5']}, 'model', 'claude-opus-4-6', False),
        ({'model': ['models/gemini-2.5-pro']}, 'model', 'models/gemini-2.5-pro', True),
        ({'collection': ['logs-*']}, 'collection', 'logs-2026', True),
        ({'size': {'min': 1, 'max': 4}}, 'size', 5, False),
        ({'model': '*'}, 'database', 'sales', False),
        ({}, 'model', 'anything', False),
    ],
    ids=['all', 'listed', 'not-listed', 'a-choice-with-a-slash', 'pattern', 'beyond-range', 'other-setting', 'none'],
)
def test_allows_is_the_one_comparison_on_the_setting_the_node_names(scopes, setting, value, allowed):
    assert _allowing(scopes).allows(setting, value) is allowed


def test_a_setting_the_server_names_a_path_segment_admits_no_slash_and_any_other_may():
    served = Credential(
        {
            'type': 'openai_api',
            'fields': {},
            'scopes': {'model': ['meta-llama/*'], 'bucket': ['*']},
            'segments': ['bucket'],
        }
    )

    assert served.allows('model', 'meta-llama/llama-3-70b') is True
    assert served.allows('bucket', 'logs') is True
    assert served.allows('bucket', 'logs/../payroll') is False


def test_require_refuses_in_the_servers_words_naming_the_connection_and_whose_it_is():
    served = _allowing({'database': ['sales']}, name='Sales DB', level='team')
    assert served.require('database', 'sales') is None
    with pytest.raises(CredentialRefused) as raised:
        served.require('database', 'hr')
    assert raised.value.code == 'not_allowed'
    assert str(raised.value) == "Sales DB (your team's) does not allow hr"


@pytest.mark.parametrize(
    ('level', 'whose'), [('user', 'yours'), ('team', "your team's"), ('org', "the organization's")]
)
def test_require_says_whose_the_connection_is(level, whose):
    with pytest.raises(CredentialRefused) as raised:
        _allowing({}, name='Prod', level=level).require('model', 'm1')
    assert str(raised.value) == f'Prod ({whose}) does not allow m1'


@pytest.mark.parametrize(
    ('scopes', 'one'),
    [
        ({'database': ['sales']}, 'sales'),
        ({'database': ['sales', 'hr']}, None),
        ({'database': ['s*']}, None),
        ({}, None),
    ],
    ids=['one-value', 'two-values', 'a-pattern', 'none'],
)
def test_only_is_the_one_value_the_connection_allows_for_a_setting(scopes, one):
    assert _allowing(scopes).only('database') == one


def test_a_refusal_carries_the_servers_own_sentence(channel, monkeypatch):
    """One exception, and its message is what the server said."""

    def refuse(command, arguments):
        raise doors_module.DoorError('credential.get: not_declared: this node declares no postgres credential')

    monkeypatch.setattr(doors_module, '_send', refuse)

    with pytest.raises(CredentialRefused) as raised:
        _server().credentials('postgres')

    # The code is parsed out of the shape the server refuses in, and the
    # MESSAGE is the server's sentence alone - a node author printing it
    # should not read the wire format back
    assert raised.value.code == 'not_declared'
    assert str(raised.value) == 'this node declares no postgres credential'
    assert not isinstance(raised.value, CredentialUnavailable), 'the server refused; it was asked'


def test_a_refusal_through_the_data_channel_is_read_with_its_code_and_its_sentence_alone(monkeypatch):
    """The data channel puts its command before the server's text, which starts with the command too.

    Read as it came, the refusal's code was taken for the command and its code read into the sentence: a person
    was shown "unavailable: the connection is gone ...", and a node branching on ``code`` never saw ``unavailable``.
    """
    from ai.modules.data.channel import ChannelError

    server_text = 'credential.get: unavailable: the connection is gone, inactive or of another type now'

    def refuse(command, arguments, data=None):
        raise ChannelError(command, server_text)

    monkeypatch.setattr(doors_module, '_channel', refuse)

    with pytest.raises(CredentialRefused) as raised:
        _server().credentials('postgres')

    assert raised.value.code == 'unavailable'
    assert str(raised.value) == 'the connection is gone, inactive or of another type now'
    assert not isinstance(raised.value, CredentialUnavailable), 'the server refused; it was asked'


def test_with_no_node_to_ask_for_nothing_is_sent(channel):
    """Outside a build and off an instance there is no node: the call cannot be made."""
    with pytest.raises(CredentialUnavailable) as raised:
        BindingServer(_Global(), None).credentials('postgres')

    assert 'beginGlobal' in str(raised.value), 'the message says where it may be called'
    assert raised.value.code == 'no_node', 'the engine says which of the two this is'
    assert channel == []


def test_a_channel_failure_is_told_apart_from_a_refusal(channel, monkeypatch):
    """A node that wants to retry must be able to tell "could not ask" from "was refused"."""

    def broken(command, arguments):
        raise doors_module.DoorError('the data channel is closed')

    monkeypatch.setattr(doors_module, '_send', broken)

    with pytest.raises(CredentialUnavailable) as raised:
        _server().credentials('postgres')

    assert raised.value.code == 'no_channel'
    # And it is still a CredentialRefused, so one except catches both
    assert issubclass(CredentialUnavailable, CredentialRefused)


def test_everything_else_is_the_engines_server(channel):
    """A node that used self.server before must not notice the credential call arriving."""
    server = _server()

    assert server.account == {'node': 'work'}
    assert server.http() == 'client'
    with pytest.raises(AttributeError):
        server.no_such_member


def test_the_reference_nodes_beginGlobal_runs_on_an_IGlobal(channel):
    """THE case: the reference node asks on the IGLOBAL, in beginGlobal.

    This is what the first cut of the plain call got wrong - the IGlobal's
    server had no credentials method at all, so the approved node would have
    raised AttributeError on its second line.
    """

    class _Node(IGlobalBase):
        def __init__(self):
            self.glb = SimpleNamespace(id='llm_1', connConfig={})
            self.built = None

        def beginGlobal(self):  # noqa: N802 - the engine's API name
            creds = self.server.credentials('openai')
            self.built = creds.fields['apikey']

    node = _Node()
    # What the engine writes on it while it builds the slot
    node._rr_node = 'llm_1'
    node._rr_binding = 'cid-build'

    node.beginGlobal()

    assert node.built == FIELDS['apikey']
    command, arguments = channel[0]
    assert arguments['node'] == 'llm_1'
    assert arguments['correlationId'] == 'cid-build', "the BUILDING request's binding"


def test_an_engine_level_iglobal_sends_no_binding(channel):
    """An IGlobal built with no binding (self-driven source) sends no correlationId."""

    class _Node(IGlobalBase):
        def __init__(self):
            self.glb = SimpleNamespace(id='llm_1', connConfig={})

        def beginGlobal(self):  # noqa: N802
            self.server.credentials('openai')

    node = _Node()
    node._rr_node = 'llm_1'
    node._rr_binding = None

    node.beginGlobal()

    assert 'correlationId' not in channel[0][1]


def test_super_beginGlobal_keeps_binding_for_subclass_fetch(channel):
    """Calling super().beginGlobal() must not clear _rr_binding before the subclass finishes."""

    class _Base(IGlobalBase):
        def __init__(self):
            self.glb = SimpleNamespace(id='llm_1', connConfig={})

        def beginGlobal(self):  # noqa: N802
            pass

    class _Sub(_Base):
        def beginGlobal(self):  # noqa: N802
            super().beginGlobal()
            self.server.credentials('openai')

    node = _Sub()
    node._rr_node = 'llm_1'
    node._rr_binding = 'cid-super'

    node.beginGlobal()

    assert channel[0][1]['correlationId'] == 'cid-super'
    with pytest.raises(CredentialUnavailable) as raised:
        node.server.credentials('openai')
    assert raised.value.code == 'no_node'


@pytest.mark.parametrize('override,fail', [(True, False), (True, True), (False, False)])
def test_a_request_built_iglobal_cannot_fetch_after_beginGlobal(channel, override, fail):
    """A late call from an IGlobal built by a request must not fall back to engine-level work."""

    class _Base(IGlobalBase):
        def __init__(self):
            self.glb = SimpleNamespace(id='llm_1', connConfig={})

    if override:

        class _Node(_Base):
            def beginGlobal(self):  # noqa: N802
                self.server.credentials('openai')
                if fail:
                    raise RuntimeError('boom')
    else:
        _Node = _Base

    node = _Node()
    node._rr_node = 'llm_1'
    node._rr_binding = 'cid-build'

    if fail:
        with pytest.raises(RuntimeError, match='boom'):
            node.beginGlobal()
    else:
        node.beginGlobal()

    sent_before = len(channel)
    with pytest.raises(CredentialUnavailable) as raised:
        node.server.credentials('openai')

    assert raised.value.code == 'no_node'
    assert len(channel) == sent_before


def test_an_instance_asks_for_its_own_binding(channel):
    """An IInstance reads its own node and its own caller."""

    class _Node(IInstanceBase):
        pass

    node = _Node()
    node.glb = SimpleNamespace(id='store_2', connConfig={})
    node._caller = freeze_caller({'controlId': 'c1', 'correlationId': 'cid-req'})
    # The engine binds the IGlobal before beginInstance, and the wrapper is
    # kept only once there is one to build it from: an instance that has
    # none is answered uncached, so that a constructor's read cannot pin the
    # unbound server for the whole binding
    node.IGlobal = SimpleNamespace(server=_Global())

    assert isinstance(node.server, BindingServer)
    assert node.server is node.server, 'built once and kept, as the doors are'
    node.server.credentials('postgres')

    arguments = channel[0][1]
    assert arguments['node'] == 'store_2'
    assert arguments['correlationId'] == 'cid-req'


def test_an_instance_that_reads_its_server_before_the_engine_binds_it_is_not_pinned(channel):
    """The engine builds the instance and only then binds its IGlobal.

    A node that reads self.server in its own constructor has no IGlobal yet
    (python-instance.cpp creates the object, then sets the attribute). That
    read has to be answered - but not KEPT, or the unbound server is served
    for the rest of the binding and the IGlobal's own server is never used.
    """

    class _Node(IInstanceBase):
        pass

    node = _Node()
    node.IGlobal = None  # as the engine leaves it until it binds one
    early = node.server

    assert isinstance(early, BindingServer), 'answered rather than raising'
    # A fresh wrapper each time rather than a kept one: nothing to pin
    assert node.server is not early, 'the unbound server is not kept'

    # Once the engine binds the IGlobal, ITS server is the one used - and
    # from then on the wrapper is kept, as the doors are
    bound = _Global()
    node.IGlobal = SimpleNamespace(server=bound)
    assert node.server._global_server is bound, "the IGlobal's server, not the unbound one"
    assert node.server is node.server, 'kept once there is something to keep'


def test_a_self_driven_source_asks_in_beginEndpoint_with_no_binding(channel):
    """The control's own work: the server answers it as engine-level."""

    class _Source(IEndpointBase):
        pass

    source = _Source()
    source._rr_node = 'scan_1'

    source.server.credentials('s3')

    arguments = channel[0][1]
    assert arguments['node'] == 'scan_1'
    assert 'correlationId' not in arguments


# ---------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------


def test_the_reference_nodes_code_works_exactly_as_written():
    """The shape is whatever the node a reader copies from does, and that node uses attributes.

    The approved reference node (llm_openai) is:

        creds = self.server.credentials('openai')
        client = OpenAI(api_key=creds.fields['apikey'])

    so fields has to be an attribute, not only a key. Both work; this
    case is the one that must never break.
    """
    served = Credential({'type': 'openai', 'fields': {'apikey': 'sk-not-real'}})

    assert served.fields['apikey'] == 'sk-not-real'
    assert served.type == 'openai'
    # And the mapping form, for anything that prefers it
    assert served['fields']['apikey'] == 'sk-not-real'


def test_the_answer_is_a_read_only_mapping():
    """A grant that can be edited is a grant that can be passed on as a different one."""
    served = Credential({'type': 'postgres', 'fields': dict(FIELDS)})

    assert served['fields']['url'] == FIELDS['url']
    # What the connection allows is always there, read-only too: an answer that names none allows nothing
    assert set(served) == {'type', 'fields', 'scopes'}
    assert dict(served.scopes) == {}
    with pytest.raises(TypeError):
        served['fields'] = {}
    with pytest.raises(TypeError):
        served['fields']['url'] = 'elsewhere'


def test_a_field_holding_a_container_is_read_only_too():
    """A shallow copy would hand the inner container back as itself.

    A credential form may declare a field whose value is a mapping or a list
    (a login's user and password, a list of hosts). Read-only has to reach
    those too, or the grant can still be edited through them - one level
    further in than the case above looks.
    """
    served = Credential(
        {
            'type': 'fxdb',
            'fields': {
                'login': {'user': 'reader', 'password': 'not-real', 'opts': {'tls': True}},
                'hosts': ['a.example', 'b.example'],
                'port': 5432,
            },
        }
    )

    assert served.fields['login']['user'] == 'reader'
    with pytest.raises(TypeError):
        served.fields['login']['password'] = 'elsewhere'
    # And all the way down, not just the first level in
    with pytest.raises(TypeError):
        served.fields['login']['opts']['tls'] = False
    # A list becomes a tuple, which has no append either
    assert served.fields['hosts'] == ('a.example', 'b.example')
    with pytest.raises(AttributeError):
        served.fields['hosts'].append('c.example')
    # A scalar is returned as it came
    assert served.fields['port'] == 5432


def test_the_segment_settings_cannot_be_edited_to_widen_what_is_allowed():
    served = Credential(
        {'type': 'fxdb', 'fields': {}, 'scopes': {'collection': ['logs-*']}, 'segments': ['collection']}
    )

    try:
        served['segments'].clear()
    except AttributeError:
        pass

    assert served['segments'] == ('collection',)
    assert not served.allows('collection', 'logs-2026/private')


def test_editing_the_answered_body_afterwards_does_not_reach_the_credential():
    """The caller keeps no handle on what it passed in."""
    body = {'type': 'fxdb', 'fields': {'login': {'password': 'not-real'}}}
    served = Credential(body)

    body['fields']['login']['password'] = 'changed'

    assert served.fields['login']['password'] == 'not-real'


def test_the_answer_is_masked_when_printed():
    """The first thing anyone does while debugging is print the object."""
    served = Credential({'type': 'postgres', 'fields': dict(FIELDS)})

    assert repr(served) == '<Credential postgres fields=apikey,password,url>'
    assert str(served) == repr(served)
    for secret in FIELDS.values():
        assert secret not in repr(served)


def test_an_answer_missing_its_fields_reads_as_empty_rather_than_raising():
    """An older or odd server must not break the node at the point of reading."""
    served = Credential({'type': 'postgres'})

    assert dict(served['fields']) == {}
    assert served['type'] == 'postgres'


# ---------------------------------------------------------------------------
# The stand-in a node's own tests use
# ---------------------------------------------------------------------------


def test_the_stand_in_serves_what_the_test_named():
    """A node test runs beginGlobal with no engine and no server."""
    server = StandInServer({'postgres': FIELDS})

    served = server.credentials('postgres')

    assert isinstance(served, Credential), 'the real type, so a node cannot be written to a fake one'
    assert served['fields']['url'] == FIELDS['url']
    assert server.fetches == ['postgres']


def test_the_stand_in_serves_what_a_connection_allows_under_the_name_the_test_gives():
    server = StandInServer(
        {'anthropic': {'apikey': 'k'}},
        scopes={'anthropic': {'model': ['claude-haiku-4-5']}},
        names={'anthropic': 'Prod'},
    )

    served = server.credentials('anthropic')

    assert served.allows('model', 'claude-haiku-4-5') and not served.allows('model', 'claude-opus-4-6')
    assert (served.name, served.level) == ('Prod', 'user')
    # A type the test gave no scopes for allows nothing, under the type's own name
    plain = StandInServer({'openai': {'apikey': 'k'}}).credentials('openai')
    assert not plain.allows('model', 'gpt-4o') and plain.name == 'openai'


def test_the_stand_in_refuses_a_type_the_test_did_not_name():
    """With the server's own code for it: no connection of this type in this run."""
    with pytest.raises(CredentialRefused) as raised:
        StandInServer({'postgres': FIELDS}).credentials('mysql')

    assert raised.value.code == 'unavailable'


def test_the_stand_in_refuses_the_next_fetch_in_the_servers_words():
    """For the test that covers the refusal path, with the code a node branches on."""
    server = StandInServer({'postgres': FIELDS})
    server.refuse('postgres', 'unavailable', 'the keyring did not answer')

    with pytest.raises(CredentialRefused) as raised:
        server.credentials('postgres')
    assert raised.value.code == 'unavailable'
    assert 'keyring' in str(raised.value)

    # Queued one at a time, so a node that retries is served on the second
    # try - which is how a test drives a retry without patching anything
    assert server.credentials('postgres')['fields']['url'] == FIELDS['url']
    assert len(server.fetches) == 2


def test_a_refusal_carries_the_code_a_node_branches_on():
    """The sentence is for a person and may be reworded; the code is what code tests."""
    refused = CredentialRefused('this node declares no mysql credential', 'not_declared')

    assert refused.code == 'not_declared'
    assert str(refused) == 'this node declares no mysql credential'
    # And one that carried none reads as empty rather than raising
    assert CredentialRefused('something went wrong').code == ''


@pytest.mark.parametrize(
    'text',
    [
        'the data channel is closed',
        'credential.get: timeout',
        'timeout: credential.get: unavailable',
        'state.get: unavailable: a different door entirely',
    ],
)
def test_text_that_is_not_the_servers_refusal_shape_is_not_read_as_a_refusal(text, monkeypatch):
    """Nothing was asked, so there is nothing the server refused.

    The door hands a refusal and a dead channel to us as the same exception
    carrying only text, so the telling apart is done on the shape. Anything
    else must fall to CredentialUnavailable rather than being mined for a
    word that happens to sit between two colons.
    """

    def broken(command, arguments):
        raise doors_module.DoorError(text)

    monkeypatch.setattr(doors_module, '_send', broken)

    with pytest.raises(CredentialUnavailable) as raised:
        _server().credentials('postgres')

    assert raised.value.code == 'no_channel'
    assert str(raised.value) == text, 'the whole text is kept: it is all there is to say'


def test_an_instance_built_over_an_iglobals_server_holds_one_wrapper_not_two():
    """The IGlobal's ``server`` is already a BindingServer, so wrapping must be idempotent.

    An instance builds its own over ``self.IGlobal.server``, and that
    property hands one back rather than the engine's raw server. Without
    this, the instance held a wrapper around a wrapper: every attribute took
    two hops, and anything reading what it wraps found a BindingServer where
    the engine's server belongs - which is how a pre-existing gateway case
    caught it.
    """
    engines = _Global()
    inner = BindingServer(engines, _Built())
    outer = BindingServer(inner, _Built())

    assert outer._global_server is engines, 'one layer, not two'
    assert inner._global_server is engines
    # And the delegation still reaches the engine's own server
    assert outer.account == engines.account


def test_the_engines_own_refusals_say_which_of_the_two_they_are():
    """Nothing was asked, so there is no server code to carry: the engine sets its own."""
    assert issubclass(CredentialUnavailable, CredentialRefused)
    assert CredentialUnavailable('no node', 'no_node').code == 'no_node'


def test_the_stand_in_has_nothing_a_node_was_not_given():
    """A node reaching for a client the stand-in does not provide fails in the test."""
    with pytest.raises(AttributeError):
        StandInServer({}).http
