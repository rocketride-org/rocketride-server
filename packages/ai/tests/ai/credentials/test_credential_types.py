# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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


"""Unit tests for ai.credentials.credential_types: reading a type's form, the uniform trim, and the table."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai.credentials import credential_types as module
from ai.credentials.credential_types import (
    LOGIN_TYPES,
    CredentialType,
    CredentialTypeError,
    CredentialTypes,
    credential_types,
    forget_credential_types,
    held_fields,
    load_credential_types,
    one_of_problem,
    parse_type,
    sending_fields,
    trimmed_fields,
)

from .types_fixture import arangoish, bearer, field, fixture_schemas, fixture_types, kind, login


def _refused(schema, name='acme', match=None):
    """Parse a type that must be refused; the error, for its message."""
    with pytest.raises(CredentialTypeError, match=match) as refused:
        parse_type(name, schema)
    return refused.value


def _form(*properties, **extra):
    """A resolved type as the engine answers it now: its form, nothing else."""
    return {'label': 'Acme', 'properties': list(properties), **extra}


# ==== The engine's types ================================================================


def test_every_type_of_the_engines_answer_parses_and_the_login_types_are_among_them():
    types = fixture_types()
    names = {ctype.name for ctype in types}
    assert {'openai', 'qdrant', 's3', 'azure_blob', 'gmi', 'zai'} <= names
    assert LOGIN_TYPES <= names
    assert LOGIN_TYPES == {'postgres', 'mysql', 'mariadb'}


def test_the_snapshot_holds_only_the_members_of_a_form():
    for name, schema in fixture_schemas().items():
        assert set(schema) <= {'type', 'label', 'description', 'properties', 'oneOf'}, name


def test_a_shipped_type_reads_its_fields_secrets_and_requirements():
    types = fixture_types()
    jira = types.get('jira')
    assert jira.fields == ('siteUrl', 'email', 'apiToken')
    assert jira.secret == {'apiToken'} and jira.required == set(jira.fields)
    qdrant = types.get('qdrant')
    assert qdrant.fields == ('url', 'apikey', 'caCertificate')
    assert (qdrant.secret, qdrant.required, qdrant.untrimmed) == ({'apikey'}, {'url'}, {'caCertificate'})
    assert qdrant.label == 'Qdrant'
    postgres = types.get('postgres')
    # A password keeps its whitespace ("trim": false); a PEM field is many lines ("format": "textarea")
    assert {'password', 'readPassword', 'sslpassword', 'sslrootcert', 'sslcert', 'sslkey'} == postgres.untrimmed
    # "May write" is a plain field of a two-login type, beside its logins
    assert 'mayWrite' in postgres.fields and 'mayWrite' not in postgres.secret


# ==== A type that cannot be read ========================================================


@pytest.mark.parametrize('name', ['', 'Open', 'open-ai', 'open ai', 'a.b', 'x' * 65, 7])
def test_a_type_name_is_a_short_name(name):
    _refused(bearer(), name=name, match='lowercase')


def test_a_type_is_an_object_that_names_itself():
    _refused(['auth'], match='is an object')
    _refused({**bearer(), 'type': 'other'}, match='names itself')
    assert parse_type('acme', {**bearer(), 'type': 'acme'}).name == 'acme'


@pytest.mark.parametrize('properties', [None, [], {'apikey': {}}, ['credential.apikey'], [{'path': 'apikey'}]])
def test_properties_are_the_expanded_fields(properties):
    _refused({**bearer(), 'properties': properties}, match='properties|field')


def test_label_and_description_are_text_a_description_of_several_lines_joined():
    _refused(bearer(label=7), match='label is text')
    ctype = parse_type('acme', bearer(description=['One line.', 'Another.']))
    assert (ctype.label, ctype.description) == ('Test', 'One line. Another.')


@pytest.mark.parametrize('scopes', [field('scopes', 'array'), field('scopes')], ids=['list', 'text'])
def test_a_field_at_scopes_is_refused_what_a_connection_allows_is_kept_beside_its_fields(scopes):
    error = _refused(_form(field('apikey'), scopes))
    assert 'scopes is no field of a connection' in str(error)


# ==== Only the form is read =============================================================


def test_parse_type_ignores_every_member_but_the_forms_so_an_older_answer_still_reads():
    old = bearer(
        allow=[{'url': '^/v1/'}],
        deny='not even a list',
        bodyTargets=7,
        tls={'ca': '$nowhere'},
        regions='none',
        hostLabels=99,
        customOrigin='$missing',
        clientBase=['/v1'],
        protocol='postgres',
        tiers={'write': {}},
        token={'flow': 'unknown'},
        usage='nobody',
        scopePatterns='yes',
        test={'url': 7},
        connect=['$tenant.example.com'],
        timeouts={'connect': -1},
    )
    assert parse_type('acme', old) == parse_type('acme', bearer())
    # A cached answer of an older engine reads the same as the new one
    table = CredentialTypes.from_mapping({'acme': old, 'beta': _form(field('apikey'))}, strict=True)
    assert table.get('acme').fields == ('url', 'apikey')


def test_a_type_has_only_the_forms_attributes():
    ctype = parse_type('acme', login())
    assert not hasattr(ctype, 'origin') and not hasattr(ctype, 'protocol') and not hasattr(ctype, 'regions')
    with pytest.raises(AttributeError):
        ctype.label = 'other'
    assert isinstance(ctype, CredentialType)


# ==== The uniform trim ==================================================================


def _trimming():
    return parse_type(
        'acme',
        _form(
            field('url'),
            field('apikey'),
            {**field('password'), 'trim': False},
            {**field('pem'), 'format': 'textarea'},
            {**field('note'), 'format': 'textarea', 'secret': True},
        ),
    )


def test_every_text_value_plain_and_secret_loses_the_whitespace_around_it():
    ctype = _trimming()
    assert trimmed_fields(ctype, {'url': ' https://a.example/\n', 'apikey': '\tsk-1 \r\n'}) == {
        'url': 'https://a.example/',
        'apikey': 'sk-1',
    }
    # Inner whitespace is the value's own; one of spaces alone is left empty, for the caller to refuse
    assert trimmed_fields(ctype, {'url': ' a b ', 'apikey': ' \n '}) == {'url': 'a b', 'apikey': ''}


def test_a_textarea_field_and_one_with_trim_false_are_kept_exactly():
    ctype = _trimming()
    assert ctype.untrimmed == {'password', 'pem', 'note'}
    kept = {'password': ' p w \n', 'pem': '-----BEGIN-----\nabc\n-----END-----\n', 'note': '\n{ }\n'}
    assert trimmed_fields(ctype, kept) == kept


def test_a_value_that_is_no_text_is_kept_and_an_unknown_type_trims_nothing():
    ctype = _trimming()
    values = {'url': 7, 'apikey': ['a '], 'scopes': [' docs '], 'flag': True}
    assert trimmed_fields(ctype, values) == values
    assert trimmed_fields(None, {'url': ' x '}) == {'url': ' x '}


def test_the_trim_returns_a_copy():
    ctype = _trimming()
    values = {'url': ' x '}
    assert trimmed_fields(ctype, values) is not values and values == {'url': ' x '}


def test_a_type_keeps_the_default_each_field_declares_and_none_for_one_without():
    """What the form fills in when nothing is entered: a saved value equal to it was not chosen."""
    properties = [
        {**field('region'), 'default': 'na'},
        {**field('retries', 'number'), 'default': 0},
        field('customEndpoint'),
        field('apikey'),
    ]
    ctype = parse_type('regional', {'label': 'Regional', 'properties': properties})
    assert dict(ctype.defaults) == {'region': 'na', 'retries': 0}
    # Read-only, as the rest of the type is
    with pytest.raises(TypeError):
        ctype.defaults['region'] = 'eu'
    assert dict(parse_type('plain', {'label': 'Plain', 'properties': [field('apikey')]}).defaults) == {}


# ==== The sending fields ================================================================


def test_the_sending_fields_are_every_non_secret_field():
    ctype = parse_type('acme', _form(field('url'), field('apikey'), field('region'), field('token')))
    assert sending_fields(ctype) == {'url', 'region'}
    assert sending_fields(fixture_types().get('openai')) == frozenset()
    assert sending_fields(fixture_types().get('s3')) == {
        'endpoint',
        'region',
        'accessKeyId',
        'caCertificate',
    }


def test_a_field_that_says_where_no_key_goes_is_no_sending_field():
    # May write decides which login a node is handed, never where a key goes: changing it needs no key again
    ctype = parse_type(
        'acme', _form(field('host'), field('apikey'), {**field('mayWrite', 'boolean'), 'sending': False})
    )
    assert sending_fields(ctype) == {'host'}


# ==== oneOf and what a connection holds =================================================


#: ``oneOf`` members refused, and the words each is refused in.
ONE_OF_REFUSED = [
    ([], 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    ([['user']], 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    ({'user': ['token']}, 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    ('user', 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    ([['user'], []], 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    ([['user'], 'token'], 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    ([['user'], [7]], 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    ([['user'], ['']], 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'),
    (
        [['user'], ['token', 'user']],
        'has a "oneOf" that is not a list of two or more groups of its fields, no field in two',
    ),
    ([['user'], ['token'], ['nope']], 'reads $nope, which is none of its fields'),
]


@pytest.mark.parametrize('one_of, refusal', ONE_OF_REFUSED)
def test_a_one_of_that_is_not_groups_of_its_fields_is_refused(one_of, refusal):
    assert refusal in str(_refused(arangoish(oneOf=one_of), name='arangoish'))


def test_a_one_of_naming_a_field_the_type_requires_is_refused():
    schema = arangoish()
    schema['properties'][1] = {**schema['properties'][1], 'required': True}
    assert 'names $user, a field the type requires' in str(_refused(schema, name='arangoish'))


def test_a_connection_holds_exactly_one_group():
    ctype = parse_type('arangoish', arangoish())
    assert ctype.one_of == (('user',), ('token',))
    assert one_of_problem(ctype, held_fields({'user': 'root', 'token': ''})) is None
    assert 'holds none of user or token' in one_of_problem(ctype, held_fields({'user': '', 'url': 'x'}))
    assert 'holds user and token together' in one_of_problem(ctype, {'user', 'token'})
    assert one_of_problem(parse_type('acme', bearer()), ()) is None


def test_held_fields_are_those_holding_something():
    assert held_fields({'a': 'x', 'b': '', 'c': None, 'd': [], 'e': {}, 'f': 0, 'g': False}) == {'a', 'f', 'g'}


# ==== The table ===========================================================================


def test_a_type_that_cannot_be_read_is_left_out_with_its_reason():
    schemas = fixture_schemas()
    schemas['broken'] = kind([], properties=[])
    table = CredentialTypes.from_mapping(schemas)
    assert 'broken' not in table and table.get('broken') is None
    assert 'properties' in table.refusal('broken')
    assert table.refusal('openai') is None and table.refusal('nobody') is None
    assert 'openai' in table
    with pytest.raises(CredentialTypeError, match='properties'):
        CredentialTypes.from_mapping(schemas, strict=True)


def test_a_table_names_each_type_once_and_is_built_from_an_object():
    ctype = parse_type('acme', bearer())
    with pytest.raises(CredentialTypeError, match='twice'):
        CredentialTypes([ctype, ctype])
    with pytest.raises(CredentialTypeError, match='object'):
        CredentialTypes.from_mapping(['acme'])


def test_without_the_engine_there_is_no_type_so_every_credential_fails_closed(monkeypatch):
    # the egress package on its own: no rocketlib binding to ask
    monkeypatch.setitem(__import__('sys').modules, 'rocketlib', None)
    monkeypatch.setattr(module, '_answer', None)
    monkeypatch.setattr(module, '_built', None)
    assert load_credential_types() == {}
    assert 'openai' not in credential_types() and credential_types().get('qdrant') is None


def test_the_engine_is_asked_once_it_declares_types_and_its_answer_is_kept_beside_the_table(monkeypatch):
    # The engine reads its services once, as it starts: nothing is asked or compared again on a request
    monkeypatch.setattr(module, '_answer', None)
    monkeypatch.setattr(module, '_built', None)
    asked = []
    schemas = fixture_schemas()

    def ask(custom):
        asked.append(1)
        return schemas

    monkeypatch.setattr(module, '_ask_engine', ask)
    monkeypatch.setattr(module, '_served', lambda: (True, []))
    table = credential_types()
    answer = load_credential_types()
    assert 'qdrant' in table
    schemas['acme'] = bearer()
    assert credential_types() is table and load_credential_types() is answer
    assert 'acme' not in table and 'acme' not in answer
    assert len(asked) == 1
    # Shared by every caller, so none can change it for the others
    with pytest.raises(TypeError):
        answer['acme'] = bearer()

    # Forgotten, both are built again from what the engine declares then, in the object every holder keeps
    forget_credential_types()
    assert 'acme' in table and 'acme' in load_credential_types() and credential_types() is table
    assert len(asked) == 2


def test_the_served_declarations_are_the_node_stores_as_last_read(monkeypatch):
    from ai.modules.task import node_store

    declaration = {'protocol': 'llm_acme://', 'properties': [], 'credentials': {'type': 'acme', 'label': 'Acme'}}
    monkeypatch.setattr(node_store, '_declarations', None)
    assert module._served() == (False, [])

    monkeypatch.setattr(node_store, '_declarations', [declaration])
    assert module._served() == (True, [declaration])


def test_a_declaration_the_engine_refuses_beside_the_others_is_left_out_named_and_the_rest_settle(monkeypatch):
    # Two declarations of one type whose forms differ refuse the call: they are asked again one at a time
    import rocketlib

    good = {'protocol': 'good://', 'credentials': {'type': 'good', 'label': 'Good'}}
    clash = {'protocol': 'clash://', 'credentials': {'type': 'good', 'label': 'Other'}}
    other = {'protocol': 'other://', 'credentials': {'type': 'other', 'label': 'Other'}}
    asked, warned = [], []

    def settle(custom):
        asked.append([d['protocol'] for d in custom])
        labels = {}
        for declaration in custom:
            block = declaration['credentials']
            if labels.setdefault(block['type'], block['label']) != block['label']:
                raise RuntimeError(f'The credential type {block["type"]} is declared two ways')
        return {name: {'type': name, 'label': label} for name, label in labels.items()}

    monkeypatch.setattr(rocketlib, 'getCredentialTypes', settle)
    monkeypatch.setattr(rocketlib, 'IJson', SimpleNamespace(toDict=lambda value: value))
    monkeypatch.setattr(rocketlib, 'warning', warned.append)

    answer = module._ask_engine([good, clash, other])

    assert answer == {'good': {'type': 'good', 'label': 'Good'}, 'other': {'type': 'other', 'label': 'Other'}}
    assert warned == [
        'NODE_CREDENTIALS_REFUSED: clash:// declares no type here: The credential type good is declared two ways'
    ]
    assert asked == [
        ['good://', 'clash://', 'other://'],
        ['good://'],
        ['good://', 'clash://'],
        ['good://', 'other://'],
        ['good://', 'other://'],
    ]


def test_the_engine_is_asked_with_the_served_declarations_and_its_answer_is_kept_only_once_they_are_known(
    monkeypatch,
):
    # An engine with no node settles the types the platform's nodes declare only when it is asked with their
    # declarations (the node store's, read from the rail): an answer asked before the node store has read
    # them must never stand for the process
    monkeypatch.setattr(module, '_answer', None)
    monkeypatch.setattr(module, '_built', None)
    served = [{'protocol': 'llm_acme://', 'credentials': {'type': 'acme'}}]
    known = {'value': False}
    asked = []

    def ask(custom):
        asked.append(custom)
        return {**fixture_schemas(), **({'acme': bearer()} if custom else {})}

    monkeypatch.setattr(module, '_ask_engine', ask)
    monkeypatch.setattr(module, '_served', lambda: (known['value'], served if known['value'] else []))

    # Before: answered, not kept, so each lookup asks again
    held = credential_types()
    assert 'acme' not in held and 'acme' not in load_credential_types()
    assert len(asked) == 2 and asked[-1] == []

    # After: asked with the served definitions and kept, and the table held all along reads it
    known['value'] = True
    assert 'acme' in held and 'acme' in load_credential_types()
    assert asked[-1] == served
    kept = len(asked)
    assert 'acme' in credential_types() and 'acme' in load_credential_types()
    assert len(asked) == kept


def test_an_empty_answer_is_not_kept_so_a_table_held_from_before_the_registry_fills_reads_it(monkeypatch):
    # A holder built as the server starts keeps the table it is handed: had the engine answered
    # none by then, the same object must read the engine's types once it declares them
    monkeypatch.setattr(module, '_answer', None)
    monkeypatch.setattr(module, '_built', None)
    registry = {}
    asked = []

    def ask(custom):
        asked.append(1)
        return registry

    monkeypatch.setattr(module, '_ask_engine', ask)
    monkeypatch.setattr(module, '_served', lambda: (True, []))
    held = credential_types()
    assert held.get('qdrant') is None and 'qdrant' not in held and load_credential_types() == {}
    # Each empty answer is asked again
    assert len(asked) == 3

    # The registry fills: the object held all along reads it, and it is kept from then on
    registry.update(fixture_schemas())
    assert held.get('qdrant').label == 'Qdrant' and 'qdrant' in load_credential_types()
    kept = len(asked)
    assert 'openai' in held and held.refusal('openai') is None and len(list(held)) == len(registry)
    assert len(asked) == kept


def test_every_ca_field_the_engine_resolves_is_marked_and_nothing_else_is():
    """The server finds a type's CA fields by "role": "ca" (its 64 KB and PEM check): every one is marked, nothing else is."""
    from ai.connections.catalogue import ca_field_paths

    marked, named = set(), set()
    for name, schema in fixture_schemas().items():
        for prop in schema.get('properties') or []:
            if prop.get('role') == 'ca':
                marked.add((name, prop['name']))
            if prop.get('name') in ('caCertificate', 'sslrootcert', 'storageCaCertificate'):
                named.add((name, prop['name']))
        assert ca_field_paths(schema) == [path for kind, path in sorted(marked) if kind == name]
    assert marked == named and len(marked) == 24
