# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The node's gates, path whitelist and sink settings are its configuration, never a call's.

Each widens what a call may do in the caller's ``.node-storage`` folder (turn
on delete, reach paths the whitelist keeps out, write under another
directory, replace files, hand out a signed download URL, keep that URL alive
longer), so ``IGlobal`` reads every one from the control's configuration when
it starts and every call of ``IInstance`` reads the control's policy. These go
through the node's real ``IGlobal`` and ``IInstance`` over the engine-resolved
schema; only the files door is a double.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from rocketlib.config import ConfigError
from test.framework.controls import assert_params, bind_call, resolved_config

from nodes.tool_filesystem.IGlobal import IGlobal
from nodes.tool_filesystem.IInstance import IInstance
from nodes.tool_filesystem.policy import OnConflict

#: The tool definition's settings, every one the node's configuration.
TOOL_SETTINGS = ('allowRead', 'allowWrite', 'allowList', 'allowMkdir', 'allowStat', 'allowDelete', 'pathWhitelist')

#: The sink definition's settings, every one the node's configuration.
SINK_SETTINGS = ('targetDir', 'onConflict', 'emitUrl', 'urlExpiresIn', 'pathWhitelist')

#: The tool switches, each on only when the configuration holds exactly true.
SWITCHES = ('allowRead', 'allowWrite', 'allowList', 'allowMkdir', 'allowStat', 'allowDelete')


def control_for(logical_type, config=None):
    """A control of ``logical_type`` started on ``config`` (the stored tree), resolved through the engine's schema."""
    control = IGlobal()
    control.glb = SimpleNamespace(connConfig=dict(config or {}), logicalType=logical_type, id='fs_1')
    control.beginGlobal()
    return control


def control_over(view):
    """A control started on a configuration view the test supplies as it stands (no schema defaults fill it)."""
    control = IGlobal()
    control._config_restricted = view
    control.beginGlobal()
    return control


def call_of(control, params=None):
    """One call of ``control``, with ``params`` as the call's own parameters and a files double as its door."""
    instance = type('IInstanceUnderTest', (IInstance,), {'files': None})()
    instance.files = MagicMock()
    instance.files.stat = MagicMock(return_value={'exists': False})
    instance.files.get_url = MagicMock(return_value='https://x/signed')
    if params is None:
        # A call with no parameters of its own: bound to the control alone
        instance.IGlobal = control
        return instance
    return bind_call(instance, control, params)


# -- the definitions -----------------------------------------------------------


@pytest.mark.parametrize('logical_type', ['rocketride.tool_filesystem', 'rocketride.filestore'])
def test_no_setting_is_a_call_parameter(logical_type):
    """Neither definition flags a parameter, so no pipeline can hand one to its callers."""
    assert_params(logical_type, [])


@pytest.mark.parametrize(
    'logical_type,keys',
    [('rocketride.tool_filesystem', TOOL_SETTINGS), ('rocketride.filestore', SINK_SETTINGS)],
)
def test_a_call_cannot_send_a_setting(logical_type, keys):
    """The engine refuses each setting as a call's parameter: it is no longer one."""
    for key in keys:
        value = [] if key == 'pathWhitelist' else True
        with pytest.raises(ConfigError):
            resolved_config(logical_type).overlay({key: value})


# -- the tool: gates and whitelist from the configuration ------------------------


def test_the_tool_reads_its_gates_and_whitelist_from_the_configuration():
    control = control_for(
        'rocketride.tool_filesystem',
        {'allowDelete': True, 'allowWrite': False, 'pathWhitelist': [{'whitelistPattern': '^docs/'}]},
    )
    policy = control.policy
    assert (policy.allow_read, policy.allow_write, policy.allow_delete) == (True, False, True)
    assert (policy.allow_list, policy.allow_mkdir, policy.allow_stat) == (True, True, True)
    assert [pattern.pattern for pattern in policy.path_patterns] == ['^docs/']


def test_the_tools_schema_defaults_leave_delete_off_and_every_path_open():
    policy = control_for('rocketride.tool_filesystem').policy
    assert (policy.allow_read, policy.allow_write, policy.allow_delete) == (True, True, False)
    assert policy.path_patterns == ()


def test_a_call_cannot_turn_a_gate_on_or_widen_the_whitelist():
    """A call that sends the old parameters, or whose settings say otherwise, keeps the control's policy."""
    control = control_for(
        'rocketride.tool_filesystem', {'allowWrite': False, 'pathWhitelist': [{'whitelistPattern': '^docs/'}]}
    )
    widening = {'allowDelete': True, 'allowWrite': True, 'pathWhitelist': []}

    sent = call_of(control, widening)
    assert not sent._is_method_allowed('delete_file')
    assert not sent._is_method_allowed('write_file')
    with pytest.raises(ValueError, match='delete access is not enabled'):
        sent.delete_file({'path': 'docs/a.txt'})
    with pytest.raises(ValueError, match='write access is not enabled'):
        sent.write_file({'path': 'docs/a.txt', 'content': 'x'})
    with pytest.raises(ValueError, match='does not match any allowed path pattern'):
        sent.stat_file({'path': 'tool_gcs/secret.txt'})
    sent.files.delete.assert_not_called()
    sent.files.write.assert_not_called()

    # Settings already resolved with the widening values are not read either
    settled = call_of(control)
    settled._settings = {**widening, 'allowRead': True}
    assert not settled._is_method_allowed('delete_file')
    with pytest.raises(ValueError, match='does not match any allowed path pattern'):
        settled._check_path('anywhere/file.txt')
    settled._check_path('docs/file.txt')


#: Each switch's schema default: what a stored config that leaves it absent or None starts with
SWITCH_DEFAULTS = {
    'allowRead': True,
    'allowWrite': True,
    'allowList': True,
    'allowMkdir': True,
    'allowStat': True,
    'allowDelete': False,
}


@pytest.mark.parametrize('stored', ['absent', None, False, True], ids=['absent', 'none', 'false', 'true'])
@pytest.mark.parametrize('switch', sorted(SWITCH_DEFAULTS))
def test_a_switch_reads_through_the_resolved_view(switch, stored):
    """As a control starts: absent and None take the schema's default, false and true are read as written."""
    config = {} if stored == 'absent' else {switch: stored}
    policy = control_for('rocketride.tool_filesystem', config).policy
    expected = SWITCH_DEFAULTS[switch] if stored in ('absent', None) else stored
    assert getattr(policy, f'allow_{switch[5:].lower()}') is expected


@pytest.mark.parametrize('stored', [{}, {key: None for key in SWITCHES}, {key: 'yes' for key in SWITCHES}])
def test_a_switch_is_off_unless_the_configuration_holds_true(stored):
    """
    A view the schema did not fill (a direct caller's mapping): absent, None or anything but true keeps each gate off.

    A control's start reads the resolved view instead, where absent and None are the schema's default (above).
    """
    policy = control_over(stored).policy
    assert not any(getattr(policy, f'allow_{key[5:].lower()}') for key in SWITCHES)
    call = call_of(control_over(stored))
    assert not any(call._is_method_allowed(name) for name in ('read_file', 'write_file', 'delete_file'))


@pytest.mark.parametrize(
    'whitelist',
    [
        [{'whitelistPattern': '(secret[unclosed'}],
        [{'whitelistPattern': '^docs/'}, {'whitelistPattern': '*secret'}],
        ['^docs/'],
        [{'whitelistPattern': 7}],
        '^docs/',
    ],
)
def test_a_malformed_whitelist_fails_the_start(whitelist):
    """A whitelist the node cannot compile stops the control, naming the setting and never its value."""
    with pytest.raises(ValueError, match='pathWhitelist') as raised:
        control_over({'allowRead': True, 'pathWhitelist': whitelist})
    assert 'secret' not in str(raised.value) and '^docs/' not in str(raised.value)


def test_a_blank_whitelist_row_is_skipped():
    policy = control_over({'pathWhitelist': [{'whitelistPattern': '  '}, {'whitelistPattern': '^docs/'}]}).policy
    assert [pattern.pattern for pattern in policy.path_patterns] == ['^docs/']


# -- the sink: where and how it writes from the configuration ------------------------


def test_the_sink_reads_its_settings_from_the_configuration():
    control = control_for(
        'rocketride.filestore',
        {
            'targetDir': 'exports/',
            'onConflict': 'overwrite',
            'emitUrl': True,
            'urlExpiresIn': 60,
            'pathWhitelist': [{'whitelistPattern': '^exports/'}],
        },
    )
    policy = control.policy
    assert (policy.target_dir, policy.on_conflict, policy.emit_url, policy.url_expires_in) == (
        'exports/',
        OnConflict.OVERWRITE,
        True,
        60,
    )
    assert [pattern.pattern for pattern in policy.path_patterns] == ['^exports/']
    # The sink declares no write switch: writing is its job. It declares no tool gate either
    assert policy.allow_write is True
    assert not (policy.allow_read or policy.allow_delete)


def test_a_call_cannot_move_the_sink_replace_files_or_mint_a_longer_url():
    """A call that sends the old sink parameters writes where, and as, the control says."""
    control = control_for('rocketride.filestore', {'urlExpiresIn': 60})
    call = call_of(
        control, {'targetDir': 'tool_gcs/', 'onConflict': 'overwrite', 'emitUrl': True, 'urlExpiresIn': 3600}
    )
    call._settings = {'targetDir': 'tool_gcs/', 'onConflict': 'overwrite', 'emitUrl': True, 'urlExpiresIn': 3600}

    policy = call._policy()
    assert (policy.target_dir, policy.on_conflict, policy.emit_url, policy.url_expires_in) == (
        'output/',
        OnConflict.UNIQUE,
        False,
        60,
    )
    assert call._sink_target_path('report.txt') == 'output/report.txt'
    assert call._sink_ref('output/report.txt')['url'] is None
    call.files.get_url.assert_not_called()


def test_a_signed_url_lives_as_long_as_the_configuration_says():
    call = call_of(control_for('rocketride.filestore', {'emitUrl': True, 'urlExpiresIn': 60}), {'urlExpiresIn': 3600})
    assert call._sink_ref('output/report.txt')['url'] == 'https://x/signed'
    call.files.get_url.assert_called_once_with('output/report.txt', expires_in=60)


@pytest.mark.parametrize('stored', [{}, {'emitUrl': None, 'onConflict': None, 'targetDir': None, 'urlExpiresIn': None}])
def test_absent_sink_settings_take_the_safe_defaults(stored):
    """No URL, no replacing, the default directory; the lifetime is the schema's default."""
    policy = control_over(stored).policy
    assert (policy.target_dir, policy.on_conflict, policy.emit_url, policy.url_expires_in) == (
        'output/',
        OnConflict.UNIQUE,
        False,
        3600,
    )


def test_the_url_switch_is_on_only_for_exactly_true():
    assert control_over({'emitUrl': 'true'}).policy.emit_url is False
    assert control_over({'emitUrl': 1}).policy.emit_url is False


@pytest.mark.parametrize(
    'stored,setting',
    [
        ({'onConflict': 'clobber'}, 'onConflict'),
        ({'onConflict': 3}, 'onConflict'),
        ({'urlExpiresIn': 0}, 'urlExpiresIn'),
        ({'urlExpiresIn': 86400}, 'urlExpiresIn'),
        ({'urlExpiresIn': True}, 'urlExpiresIn'),
        ({'urlExpiresIn': '60'}, 'urlExpiresIn'),
        ({'targetDir': ['clobber']}, 'targetDir'),
    ],
)
def test_a_sink_value_the_node_refuses_fails_the_start(stored, setting):
    """The message names the setting, never the value it held."""
    with pytest.raises(ValueError, match=setting) as raised:
        control_over(stored)
    assert 'clobber' not in str(raised.value) and '86400' not in str(raised.value)


def test_the_tool_definition_never_writes_through_the_sink_without_its_write_switch():
    """The sink's write is on only under the sink's definition; under the tool's it follows allowWrite."""
    call = call_of(control_for('rocketride.tool_filesystem', {'allowWrite': False}))
    with pytest.raises(ValueError, match='write access is not enabled'):
        call._sink_write(b'd', 'report.txt')
    call.files.write.assert_not_called()


def test_the_source_definition_starts_without_parameters_in_conn_config():
    """The scan source renders with an empty filter connConfig; beginGlobal must not require parameters.path."""
    control = control_for('rocketride.filestore_source', {})
    assert control.policy.allow_write is False
    assert control.policy.allow_delete is False
