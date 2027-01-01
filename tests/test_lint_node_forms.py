# =============================================================================
# MIT License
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

"""
The connection-form lint: red on each rule's fixture, green on every catalog node.

A gate nobody has watched fail is not a gate, so every rule has a file written to make it fire, and
the shapes that are right are here beside them to show it stays quiet. The last test is the one the
cut is held on: every property name every catalog file names resolves with the central file gone.
"""

import importlib.util
import json

import pytest

from pathlib import Path

SCRIPT = Path(__file__).parents[1] / 'scripts' / 'lint-node-forms.py'
SPEC = importlib.util.spec_from_file_location('lint_node_forms', SCRIPT)
LINT = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(LINT)

ROOT = Path(__file__).parents[1]

#: A shared file the cut keeps, and the one it removes, as the fixtures need them.
SURVIVES = {'propertyDefinitions': {'vector.host': {'type': 'string'}}}
REMOVED = {'propertyDefinitions': {'database.host': {'type': 'string'}}}


# =============================================================================
# Helpers
# =============================================================================


def write_tree(tmp_path, files):
    """Write ``{"<folder>/<file>": parsed or text}`` as a nodes directory, and return its root."""
    for name, content in files.items():
        path = tmp_path / LINT.NODES / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding='utf-8')
    return tmp_path


def form(**over):
    """A service file whose form is right in every way, with ``over`` written over its block."""
    block = {
        'type': 'thing',
        'label': 'A Thing',
        'description': 'The thing this node sends to.',
        'properties': ['thing.key'],
    }
    block.update(over)
    return {
        'title': 'A node',
        'protocol': 'thing://',
        'propertyDefinitions': {'thing.key': {'type': 'string', 'title': 'Key', 'secret': True}},
        'credentials': block,
        'properties': ['type'],
    }


def central(types, definitions=None):
    """The central file as a fixture: ``types`` its credential types, ``definitions`` its property definitions."""
    return {'propertyDefinitions': definitions or {}, 'credentials': types}


#: A generic definition the central file builds a type's field from, as it does for most of its keys.
GENERIC_KEY = {'credential.apikey': {'type': 'string', 'title': 'Key', 'description': 'The key.', 'secret': True}}

#: The central ``thing`` type, its one field built from the generic definition.
THING = {'label': 'A Thing', 'description': 'The thing.', 'properties': ['credential.apikey']}


def keyed(**field):
    """A form whose one field is ``thing.apikey``, defined as ``field`` (by default, as the central type has it)."""
    service = form(properties=['thing.apikey'])
    service['propertyDefinitions'] = {
        'thing.apikey': field or {'type': 'string', 'title': 'Key', 'description': 'Reworded.', 'secret': True}
    }
    return service


def rules(root, secrets=None):
    """The rule ids the lint reports under ``root``, sorted; ``secrets`` stands in for the committed list."""
    return sorted(finding.rule for finding in LINT.lint(root, secrets={} if secrets is None else secrets))


def named(root):
    """The property names the lint reports as unresolved under ``root``, sorted."""
    return sorted(finding.detail.split('"')[1] for finding in LINT.lint(root) if finding.rule == 'unresolved-property')


# =============================================================================
# The form a person fills in
# =============================================================================


def test_a_form_with_no_label_or_description_is_refused(tmp_path):
    """Nothing else names the type for a person once the central file is gone."""
    service = form()
    del service['credentials']['label']
    del service['credentials']['description']
    root = write_tree(tmp_path, {'a_node/services.json': service})

    assert rules(root) == ['description', 'label']


def test_a_label_or_description_that_is_only_spaces_is_no_label_at_all(tmp_path):
    root = write_tree(tmp_path, {'a_node/services.json': form(label='  ', description='\n')})

    assert rules(root) == ['description', 'label']


def test_a_description_that_still_describes_a_proxy_is_refused(tmp_path):
    """The proxy is gone; a sentence a person reads may not still explain it."""
    root = write_tree(
        tmp_path, {'a_node/services.json': form(description='The proxy signs every request with this key.')}
    )

    assert rules(root) == ['description']


def test_a_right_form_is_reported_nothing(tmp_path):
    root = write_tree(tmp_path, {'a_node/services.json': form()})

    assert rules(root) == []


# =============================================================================
# What the block may carry
# =============================================================================


def test_a_member_the_proxy_read_is_refused(tmp_path):
    root = write_tree(tmp_path, {'a_node/services.json': form(origin='https://thing.example', usage={'parse': 'x'})})

    assert rules(root) == ['proxy-member', 'proxy-member']


def test_a_member_that_is_not_a_forms_is_refused_so_a_typo_is_not_read_as_nothing(tmp_path):
    root = write_tree(tmp_path, {'a_node/services.json': form(propertise=['thing.key'])})

    assert rules(root) == ['block-member']


def test_the_members_the_engine_reads_are_a_nodes_own_and_are_kept(tmp_path):
    """scopes, when, needs and matches are read by the engine and the server, so a form carries them."""
    root = write_tree(
        tmp_path,
        {
            'a_node/services.json': form(
                scopes=['write', {'field': 'database'}],
                when={'mode': ['cloud', None]},
                needs=['pgvector'],
                matches={'account': 'parameters.account'},
            )
        },
    )

    assert rules(root) == []


def test_a_block_carrying_one_of_is_refused_as_the_engine_refuses_an_unknown_member(tmp_path):
    """Before: a block's oneOf (a password or a token) was a form's member. The ways in are credential modes now."""
    service = form(oneOf=[['key'], ['token']])
    service['credentials']['properties'] = ['thing.key', 'thing.token']
    service['propertyDefinitions']['thing.token'] = {'type': 'string', 'title': 'Token', 'secret': True}
    root = write_tree(tmp_path, {'a_node/services.json': service})

    found = LINT.lint(root, secrets={})
    assert [finding.rule for finding in found] == ['block-member']
    assert '"oneOf"' in found[0].detail and 'credentialMode' in found[0].detail


def test_a_block_with_no_properties_is_still_the_proxys(tmp_path):
    """It names a type it does not carry, which is what the cut removes."""
    service = form()
    del service['credentials']['properties']
    root = write_tree(tmp_path, {'a_node/services.json': service})

    assert rules(root) == ['old-block']


def test_a_name_the_block_lists_but_the_file_does_not_define_is_refused(tmp_path):
    root = write_tree(tmp_path, {'a_node/services.json': form(properties=['thing.key', 'thing.secret'])})

    assert 'undefined-property' in rules(root)


def test_a_field_a_shared_definitions_file_defines_is_defined_for_every_form_that_lists_it(tmp_path):
    """One kind of key is one type: its nodes list the fields a common file defines once, so their forms agree."""
    shared = {'propertyDefinitions': {'shared.key': {'type': 'string', 'title': 'Key', 'secret': True}}}
    first, second = form(properties=['shared.key']), form(properties=['shared.key'])
    second['protocol'] = 'other_thing://'
    root = write_tree(
        tmp_path,
        {'core/services.common.shared.json': shared, 'a_node/services.json': first, 'b_node/services.json': second},
    )

    assert rules(root) == []


def test_a_form_field_that_is_a_group_is_refused(tmp_path):
    """The node and the server read a connection's fields at the top level and in its mode only, never in a group."""
    group = form()
    group['propertyDefinitions']['thing.key'] = {'type': 'object', 'properties': [{'name': 'inner', 'type': 'string'}]}

    assert rules(write_tree(tmp_path, {'a_node/services.json': group})) == ['group']


def test_a_selector_holding_fields_that_is_not_the_credential_mode_is_refused(tmp_path):
    """Only the selector named credentialMode holds fields, so a form has one at most."""
    selector = form()
    selector['propertyDefinitions']['thing.key'] = {
        'type': 'string',
        'enum': {'a': {'title': 'A', 'properties': [{'name': 'inner', 'type': 'string'}]}},
    }
    found = LINT.lint(write_tree(tmp_path, {'a_node/services.json': selector}), secrets={})

    assert [finding.rule for finding in found] == ['credential-mode']
    assert 'only the selector named credentialMode' in found[0].detail


def test_a_selector_whose_branches_hold_no_fields_is_a_plain_field(tmp_path):
    """A choice among values (a region) holds no fields, so any name may have it."""
    service = form(properties=['thing.key', 'thing.region'])
    service['propertyDefinitions']['thing.region'] = {
        'type': 'string',
        'title': 'Region',
        'enum': {'eu': {'title': 'Europe'}, 'us': {'title': 'United States'}},
    }

    assert rules(write_tree(tmp_path, {'a_node/services.json': service})) == []


def test_a_field_whose_base_is_a_group_is_refused_as_a_group_written_out_is(tmp_path):
    """The shape is judged once the base is followed, so an alias of a group is still a group."""
    aliased = form()
    aliased['propertyDefinitions'] = {
        'thing.key': {'base': 'thing.box'},
        'thing.box': {'type': 'object', 'properties': [{'name': 'inner', 'type': 'string'}]},
    }

    assert rules(write_tree(tmp_path, {'a_node/services.json': aliased})) == ['group']


def test_a_field_whose_base_leads_back_to_itself_is_reported(tmp_path):
    looped = form()
    looped['propertyDefinitions'] = {'thing.key': {'base': 'thing.key', 'secret': True}}

    assert rules(write_tree(tmp_path, {'a_node/services.json': looped})) == ['base-cycle']


def test_two_names_that_are_one_field_are_refused(tmp_path):
    """Both shorten to ``key``: one would hide the other, a secret flag included, and the engine refuses them."""
    twice = form(properties=['thing.key', 'other.key'])
    twice['propertyDefinitions']['other.key'] = {'type': 'string', 'title': 'Key', 'secret': False}

    assert rules(write_tree(tmp_path, {'a_node/services.json': twice})) == ['duplicate-field']


def test_a_trailing_comma_inside_a_string_is_kept():
    """Only a comma that closes an object or a list goes; a sentence keeps its own, and a comment may sit between."""
    text = '{"description": "Use ,} and ,] literally", "list": [1, 2, // last\n], // end\n}'

    assert json.loads(LINT.without_comments(text)) == {'description': 'Use ,} and ,] literally', 'list': [1, 2]}


def test_a_revision_git_cannot_read_fails_the_lint_rather_than_passing_it():
    with pytest.raises(SystemExit, match='git could not list'):
        LINT.service_files(ROOT, 'no-such-revision-of-this-repository')


def test_a_name_the_file_defines_only_inside_a_group_is_undefined(tmp_path):
    """A field written inline inside another definition is no definition the form can list."""
    nested = form(properties=['thing.key', 'thing.inner'])
    nested['propertyDefinitions']['thing.box'] = {
        'type': 'object',
        'properties': [{'name': 'thing.inner', 'type': 'string'}],
    }

    assert 'undefined-property' in rules(write_tree(tmp_path, {'a_node/services.json': nested}))


# =============================================================================
# Credential modes
# =============================================================================


def moded(**over):
    """
    A form a connection fills one of two ways, stated by its credentialMode selector, with ``over`` over its block.

    The server's URL is shared by both modes; ``personal`` holds a token, ``app`` an app's ID and key.
    """
    service = form(properties=['thing.url', 'thing.credentialMode'], **over)
    service['propertyDefinitions'] = {
        'thing.url': {'type': 'string', 'title': 'Server'},
        'thing.credentialMode': {
            'type': 'string',
            'title': 'Sign in with',
            'default': 'personal',
            'enum': {
                'personal': {'title': 'Personal token', 'properties': ['thing.token']},
                'app': {'title': 'App', 'properties': ['thing.appId', 'thing.privateKey']},
            },
        },
        'thing.token': {'type': 'string', 'title': 'Token', 'secret': True, 'required': True},
        'thing.appId': {'type': 'string', 'title': 'App ID', 'required': True},
        'thing.privateKey': {'type': 'string', 'title': 'Private key', 'secret': True, 'format': 'textarea'},
    }
    return service


def modes(service):
    """The ``credentialMode`` selector's branches of a fixture, to write a case into."""
    return service['propertyDefinitions']['thing.credentialMode']['enum']


def lint_one(tmp_path, service, secrets=None):
    """What the lint reports for one file, ``secrets`` standing in for the committed list."""
    return LINT.lint(write_tree(tmp_path, {'a_node/services.json': service}), secrets=secrets or {})


def test_a_form_with_two_credential_modes_and_nodes_taking_some_of_them_is_right(tmp_path):
    """Nodes of one type declare one form; which of its modes each takes is the node's own, as scopes are."""
    root = write_tree(
        tmp_path,
        {
            'a_node/services.json': moded(credentialModes=['app']),
            'b_node/services.json': moded(credentialModes=['personal', 'app']),
            'c_node/services.json': moded(),
        },
    )

    assert rules(root, secrets={'thing': ['token', 'privateKey']}) == []


def test_a_modes_own_field_is_kept_under_the_mode_and_a_field_every_mode_lists_beside_it(tmp_path):
    """As the engine expands the branches: ``<mode>.<field>``, and a specifier in every branch is resolved once."""
    service = moded()
    modes(service)['personal']['properties'].append('thing.timeout')
    modes(service)['app']['properties'].append('thing.timeout')
    service['propertyDefinitions']['thing.timeout'] = {'type': 'number', 'title': 'Timeout'}

    fields = LINT.resolve_form(service['credentials']['properties'], service['propertyDefinitions'], {})
    found = [(field['path'], mode) for field, mode in LINT.every_field(fields.values())]

    assert found == [
        ('url', None),
        ('credentialMode', None),
        ('personal.token', 'personal'),
        ('timeout', None),
        ('app.appId', 'app'),
        ('app.privateKey', 'app'),
    ]
    assert rules(write_tree(tmp_path, {'a_node/services.json': service})) == []


def test_a_credential_mode_field_that_is_not_a_selector_is_refused(tmp_path):
    service = moded()
    service['propertyDefinitions']['thing.credentialMode'] = {
        'type': 'string',
        'title': 'Sign in with',
        'enum': [['personal', 'Personal token'], ['app', 'App']],
    }

    found = lint_one(tmp_path, service)
    assert [finding.rule for finding in found] == ['credential-mode']
    assert 'not a selector' in found[0].detail


@pytest.mark.parametrize(
    ('branches', 'said'),
    [({}, 'has no credential mode'), ({'personal': 'Personal token'}, 'is not an object')],
    ids=['no-mode', 'mode-not-an-object'],
)
def test_a_credential_mode_selector_with_no_mode_or_a_mode_that_is_no_object_is_refused(tmp_path, branches, said):
    service = moded()
    service['propertyDefinitions']['thing.credentialMode']['enum'] = branches

    found = lint_one(tmp_path, service)
    assert [finding.rule for finding in found] == ['credential-mode']
    assert said in found[0].detail


@pytest.mark.parametrize(
    'inner',
    [
        {'name': 'box', 'type': 'object', 'properties': [{'name': 'inner', 'type': 'string'}]},
        {
            'name': 'how',
            'type': 'string',
            'enum': {'a': {'title': 'A', 'properties': [{'name': 'x', 'type': 'string'}]}},
        },
    ],
    ids=['group', 'selector-holding-fields'],
)
def test_a_mode_holds_plain_fields_only(tmp_path, inner):
    service = moded()
    modes(service)['app']['properties'].append(inner)

    found = lint_one(tmp_path, service)
    assert [finding.rule for finding in found] == ['mode-field']
    assert 'credential mode app' in found[0].detail


def test_a_modes_field_with_the_short_name_of_a_shared_field_is_refused(tmp_path):
    """The node is handed the shared fields and its mode's by short name: two ``url`` would be one."""
    service = moded()
    modes(service)['app']['properties'].append('app.url')
    service['propertyDefinitions']['app.url'] = {'type': 'string', 'title': 'App server'}

    found = lint_one(tmp_path, service)
    assert [finding.rule for finding in found] == ['mode-shadow']
    assert 'url' in found[0].detail and 'credential mode app' in found[0].detail


def test_a_mode_named_as_a_shared_field_is_refused(tmp_path):
    """The engine keeps a selector's branch names in the name space of the fields beside it."""
    service = moded()
    modes(service)['url'] = modes(service).pop('app')

    found = lint_one(tmp_path, service)
    assert [finding.rule for finding in found] == ['mode-shadow']


def test_a_field_every_mode_lists_that_is_also_beside_the_selector_is_refused(tmp_path):
    """Listed in every branch it is resolved beside the selector, where a field of its name already is."""
    service = moded()
    modes(service)['personal']['properties'].append('thing.url')
    modes(service)['app']['properties'].append('thing.url')

    assert [finding.rule for finding in lint_one(tmp_path, service)] == ['duplicate-field']


def test_a_mode_naming_one_field_twice_is_refused(tmp_path):
    service = moded()
    modes(service)['app']['properties'].append('other.appId')
    service['propertyDefinitions']['other.appId'] = {'type': 'string', 'title': 'App ID'}

    assert [finding.rule for finding in lint_one(tmp_path, service)] == ['duplicate-field']


def test_a_name_a_mode_lists_that_nothing_defines_is_refused(tmp_path):
    service = moded()
    modes(service)['app']['properties'].append('thing.nobody')

    found = [finding for finding in lint_one(tmp_path, service) if finding.rule == 'undefined-property']
    assert len(found) == 1 and 'credential mode app' in found[0].detail and 'thing.nobody' in found[0].detail


def test_a_modes_field_whose_base_leads_back_to_itself_is_reported(tmp_path):
    service = moded()
    service['propertyDefinitions']['thing.appId'] = {'base': 'thing.appId', 'title': 'App ID'}

    found = lint_one(tmp_path, service)
    assert [finding.rule for finding in found] == ['base-cycle']
    assert 'credential mode app' in found[0].detail


def test_a_mode_that_lists_its_own_selector_is_reported_and_the_other_modes_still_resolve(tmp_path):
    """The selector would hold itself without end: the lint reports the cycle instead of following it."""
    service = moded()
    modes(service)['app']['properties'].append('thing.credentialMode')

    found = lint_one(tmp_path, service)
    assert [finding.rule for finding in found] == ['base-cycle']
    assert 'credential mode app' in found[0].detail and 'thing.credentialMode' in found[0].detail

    fields = LINT.resolve_form(service['credentials']['properties'], service['propertyDefinitions'], {})
    found = [field['path'] for field, _mode in LINT.every_field(fields.values())]
    assert found == ['url', 'credentialMode', 'personal.token', 'app.appId', 'app.privateKey']


def test_a_mode_that_lists_its_own_selector_inside_an_array_item_is_reported_too(tmp_path):
    """The cycle is found through an array's item as well: it is recorded, never dropped with the item resolved."""
    service = moded()
    modes(service)['app']['properties'].append('thing.credentialMode')
    problems: list = []
    LINT.resolve_field(
        {'name': 'arr', 'type': 'array', 'item': 'thing.credentialMode'},
        service['propertyDefinitions'],
        {},
        problems=problems,
    )
    assert [(mode, type(error).__name__) for _selector, mode, _name, error in problems] == [('app', 'SelfReference')]


def test_a_modes_field_the_committed_list_holds_secret_must_say_so(tmp_path):
    """A mode's field is a field of the connection: the secret rule reads it as a top-level one."""
    service = moded()
    service['propertyDefinitions']['thing.privateKey']['secret'] = False

    found = lint_one(tmp_path, service, secrets={'thing': ['privateKey']})
    assert [finding.rule for finding in found] == ['secret']
    assert 'app.privateKey' in found[0].detail


def test_a_ca_field_in_a_mode_carries_the_marker(tmp_path):
    service = moded()
    modes(service)['app']['properties'].append('thing.caCertificate')
    service['propertyDefinitions']['thing.caCertificate'] = {'type': 'string', 'title': 'CA', 'format': 'textarea'}

    found = lint_one(tmp_path, service)
    assert [finding.rule for finding in found] == ['ca-role']
    assert 'app.caCertificate' in found[0].detail


def test_two_files_of_one_type_whose_modes_field_differs_are_refused(tmp_path):
    """A mode's field is compared on its own, as the engine compares the whole form."""
    other = moded()
    other['propertyDefinitions']['thing.appId']['title'] = 'Application'
    root = write_tree(tmp_path, {'a_node/services.json': moded(), 'b_node/services.json': other})

    found = LINT.lint(root, secrets={})
    assert [finding.rule for finding in found] == ['type-agrees']
    assert 'app.appId (title)' in found[0].detail


def test_two_files_of_one_type_whose_modes_differ_are_refused(tmp_path):
    other = moded()
    del modes(other)['personal']
    root = write_tree(tmp_path, {'a_node/services.json': moded(), 'b_node/services.json': other})

    assert rules(root) == ['type-agrees']


def test_two_files_of_one_type_that_write_its_modes_in_another_order_agree(tmp_path):
    """The engine holds a selector's modes in an object map ordered by key, so the order they are written in is no difference."""
    other = moded()
    other['propertyDefinitions']['thing.credentialMode']['enum'] = dict(reversed(list(modes(other).items())))
    root = write_tree(tmp_path, {'a_node/services.json': moded(), 'b_node/services.json': other})

    assert list(modes(other)) == ['app', 'personal']
    assert rules(root) == []


def test_two_files_of_one_type_whose_mode_lists_its_fields_in_another_order_are_refused(tmp_path):
    """A mode's fields are a list, and the engine keeps their order as it keeps the top-level fields'."""
    other = moded()
    modes(other)['app']['properties'].reverse()
    root = write_tree(tmp_path, {'a_node/services.json': moded(), 'b_node/services.json': other})

    assert rules(root) == ['type-agrees']
    (finding,) = LINT.lint(root, secrets={})
    assert 'the order of its fields' in finding.detail


@pytest.mark.parametrize(
    ('listed', 'said'),
    [
        ('app', 'not a list of credential mode names'),
        ([], 'not a list of credential mode names'),
        (['app', 'app'], 'not a list of credential mode names'),
        (['app', ''], 'not a list of credential mode names'),
        (['app', 'oauth'], 'oauth, which are no credential mode'),
    ],
    ids=['not-a-list', 'empty', 'twice', 'empty-name', 'unknown-mode'],
)
def test_credential_modes_the_engine_or_the_server_would_refuse_are_reported(tmp_path, listed, said):
    found = lint_one(tmp_path, moded(credentialModes=listed))

    assert [finding.rule for finding in found] == ['credential-modes']
    assert said in found[0].detail


def test_credential_modes_on_a_form_with_no_credential_mode_are_refused(tmp_path):
    found = lint_one(tmp_path, form(credentialModes=['app']))

    assert [finding.rule for finding in found] == ['credential-modes']
    assert 'no credentialMode selector' in found[0].detail


# =============================================================================
# Two files of one type
# =============================================================================


def test_two_files_of_one_type_must_say_the_same_thing(tmp_path):
    """A person adding one connection sees one form, whichever node asked for it."""
    other = form(label='Another Thing')
    root = write_tree(tmp_path, {'a_node/services.json': form(), 'b_node/services.json': other})

    assert rules(root) == ['type-agrees']


def test_two_files_of_one_type_may_ask_different_things_of_it(tmp_path):
    """What a node reaches and what its database must hold are its own, not the form's."""
    root = write_tree(
        tmp_path,
        {
            'a_node/services.json': form(needs=['pgvector'], scopes=['write']),
            'b_node/services.json': form(),
        },
    )

    assert rules(root) == []


def test_two_files_of_one_type_that_list_its_fields_in_another_order_are_refused(tmp_path):
    """The engine keeps the first declarer's order, and which file is first differs between installs."""
    first = form(properties=['thing.key', 'thing.url'])
    first['propertyDefinitions']['thing.url'] = {'type': 'string', 'title': 'Server'}
    second = form(properties=['thing.url', 'thing.key'])
    second['propertyDefinitions']['thing.url'] = {'type': 'string', 'title': 'Server'}
    root = write_tree(tmp_path, {'a_node/services.json': first, 'b_node/services.json': second})

    assert rules(root) == ['type-agrees']
    (finding,) = LINT.lint(root, secrets={})
    assert 'the order of its fields' in finding.detail


def test_two_files_of_one_type_whose_field_differs_only_in_its_description_are_refused(tmp_path):
    """The engine compares a field whole, its description too, and refuses the pair at start."""
    other = form()
    other['propertyDefinitions']['thing.key']['description'] = 'Said another way.'
    root = write_tree(tmp_path, {'a_node/services.json': form(), 'b_node/services.json': other})

    found = LINT.lint(root, secrets={})
    assert [finding.rule for finding in found] == ['type-agrees']
    assert 'key' in found[0].detail and 'description' in found[0].detail


def test_two_files_of_one_type_whose_field_differs_in_its_secret_flag_are_refused(tmp_path):
    other = form()
    other['propertyDefinitions']['thing.key']['secret'] = False
    root = write_tree(tmp_path, {'a_node/services.json': form(), 'b_node/services.json': other})

    assert rules(root) == ['type-agrees']


def test_two_files_that_reach_one_field_through_different_bases_agree(tmp_path):
    """The resolved field is compared, as the engine merges it, not the definition as written."""
    other = form()
    other['propertyDefinitions'] = {
        'thing.key': {'base': 'thing.plain', 'secret': True},
        'thing.plain': {'type': 'string', 'title': 'Key'},
    }
    root = write_tree(tmp_path, {'a_node/services.json': form(), 'b_node/services.json': other})

    assert rules(root) == []


# =============================================================================
# Against the central file, while it is there
# =============================================================================


def test_a_form_field_that_matches_the_central_one_but_for_its_sentence_is_right(tmp_path):
    """The central field is resolved through its generic definition, and only the description may differ."""
    root = write_tree(
        tmp_path,
        {'core/services.credentials.json': central({'thing': THING}, GENERIC_KEY), 'a_node/services.json': keyed()},
    )

    assert rules(root) == []


def test_a_form_field_that_drops_what_the_central_field_has_is_refused(tmp_path):
    """The central type builds the key from a generic definition; dropping its secret flag is still seen."""
    root = write_tree(
        tmp_path,
        {
            'core/services.credentials.json': central({'thing': THING}, GENERIC_KEY),
            'a_node/services.json': keyed(type='string', title='Key'),
        },
    )

    found = LINT.lint(root, secrets={})
    assert [finding.rule for finding in found] == ['shared-field']
    assert 'secret' in found[0].detail


def test_a_form_that_drops_a_field_of_its_type_is_refused(tmp_path):
    with_host = dict(THING, properties=['credential.apikey', 'thing.host'])
    root = write_tree(
        tmp_path,
        {
            'core/services.credentials.json': central(
                {'thing': with_host}, dict(GENERIC_KEY, **{'thing.host': {'type': 'string', 'title': 'Host'}})
            ),
            'a_node/services.json': keyed(),
        },
    )

    assert rules(root) == ['missing-field']


def test_a_form_that_offers_a_field_its_type_has_not_is_refused(tmp_path):
    service = keyed()
    service['credentials']['properties'].append('thing.host')
    service['propertyDefinitions']['thing.host'] = {'type': 'string', 'title': 'Host'}
    root = write_tree(
        tmp_path,
        {'core/services.credentials.json': central({'thing': THING}, GENERIC_KEY), 'a_node/services.json': service},
    )

    assert rules(root) == ['extra-field']


def test_a_field_the_central_file_says_no_person_enters_may_be_left_out(tmp_path):
    minted = dict(THING, properties=['credential.apikey', 'thing.accessToken'])
    definitions = dict(
        GENERIC_KEY, **{'thing.accessToken': {'type': 'string', 'description': 'Minted, never entered.'}}
    )
    root = write_tree(
        tmp_path,
        {'core/services.credentials.json': central({'thing': minted}, definitions), 'a_node/services.json': keyed()},
    )

    assert rules(root) == []


# =============================================================================
# The region a type with regions offers
# =============================================================================

#: The central ``thing`` type with two regions, which the engine turns into a ``region`` field.
REGIONED = dict(THING, regions=[{'id': 'na', 'label': 'North America'}, {'id': 'eu', 'label': 'Europe'}])

#: The ``region`` field a form of the regioned type declares for itself.
REGION = {
    'type': 'string',
    'title': 'Region',
    'description': 'Where the connection goes.',
    'default': 'na',
    'enum': [['na', 'North America'], ['eu', 'Europe']],
}


def regioned(region=None):
    """A form of the regioned type: its key and, when given, its own ``region`` field."""
    service = keyed()
    if region is not None:
        service['credentials']['properties'].append('thing.region')
        service['propertyDefinitions']['thing.region'] = region
    return service


def test_a_form_of_a_type_with_regions_offers_its_region(tmp_path):
    root = write_tree(
        tmp_path,
        {
            'core/services.credentials.json': central({'thing': REGIONED}, GENERIC_KEY),
            'a_node/services.json': regioned(REGION),
        },
    )

    assert rules(root) == []


def test_a_form_that_drops_its_types_region_is_refused(tmp_path):
    root = write_tree(
        tmp_path,
        {
            'core/services.credentials.json': central({'thing': REGIONED}, GENERIC_KEY),
            'a_node/services.json': regioned(),
        },
    )

    assert rules(root) == ['missing-field']


def test_a_region_whose_choices_or_default_differ_from_the_types_regions_is_refused(tmp_path):
    root = write_tree(
        tmp_path,
        {
            'core/services.credentials.json': central({'thing': REGIONED}, GENERIC_KEY),
            'a_node/services.json': regioned(dict(REGION, default='eu')),
        },
    )

    assert rules(root) == ['shared-field']


def test_a_region_on_a_type_with_no_regions_is_refused(tmp_path):
    root = write_tree(
        tmp_path,
        {
            'core/services.credentials.json': central({'thing': THING}, GENERIC_KEY),
            'a_node/services.json': regioned(REGION),
        },
    )

    assert rules(root) == ['extra-field']


# =============================================================================
# The secret flag, with or without the central file
# =============================================================================


def test_a_field_the_committed_list_holds_secret_must_say_so(tmp_path):
    """No central file here: the committed list alone says the key is secret."""
    root = write_tree(tmp_path, {'a_node/services.json': keyed(type='string', title='Key', secret=False)})

    assert rules(root, secrets={'thing': ['apikey']}) == ['secret']


def test_a_secret_field_dropped_through_a_base_is_seen(tmp_path):
    """The field is resolved: a base that carries the flag does not hide an override that drops it."""
    service = keyed(base='thing.plain', secret=False)
    service['propertyDefinitions']['thing.plain'] = {'type': 'string', 'title': 'Key', 'secret': True}
    root = write_tree(tmp_path, {'a_node/services.json': service})

    assert rules(root, secrets={'thing': ['apikey']}) == ['secret']


def _with_ca(name='caCertificate', **field):
    """A right form with one more field, ``thing.<name>``, defined as ``field``."""
    service = form(properties=['thing.key', f'thing.{name}'])
    service['propertyDefinitions'][f'thing.{name}'] = field
    return service


@pytest.mark.parametrize('name', ['caCertificate', 'sslrootcert', 'serverCa'])
def test_a_ca_field_marked_ca_on_plain_text_is_right(tmp_path, name):
    """The marker the server finds a CA field by, on a text field, whatever the field is called."""
    service = _with_ca(name, type='string', title='CA', format='textarea', role='ca')
    root = write_tree(tmp_path, {'a_node/services.json': service})

    assert rules(root) == []


@pytest.mark.parametrize('name', ['caCertificate', 'sslrootcert'])
def test_a_ca_field_without_the_marker_is_refused(tmp_path, name):
    """The server's 64 KB and PEM check finds a CA field by the marker: one left unmarked would go unchecked."""
    root = write_tree(tmp_path, {'a_node/services.json': _with_ca(name, type='string', title='CA', format='textarea')})

    assert rules(root) == ['ca-role']


@pytest.mark.parametrize(
    'field',
    [
        {'type': 'string', 'title': 'CA', 'role': 'ca', 'secret': True},
        {'type': 'array', 'title': 'CA', 'role': 'ca'},
        {'type': 'string', 'title': 'CA', 'role': 'client'},
    ],
    ids=['secret', 'not text', 'another role'],
)
def test_the_marker_is_ca_and_sits_only_on_plain_text(tmp_path, field):
    root = write_tree(tmp_path, {'a_node/services.json': _with_ca('caCertificate', **field)})

    assert rules(root) == ['ca-role']


def test_a_secret_flag_the_central_file_would_lend_does_not_count(tmp_path):
    """
    A flag lent by the central file's definition of the same name is not the form's own.

    While that file is there, a local definition is laid over its one of the same name, so the flag
    looks kept; the form is judged as it stands once that file is gone.
    """
    root = write_tree(
        tmp_path,
        {
            'core/services.credentials.json': central(
                {'thing': dict(THING, properties=['thing.apikey'])},
                {'thing.apikey': {'type': 'string', 'title': 'Key', 'secret': True}},
            ),
            'a_node/services.json': keyed(type='string', title='Key'),
        },
    )

    assert rules(root, secrets={'thing': ['apikey']}) == ['secret', 'shared-field']


def test_the_lint_reads_the_committed_secret_list_by_default(tmp_path):
    """The shipped list holds an openai key, so an openai form without the flag is refused."""
    service = form(type='openai', properties=['openai.apikey'])
    service['propertyDefinitions'] = {'openai.apikey': {'type': 'string', 'title': 'API key'}}
    root = write_tree(tmp_path, {'a_node/services.json': service})

    assert sorted(finding.rule for finding in LINT.lint(root)) == ['secret']


def test_the_committed_secret_list_stands_alone_and_covers_every_secret_a_form_declares():
    """
    The central file is gone, so the committed list is the only record of which fields are secret.

    Every type it names is one a node's form declares, so it names no type that has no form. Every field a
    form declares secret, at the top level or in a credential mode, is in it by its short name. It may hold
    a field no form offers: one no person enters, which a form may leave out.
    """
    parsed = LINT.parse_all(ROOT)
    assert LINT.CENTRAL not in parsed
    shared = LINT.global_definitions(parsed, with_central=False)
    declared: dict = {}
    for service in parsed.values():
        block = service.get('credentials')
        if isinstance(block, dict) and isinstance(block.get('properties'), list):
            fields = LINT.resolve_form(block['properties'], LINT._definitions(service), shared)
            secret = {
                field['name'] for field, _mode in LINT.every_field(fields.values()) if field.get('secret') is True
            }
            declared.setdefault(block['type'], set()).update(secret)
    listed = LINT.load_secrets()

    assert sorted(set(listed) - set(declared)) == []
    assert {kind: sorted(names - set(listed.get(kind, []))) for kind, names in declared.items()} == {
        kind: [] for kind in declared
    }


# =============================================================================
# The rule the cut is held on
# =============================================================================


def test_a_base_only_the_central_file_defines_is_reported(tmp_path):
    root = write_tree(
        tmp_path,
        {
            'core/services.credentials.json': REMOVED,
            'core/services.common.vector.json': SURVIVES,
            'db_postgres/services.json': {
                'protocol': 'postgresdb://',
                'propertyDefinitions': {'postgres.host': {'base': 'database.host'}},
                'properties': ['type', 'postgres.host'],
            },
        },
    )

    assert named(root) == ['database.host']


def test_a_bare_string_only_the_central_file_defines_is_reported_too(tmp_path):
    """Not only a base: a bare string in a properties list is the same reference."""
    root = write_tree(
        tmp_path,
        {
            'core/services.credentials.json': REMOVED,
            'store_postgres/services.json': {'protocol': 'pgvector://', 'properties': ['type', 'database.host']},
        },
    )

    assert named(root) == ['database.host']


def test_a_name_nothing_defines_at_all_is_reported(tmp_path):
    root = write_tree(tmp_path, {'a_node/services.json': {'protocol': 'x://', 'properties': ['nobody.wrote.this']}})

    assert named(root) == ['nobody.wrote.this']


def test_a_name_a_surviving_file_or_the_file_itself_defines_is_not_reported(tmp_path):
    root = write_tree(
        tmp_path,
        {
            'core/services.credentials.json': REMOVED,
            'core/services.common.vector.json': SURVIVES,
            'a_node/services.json': {
                'protocol': 'x://',
                'propertyDefinitions': {'a.own': {'type': 'string'}},
                'properties': ['vector.host', 'a.own', {'base': 'a.own', 'title': 'Its own'}],
            },
        },
    )

    assert named(root) == []


def test_the_name_the_engine_defines_is_free_to_a_service_file_and_to_nothing_else(tmp_path):
    """The engine makes "type" from a file's protocol; a file with no protocol gets no such gift."""
    root = write_tree(
        tmp_path,
        {
            'a_node/services.json': {'protocol': 'x://', 'properties': ['type']},
            'core/services.common.other.json': {'properties': ['type']},
        },
    )

    assert named(root) == ['type']


def test_a_name_inside_an_array_item_a_selector_branch_or_the_block_is_reached(tmp_path):
    """A specifier nests, so the whole file is walked rather than the places a node usually puts them."""
    root = write_tree(
        tmp_path,
        {
            'core/services.credentials.json': REMOVED,
            'a_node/services.json': {
                'protocol': 'x://',
                'credentials': {
                    'type': 'thing',
                    'label': 'A Thing',
                    'description': 'The thing.',
                    'properties': ['database.host'],
                },
                'properties': [
                    {'name': 'list', 'type': 'array', 'item': 'database.host'},
                    {
                        'name': 'pick',
                        'type': 'string',
                        'enum': {'one': {'title': 'One', 'properties': [{'base': 'database.host'}]}},
                    },
                ],
            },
        },
    )

    assert named(root) == ['database.host'] * 3


def test_the_walk_takes_a_bare_string_a_base_a_nested_property_and_an_array_item(tmp_path):
    collected = []
    LINT.names_named(
        {
            'title': 'not a property',
            'properties': ['a', {'base': 'b'}, {'name': 'inline', 'type': 'string'}],
            'propertyDefinitions': {'c': {'properties': ['d'], 'item': 'e'}},
        },
        '',
        collected,
    )

    assert sorted(name for name, _where in collected) == ['a', 'b', 'd', 'e']


# =============================================================================
# The file that is going away
# =============================================================================


def test_the_lint_runs_once_the_central_file_is_gone(tmp_path):
    """The same command before and after the cut: what reads that file is skipped, the rest still runs."""
    root = write_tree(
        tmp_path,
        {
            'a_node/services.json': form(),
            'b_node/services.json': {'protocol': 'y://', 'properties': ['type', 'database.host']},
        },
    )

    assert rules(root) == ['unresolved-property']


def test_a_service_file_that_does_not_parse_is_reported_and_stops_nothing(tmp_path):
    root = write_tree(tmp_path, {'a_node/services.json': '{ "protocol": "x://",, }', 'b_node/services.json': form()})

    assert rules(root) == ['parses']


# =============================================================================
# The catalog itself
# =============================================================================


def test_no_service_file_holds_a_block_that_only_names_its_type():
    """Every credentials block in the tree carries its form: none is a reference to a type declared elsewhere."""
    parsed = LINT.parse_all(ROOT)
    bare = sorted(
        name
        for name, service in parsed.items()
        if isinstance(service.get('credentials'), dict) and 'properties' not in service['credentials']
    )

    assert bare == []
    assert any(isinstance(service.get('credentials'), dict) for service in parsed.values()), 'no form was found'


def test_every_catalog_form_passes_the_lint():
    """What the gate is for: the whole nodes directory, as it is on this branch."""
    found = LINT.lint(ROOT)

    assert not found, '\n'.join(f'  {finding}' for finding in found)


# =============================================================================
# No field declares a variable
# =============================================================================


def test_a_field_that_declares_a_variable_is_refused_wherever_it_sits(tmp_path):
    """An "env" on a field, at the top, in a definition or inside a branch, is reported with where and which."""
    service = form()
    service['propertyDefinitions']['thing.key']['env'] = 'ROCKETRIDE_THING_KEY'
    service['propertyDefinitions']['thing.mode'] = {
        'type': 'string',
        'enum': {'cloud': {'properties': [{'name': 'token', 'type': 'string', 'env': 'ROCKETRIDE_THING_TOKEN'}]}},
    }
    root = write_tree(tmp_path, {'a_node/services.json': service})

    found = [finding for finding in LINT.lint(root, secrets={}) if finding.rule == 'env-variable']

    assert [(finding.file, finding.detail.split(' declares ')[0]) for finding in found] == [
        ('a_node/services.json', 'propertyDefinitions.thing.key'),
        ('a_node/services.json', 'propertyDefinitions.thing.mode.enum.cloud.properties[0]'),
    ]
    assert 'ROCKETRIDE_THING_KEY' in found[0].detail and "the node's connection" in found[0].detail


def test_a_member_named_env_that_holds_no_variable_name_is_not_a_declaration(tmp_path):
    """A default holding an environment map (an MCP server's, say) is a value, not a variable declaration."""
    service = form()
    service['propertyDefinitions']['thing.servers'] = {'type': 'object', 'default': {'env': {'PATH': '/usr/bin'}}}
    root = write_tree(tmp_path, {'a_node/services.json': service})

    assert [finding for finding in LINT.lint(root, secrets={}) if finding.rule == 'env-variable'] == []


def test_a_default_whose_value_names_env_is_not_a_declaration(tmp_path):
    """A default is the node's value, not field metadata: {"env": "production"} in it is a subprocess environment."""
    service = form()
    service['propertyDefinitions']['thing.environment'] = {'type': 'object', 'default': {'env': 'production'}}
    root = write_tree(tmp_path, {'a_node/services.json': service})

    assert [finding for finding in LINT.lint(root, secrets={}) if finding.rule == 'env-variable'] == []


def test_a_selector_branch_named_default_is_still_searched(tmp_path):
    """Skipping a field's default value must not skip a selector branch that happens to be called "default"."""
    service = form()
    service['propertyDefinitions']['thing.mode'] = {
        'type': 'string',
        'enum': {'default': {'properties': [{'name': 'token', 'type': 'string', 'env': 'ROCKETRIDE_THING_TOKEN'}]}},
    }
    root = write_tree(tmp_path, {'a_node/services.json': service})

    found = [finding for finding in LINT.lint(root, secrets={}) if finding.rule == 'env-variable']

    assert [finding.detail.split(' declares ')[0] for finding in found] == [
        'propertyDefinitions.thing.mode.enum.default.properties[0]'
    ]


def test_a_property_definition_named_default_is_still_searched(tmp_path):
    """A definition's name is a key of propertyDefinitions, not a field's default value: one called "default" is read."""
    service = form()
    service['propertyDefinitions']['default'] = {'type': 'string', 'env': 'ROCKETRIDE_THING_TOKEN'}
    root = write_tree(tmp_path, {'a_node/services.json': service})

    found = [finding for finding in LINT.lint(root, secrets={}) if finding.rule == 'env-variable']

    assert [finding.detail.split(' declares ')[0] for finding in found] == ['propertyDefinitions.default']


def test_the_finding_says_where_a_secret_goes_with_and_without_a_connection(tmp_path):
    """A node with no credentials block has no connection: the finding names a secret setting too."""
    service = form()
    service['propertyDefinitions']['thing.key']['env'] = 'ROCKETRIDE_THING_KEY'
    root = write_tree(tmp_path, {'a_node/services.json': service})

    [found] = [finding for finding in LINT.lint(root, secrets={}) if finding.rule == 'env-variable']

    assert "the node's connection" in found.detail and '"secret": true' in found.detail


def test_no_service_file_in_the_tree_declares_a_variable():
    """Before: 59 declarations in 31 files. Nothing fills a ${ROCKETRIDE_...}, so no field offers one."""
    found = sorted(
        f'{finding.file}: {finding.detail.split(" declares ")[0]}'
        for finding in LINT.env_declarations(LINT.parse_all(ROOT))
    )

    assert found == []


# =============================================================================
# An array's item the engine never resolves
# =============================================================================


def _listing(item_key, item):
    """A service file with one array field whose item is written under ``item_key``."""
    return {
        'title': 'A node',
        'protocol': 'thing://',
        'propertyDefinitions': {
            'thing.module': {'type': 'string', 'title': 'Module'},
            'thing.modules': {'type': 'array', 'title': 'Modules', item_key: item},
        },
        'properties': ['type', 'thing.modules'],
    }


def test_an_item_that_names_its_properties_under_items_is_reported(tmp_path):
    """Before: tool_python's allowedModules took [5]: the names stayed names, so no element was checked."""
    root = write_tree(
        tmp_path, {'thing/services.json': _listing('items', {'type': 'object', 'properties': ['thing.module']})}
    )

    [found] = [finding for finding in LINT.lint(root, secrets={}) if finding.rule == 'items-unresolved']
    assert found.file == 'thing/services.json'
    assert found.detail.startswith('thing.modules names its item') and '"item": {"name": "entry"' in found.detail


def test_an_item_written_item_or_an_inline_scalar_under_items_is_not_reported(tmp_path):
    root = write_tree(
        tmp_path,
        {
            'one/services.json': _listing('item', {'name': 'entry', 'properties': ['thing.module']}),
            'two/services.json': _listing('items', {'type': 'string'}),
            # A default is a value the node receives, not a field: a JSON Schema in it is the application's own
            'three/services.json': {
                'title': 'A node',
                'protocol': 'three://',
                'propertyDefinitions': {
                    'three.schema': {'type': 'object', 'default': {'items': {'properties': ['a']}}},
                },
                'properties': ['type', 'three.schema'],
            },
        },
    )

    assert [finding for finding in LINT.lint(root, secrets={}) if finding.rule == 'items-unresolved'] == []


def _selector(branches):
    """A service file with one selector whose enum map holds the given branches."""
    return {
        'title': 'A node',
        'protocol': 'pick://',
        'propertyDefinitions': {
            'pick.module': {'type': 'string', 'title': 'Module'},
            'pick.profile': {'type': 'string', 'title': 'Profile', 'enum': branches},
        },
        'properties': ['type', 'pick.profile'],
    }


_UNRESOLVED_FIELD = {'name': 'modules', 'type': 'array', 'items': {'type': 'object', 'properties': ['pick.module']}}


def test_a_selector_branch_named_items_is_a_branch_not_an_array_item(tmp_path):
    """Before: the enum map's "items" branch was read as the map's own array item, and reported."""
    root = write_tree(
        tmp_path, {'pick/services.json': _selector({'items': {'title': 'Items', 'properties': ['pick.module']}})}
    )

    assert [finding for finding in LINT.lint(root, secrets={}) if finding.rule == 'items-unresolved'] == []


def test_a_branch_or_definition_named_default_is_still_walked(tmp_path):
    """Before: a key "default" was skipped as a field's value even where it named a branch or a definition."""
    listing = _listing('items', {'type': 'object', 'properties': ['thing.module']})
    listing['propertyDefinitions']['default'] = listing['propertyDefinitions'].pop('thing.modules')
    root = write_tree(
        tmp_path,
        {
            'pick/services.json': _selector({'default': {'title': 'Default', 'properties': [_UNRESOLVED_FIELD]}}),
            'thing/services.json': listing,
        },
    )

    found = sorted(
        (finding.file, finding.detail.split(' names')[0])
        for finding in LINT.lint(root, secrets={})
        if finding.rule == 'items-unresolved'
    )
    assert found == [
        ('pick/services.json', 'pick.profile.enum.default.properties[0]'),
        ('thing/services.json', 'default'),
    ]


def test_no_service_file_in_the_tree_leaves_an_item_unresolved():
    """Before: 11 fields in 5 files (5 arrays nodes use, 6 unused definitions in core)."""
    assert LINT.unresolved_items(LINT.parse_all(ROOT)) == []
