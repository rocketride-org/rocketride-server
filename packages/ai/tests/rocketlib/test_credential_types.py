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

"""``getCredentialTypes(custom)``: the credential types, resolved by the engine, the one parser of them.

The server reads the types here: the ones a node declares for itself in its
own services.json, and those of a call's custom services. Each is its
connection's form: ``{type, label, description?, properties}``, a connection that
logs in more than one way stating its credential mode in its ``credentialMode``
selector. These
run inside the engine (``engine.exe -m pytest``), against the real registry.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip('engLib')

from rocketlib import IJson, getCredentialTypes  # noqa: E402

#: The members a type holds: its connection's form, and nothing else.
FORM = {'type', 'label', 'description', 'properties'}

#: The engine's types as the egress tests read them outside the engine (``types_fixture.py``).
SNAPSHOT = Path(__file__).resolve().parents[1] / 'ai' / 'credentials' / 'credential_types.json'

#: The providers of the egress catalog: each one's form is declared by the node that uses it.
PORTED = (
    'openai',
    'anthropic',
    # Gemini's key: the Google connection's API key mode
    'google',
    'mistral',
    'xai',
    'perplexity',
    'deepseek',
    'zai',
    'moonshot',
    'gmi',
    'minimax',
    'qianfan',
    'dashscope',
    'nebius',
    'openai_compatible',
    'cohere',
    'rime',
    'elevenlabs',
    'qdrant',
    'milvus',
)


def _types(custom: list = ()) -> dict:
    return IJson.toDict(getCredentialTypes(list(custom)))


def _custom(name: str, credentials: dict) -> dict:
    """A custom service whose credentials block is the given one."""
    return {
        'title': name,
        'protocol': f'{name}://',
        'path': f'nodes.{name}',
        'prefix': name,
        'register': 'filter',
        'node': 'python',
        'classType': ['text'],
        'capabilities': [],
        'lanes': {'text': ['text']},
        'propertyDefinitions': {
            f'{name}.url': {'type': 'string', 'title': 'Server'},
            f'{name}.apikey': {'type': 'string', 'title': 'Key', 'secret': True},
        },
        'properties': [],
        'icon': 'data:image/svg+xml;base64,PHN2Zy8+',
        'credentials': credentials,
    }


def _declared(name: str, kind: str) -> dict:
    """A custom service that declares the type ``kind`` for itself."""
    return _custom(
        name,
        {
            'type': kind,
            'label': 'Own',
            'properties': [f'{name}.url', f'{name}.apikey'],
        },
    )


def test_the_egress_tests_snapshot_is_what_the_engine_resolves():
    """
    The snapshot the egress tests run on cannot drift from the forms the nodes declare.

    It is exactly what the engine answers with no custom services: every
    registered type's form. Rewritten with
    ``json.dumps(types, indent='\\t', sort_keys=True) + '\\n'`` (LF) from
    this test's ``_types()``.
    """
    snapshot = json.loads(SNAPSHOT.read_text(encoding='utf-8'))
    assert snapshot == _types(), f'{SNAPSHOT.name} differs from what the engine resolves: rewrite it'


def test_every_ported_provider_is_a_type_and_every_type_is_its_form_alone():
    types = _types()
    assert set(PORTED) <= set(types)
    for name, kind in types.items():
        assert kind['type'] == name
        assert set(kind) <= FORM and kind['label'] and isinstance(kind.get('description', ''), str)
        # Every field is expanded: a name and the path its value is kept under
        assert all(field['name'] and field['path'] for field in kind['properties'])


def test_a_type_comes_back_resolved():
    types = _types()

    (apikey,) = types['openai']['properties']
    assert (apikey['name'], apikey['path'], apikey['type'], apikey['secret']) == ('apikey', 'apikey', 'string', True)
    assert apikey['required'] is True

    # An OpenAI-compatible server may take no key: its own apikey, not required; and its own CA, optional
    url, ca, key = types['openai_compatible']['properties']
    assert (url['path'], url['required']) == ('url', True)
    assert (ca['path'], ca['format']) == ('caCertificate', 'textarea') and 'required' not in ca
    assert (key['name'], key['path'], key['secret'], key['title']) == ('apikey', 'apikey', True, 'API key')
    assert 'required' not in key

    qdrant = types['qdrant']
    # What a connection allows is kept beside its fields: no form has a field at scopes
    assert [field['path'] for field in qdrant['properties']] == ['url', 'apikey', 'caCertificate']
    assert qdrant['properties'][1]['secret'] is True and 'required' not in qdrant['properties'][1]
    # A CA's PEM text is many lines, kept exactly as given
    assert qdrant['properties'][2]['format'] == 'textarea'


def test_the_login_types_come_back_resolved():
    """The database types: a host and port, a user and a read-only one, "May write", each password kept exactly."""
    types = _types()
    for name in ('postgres', 'mysql', 'mariadb'):
        kind = types[name]
        assert set(kind) <= FORM
        # postgres alone takes options (libpq's PGOPTIONS; MySQL has no startup options)
        assert [field['path'] for field in kind['properties']] == [
            'host',
            'port',
            'user',
            'password',
            'readUser',
            'readPassword',
            'mayWrite',
            'sslmode',
            'sslrootcert',
            'sslcert',
            'sslkey',
            'sslpassword',
            *(['options', 'targetSessionAttrs'] if name == 'postgres' else []),
        ]
        by_path = {field['path']: field for field in kind['properties']}
        assert by_path['password']['secret'] is True and by_path['password']['trim'] is False
        # Whether the write login is handed: a plain boolean field, never a secret
        assert by_path['mayWrite']['type'] == 'boolean' and 'secret' not in by_path['mayWrite']
        # A new connection may write until its owner says otherwise, and saying so needs no key: it decides which
        # login a node is handed, never where a key goes
        assert (by_path['mayWrite'].get('default'), by_path['mayWrite'].get('sending')) == (True, False), name
    assert [types[name]['label'] for name in ('postgres', 'mysql', 'mariadb')] == ['PostgreSQL', 'MySQL', 'MariaDB']


def test_a_type_a_custom_service_declares_is_seen_by_its_call_only():
    seen = _types([_declared('types_own', 'types_own')])
    assert seen['types_own']['label'] == 'Own'
    assert [field['path'] for field in seen['types_own']['properties']] == ['url', 'apikey']
    assert 'openai' in seen
    assert 'types_own' not in _types()


def test_a_declaration_holding_a_member_beyond_the_form_is_refused_by_the_engine():
    declared = _declared('types_extra', 'types_extra')
    declared['credentials']['origin'] = '$url'
    with pytest.raises(Exception, match='has the unknown member "origin"'):
        getCredentialTypes([declared])


def _moded(name: str) -> dict:
    """A custom service declaring a type with two credential modes: a key, or a login (a user and its password)."""
    declared = _custom(
        name,
        {'type': name, 'label': 'Moded', 'properties': [f'{name}.url', f'{name}.credentialMode']},
    )
    declared['propertyDefinitions'].update(
        {
            f'{name}.credentialMode': {
                'type': 'string',
                'title': 'Sign in with',
                'default': 'key',
                'enum': {
                    'key': {'title': 'A key', 'properties': [f'{name}.apikey']},
                    'login': {'title': 'A login', 'properties': [f'{name}.user', f'{name}.password']},
                },
            },
            f'{name}.user': {'type': 'string', 'title': 'User', 'required': True},
            f'{name}.password': {'type': 'string', 'title': 'Password', 'secret': True},
        }
    )
    return declared


def test_a_form_with_credential_modes_resolves_each_modes_fields_under_its_path():
    """The shape the server reads (``credential_types.parse_type``) and the egress tests' fixture builds."""
    from ai.credentials.credential_types import parse_type

    resolved = _types([_moded('types_moded')])['types_moded']

    url, mode = resolved['properties']
    assert (url['path'], mode['name'], mode['path'], mode['default']) == (
        'url',
        'credentialMode',
        'credentialMode',
        'key',
    )
    assert sorted(mode['enum']) == ['key', 'login']
    assert [(field['name'], field['path']) for field in mode['enum']['key']['properties']] == [('apikey', 'key.apikey')]
    assert [(field['name'], field['path']) for field in mode['enum']['login']['properties']] == [
        ('user', 'login.user'),
        ('password', 'login.password'),
    ]
    assert mode['enum']['login']['properties'][0]['required'] is True
    ctype = parse_type('types_moded', resolved)
    assert sorted(ctype.modes) == ['key', 'login']
    assert dict(ctype.mode_of) == {'key.apikey': 'key', 'login.user': 'login', 'login.password': 'login'}


def test_a_form_holding_one_of_or_a_modes_field_named_as_a_shared_one_is_refused_by_the_engine():
    """``oneOf`` is no member of a form any more; a node reads a mode's field by its short name beside the shared ones."""
    declared = _declared('types_oneof', 'types_oneof')
    declared['credentials']['oneOf'] = [['url'], ['apikey']]
    with pytest.raises(Exception, match='has the unknown member "oneOf"'):
        getCredentialTypes([declared])

    clash = _moded('types_clash')
    clash['propertyDefinitions']['types_clash.credentialMode']['enum']['key']['properties'].append('types_clash.url')
    clash['credentials']['properties'] = ['types_clash.url', 'types_clash.credentialMode']
    with pytest.raises(Exception, match='among the fields every mode shares'):
        getCredentialTypes([clash])


def test_a_type_with_regions_carries_its_region_field():
    """A type whose provider serves several regions: the connection picks one in its region field."""
    region = next(field for field in _types()['zai']['properties'] if field['path'] == 'region')
    assert region['type'] == 'string' and region['enum'] and region['default'] == region['enum'][0][0]


def _served_copy(provider: str, name: str) -> dict:
    """A node the engine carries, as an installed server serves it: its own definition, as a custom service named ``name``."""
    from rocketlib import getServiceDefinition

    definition = json.loads(json.dumps(getServiceDefinition(provider)))
    definition['protocol'] = f'{name}://'
    definition['icon'] = 'data:image/svg+xml;base64,PHN2Zy8+'
    return definition


def test_the_served_nodes_of_a_type_the_engine_carries_settle_with_it_for_the_call():
    """
    The mixed state of an installed server: one node of a type unpacked and walked, its siblings served.

    Each served copy declares the form the walked nodes declare, so the call is taken and the type is the one
    the engine registered.
    """
    served = [
        _served_copy('rocketride.embedding_openai', 'types_embedding_copy'),
        _served_copy('rocketride.image_vision_openai', 'types_vision_copy'),
        _served_copy('rocketride.tts_openai', 'types_tts_copy'),
        _served_copy('rocketride.llm_openai', 'types_llm_copy'),
    ]
    assert all(definition['credentials']['type'] == 'openai' for definition in served)
    assert _types(served)['openai'] == _types()['openai']


def test_a_served_node_whose_form_leaves_out_a_field_of_its_type_is_refused_naming_the_node_that_has_it():
    """
    One form per type: a served copy of the qdrant node whose form leaves out its last field is refused.

    A form that only left a field out was taken before, so a served node and a walked one held two forms.
    The refusal names the walked node, the one that has the field.
    """
    copy = _served_copy('rocketride.qdrant', 'types_qdrant_other')
    listed = copy['credentials']['properties']
    last = listed[-1]
    # The field's name as the engine keys it: the specifier's last dotted part (a name, or a {base} or inline field)
    spec = last if isinstance(last, str) else (last.get('name') or last['base'])
    name = spec.split('.')[-1]
    copy['credentials']['properties'] = listed[:-1]
    with pytest.raises(Exception, match='every node of a type declares the same form') as refused:
        getCredentialTypes([copy])
    text = str(refused.value)
    marker = f'the field "{name}" is only in '
    assert marker in text
    holder = text.split(marker, 1)[1].split(')', 1)[0]
    assert 'store_qdrant' in holder and 'types_qdrant_other' not in holder


def test_a_served_node_whose_form_lists_its_types_fields_in_another_order_is_refused():
    copy = _served_copy('rocketride.qdrant', 'types_qdrant_other')
    copy['credentials']['properties'] = list(reversed(copy['credentials']['properties']))
    with pytest.raises(Exception, match='every node of a type declares the same form') as refused:
        getCredentialTypes([copy])
    assert 'its fields are listed in another order' in str(refused.value)


def test_a_custom_service_whose_form_defines_a_field_otherwise_refuses_the_call_naming_it():
    # Its "apikey" is not the registered type's
    with pytest.raises(Exception, match='defines the field "apikey"'):
        getCredentialTypes([_declared('types_again', 'openai')])


def test_two_custom_services_declaring_one_type_settle_it_together():
    alone = _types([_declared('types_a', 'types_twice')])['types_twice']
    assert _types([_declared('types_a', 'types_twice'), _declared('types_b', 'types_twice')])['types_twice'] == alone

    # A field the second defines otherwise refuses the call, naming it
    other = _declared('types_b', 'types_twice')
    other['propertyDefinitions']['types_b.apikey']['secret'] = False
    with pytest.raises(Exception, match='defines the field "apikey"'):
        getCredentialTypes([_declared('types_a', 'types_twice'), other])


def test_every_node_declares_the_form_of_the_type_it_uses():
    """
    No node only references a type: every node's credentials block declares its connection's form.

    An installed server walks only the C++ nodes and the folders a run placed; its other Python nodes
    arrive as custom services of each call. A walked node that only referenced a type would find no
    walked declarer and refuse the start, while a development tree (which walks every node) would
    start, and the server refuses to serve a node that only references one. And no Python node
    declares a type a C++ node declares: in an installed server a call's served node may not change a
    type the walked nodes declare, so one that did would be held to their form.
    """
    from rocketlib import getServiceDefinition, getServiceDefinitions

    listed = IJson.toDict(getServiceDefinitions([], True))
    services = listed.get('services', listed)
    walked, served = {}, {}
    for name in services:
        definition = getServiceDefinition(name) or {}
        block = definition.get('credentials')
        if not isinstance(block, dict):
            continue
        assert FORM & set(block) - {'type'}, f'{name} only references the type {block.get("type")}'
        if definition.get('node') == 'cpp':
            walked.setdefault(block['type'], []).append(name)
        else:
            served.setdefault(block['type'], []).append(name)
    if not walked:
        pytest.skip('this engine carries no C++ node with a connection (no node tree beside it)')
    types = _types()
    for kind in walked:
        assert kind in types, f'{kind}, declared by {walked[kind]}, is not registered'
        assert kind not in served, f'{kind} is declared by the C++ nodes {walked[kind]} and by {served[kind]}'


def _declarers() -> dict:
    """``{type: [node, ...]}``: every node the engine walked whose definition declares a credential type's form."""
    from rocketlib import getServiceDefinition, getServiceDefinitions

    listed = IJson.toDict(getServiceDefinitions([], True))
    out: dict = {}
    for name in sorted(listed.get('services', listed)):
        block = (getServiceDefinition(name) or {}).get('credentials')
        if isinstance(block, dict) and 'properties' in block:
            out.setdefault(block['type'], []).append(name)
    return out


def _probe(provider: str, name: str, kind: str) -> dict:
    """A node's own definition as a custom service named ``name``, its form declaring the type ``kind``."""
    definition = _served_copy(provider, name)
    definition['credentials']['type'] = kind
    return definition


def _shared() -> dict:
    """The types more than one node declares: the ones whose declarers must agree."""
    shared = {kind: names for kind, names in _declarers().items() if len(names) > 1}
    if not shared:
        pytest.skip('this engine carries no type that two nodes declare (no node tree beside it)')
    return shared


def test_every_declarer_of_a_shared_type_resolves_alone_to_the_same_form():
    """
    Each node's form, resolved by the engine on its own, is the same for every node of its type.

    The same fields in the same order, label, description and credential modes. An installed server registers one
    declarer and serves the others in a call, and refuses a call whose form would change the type, so
    a difference here would make that node unavailable, and which one depends on the install.
    """
    for kind, names in _shared().items():
        forms = {}
        for name in names:
            # A type's name holds no dot, and a node's does
            probe = f'probe_alone_{name.replace(".", "_")}'
            resolved = _types([_probe(name, probe, probe)])[probe]
            forms[name] = {key: value for key, value in resolved.items() if key != 'type'}
        first = names[0]
        for name in names[1:]:
            differs = sorted(
                key for key in set(forms[first]) | set(forms[name]) if forms[first].get(key) != forms[name].get(key)
            )
            assert not differs, f'{kind}: the form of {name} differs from {first} in {", ".join(differs)}'


def test_the_declarers_of_a_shared_type_served_together_settle_to_any_one_of_them_in_either_order():
    """
    The call side of an installed server: every declarer of a type in one call, under a type of their own.

    No refusal, whichever declarer sorts first (the engine merges in logical-type order), and the
    type each call settles is what any one of them declares alone.
    """
    for kind, names in _shared().items():
        probe = f'probe_together_{kind}'
        alone = _types([_probe(names[0], f'{probe}_alone', probe)])[probe]
        count = len(names)
        # The same declarers named so the first sorts first, then so it sorts last
        forward = [_probe(name, f'{probe}_{index:02d}', probe) for index, name in enumerate(names)]
        backward = [_probe(name, f'{probe}_{count - 1 - index:02d}', probe) for index, name in enumerate(names)]
        for call in (forward, backward):
            assert _types(call)[probe] == alone, f'{kind}: its declarers served together settle another form'


def test_a_reference_carries_no_declaration_of_its_own():
    """A custom service that references a shared type adds nothing to the types."""
    referencing = _custom('types_ref', {'type': 'qdrant', 'scopes': [{'field': 'collection'}]})
    assert _types([referencing]) == _types()
