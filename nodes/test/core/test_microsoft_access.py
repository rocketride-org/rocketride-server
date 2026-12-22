# =============================================================================
# RocketRide Engine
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

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# core/ is a flat dir of engine-loaded modules (no __init__.py) and nodes/src is
# not on pytest's pythonpath, so import the module by adding its dir to sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'core'))
from microsoft_access import (  # noqa: E402
    CONTROL_ACCESS_REFUSED,
    EXCEL,
    ONEDRIVE,
    OUTLOOK_CALENDAR,
    OUTLOOK_MAIL,
    WORD,
    MicrosoftAccessError,
    missing_scopes,
    resolve_control_access,
    resolve_microsoft_access,
)


def test_default_tier_and_write():
    acc = resolve_microsoft_access({}, EXCEL)
    assert acc.tier == 'write'
    assert acc.scopes == ['Files.ReadWrite']
    assert acc.can_write


def test_readonly_blocks_write():
    acc = resolve_microsoft_access({'excelAccess': 'readonly'}, EXCEL)
    assert not acc.can_write
    with pytest.raises(MicrosoftAccessError, match='read-only'):
        acc.require_write('update_range')


def test_unknown_tier_fails_loud():
    with pytest.raises(MicrosoftAccessError):
        resolve_microsoft_access({'excelAccess': 'admin'}, EXCEL)


def test_gate_flag_default_off_and_non_bool_rejected():
    acc = resolve_microsoft_access({}, ONEDRIVE)
    with pytest.raises(MicrosoftAccessError, match='allowHardDelete'):
        acc.require_flag('allowHardDelete', 'permanently_delete')
    with pytest.raises(MicrosoftAccessError, match='boolean'):
        resolve_microsoft_access({'allowPublicSharing': 'true'}, ONEDRIVE)


def test_onedrive_write_tier_never_requires_directory_scope():
    # User.ReadBasic.All is requested at sign-in (widget/broker) for the invite
    # gate, but must never be REQUIRED here: personal accounts cannot grant
    # directory scopes, and requiring it would block their entire write tier.
    acc = resolve_microsoft_access({}, ONEDRIVE)
    assert acc.scopes == ['Files.ReadWrite']
    assert 'User.ReadBasic.All' not in acc.scopes
    assert resolve_microsoft_access({'onedriveAccess': 'readonly'}, ONEDRIVE).scopes == ['Files.Read']


def test_mail_tiers():
    scopes = resolve_microsoft_access({'outlookMailAccess': 'send'}, OUTLOOK_MAIL).scopes
    assert scopes == ['Mail.Read', 'Mail.Send']
    assert resolve_microsoft_access({}, OUTLOOK_MAIL).tier == 'modify'


def test_scope_supersets():
    # ReadWrite satisfies Read; .All satisfies non-.All;
    # ReadWrite.All satisfies everything in family
    assert missing_scopes({'Files.ReadWrite'}, ['Files.Read']) == []
    assert missing_scopes({'Mail.ReadWrite'}, ['Mail.Read']) == []
    assert missing_scopes({'Files.Read.All'}, ['Files.Read']) == []
    expected = ['Files.Read', 'Files.ReadWrite']
    assert missing_scopes({'Files.ReadWrite.All'}, expected) == []
    assert missing_scopes({'Mail.Read'}, ['Mail.Send']) == ['Mail.Send']
    # Family-wide ReadWrite.All never satisfies an action scope (Mail.Send is
    # a separate Graph grant), only the family's Read/ReadWrite scopes.
    assert missing_scopes({'Mail.ReadWrite.All'}, ['Mail.Send']) == ['Mail.Send']
    assert missing_scopes({'Mail.ReadWrite.All'}, ['Mail.Read', 'Mail.ReadWrite']) == []
    # Fail-open on unknown grant (empty set), mirroring google_access
    assert missing_scopes(set(), ['Mail.Send']) == []


def test_excel_readonly_tier_requests_files_readwrite():
    # Graph workbook endpoints accept only delegated Files.ReadWrite, even for
    # reads; readonly stays a node-side write gate, not a narrower scope.
    ro = resolve_microsoft_access({'excelAccess': 'readonly'}, EXCEL)
    assert ro.scopes == ['Files.ReadWrite']
    assert ro.can_write is False


# ==== The control's resolution: the start and the save-time check share it ====


@pytest.mark.parametrize(
    'config', [{}, {'outlookMailAccess': None}, {'outlookMailAccess': ''}, {'outlookMailAccess': '   '}]
)
def test_a_mapping_the_resolver_did_not_fill_with_no_tier_is_read_only(config):
    """
    A direct caller's plain mapping with an absent, None or blank tier is read only.

    A control's start passes the resolved view instead, where an absent or None tier is the schema's default
    (the cases below); only a blank one reaches this fallback there.
    """
    assert resolve_control_access(config, OUTLOOK_MAIL).tier == 'readonly'


# ==== Through the resolved view: what a control starts with ====

#: Each service, its spec, and the schema's default tier: what an absent or None access setting starts with
SERVICES = [
    ('rocketride.tool_onedrive_app', ONEDRIVE, 'write'),
    ('rocketride.tool_word_app', WORD, 'write'),
    ('rocketride.tool_outlook_calendar_app', OUTLOOK_CALENDAR, 'write'),
    ('rocketride.tool_outlook_mail_app', OUTLOOK_MAIL, 'modify'),
]


def _view(logical_type, stored):
    """The control's configuration as its start reads it: the stored config through the engine's schema."""
    from test.framework.controls import control_config

    return control_config(logical_type, stored)


@pytest.mark.parametrize('stored', ['absent', None], ids=['absent', 'none'])
@pytest.mark.parametrize(('logical_type', 'spec', 'default'), SERVICES, ids=[service[0] for service in SERVICES])
def test_an_absent_or_none_tier_starts_with_the_schemas_default(logical_type, spec, default, stored):
    """The resolved view fills the default before the resolution reads it: write, or modify for mail."""
    config = {} if stored == 'absent' else {spec.setting: stored}
    assert resolve_control_access(_view(logical_type, config), spec).tier == default


@pytest.mark.parametrize(('logical_type', 'spec', 'default'), SERVICES, ids=[service[0] for service in SERVICES])
def test_a_stored_readonly_tier_starts_read_only(logical_type, spec, default):
    access = resolve_control_access(_view(logical_type, {spec.setting: 'readonly'}), spec)
    assert (access.tier, access.can_write) == ('readonly', False)


@pytest.mark.parametrize('stored', [False, True], ids=['false', 'true'])
def test_a_boolean_tier_never_starts(stored):
    """A tier stored as false or true is no tier: the view or the resolution refuses it, never a default."""
    from rocketlib.config import ConfigError

    with pytest.raises((ConfigError, MicrosoftAccessError)):
        resolve_control_access(_view('rocketride.tool_onedrive_app', {'onedriveAccess': stored}), ONEDRIVE)


#: Each gate, where it lives, and its schema default (off)
GATES = [
    ('rocketride.tool_onedrive_app', ONEDRIVE, 'allowPublicSharing'),
    ('rocketride.tool_onedrive_app', ONEDRIVE, 'allowHardDelete'),
    ('rocketride.tool_outlook_mail_app', OUTLOOK_MAIL, 'allowHardDelete'),
]


@pytest.mark.parametrize('stored', ['absent', None, False, True], ids=['absent', 'none', 'false', 'true'])
@pytest.mark.parametrize(('logical_type', 'spec', 'gate'), GATES, ids=[f'{g[0]}-{g[2]}' for g in GATES])
def test_a_gate_reads_through_the_resolved_view(logical_type, spec, gate, stored):
    """Absent and None take the schema's default, off; false and true are read as written."""
    config = {} if stored == 'absent' else {gate: stored}
    flags = resolve_control_access(_view(logical_type, config), spec).flags
    assert flags[gate] is (stored is True)


@pytest.mark.parametrize('tier', [False, 0, [], {}, 'admin-tier'])
def test_a_tier_that_is_not_one_the_service_offers_is_refused_without_its_value(tier):
    """A falsy non-string tier is refused rather than read as absent, which would reach the widest default."""
    with pytest.raises(MicrosoftAccessError) as refused:
        resolve_control_access({'outlookMailAccess': tier}, OUTLOOK_MAIL)
    assert str(refused.value) == CONTROL_ACCESS_REFUSED


def test_a_control_gate_is_on_only_for_an_explicit_true():
    """A gate the configuration holds as anything but True is off, never refused and never on."""
    flags = resolve_control_access(
        {'onedriveAccess': 'write', 'allowHardDelete': 'true', 'allowPublicSharing': True}, ONEDRIVE
    ).flags
    assert flags == {'allowHardDelete': False, 'allowPublicSharing': True}
