# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The tools allowlist, the gates and the integer options, parsed at pipeline start.

The read-only gate, the allowlist, the GraphQL mutation gate and the rate-limit
retry policy are the node's configuration: the control reads them when it
starts and no call can widen them. The default repository and the GraphQL
response cap are each call's own settings.
"""

import json
import re
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocketlib.config import ConfigError

from ._fake_github import connected
from ._stubs import conn_config, flat_config, scoped_stubs

ALLOWED = ['graphql', 'repo_tree', 'label_list']


def _begin(cfg):
    """Begin a control on the stored config ``cfg`` (a PAT node on its connection) and return one call's options.

    The gates, the allowlist and the retry policy are the control's; a call with no
    params of its own reads the stored default repository and response cap.
    """
    with scoped_stubs(cfg):
        from tool_github.IGlobal import IGlobal
        from tool_github.IInstance import IInstance

        glb = IGlobal()
        glb.glb = types.SimpleNamespace(logicalType='rocketride.tool_github', connConfig=conn_config())
        with connected(IGlobal):
            glb.beginGlobal()
        inst = IInstance()
        inst.IGlobal = glb
        return inst._options()


def _published(tools):
    with scoped_stubs():
        from tool_github.IInstance import IInstance, tool_names

        inst = IInstance()
        # The allowlist, as the call gathers it from its control
        inst._call_options = SimpleNamespace(tools=frozenset(tools))
        return set(inst._collect_tool_methods()), tool_names()


def test_allowlist_registers_only_the_named_tools():
    published, _ = _published(ALLOWED)
    assert published == set(ALLOWED)


def test_empty_allowlist_registers_every_tool():
    published, names = _published([])
    assert published == names
    assert {'graphql', 'repo_tree', 'file_get', 'issue_create', 'commit_get'} <= names
    assert '_collect_tool_methods' not in names
    assert len(names) > 40


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        (ALLOWED, frozenset(ALLOWED)),
        (['graphql', 'graphql'], frozenset({'graphql'})),
        ([], frozenset()),
        (None, frozenset()),
    ],
    ids=['list', 'duplicates', 'empty-list', 'none'],
)
def test_begin_global_reads_the_allowlist(raw, expected):
    assert _begin({'tools': raw}).tools == expected


@pytest.mark.parametrize('raw', [[' '], ['', '  ']], ids=['blank-item', 'blank-items'])
def test_an_allowlist_of_blank_entries_is_a_schema_error(raw):
    """The schema types the entries as the known names; a blank is not one of them."""
    with pytest.raises(ConfigError, match='"tools\\[\\d\\]" must be one of'):
        _begin({'tools': raw})


def test_absent_allowlist_means_every_tool():
    assert _begin({}).tools == frozenset()


def test_unknown_allowlist_name_fails_at_start_naming_it():
    """The schema's item enum refuses a name it does not list, naming the entry, never the value."""
    with pytest.raises(ConfigError) as error:
        _begin({'tools': ['graphql', 'repo_trees', 'delete_everything']})
    message = str(error.value)
    assert '"tools[1]" must be one of' in message
    assert '"tools[2]" must be one of' in message
    # rocketlib names the options, never the rejected value (a secret in the wrong field must not print)
    assert 'repo_trees' not in message
    assert 'delete_everything' not in message


def test_validate_tool_names_names_the_unknown_tools_and_the_valid_names():
    """The node-side check behind the schema enum keeps its teaching message."""
    with scoped_stubs():
        from tool_github.IInstance import validate_tool_names

        with pytest.raises(ValueError) as error:
            validate_tool_names(frozenset({'graphql', 'repo_trees', 'delete_everything'}))
    message = str(error.value)
    assert 'unknown tool name(s) in tools: delete_everything, repo_trees.' in message
    valid = message.split('Valid names: ', 1)[1].split(', ')
    assert valid == sorted(valid)
    assert {'graphql', 'repo_tree', 'label_list', 'file_get'} <= set(valid)
    assert 'repo_trees' not in valid


@pytest.mark.parametrize('raw', [5, {'graphql': True}, ['graphql', 7]])
def test_allowlist_of_the_wrong_shape_fails_at_start(raw):
    with pytest.raises(ConfigError, match='tools'):
        _begin({'tools': raw})


def test_integer_options_default():
    options = _begin({})
    assert options.graphql_max_bytes == 4 * 1024 * 1024
    assert options.retry_policy.budget_seconds == 60
    assert options.retry_policy.max_retries == 3
    assert options.retry_policy.sleep is None


def test_unset_integer_options_mean_the_default():
    """None is "unset" in the stored tree, so the declared default applies."""
    options = _begin({'graphqlMaxResponseBytes': None, 'rateLimitBudgetSeconds': None, 'rateLimitMaxRetries': None})
    assert (options.graphql_max_bytes, options.retry_policy.budget_seconds, options.retry_policy.max_retries) == (
        4194304,
        60,
        3,
    )


def test_integer_options_are_read_as_stored():
    options = _begin({'rateLimitBudgetSeconds': 30, 'rateLimitMaxRetries': 0, 'graphqlMaxResponseBytes': 2048})
    assert options.retry_policy.budget_seconds == 30
    assert options.retry_policy.max_retries == 0
    assert options.graphql_max_bytes == 2048


@pytest.mark.parametrize(
    ('key', 'value'),
    [
        ('rateLimitBudgetSeconds', -1),
        ('rateLimitBudgetSeconds', 601),
        ('rateLimitBudgetSeconds', 'soon'),
        ('rateLimitBudgetSeconds', 1.5),
        ('rateLimitMaxRetries', 11),
        ('rateLimitMaxRetries', True),
        ('rateLimitMaxRetries', '\u00b2'),
        ('graphqlMaxResponseBytes', 512),
        ('graphqlMaxResponseBytes', 200 * 1024 * 1024),
    ],
)
def test_out_of_range_integer_options_fail_at_start_naming_the_field(key, value):
    """The schema's type and range checks replace the node's own: the resolver names the leaf."""
    with pytest.raises(ConfigError, match=f'"{key}"'):
        _begin({key: value})


def test_graphql_mutations_are_off_by_default():
    assert _begin({}).graphql_allow_mutations is False


@pytest.mark.parametrize(('raw', 'expected'), [(True, True), (False, False), (None, False)])
def test_graphql_allow_mutations_reads_the_stored_boolean(raw, expected):
    assert _begin({'graphqlAllowMutations': raw}).graphql_allow_mutations is expected


@pytest.mark.parametrize('raw', ['yes', 1, 0, 'on', [True], 'true'])
def test_a_bad_graphql_allow_mutations_fails_at_start_naming_the_field(raw):
    """The leaf is a boolean; the resolver refuses every other spelling."""
    with pytest.raises(ConfigError, match='"graphqlAllowMutations" expects boolean'):
        _begin({'graphqlAllowMutations': raw})


#: The options that widen what a call may do with the credential: the control's configuration.
CONTROL_OPTIONS = ('readOnly', 'tools', 'graphqlAllowMutations', 'rateLimitBudgetSeconds', 'rateLimitMaxRetries')

#: The options a call sets for itself: neither widens what it may do with the credential.
CALL_OPTIONS = ('defaultRepo', 'graphqlMaxResponseBytes')


def _control(cfg=None, *, view=None):
    """A control begun on the stored config ``cfg``, or on ``view`` as the configuration it reads, as it stands."""
    from tool_github.IGlobal import IGlobal

    glb = IGlobal()
    glb.glb = types.SimpleNamespace(logicalType='rocketride.tool_github', connConfig=conn_config())
    if view is not None:
        glb._config_restricted = view
    with connected(IGlobal):
        glb.beginGlobal()
    return glb


def test_the_control_config_serves_the_gates_and_refuses_the_call_options():
    """The gates, the allowlist and the retry policy are the control's; the default repository and the cap are a call's."""
    with scoped_stubs():
        glb = _control()
        for key in CONTROL_OPTIONS:
            assert key in glb.config
            getattr(glb.config, key)
        for key in CALL_OPTIONS:
            with pytest.raises(ConfigError):
                getattr(glb.config, key)


@pytest.mark.parametrize(
    ('stored', 'expected'),
    [
        # Absent and None take the schema's defaults: writes allowed, mutations off, every tool
        ({}, (False, False, frozenset())),
        ({'readOnly': None, 'graphqlAllowMutations': None, 'tools': None}, (False, False, frozenset())),
        ({'readOnly': False, 'graphqlAllowMutations': False}, (False, False, frozenset())),
        ({'readOnly': True, 'graphqlAllowMutations': True}, (True, True, frozenset())),
    ],
    ids=['absent', 'none', 'false', 'true'],
)
def test_each_gate_reads_through_the_resolved_view(stored, expected):
    """``(read_only, graphql_allow_mutations, tools)`` as a control starts with them, from its stored config."""
    with scoped_stubs(stored):
        glb = _control()
    assert (glb.read_only, glb.graphql_allow_mutations, glb.tools) == expected


def test_the_control_reads_the_gates_the_allowlist_and_the_retry_policy():
    cfg = {
        'readOnly': False,
        'tools': ALLOWED,
        'graphqlAllowMutations': True,
        'rateLimitBudgetSeconds': 30,
        'rateLimitMaxRetries': 1,
    }
    with scoped_stubs(cfg):
        glb = _control()
    assert (glb.read_only, glb.tools, glb.graphql_allow_mutations) == (False, frozenset(ALLOWED), True)
    assert (glb.retry_policy.budget_seconds, glb.retry_policy.max_retries) == (30, 1)


def test_a_call_cannot_widen_the_controls_gates_allowlist_or_retries():
    """A call whose settings say otherwise, the old parameters among them, keeps the control's options."""
    widening = {
        'readOnly': False,
        'tools': [],
        'graphqlAllowMutations': True,
        'rateLimitBudgetSeconds': 600,
        'rateLimitMaxRetries': 10,
        'defaultRepo': 'acme/api',
    }
    with scoped_stubs({'readOnly': True, 'tools': ['graphql'], 'rateLimitBudgetSeconds': 0, 'rateLimitMaxRetries': 0}):
        from tool_github.IInstance import IInstance

        glb = _control()
        call = type('Call', (IInstance,), {'settings': property(lambda self: flat_config(widening))})()
        call.IGlobal = glb
        options = call._options()
        published = set(call._collect_tool_methods())
        with pytest.raises(ValueError, match='read-only mode'):
            call._require_write()

    assert (options.read_only, options.tools, options.graphql_allow_mutations) == (True, frozenset({'graphql'}), False)
    assert (options.retry_policy.budget_seconds, options.retry_policy.max_retries) == (0, 0)
    assert published == {'graphql'}
    # The call's own setting is still its own
    assert options.default_repo == 'acme/api'


#: The control options a configuration may leave absent or None.
_GATES_AND_RETRIES = ('readOnly', 'graphqlAllowMutations', 'rateLimitBudgetSeconds', 'rateLimitMaxRetries')


def _view(stored, *, absent=()):
    """The configuration as it stands, past the schema: ``stored`` over the defaults, without the ``absent`` keys."""
    view = flat_config(stored)
    for key in absent:
        del view._values[key]
    return view


@pytest.mark.parametrize(
    ('stored', 'absent'),
    [({}, _GATES_AND_RETRIES), (dict.fromkeys(_GATES_AND_RETRIES), ())],
    ids=['absent', 'none'],
)
def test_absent_or_none_gates_keep_writes_and_mutations_off(stored, absent):
    """Unless the configuration says false, read-only mode stays on; unless it says true, mutations stay off."""
    with scoped_stubs():
        glb = _control(view=_view(stored, absent=absent))
    assert (glb.read_only, glb.graphql_allow_mutations) == (True, False)
    # The retry policy takes its schema defaults
    assert (glb.retry_policy.budget_seconds, glb.retry_policy.max_retries) == (60, 3)


@pytest.mark.parametrize(('raw', 'read_only'), [('no', True), (0, True), (False, False)])
def test_only_an_explicit_false_turns_read_only_mode_off(raw, read_only):
    with scoped_stubs():
        assert _control(view=_view({'readOnly': raw})).read_only is read_only


@pytest.mark.parametrize(
    ('key', 'value'),
    [('rateLimitBudgetSeconds', 601), ('rateLimitMaxRetries', -1), ('rateLimitMaxRetries', True), ('tools', 'graphql')],
)
def test_a_control_option_the_node_refuses_fails_the_start(key, value):
    """Past the schema (a view as it stands), the node's own checks stop the control, naming the setting."""
    with scoped_stubs():
        with pytest.raises(ValueError, match=key):
            _control(view=_view({key: value}))


def test_an_allowlist_naming_an_unknown_tool_fails_the_start():
    """Past the schema's enum, the node's own check stops the control."""
    with scoped_stubs():
        with pytest.raises(ValueError, match='unknown tool name'):
            _control(view=_view({'tools': ['graphql', 'repo_trees']}))


def test_services_json_offers_exactly_the_registered_tools_as_choices():
    # The canvas renders the allowlist as checkboxes from this list, so it must not drift.
    with scoped_stubs():
        from tool_github.IInstance import tool_names

        registered = tool_names()
    text = (Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_github' / 'services.json').read_text(
        encoding='utf-8'
    )
    services = json.loads('\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('//')))
    field = services['propertyDefinitions']['github.tools']
    choices = field['items']['enum']
    assert field['uniqueItems'] is True and field['default'] == []
    assert 'ui' not in field  # the same select the canvas draws for tool_pipedrive's tool groups
    values = [value for value, _label in choices]
    assert len(values) == len(set(values))
    assert set(values) == registered
    for value, label in choices:
        assert value in label and label.split(':')[0].strip()


def test_readme_tool_tables_list_exactly_the_registered_tools():
    readme_path = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_github' / 'README.md'
    readme = readme_path.read_text(encoding='utf-8')
    section = readme.split('\n## As a tool\n', 1)[1].split('\n## Configuration\n', 1)[0]
    documented = re.findall(r'^\| `([a-z_]+)` +\|', section, re.M)
    _, registered = _published([])
    assert len(documented) == len(set(documented)), 'a tool is listed twice'
    assert set(documented) == registered
