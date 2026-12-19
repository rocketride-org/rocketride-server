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

"""
Unit tests for ai.credentials.credentials_file: the OSS keyring in credentials.json.

The file is the one place an OSS server keeps keys, so the tests hold it to
what a key store owes: no plaintext on disk, a sealed secret that opens only
where it was sealed, resolution through the person's own accounts, then their
home team's, then the org's, writes that are whole or absent, and errors that
name a file but never quote it.
"""

from __future__ import annotations

import base64
import errno
import json
import logging
import os
import sys
import threading

import pytest

from ai.credentials import credentials_file as cf
from ai.credentials.credentials_file import (
    AccountExists,
    AccountInactive,
    AccountNotFound,
    CredentialsFileError,
    CredentialsInvalid,
    FileKeyringBackend,
    StoredAccount,
)
from ai.credentials.keyring import ScopeEdit
from ai.common.scopes import target_refusal

KEY = 'sk-live-0123456789-THIS-IS-THE-SECRET'  # gitleaks:allow (a fixture: the tests prove it never reaches the disk)

# A credential's secret fields as every keyring stores them: one JSON object's text
SECRET = json.dumps({'apikey': KEY})
ORG = 'org-1'
TEAM = 'team-1'
USER = 'user-1'


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / 'keyring' / 'credentials.json')


@pytest.fixture
def ring(path):
    return FileKeyringBackend(path)


def _sealed(key):
    # Any other secret the tests store, in the same form as SECRET
    return json.dumps({'apikey': key})


def _load(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def _save(path, content):
    # A hand edit, as another process or an operator would make it: a new file in place of the old.
    # Through the module's own replace: on Windows a scanner or the indexer holds a file just written
    # for a moment, and a bare os.replace is then refused (WinError 5) where the server's writes wait
    with open(path + '.edit', 'w', encoding='utf-8') as f:
        json.dump(content, f)
    cf._replace(path + '.edit', path)


# =============================================================================
# Round trip and the file on disk
# =============================================================================


def test_a_secret_round_trips(ring):
    stored = ring.create(
        ORG,
        'user',
        USER,
        'openai',
        'work',
        SECRET,
        origin='https://api.openai.com',
        fields={'region': 'us'},
        scopes=['write', 'read', 'read'],
    )
    assert isinstance(stored, StoredAccount)
    assert stored.status == 'active'
    assert stored.org_id == ORG
    assert stored.scopes == ('read', 'write')
    assert ring.secret(stored.id) == SECRET

    ref = ring.get(stored.id)
    assert ref.row_id == stored.id
    assert ref.scope == 'user'
    assert (ref.provider, ref.name, ref.origin) == ('openai', 'work', 'https://api.openai.com')
    assert dict(ref.fields) == {'region': 'us'}
    assert ref.scopes == ('read', 'write')


def test_a_connection_holding_no_secret_round_trips_and_takes_one_later(ring):
    # A keyless local server's: {} is the sealed form of no secret field (keyring.secret_fields)
    stored = ring.create(
        ORG, 'user', USER, 'openai_compatible', 'local', '{}', fields={'url': 'http://127.0.0.1:11434'}
    )
    assert ring.secret(stored.id) == '{}'

    ring.update(stored.id, org_id=ORG, secret=SECRET)
    assert ring.secret(stored.id) == SECRET
    ring.update(stored.id, org_id=ORG, secret='{}')
    assert ring.secret(stored.id) == '{}'


def test_another_backend_on_the_same_file_opens_the_secret(ring, path):
    stored = ring.create(ORG, 'org', ORG, 'anthropic', 'shared', SECRET)
    assert FileKeyringBackend(path).secret(stored.id) == SECRET


def test_the_files_on_disk_hold_no_plaintext_secret(ring, path):
    ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    for name in (path, ring.key_path):
        with open(name, 'rb') as f:
            content = f.read()
        assert KEY.encode() not in content
        assert base64.b64encode(KEY.encode()) not in content
    account = _load(path)['accounts'][0]
    assert set(account) == {
        'id', 'org_id', 'scope_kind', 'scope_id', 'provider', 'name', 'origin', 'fields', 'scopes',
        'status', 'created_at', 'updated_at', 'nonce', 'ciphertext', 'revision',
    }  # fmt: skip


def test_the_key_file_is_32_bytes_beside_the_keyring(ring, path):
    ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    assert ring.key_path == os.path.join(os.path.dirname(path), 'credentials.key')
    assert os.path.getsize(ring.key_path) == 32


def test_reading_a_missing_file_is_an_empty_keyring_and_makes_nothing(ring, path):
    assert ring.usable(org_id=ORG, user_id=USER, team_id=TEAM, provider='openai') == []
    assert ring.list() == []
    assert ring.get('0' * 32) is None
    assert ring.choice(org_id=ORG, owner_kind='user', owner_id=USER, pipeline_key='p', node_id='n') is None
    assert ring.choices_of(org_id=ORG, row_id='0' * 32) == 0 and ring.requirements(org_id=ORG) == []
    assert not os.path.exists(os.path.dirname(path))


def test_the_backend_shows_its_file_and_never_its_key(ring):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    with open(ring.key_path, 'rb') as f:
        key = f.read()
    text = repr(ring) + repr(ring.list()) + repr(ring.get(stored.id))
    assert KEY not in text
    assert key.hex() not in text
    assert repr(ring) == f'FileKeyringBackend({ring.path!r})'


# =============================================================================
# Seals that do not open
# =============================================================================


def test_a_tampered_ciphertext_does_not_open(ring, path):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    content = _load(path)
    sealed = bytearray(base64.b64decode(content['accounts'][0]['ciphertext']))
    sealed[0] ^= 0x01
    content['accounts'][0]['ciphertext'] = base64.b64encode(bytes(sealed)).decode()
    _save(path, content)
    with pytest.raises(CredentialsFileError) as caught:
        ring.secret(stored.id)
    assert path in str(caught.value)
    assert KEY not in str(caught.value)


def test_a_ciphertext_moved_to_another_account_does_not_open(ring, path):
    first = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    second = ring.create(ORG, 'user', 'user-2', 'openai', 'work', _sealed('the-other-secret'))
    content = _load(path)
    source, target = content['accounts']
    target['nonce'], target['ciphertext'] = source['nonce'], source['ciphertext']
    _save(path, content)
    assert ring.secret(first.id) == SECRET
    with pytest.raises(CredentialsFileError):
        ring.secret(second.id)


@pytest.mark.parametrize(
    'field, value',
    [('org_id', 'org-2'), ('scope_id', 'user-2'), ('scope_kind', 'team'), ('provider', 'anthropic'), ('name', 'other')],
)
def test_an_account_edited_to_another_owner_does_not_open(ring, path, field, value):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    content = _load(path)
    content['accounts'][0][field] = value
    _save(path, content)
    with pytest.raises(CredentialsFileError):
        ring.secret(stored.id)


# =============================================================================
# Resolution: the person's own, then their home team's, then the org's
# =============================================================================


def _layers(ring):
    return {
        'org': ring.create(ORG, 'org', ORG, 'openai', 'shared', _sealed('org-key')).id,
        'team': ring.create(ORG, 'team', TEAM, 'openai', 'shared', _sealed('team-key')).id,
        'user_b': ring.create(ORG, 'user', USER, 'openai', 'b-personal', _sealed('user-key-b')).id,
        'user_a': ring.create(ORG, 'user', USER, 'openai', 'a-personal', _sealed('user-key-a')).id,
        'other_provider': ring.create(ORG, 'user', USER, 'anthropic', 'a-personal', _sealed('x')).id,
        'other_user': ring.create(ORG, 'user', 'user-2', 'openai', 'mine', _sealed('x')).id,
        'other_team': ring.create(ORG, 'team', 'team-2', 'openai', 'theirs', _sealed('x')).id,
        'other_org': ring.create('org-2', 'org', 'org-2', 'openai', 'theirs', _sealed('x')).id,
    }


def test_usable_lists_own_then_team_then_org(ring):
    ids = _layers(ring)
    found = ring.usable(org_id=ORG, user_id=USER, team_id=TEAM, provider='openai')
    assert [ref.row_id for ref in found] == [ids['user_a'], ids['user_b'], ids['team'], ids['org']]
    assert [ref.scope for ref in found] == ['user', 'user', 'team', 'org']


def test_usable_skips_the_layers_a_run_does_not_have(ring):
    ids = _layers(ring)
    assert [r.row_id for r in ring.usable(org_id=ORG, user_id=None, team_id=TEAM, provider='openai')] == [
        ids['team'],
        ids['org'],
    ]
    assert [r.row_id for r in ring.usable(org_id=ORG, user_id=USER, team_id=None, provider='openai')] == [
        ids['user_a'],
        ids['user_b'],
        ids['org'],
    ]
    assert ring.usable(org_id=ORG, user_id=USER, team_id=TEAM, provider='mistral') == []


def test_nothing_crosses_an_org(ring):
    # A person's own account and their team's, both in org A
    own = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET).id
    team = ring.create(ORG, 'team', TEAM, 'openai', 'shared', SECRET).id
    in_b = ring.create('org-2', 'user', USER, 'openai', 'work', _sealed('org-b-key')).id

    # From org B, the same person and team ids see only what lives in org B
    found = ring.usable(org_id='org-2', user_id=USER, team_id=TEAM, provider='openai')
    assert [ref.row_id for ref in found] == [in_b]

    # and cannot choose org A's accounts there
    for kind, owner, row_id in (('user', USER, own), ('team', TEAM, team)):
        with pytest.raises(AccountNotFound):
            ring.set_choice(**_choice_args(org_id='org-2', owner_kind=kind, owner_id=owner), row_id=row_id)
        assert ring.choice(**_choice_args(org_id='org-2', owner_kind=kind, owner_id=owner)) is None

    # while in org A both are still theirs
    assert {ref.row_id for ref in ring.usable(org_id=ORG, user_id=USER, team_id=TEAM, provider='openai')} == {own, team}


def test_an_org_account_names_its_own_org(ring):
    with pytest.raises(CredentialsInvalid) as caught:
        ring.create(ORG, 'org', 'org-2', 'openai', 'shared', SECRET)
    assert caught.value.field == 'scope_id'


@pytest.mark.parametrize('status', ['disabled', 'auth_required'])
def test_an_inactive_account_is_skipped_everywhere(ring, status):
    ids = _layers(ring)
    ring.update(ids['user_a'], org_id=ORG, status=status)
    found = ring.usable(org_id=ORG, user_id=USER, team_id=TEAM, provider='openai')
    assert ids['user_a'] not in [ref.row_id for ref in found]
    assert len(found) == 3
    assert ring.get(ids['user_a']) is None
    with pytest.raises(AccountInactive):
        ring.secret(ids['user_a'])
    # and it is still listed for management, with its status
    assert [a.status for a in ring.list(name='a-personal', provider='openai')] == [status]


def test_get_and_secret_of_an_unknown_id(ring):
    assert ring.get('f' * 32) is None
    with pytest.raises(AccountNotFound) as caught:
        ring.secret('f' * 32)
    # the protocol's KeyError, with its message as written rather than quoted as a key
    assert isinstance(caught.value, KeyError)
    assert str(caught.value) == f'No account has the id {"f" * 32!r}'


def test_an_inactive_accounts_secret_is_a_key_error_too(ring):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    ring.update(stored.id, org_id=ORG, status='disabled')
    with pytest.raises(KeyError):
        ring.secret(stored.id)


def test_the_backend_meets_the_keyring_protocol(ring):
    from ai.credentials.keyring import AccountRef, KeyringBackend

    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    assert isinstance(ring.get(stored.id), AccountRef)
    for method in ('get', 'usable', 'secret', 'choice', 'set_choice', 'choices_of', 'put_requirements', 'requirements'):
        assert callable(getattr(ring, method)), method
        assert hasattr(KeyringBackend, method), method


def test_the_fields_handed_out_cannot_change_the_keyring(ring):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET, fields={'nested': {'a': 1}})
    ref = ring.get(stored.id)
    with pytest.raises(TypeError):
        ref.fields['nested'] = 2
    ref.fields['nested']['a'] = 99
    assert ring.get(stored.id).fields['nested'] == {'a': 1}


# =============================================================================
# Choices: each level's row for one node of one pipeline
# =============================================================================


def _choice_args(**overrides):
    args = {'org_id': ORG, 'owner_kind': 'user', 'owner_id': USER, 'pipeline_key': 'dev.pipe-1', 'node_id': 'llm_1'}
    args.update(overrides)
    return args


def test_a_choice_is_recorded_replaced_and_cleared(ring, path):
    first = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET).id
    second = ring.create(ORG, 'user', USER, 'openai', 'other', SECRET).id
    assert ring.choice(**_choice_args()) is None

    ring.set_choice(**_choice_args(), row_id=first)
    assert ring.choice(**_choice_args()) == first

    ring.set_choice(**_choice_args(), row_id=second)
    assert ring.choice(**_choice_args()) == second
    assert len(_load(path)['choices']) == 1

    # another backend sees it, as the server would after a restart
    assert FileKeyringBackend(path).choice(**_choice_args()) == second

    ring.set_choice(**_choice_args(), row_id=None)
    assert ring.choice(**_choice_args()) is None and _load(path)['choices'] == []


def test_clearing_a_choice_never_made_writes_nothing(ring, path):
    ring.set_choice(**_choice_args(), row_id=None)
    assert not os.path.exists(path)


def test_each_level_keeps_its_own_choice_for_a_node(ring):
    mine = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET).id
    teams = ring.create(ORG, 'team', TEAM, 'openai', 'shared', SECRET).id
    orgs = ring.create(ORG, 'org', ORG, 'openai', 'shared', SECRET).id
    ring.set_choice(**_choice_args(), row_id=mine)
    ring.set_choice(**_choice_args(owner_kind='team', owner_id=TEAM), row_id=teams)
    ring.set_choice(**_choice_args(owner_kind='org', owner_id=ORG), row_id=orgs)

    assert ring.choice(**_choice_args()) == mine
    assert ring.choice(**_choice_args(owner_kind='team', owner_id=TEAM)) == teams
    assert ring.choice(**_choice_args(owner_kind='org', owner_id=ORG)) == orgs


def test_choices_are_per_owner_pipeline_and_node(ring):
    mine = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET).id
    ring.set_choice(**_choice_args(), row_id=mine)
    others = (
        {'owner_id': 'user-2'},
        {'owner_kind': 'team'},
        {'pipeline_key': 'dev.pipe-2'},
        {'node_id': 'llm_2'},
        {'org_id': 'org-2'},
    )
    for other in others:
        assert ring.choice(**_choice_args(**other)) is None


def test_a_choice_names_an_account_that_exists(ring):
    with pytest.raises(AccountNotFound):
        ring.set_choice(**_choice_args(), row_id='a' * 32)


@pytest.mark.parametrize(
    'org_id, scope_kind, scope_id',
    [
        (ORG, 'user', 'user-2'),
        (ORG, 'team', TEAM),
        (ORG, 'org', ORG),
        ('org-2', 'org', 'org-2'),
        ('org-2', 'user', USER),
    ],
    ids=['another-person', 'their-team', 'their-org', 'another-org', 'own-in-another-org'],
)
def test_a_level_chooses_only_its_own_accounts(ring, org_id, scope_kind, scope_id):
    """A person's choice names their own account: never their team's or org's, which choose for themselves."""
    theirs = ring.create(org_id, scope_kind, scope_id, 'openai', 'theirs', SECRET).id
    with pytest.raises(AccountNotFound) as caught:
        ring.set_choice(**_choice_args(), row_id=theirs)
    # The protocol's KeyError, and the same text as for an id that names nothing
    assert isinstance(caught.value, KeyError)
    assert str(caught.value) == f'No account of this owner has the id {theirs!r}'
    assert ring.choice(**_choice_args()) is None


@pytest.mark.parametrize('status', ['disabled', 'auth_required'])
def test_a_choice_of_an_account_that_is_not_active_is_refused_and_keeps_the_old_choice(ring, status):
    # Disabled after the caller listed it: refused in the write itself, as the protocol's KeyError
    kept = ring.create(ORG, 'user', USER, 'openai', 'kept', SECRET).id
    inactive = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET).id
    ring.set_choice(**_choice_args(), row_id=kept)
    ring.update(inactive, org_id=ORG, status=status)

    with pytest.raises(AccountInactive) as caught:
        ring.set_choice(**_choice_args(), row_id=inactive)
    assert isinstance(caught.value, KeyError)
    assert str(caught.value) == f'The account {inactive} is {status}, not active'
    assert ring.choice(**_choice_args()) == kept


@pytest.mark.parametrize(
    'field, value',
    [
        ('org_id', ''),
        ('owner_kind', 'group'),
        ('owner_id', ''),
        ('owner_id', None),
        ('pipeline_key', 'x' * 513),
        ('node_id', 'a\nb'),
    ],
)
def test_a_choice_with_a_malformed_key_is_refused(ring, field, value):
    row_id = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET).id
    for chosen in (row_id, None):
        with pytest.raises(CredentialsInvalid) as caught:
            ring.set_choice(**_choice_args(**{field: value}), row_id=chosen)
        assert isinstance(caught.value, ValueError)


def test_the_org_levels_owner_is_the_org(ring):
    row_id = ring.create(ORG, 'org', ORG, 'openai', 'shared', SECRET).id
    with pytest.raises(CredentialsInvalid) as caught:
        ring.set_choice(**_choice_args(owner_kind='org', owner_id='org-2'), row_id=row_id)
    assert caught.value.field == 'owner_id'


def test_choices_of_counts_every_levels_choices_of_an_account_in_its_org(ring):
    mine = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET).id
    other = ring.create(ORG, 'user', USER, 'openai', 'other', SECRET).id
    ring.set_choice(**_choice_args(node_id='a'), row_id=mine)
    ring.set_choice(**_choice_args(node_id='b', pipeline_key='dev.pipe-2'), row_id=mine)
    ring.set_choice(**_choice_args(node_id='c'), row_id=other)

    assert ring.choices_of(org_id=ORG, row_id=mine) == 2
    assert ring.choices_of(org_id=ORG, row_id=other) == 1
    assert ring.choices_of(org_id='org-2', row_id=mine) == 0


def test_choices_of_reads_preindexed_counts_across_updates_and_dangling_choices(ring, path):
    first = ring.create(ORG, 'user', USER, 'openai', 'first', SECRET).id
    second = ring.create(ORG, 'user', USER, 'openai', 'second', SECRET).id
    ring.set_choice(**_choice_args(node_id='a'), row_id=first)
    ring.set_choice(**_choice_args(node_id='b'), row_id=first)
    assert ring.choices_of(org_id=ORG, row_id=first) == 2
    assert ring.choices_of(org_id=ORG, row_id=second) == 0

    # Moving and clearing choices rebuilds _Doc.choice_counts consistently
    ring.set_choice(**_choice_args(node_id='a'), row_id=second)
    assert ring.choices_of(org_id=ORG, row_id=first) == 1
    assert ring.choices_of(org_id=ORG, row_id=second) == 1
    ring.set_choice(**_choice_args(node_id='b'), row_id=None)
    assert ring.choices_of(org_id=ORG, row_id=first) == 0
    assert ring.choices_of(org_id=ORG, row_id=second) == 1

    # Dangling choices loaded from disk are ignored in choice_counts just like in doc.choices
    content = _load(path)
    content['choices'].append(
        {
            'org_id': ORG,
            'owner_kind': 'user',
            'owner_id': USER,
            'pipeline_key': 'dev.pipe-dangling',
            'node_id': 'x',
            'credential_id': 'f' * 32,
            'updated_at': '2026-12-19T00:00:00Z',
        }
    )
    _save(path, content)
    assert ring.choices_of(org_id=ORG, row_id='f' * 32) == 0
    assert ring.choices_of(org_id=ORG, row_id=second) == 1
    assert ring._doc.choice_counts == {(ORG, second): 1}


def test_snapshot_reads_consistent_accounts_and_choice_counts_across_concurrent_writes(ring):
    first = ring.create(ORG, 'user', USER, 'openai', 'first', SECRET).id
    second = ring.create(ORG, 'user', USER, 'openai', 'second', SECRET).id
    ring.set_choice(**_choice_args(node_id='a'), row_id=first)

    snap = ring.snapshot()

    # Concurrent choice move and account creation do not tear the already-captured snapshot
    ring.set_choice(**_choice_args(node_id='a'), row_id=second)
    third = ring.create(ORG, 'user', USER, 'openai', 'third', SECRET).id

    assert [row.id for row in snap.list(org_id=ORG)] == [first, second]
    assert snap.choices_of(org_id=ORG, row_id=first) == 1
    assert snap.choices_of(org_id=ORG, row_id=second) == 0

    after = ring.snapshot()
    assert [row.id for row in after.list(org_id=ORG)] == [first, second, third]
    assert after.choices_of(org_id=ORG, row_id=first) == 0
    assert after.choices_of(org_id=ORG, row_id=second) == 1


def test_deleting_an_account_deletes_its_choices(ring, path):
    doomed = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET).id
    kept = ring.create(ORG, 'user', USER, 'openai', 'kept', SECRET).id
    ring.set_choice(**_choice_args(node_id='a'), row_id=doomed)
    ring.set_choice(**_choice_args(node_id='b'), row_id=doomed)
    ring.set_choice(**_choice_args(node_id='c'), row_id=kept)

    ring.delete(doomed, org_id=ORG)
    assert ring.choice(**_choice_args(node_id='a')) is None
    assert ring.choice(**_choice_args(node_id='b')) is None
    assert ring.choice(**_choice_args(node_id='c')) == kept
    assert ring.choices_of(org_id=ORG, row_id=doomed) == 0
    assert [choice['credential_id'] for choice in _load(path)['choices']] == [kept]
    with pytest.raises(AccountNotFound):
        ring.delete(doomed, org_id=ORG)


# =============================================================================
# Picks: kept by an unreleased server in place of choices, never read
# =============================================================================


def _picks_of(row_id):
    # One pick, as the unreleased server kept it, of the person's own account for the node _choice_args names
    return [
        {
            'org_id': ORG,
            'user_id': USER,
            'pipeline_key': 'dev.pipe-1',
            'node_id': 'llm_1',
            'credential_id': row_id,
            'updated_at': '2026-11-29T09:10:11Z',
        }
    ]


@pytest.mark.parametrize(
    'picks',
    [_picks_of, lambda row_id: {KEY: 1}, lambda row_id: [KEY]],
    ids=['a-pick-of-their-own', 'not-a-list', 'not-an-object'],
)
def test_a_file_holding_picks_opens_without_them_says_so_and_the_next_write_leaves_them_out(ring, path, picks, caplog):
    mine = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET).id
    content = _load(path)
    content['picks'] = picks(mine)
    _save(path, content)

    # Opens, whatever the picks hold, and no pick becomes a choice
    with caplog.at_level(logging.WARNING, logger=cf.__name__):
        assert [account.id for account in ring.list()] == [mine]
    assert ring.choice(**_choice_args()) is None
    assert 'holds picks, which are not read' in caplog.text and KEY not in caplog.text

    # Any write: here an account added
    ring.create(ORG, 'user', USER, 'anthropic', 'work', SECRET)
    assert 'picks' not in _load(path)


# =============================================================================
# Requirements: what each credentialed node of a pipeline needs
# =============================================================================


def _needs(*nodes):
    return [{'node_id': node_id, 'type': 'qdrant', 'scopes': list(scopes)} for node_id, scopes in nodes]


def test_requirements_are_recorded_per_pipeline_and_replaced_whole(ring, path):
    ring.put_requirements(org_id=ORG, pipeline_key='dev:b', nodes=_needs(('store_1', ['docs'])))
    ring.put_requirements(
        org_id=ORG,
        pipeline_key='dev:a',
        nodes=[
            {'node_id': 'store_2', 'type': 'qdrant', 'scopes': ['read', 'My Collection'], 'title': 'Knowledge base'},
            {'node_id': 'store_1', 'type': 'qdrant', 'scopes': ('docs',), 'pipeline': 'Doc brain'},
        ],
    )

    found = ring.requirements(org_id=ORG)
    # By pipeline key, then in the order the pipeline's nodes were recorded in
    assert [(row['pipeline_key'], row['node_id']) for row in found] == [
        ('dev:a', 'store_2'),
        ('dev:a', 'store_1'),
        ('dev:b', 'store_1'),
    ]
    first = found[0]
    assert (first['type'], first['scopes'], first['title'], first['pipeline']) == (
        'qdrant',
        ['read', 'My Collection'],
        'Knowledge base',
        '',
    )
    assert found[1]['pipeline'] == 'Doc brain' and first['updated_at'].endswith('Z') and 'org_id' not in first
    # Recorded for nobody: the org's
    assert {row['recorded_by'] for row in found} == {None}

    # One pipeline's, and another backend's read of the same file
    assert [row['node_id'] for row in FileKeyringBackend(path).requirements(org_id=ORG, pipeline_key='dev:b')] == [
        'store_1'
    ]

    # Replaced whole; none removes the pipeline's
    ring.put_requirements(org_id=ORG, pipeline_key='dev:a', nodes=_needs(('store_9', [])))
    assert [row['node_id'] for row in ring.requirements(org_id=ORG, pipeline_key='dev:a')] == ['store_9']
    ring.put_requirements(org_id=ORG, pipeline_key='dev:a', nodes=[])
    assert [row['pipeline_key'] for row in ring.requirements(org_id=ORG)] == ['dev:b']


def test_dev_requirements_evict_oldest_dev_pipelines_past_cap_without_touching_published(ring, monkeypatch):
    """Unpublished dev: requirements per recorder are bounded, while published/app/other-recorder rows stay intact."""
    monkeypatch.setattr(ring, '_MAX_DEV_PIPELINES_PER_RECORDER', 2)
    times = iter(
        [
            '2026-01-01T00:00:01Z',
            '2026-01-01T00:00:01Z',
            '2026-01-01T00:00:01Z',
            '2026-01-01T00:00:02Z',
            '2026-01-01T00:00:03Z',
            '2026-01-01T00:00:04Z',
            '2026-01-01T00:00:05Z',
        ]
    )
    monkeypatch.setattr('ai.credentials.credentials_file._now', lambda: next(times))

    ring.put_requirements(org_id=ORG, pipeline_key='acme.published', nodes=_needs(('pub_1', [])))
    ring.put_requirements(org_id=ORG, pipeline_key='app:acme.viewer/p', nodes=_needs(('app_1', [])))
    ring.put_requirements(org_id=ORG, pipeline_key='dev:other-user', nodes=_needs(('n1', [])), recorded_by='user-other')
    ring.put_requirements(org_id=ORG, pipeline_key='dev:old', nodes=_needs(('n1', [])), recorded_by=USER)
    ring.put_requirements(org_id=ORG, pipeline_key='dev:mid', nodes=_needs(('n1', [])), recorded_by=USER)
    # Refreshing dev:old makes dev:mid the oldest, so dev:new evicts dev:mid
    ring.put_requirements(org_id=ORG, pipeline_key='dev:old', nodes=_needs(('n1', ['read'])), recorded_by=USER)
    ring.put_requirements(org_id=ORG, pipeline_key='dev:new', nodes=_needs(('n1', [])), recorded_by=USER)

    keys = [(row['pipeline_key'], row['recorded_by']) for row in ring.requirements(org_id=ORG)]
    assert keys == [
        ('acme.published', None),
        ('app:acme.viewer/p', None),
        ('dev:new', USER),
        ('dev:old', USER),
        ('dev:other-user', 'user-other'),
    ]


def test_each_recorder_keeps_their_own_requirements_of_one_dev_pipeline(ring, path):
    ring.put_requirements(org_id=ORG, pipeline_key='dev:a', nodes=_needs(('store_1', ['docs'])), recorded_by=USER)
    ring.put_requirements(org_id=ORG, pipeline_key='dev:a', nodes=_needs(('store_1', ['other'])), recorded_by='user-2')
    ring.put_requirements(org_id=ORG, pipeline_key='acme.search', nodes=_needs(('store_1', [])))

    def held(backend=ring):
        return sorted(
            (row['pipeline_key'], row['recorded_by'] or '', row['scopes']) for row in backend.requirements(org_id=ORG)
        )

    # The same key and node twice, once for each person, and read back from the file the same
    both = [('acme.search', '', []), ('dev:a', USER, ['docs']), ('dev:a', 'user-2', ['other'])]
    assert held() == both and held(FileKeyringBackend(path)) == both

    # One person's replaces their own alone; none removes theirs and leaves the other's
    ring.put_requirements(org_id=ORG, pipeline_key='dev:a', nodes=_needs(('store_2', ['docs'])), recorded_by=USER)
    assert [row['node_id'] for row in ring.requirements(org_id=ORG) if row['recorded_by'] == USER] == ['store_2']
    ring.put_requirements(org_id=ORG, pipeline_key='dev:a', nodes=[], recorded_by=USER)
    assert held() == [('acme.search', '', []), ('dev:a', 'user-2', ['other'])]

    # '' is nobody, as None is; anything that is no id is refused
    ring.put_requirements(org_id=ORG, pipeline_key='acme.search', nodes=[], recorded_by='')
    assert held() == [('dev:a', 'user-2', ['other'])]
    for recorder in (7, 'a\nb', 'x' * 257):
        with pytest.raises(CredentialsInvalid):
            ring.put_requirements(org_id=ORG, pipeline_key='dev:a', nodes=[], recorded_by=recorder)


def test_a_file_whose_requirements_name_no_recorder_is_read_as_recorded_for_nobody(ring, path):
    ring.put_requirements(org_id=ORG, pipeline_key='acme.search', nodes=_needs(('store_1', ['docs'])))
    with open(path, encoding='utf-8') as f:
        content = json.load(f)
    # As a file written before requirements named their recorder
    del content['requirements'][0]['recorded_by']
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(content, f)

    [row] = FileKeyringBackend(path).requirements(org_id=ORG)
    assert (row['node_id'], row['recorded_by']) == ('store_1', None)


def test_requirements_never_cross_an_org_and_what_is_read_cannot_change_the_keyring(ring):
    ring.put_requirements(org_id=ORG, pipeline_key='dev:a', nodes=_needs(('store_1', ['docs'])))
    ring.put_requirements(org_id='org-2', pipeline_key='dev:a', nodes=_needs(('store_7', ['theirs'])))

    (mine,) = ring.requirements(org_id=ORG)
    assert mine['node_id'] == 'store_1'
    mine['scopes'].append('more')
    assert ring.requirements(org_id=ORG)[0]['scopes'] == ['docs']


def test_requirements_stay_when_accounts_and_choices_change(ring):
    ring.put_requirements(org_id=ORG, pipeline_key='dev:a', nodes=_needs(('store_1', ['docs'])))
    row_id = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET).id
    ring.set_choice(**_choice_args(pipeline_key='dev:a', node_id='store_1'), row_id=row_id)
    ring.update(row_id, org_id=ORG, name='renamed')
    ring.delete(row_id, org_id=ORG)

    assert [row['node_id'] for row in ring.requirements(org_id=ORG)] == ['store_1']


@pytest.mark.parametrize(
    'nodes',
    [
        'store_1',
        {'node_id': 'store_1'},
        ['store_1'],
        [{'type': 'qdrant'}],
        [{'node_id': 'store_1', 'type': 'Qdrant'}],
        [{'node_id': 'store_1', 'type': 'qdrant', 'scopes': 'docs'}],
        [{'node_id': 'store_1', 'type': 'qdrant', 'scopes': ['']}],
        [{'node_id': 'store_1', 'type': 'qdrant', 'scopes': {'docs': True}}],
        [{'node_id': 'store_1', 'type': 'qdrant', 'title': 'a\nb'}],
        [{'node_id': 'store_1', 'type': 'qdrant'}, {'node_id': 'store_1', 'type': 'qdrant'}],
    ],
    ids=[
        'text',
        'one-mapping',
        'a-node-that-is-text',
        'no-node-id',
        'type-not-a-type',
        'scopes-text',
        'an-empty-scope',
        'scopes-an-object',
        'a-title-with-a-line-break',
        'a-node-twice',
    ],
)
def test_malformed_requirements_are_refused_and_nothing_is_written(ring, path, nodes):
    with pytest.raises(CredentialsInvalid):
        ring.put_requirements(org_id=ORG, pipeline_key='dev:a', nodes=nodes)
    assert not os.path.exists(path)


@pytest.mark.parametrize('where', [{'org_id': ''}, {'pipeline_key': ''}, {'pipeline_key': 'x' * 513}])
def test_requirements_with_a_malformed_key_are_refused(ring, where):
    with pytest.raises(CredentialsInvalid):
        ring.put_requirements(**{'org_id': ORG, 'pipeline_key': 'dev:a', 'nodes': [], **where})


# =============================================================================
# Scopes: catalog short names and targets
# =============================================================================


def test_an_accounts_scopes_hold_names_and_targets(ring):
    scopes = ['read', 'My Collection', 'invoices-2026.v2', 'gmail.readonly', 'Ünïcode']
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=scopes)
    assert set(stored.scopes) == set(scopes) and ring.get(stored.id).scopes == stored.scopes

    updated = ring.update(stored.id, org_id=ORG, scopes=['docs'])
    assert updated.scopes == ('docs',)


@pytest.mark.parametrize('scope', ['a%62', '100%', 'docs%2Fpayroll', 'a/b', 'a\\b', '.', '..'])
def test_a_scope_the_proxy_cannot_match_is_refused_as_it_is_given(ring, path, scope):
    # Allowed, every request to it would be refused: "a/b" spans two segments, and a server
    # decodes "%" before it routes, so "a%62" would reach "ab"
    with pytest.raises(CredentialsInvalid) as refused:
        ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=['docs', scope])
    # The one refusal every place that takes a target gives: the field, never the value
    assert (refused.value.field, str(refused.value)) == ('scopes', target_refusal('scopes'))
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=['docs'])
    with pytest.raises(CredentialsInvalid) as refused:
        ring.update(stored.id, org_id=ORG, scopes=[scope])
    assert str(refused.value) == target_refusal('scopes')
    assert ring.get(stored.id).scopes == ('docs',)


@pytest.mark.parametrize('scope', ['a%62', 'a/b', '..'])
def test_a_scope_the_proxy_cannot_match_stored_before_it_was_refused_still_opens(ring, path, scope):
    # The keyring opens, the scope as it was: the proxy never matches it (rules.usable_target)
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=['docs'])
    content = _load(path)
    content['accounts'][0]['scopes'] = sorted([scope, 'docs'])
    _save(path, content)
    assert ring.get(stored.id).scopes == tuple(sorted([scope, 'docs']))


# ==== add_scopes: one write, merged with what the file holds then ===============


def test_add_scopes_merges_with_what_the_account_holds_and_returns_it(ring, path):
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=['docs', 'invoices'])

    added = ring.add_scopes(ORG, stored.id, ['reports', 'docs'])

    # Each once, in the file's canonical order; the rest of the account as it was
    assert added.scopes == ('docs', 'invoices', 'reports') and ring.get(stored.id).scopes == added.scopes
    assert added.name == 'work' and ring.secret(stored.id) == SECRET
    assert _load(path)['accounts'][0]['scopes'] == ['docs', 'invoices', 'reports']


def test_add_scopes_holds_the_limit_inside_the_write_and_then_writes_nothing(ring, path):
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=['a', 'b'])
    before = _load(path)

    with pytest.raises(CredentialsInvalid) as refused:
        ring.add_scopes(ORG, stored.id, ['c', 'd'], max_scopes=3)

    assert refused.value.field == 'scopes' and 'at most 3' in str(refused.value)
    assert _load(path) == before
    # Up to the limit, and names already held count once
    assert ring.add_scopes(ORG, stored.id, ['a', 'c'], max_scopes=3).scopes == ('a', 'b', 'c')


def test_add_scopes_finds_no_account_of_another_org_and_refuses_what_update_would(ring):
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=['docs'])

    with pytest.raises(AccountNotFound):
        ring.add_scopes('org-2', stored.id, ['reports'])
    with pytest.raises(AccountNotFound):
        ring.add_scopes(ORG, '0' * 32, ['reports'])
    for scopes in ('reports', ['a/b'], ['a%62'], ['']):
        with pytest.raises(CredentialsInvalid) as refused:
            ring.add_scopes(ORG, stored.id, scopes)
        assert refused.value.field == 'scopes'
    assert ring.get(stored.id).scopes == ('docs',)


def test_add_scopes_from_two_writers_at_once_loses_none(path):
    # Two backends on one file, as two server processes are: every addition lands
    first, second = FileKeyringBackend(path), FileKeyringBackend(path)
    stored = first.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=['docs'])
    start = threading.Barrier(2)
    failures = []

    def add(ring, prefix):
        try:
            start.wait(timeout=10)
            for n in range(15):
                ring.add_scopes(ORG, stored.id, [f'{prefix}-{n}'])
        except Exception as error:  # noqa: BLE001 - a failure in a thread is reported by the test
            failures.append(error)

    threads = [threading.Thread(target=add, args=(ring, prefix)) for ring, prefix in ((first, 'a'), (second, 'b'))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert failures == []
    assert set(first.get(stored.id).scopes) == {'docs', *(f'{p}-{n}' for p in 'ab' for n in range(15))}


# ==== update's scope_edit: only a form's own changes, in one write ===============


def test_an_edit_keeps_a_scope_allowed_after_the_form_loaded_and_drops_only_its_own_removal(ring):
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=['docs', 'invoices'])
    # The form loads docs and invoices; meanwhile a run's "allow" adds reports
    ring.add_scopes(ORG, stored.id, ['reports'])

    # The form saves docs and archive: it removed invoices and added archive
    edited = ring.update(
        stored.id,
        org_id=ORG,
        fields={'url': 'https://q'},
        scope_edit=ScopeEdit.between(['docs', 'invoices'], ['docs', 'archive']),
    )

    assert edited.scopes == ('archive', 'docs', 'reports')
    assert ring.get(stored.id).scopes == edited.scopes and dict(edited.fields) == {'url': 'https://q'}


def test_an_edit_never_brings_back_a_scope_removed_after_the_form_loaded(ring):
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=['docs', 'invoices'])
    # Another save takes invoices away after this form loaded it
    ring.update(stored.id, org_id=ORG, scopes=['docs'])

    # This form kept invoices (loaded and saved): that is no edit of it
    edited = ring.update(
        stored.id, org_id=ORG, scope_edit=ScopeEdit.between(['docs', 'invoices'], ['docs', 'invoices', 'new'])
    )

    assert edited.scopes == ('docs', 'new')


def test_an_edit_holds_the_limit_inside_the_write_and_then_writes_nothing(ring, path):
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=['a'])
    ring.add_scopes(ORG, stored.id, ['b'])
    before = _load(path)

    with pytest.raises(CredentialsInvalid) as refused:
        ring.update(stored.id, org_id=ORG, name='renamed', scope_edit=ScopeEdit(added=('c', 'd'), limit=3))

    assert refused.value.field == 'scopes' and 'at most 3' in str(refused.value)
    assert _load(path) == before  # the rename went nowhere either: one write


def test_an_edit_and_a_replacement_together_are_refused_and_an_added_target_is_checked(ring):
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=['docs'])
    with pytest.raises(CredentialsInvalid) as both:
        ring.update(stored.id, org_id=ORG, scopes=['a'], scope_edit=ScopeEdit(added=('b',)))
    assert both.value.field == 'scopes'
    with pytest.raises(CredentialsInvalid) as unusable:
        ring.update(stored.id, org_id=ORG, scope_edit=ScopeEdit(added=('a/b',)))
    assert str(unusable.value) == target_refusal('scopes')
    assert ring.get(stored.id).scopes == ('docs',)


def test_an_edit_removes_a_scope_stored_before_the_proxy_check(ring, path):
    # A scope the proxy never matches, stored before the check: an edit may take it away
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=['docs'])
    content = _load(path)
    content['accounts'][0]['scopes'] = ['a/b', 'docs']
    _save(path, content)

    assert ring.update(stored.id, org_id=ORG, scope_edit=ScopeEdit(removed=('a/b',))).scopes == ('docs',)


def test_scope_edit_between_and_apply():
    edit = ScopeEdit.between(['a', 'b', 'b'], ['b', 'c', 'c'], limit=5)
    assert (edit.added, edit.removed) == (('c',), ('a',))
    # applied to what is stored then: d (added meanwhile) stays, a goes, c comes
    assert edit.apply(['a', 'b', 'd']) == ['b', 'd', 'c']
    with pytest.raises(ValueError, match='at most 2'):
        ScopeEdit(added=('x', 'y'), limit=2).apply(['a'])


# =============================================================================
# Management calls
# =============================================================================


def test_update_seals_a_new_secret_under_a_new_nonce(ring, path):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    before = _load(path)['accounts'][0]
    ring.update(stored.id, org_id=ORG, secret=_sealed('rotated'))
    after = _load(path)['accounts'][0]
    assert ring.secret(stored.id) == _sealed('rotated')
    assert after['nonce'] != before['nonce']
    assert after['created_at'] == before['created_at']


def test_a_rename_seals_the_secret_to_the_new_name(ring):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    renamed = ring.update(
        stored.id, org_id=ORG, name='personal', origin='https://example.test', fields={'a': 1}, scopes=['read']
    )
    assert (renamed.name, renamed.origin, dict(renamed.fields), renamed.scopes) == (
        'personal',
        'https://example.test',
        {'a': 1},
        ('read',),
    )
    assert ring.secret(stored.id) == SECRET


def test_another_org_can_neither_change_nor_delete_an_account(ring):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    with pytest.raises(AccountNotFound):
        ring.update(stored.id, org_id='org-2', status='disabled')
    with pytest.raises(AccountNotFound):
        ring.delete(stored.id, org_id='org-2')
    assert ring.get(stored.id) is not None
    assert ring.secret(stored.id) == SECRET


def test_update_and_delete_of_an_unknown_id(ring):
    with pytest.raises(AccountNotFound):
        ring.update('b' * 32, org_id=ORG, status='disabled')
    with pytest.raises(AccountNotFound):
        ring.delete('b' * 32, org_id=ORG)


def test_names_are_unique_per_org_scope_and_provider(ring):
    ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    with pytest.raises(AccountExists):
        ring.create(ORG, 'user', USER, 'openai', 'work', _sealed('again'))
    # the same name in another org, another scope, or of another provider, is another account
    ring.create('org-2', 'user', USER, 'openai', 'work', SECRET)
    ring.create(ORG, 'user', 'user-2', 'openai', 'work', SECRET)
    ring.create(ORG, 'team', USER, 'openai', 'work', SECRET)
    ring.create(ORG, 'user', USER, 'anthropic', 'work', SECRET)
    other = ring.create(ORG, 'user', USER, 'openai', 'home', SECRET)
    with pytest.raises(AccountExists):
        ring.update(other.id, org_id=ORG, name='work')


def test_list_filters_and_never_carries_a_secret(ring):
    ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    ring.create(ORG, 'org', ORG, 'openai', 'shared', SECRET)
    ring.create(ORG, 'org', ORG, 'anthropic', 'shared', SECRET)
    ring.create('org-2', 'user', USER, 'openai', 'work', SECRET)
    assert [a.name for a in ring.list()] == ['work', 'shared', 'shared', 'work']
    assert [a.org_id for a in ring.list(org_id='org-2')] == ['org-2']
    assert [a.name for a in ring.list(org_id=ORG, scope_id=USER)] == ['work']
    assert [a.provider for a in ring.list(scope_kind='org')] == ['openai', 'anthropic']
    assert [a.scope_id for a in ring.list(provider='openai', name='shared')] == [ORG]
    assert ring.list(status='disabled') == []
    for account in ring.list():
        assert not hasattr(account, 'ciphertext')
        assert not hasattr(account, 'secret')
        assert KEY not in repr(account)


@pytest.mark.parametrize(
    'args',
    [
        {'org_id': ''},
        {'org_id': None},
        {'scope_kind': 'group'},
        {'scope_id': ''},
        {'scope_id': 'a\tb'},
        {'provider': 'OpenAI'},
        {'provider': 'open-ai'},
        {'provider': 'x' * 65},
        {'name': ''},
        {'name': 'a~b'},
        {'name': 'a.b'},
        {'name': 'x' * 65},
        {'origin': 'a\nb'},
        {'fields': ['not', 'a', 'mapping']},
        {'fields': {1: 'x'}},
        {'fields': {'x': object()}},
        {'fields': {'x': float('nan')}},
        {'scopes': 'read'},
        {'scopes': ['']},
        {'scopes': ['a\nb']},
        {'scopes': ['x' * 257]},
        {'scopes': [7]},
    ],
)
def test_create_refuses_a_malformed_argument(ring, path, args):
    call = {
        'org_id': ORG,
        'scope_kind': 'user',
        'scope_id': USER,
        'provider': 'openai',
        'name': 'work',
        'secret': SECRET,
    }
    call.update(args)
    with pytest.raises(CredentialsInvalid):
        ring.create(**call)
    assert not os.path.exists(path)


# Named ids: pytest puts a test's id in an environment variable, which Windows caps at 32767 characters
@pytest.mark.parametrize(
    'secret', ['', None, b'bytes', 'x' * 65537, KEY], ids=['empty', 'none', 'bytes', 'too-long', 'bare-key']
)
def test_a_malformed_secret_is_refused_without_being_repeated(ring, path, secret):
    # A bare key is not the stored form: sealed, it would fail on its first use instead of here
    with pytest.raises(CredentialsInvalid) as caught:
        ring.create(ORG, 'user', USER, 'openai', 'work', secret)
    assert caught.value.field == 'secret'
    assert 'xxxxxxxx' not in str(caught.value)
    assert KEY not in str(caught.value)
    assert not os.path.exists(path)


@pytest.mark.parametrize(
    'unsealable',
    [
        f'{{"apikey": "{KEY}\ud800"}}',  # gitleaks:allow (built from the KEY fixture)
        f'{{"apikey": "{KEY}\\ud800"}}',  # gitleaks:allow (built from the KEY fixture)
        f'{{"\\ud800": "{KEY}"}}',  # gitleaks:allow (built from the KEY fixture)
    ],
    ids=['raw', 'escaped-in-a-member', 'escaped-in-a-name'],
)
def test_a_secret_utf8_cannot_carry_is_refused_before_the_key_file_is_made(ring, path, unsealable):
    # An unpaired surrogate parses as JSON but cannot be sealed or sent: refused before the first create
    # writes the key. Written as a JSON escape the text is plain ASCII, so only its decoded members show it
    with pytest.raises(CredentialsInvalid) as caught:
        ring.create(ORG, 'user', USER, 'openai', 'work', unsealable)
    assert caught.value.field == 'secret'
    assert KEY not in str(caught.value)
    assert not os.path.exists(path)
    assert not os.path.exists(ring.key_path)


def test_a_secret_with_several_fields_is_stored_and_read_back_whole(ring, path):
    # A database login's password and its read-only user's; an S3 key's session token: one secret, every field
    several = json.dumps({'password': KEY, 'readPassword': 'read-' + KEY})
    stored = ring.create(ORG, 'user', USER, 'postgres', 'work', several)
    assert ring.secret(stored.id) == several

    s3 = ring.create(ORG, 'user', USER, 's3', 'work', SECRET)
    token = json.dumps({'secretAccessKey': KEY, 'sessionToken': 'token-' + KEY})
    ring.update(s3.id, org_id=ORG, secret=token)
    assert ring.secret(s3.id) == token

    # The form is still checked: one JSON object of non-empty text, whatever the count
    with pytest.raises(CredentialsInvalid) as caught:
        ring.create(ORG, 'user', USER, 'postgres', 'work2', json.dumps({'password': KEY, 'readPassword': ''}))
    assert caught.value.field == 'secret' and KEY not in str(caught.value)


def test_update_refuses_an_unknown_status(ring):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    with pytest.raises(CredentialsInvalid):
        ring.update(stored.id, org_id=ORG, status='paused')


# =============================================================================
# Writes are whole or absent, and serialized
# =============================================================================


@pytest.mark.parametrize('failing', ['fsync', 'replace'])
def test_a_failed_write_leaves_the_old_file_whole(ring, path, monkeypatch, failing):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    with open(path, 'rb') as f:
        before = f.read()

    def boom(*args, **kwargs):
        raise OSError('disk gone')

    monkeypatch.setattr(os, failing, boom)
    with pytest.raises(CredentialsFileError):
        ring.create(ORG, 'user', USER, 'openai', 'second', _sealed('another'))
    monkeypatch.undo()

    with open(path, 'rb') as f:
        assert f.read() == before
    assert [name for name in os.listdir(os.path.dirname(path)) if name.endswith('.tmp')] == []
    assert [a.name for a in ring.list()] == ['work']
    assert ring.secret(stored.id) == SECRET


def _folder_flush_failing(monkeypatch, path, *, opening=None, flushing=None):
    # The POSIX folder flush, run on every platform: Windows has none, so the switch is turned on and the
    # folder's open is answered with a stand-in descriptor, or refused with the errno `opening`; the
    # stand-in's fsync fails with the errno `flushing`. A stand-in counts once: the flush closes it, and
    # the next write's temporary file may get its number. Returns the refusals, as they happen
    directory = os.path.dirname(path)
    real_open, real_fsync = os.open, os.fsync
    stand_ins, refused = set(), []

    def open_(name, flags, *args, **kwargs):
        if os.path.abspath(name) != directory:
            return real_open(name, flags, *args, **kwargs)
        if opening is not None:
            refused.append('open')
            raise OSError(opening, os.strerror(opening))
        fd = real_open(os.devnull, os.O_RDONLY)
        stand_ins.add(fd)
        return fd

    def fsync(fd):
        if fd not in stand_ins:
            return real_fsync(fd)
        stand_ins.discard(fd)
        refused.append('fsync')
        raise OSError(flushing, os.strerror(flushing))

    monkeypatch.setattr(cf, '_DIRECTORY_FSYNC', True)
    monkeypatch.setattr(os, 'open', open_)
    monkeypatch.setattr(os, 'fsync', fsync)
    return refused


@pytest.mark.parametrize('failing', ['open', 'fsync'])
def test_a_folder_that_cannot_be_flushed_after_the_replace_is_an_error_naming_it(ring, path, monkeypatch, failing):
    # Apart from the file's own fsync, which fails before the replace (test_a_failed_write_leaves_the_old_file_whole):
    # here the new file is already in place
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    if failing == 'open':
        refused = _folder_flush_failing(monkeypatch, path, opening=errno.EACCES)
    else:
        refused = _folder_flush_failing(monkeypatch, path, flushing=errno.EIO)
    with pytest.raises(CredentialsFileError) as caught:
        ring.create(ORG, 'user', USER, 'openai', 'second', _sealed('another'))
    monkeypatch.undo()

    assert refused == [failing]
    message = str(caught.value)
    assert os.path.dirname(path) in message and 'is replaced, but may not survive a power cut' in message
    assert KEY not in message
    # The change is in place: the error says durability is unknown, not that nothing was written
    assert [a.name for a in ring.list()] == ['work', 'second']
    assert ring.secret(stored.id) == SECRET


@pytest.mark.parametrize('answer', [errno.EINVAL, errno.EBADF], ids=['EINVAL', 'EBADF'])
def test_a_file_system_that_cannot_flush_a_folder_is_skipped_as_windows_is(ring, path, monkeypatch, answer):
    # A file system with no folder flush answers EINVAL or EBADF: the write stands, as on Windows
    refused = _folder_flush_failing(monkeypatch, path, flushing=answer)
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    monkeypatch.undo()

    # The key file's write and the keyring's each flushed the folder
    assert refused == ['fsync', 'fsync']
    assert ring.secret(stored.id) == SECRET


def test_a_replace_refused_while_another_process_holds_the_file_goes_through_once_it_lets_go(path, monkeypatch):
    # Windows refuses os.replace (WinError 5) while a scanner or the indexer holds a file just written;
    # the server's writes, and the tests' hand edits (_save), wait it out. A refusal that lasts is raised
    os.makedirs(os.path.dirname(path))
    real_replace = os.replace
    refusals = []

    def replace(source, target):
        if len(refusals) < 2:
            refusals.append(target)
            raise PermissionError(errno.EACCES, 'Access is denied')
        real_replace(source, target)

    monkeypatch.setattr(cf, '_REPLACE_TRIES', 3)
    monkeypatch.setattr(cf, '_REPLACE_PAUSE_SECS', 0)
    monkeypatch.setattr(os, 'replace', replace)
    _save(path, {'version': 1, 'accounts': []})
    assert refusals == [path, path] and _load(path) == {'version': 1, 'accounts': []}

    refusals.clear()
    monkeypatch.setattr(cf, '_REPLACE_TRIES', 2)
    with pytest.raises(PermissionError):
        _save(path, {'version': 1, 'accounts': [], 'choices': []})
    assert _load(path) == {'version': 1, 'accounts': []}


def test_two_writers_lose_nothing(path):
    # Two backends on one file stand for two processes: only the file lock serializes them
    errors = []

    def write(prefix):
        backend = FileKeyringBackend(path)
        try:
            for n in range(8):
                backend.create(ORG, 'user', USER, 'openai', f'{prefix}-{n}', _sealed(f'{prefix}-secret-{n}'))
        except Exception as e:  # reported below, so a failure names itself
            errors.append(e)

    threads = [threading.Thread(target=write, args=(prefix,)) for prefix in ('a', 'b')]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    reader = FileKeyringBackend(path)
    accounts = reader.list()
    assert len(accounts) == 16
    for account in accounts:
        prefix, n = account.name.split('-')
        assert reader.secret(account.id) == _sealed(f'{prefix}-secret-{n}')


def test_a_change_on_disk_is_seen_without_a_restart(ring, path):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    assert ring.get(stored.id) is not None

    # another process (the management API in another worker, say) writes
    FileKeyringBackend(path).create(ORG, 'org', ORG, 'openai', 'shared', SECRET)
    assert [a.name for a in ring.list()] == ['work', 'shared']

    # and a hand edit, same size and all, is seen too
    content = _load(path)
    content['accounts'][0]['status'] = 'disabled'
    _save(path, content)
    assert ring.get(stored.id) is None


# =============================================================================
# Corrupt files and key files
# =============================================================================


def _one_account(**overrides):
    # A keyring file with one well-formed account, the overrides applied to it.
    # Reading never opens a seal, so zero bytes of the right length stand in
    # for the nonce and the ciphertext
    account = {
        'id': '0' * 32,
        'org_id': ORG,
        'scope_kind': 'user',
        'scope_id': USER,
        'provider': 'openai',
        'name': 'work',
        'origin': '',
        'fields': {},
        'scopes': ['read'],
        'status': 'active',
        'created_at': '2026-11-30T18:04:05Z',
        'updated_at': '2026-11-30T18:04:05Z',
        'nonce': base64.b64encode(bytes(12)).decode(),
        'ciphertext': base64.b64encode(bytes(32)).decode(),
    }
    account.update(overrides)
    return {'version': 1, 'key_id': '0' * 32, 'accounts': [account]}


@pytest.mark.parametrize(
    'content',
    [
        b'not json ' + KEY.encode(),
        b'\xff\xfe' + KEY.encode(),
        json.dumps([KEY]).encode(),
        json.dumps({'accounts': []}).encode(),
        json.dumps({'version': True, 'accounts': []}).encode(),
        json.dumps({'version': 1, 'accounts': {KEY: 1}}).encode(),
        json.dumps({'version': 1, 'key_id': '0' * 32, 'accounts': [KEY]}).encode(),
        # A complete entry, so the parser reaches the name; "!" is a character no label carries
        json.dumps(_one_account(name=KEY + '!')).encode(),
        json.dumps({'version': 1, 'choices': [{'org_id': KEY}]}).encode(),
        json.dumps({'version': 1, 'choices': {KEY: 1}}).encode(),
        json.dumps({'version': 1, 'requirements': [{'org_id': ORG, 'pipeline_key': KEY}]}).encode(),
        json.dumps({'version': 1, 'requirements': KEY}).encode(),
        # Deeper than the JSON parser recurses: a RecursionError, not a parse error
        b'[' * 200_000 + json.dumps(KEY).encode() + b']' * 200_000,
    ],
    ids=[
        'not-json',
        'not-utf8',
        'not-an-object',
        'no-version',
        'version-true',
        'accounts-not-a-list',
        'account-not-an-object',
        'account-bad-name',
        'choice-incomplete',
        'choices-not-a-list',
        'requirement-incomplete',
        'requirements-not-a-list',
        'nested-too-deep',
    ],
)
def test_a_corrupt_file_is_an_error_naming_the_file_not_its_content(ring, path, content):
    os.makedirs(os.path.dirname(path))
    with open(path, 'wb') as f:
        f.write(content)
    with pytest.raises(CredentialsFileError) as caught:
        ring.list()
    message = str(caught.value)
    assert path in message
    assert KEY not in message
    # nothing chained to it either, whose message could quote the content (a UnicodeDecodeError would)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None or caught.value.__suppress_context__


def test_a_well_formed_entry_is_read(ring, path):
    # The baseline every malformed entry below differs from in one field
    os.makedirs(os.path.dirname(path))
    _save(path, _one_account())
    [account] = ring.list()
    assert (account.name, account.scopes) == ('work', ('read',))


@pytest.mark.parametrize(
    'field, value',
    [('name', KEY + '!'), ('scopes', {'read': False}), ('scopes', 'read'), ('scopes', None)],
    ids=['name-not-a-label', 'scopes-an-object', 'scopes-text', 'scopes-null'],
)
def test_a_malformed_account_field_is_named_and_not_quoted(ring, path, field, value):
    # Scopes as a JSON object would otherwise read as its keys ({"read": false} as ["read"])
    os.makedirs(os.path.dirname(path))
    _save(path, _one_account(**{field: value}))
    with pytest.raises(CredentialsFileError) as caught:
        ring.list()
    assert str(caught.value) == f'The keyring file {path} is corrupt: account 0 has no valid {field}'


def test_accounts_without_a_key_id_are_corrupt(ring, path):
    ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    content = _load(path)
    content['key_id'] = None
    _save(path, content)
    with pytest.raises(CredentialsFileError, match='key_id'):
        ring.list()


def test_a_file_from_a_newer_server_is_refused(ring, path):
    os.makedirs(os.path.dirname(path))
    _save(path, {'version': 2, 'accounts': []})
    with pytest.raises(CredentialsFileError, match='newer'):
        ring.list()


def test_a_missing_key_file_is_an_error_and_is_never_made_again(ring, path):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    os.remove(ring.key_path)
    with pytest.raises(CredentialsFileError) as caught:
        ring.secret(stored.id)
    assert ring.key_path in str(caught.value)
    # a new key would leave the old secrets sealed for good, so a write refuses too
    with pytest.raises(CredentialsFileError):
        ring.create(ORG, 'user', USER, 'openai', 'second', SECRET)
    assert not os.path.exists(ring.key_path)


def test_a_wrong_key_file_is_an_error_naming_it(ring):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    with open(ring.key_path, 'wb') as f:
        f.write(os.urandom(32))
    with pytest.raises(CredentialsFileError, match='is not the key') as caught:
        ring.secret(stored.id)
    assert ring.key_path in str(caught.value)


@pytest.mark.parametrize('size', [0, 31, 33])
def test_a_key_file_of_the_wrong_size_is_an_error(ring, size):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    with open(ring.key_path, 'wb') as f:
        f.write(b'k' * size)
    with pytest.raises(CredentialsFileError, match='32-byte') as caught:
        ring.secret(stored.id)
    assert 'kkkk' not in str(caught.value)


def test_a_new_key_is_made_once_no_account_is_left(ring):
    first = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    ring.delete(first.id, org_id=ORG)
    os.remove(ring.key_path)
    second = ring.create(ORG, 'user', USER, 'openai', 'work', _sealed('fresh'))
    assert ring.secret(second.id) == _sealed('fresh')


def test_a_keyring_file_cannot_be_its_own_key_file(tmp_path):
    with pytest.raises(ValueError):
        FileKeyringBackend(str(tmp_path / 'credentials.key'))


# =============================================================================
# Permissions
# =============================================================================


@pytest.mark.skipif(os.name == 'nt', reason='POSIX mode bits')
def test_both_files_are_0600_on_posix(ring, path):
    # A umask that would leave a plainly created file readable by everyone
    old = os.umask(0o000)
    try:
        ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    finally:
        os.umask(old)
    for name in (path, ring.key_path):
        assert os.stat(name).st_mode & 0o777 == 0o600


@pytest.mark.skipif(os.name != 'nt', reason='Windows access lists')
def test_both_files_are_this_users_alone_on_windows(ring, path):
    win32api = pytest.importorskip('win32api')
    win32security = pytest.importorskip('win32security')
    ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
    me = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    for name in (path, ring.key_path):
        descriptor = win32security.GetFileSecurity(name, win32security.DACL_SECURITY_INFORMATION)
        control, _ = descriptor.GetSecurityDescriptorControl()
        assert control & win32security.SE_DACL_PROTECTED
        dacl = descriptor.GetSecurityDescriptorDacl()
        assert dacl.GetAceCount() == 1
        assert dacl.GetAce(0)[2] == me


def _refuse_access_lists(monkeypatch):
    win32security = pytest.importorskip('win32security')

    def refuse(*args, **kwargs):
        raise RuntimeError('access list refused')

    monkeypatch.setattr(win32security, 'SetNamedSecurityInfo', refuse)


@pytest.mark.skipif(os.name != 'nt', reason='Windows access lists')
@pytest.mark.parametrize('cause', ['no-pywin32', 'refused'])
def test_a_key_file_windows_cannot_make_private_is_never_written(ring, path, monkeypatch, cause):
    if cause == 'no-pywin32':
        # None in sys.modules makes the import fail, as it does where pywin32 is not installed
        monkeypatch.setitem(sys.modules, 'win32security', None)
    else:
        _refuse_access_lists(monkeypatch)

    with pytest.raises(CredentialsFileError) as caught:
        ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    message = str(caught.value)
    assert ring.key_path in message
    assert 'cannot be limited to this user' in message
    assert KEY not in message

    # Neither file is there, nor a temporary one with the key in it
    assert not os.path.exists(ring.key_path)
    assert not os.path.exists(path)
    assert [name for name in os.listdir(os.path.dirname(path)) if name.endswith('.tmp')] == []


@pytest.mark.skipif(os.name != 'nt', reason='Windows access lists')
def test_a_keyring_file_windows_cannot_make_private_is_left_as_it_was(ring, path, monkeypatch):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    with open(path, 'rb') as f:
        before = f.read()

    _refuse_access_lists(monkeypatch)
    with pytest.raises(CredentialsFileError) as caught:
        ring.update(stored.id, org_id=ORG, status='disabled')
    assert path in str(caught.value)
    monkeypatch.undo()

    with open(path, 'rb') as f:
        assert f.read() == before
    assert ring.get(stored.id) is not None


def test_the_module_logs_nothing_secret(ring, caplog):
    caplog.set_level('DEBUG', logger=cf.__name__)
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    ring.secret(stored.id)
    ring.update(stored.id, org_id=ORG, secret=_sealed('rotated-' + KEY))
    assert KEY not in caplog.text


# =============================================================================
# A connection's id
# =============================================================================


def test_a_connections_id_is_stable_its_own_and_no_secret(ring, path, tmp_path):
    """The id a node keys its state by: the row's alone, kept through edits, never the row id or the key."""
    import re

    one = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET, origin='https://api.openai.com')
    two = ring.create(ORG, 'user', USER, 'openai', 'other', SECRET, origin='https://api.openai.com')
    first = ring.connection_id(one.id)
    assert re.fullmatch(r'[0-9a-f]{32}', first)
    # the same connection, the same id: from another backend on the file, after a key rotation and a rename
    assert FileKeyringBackend(path).connection_id(one.id) == first
    ring.update(one.id, org_id=ORG, secret=_sealed('sk-rotated-0000000000000000'), name='renamed')
    assert ring.connection_id(one.id) == first
    # another connection holding the same key: another id
    assert ring.connection_id(two.id) != first
    # it is neither the row's id nor anything of the key file
    assert one.id not in first and first not in one.id
    with open(ring.key_path, 'rb') as handle:
        assert first.encode() not in handle.read()
    # another server's keyring (another key) gives another id for the same row id
    other = FileKeyringBackend(str(tmp_path / 'elsewhere' / 'credentials.json'))
    other.create(ORG, 'user', USER, 'openai', 'x', SECRET, origin='https://api.openai.com')
    from ai.credentials.keyring import connection_id_from

    with open(other.key_path, 'rb') as handle:
        assert connection_id_from(handle.read(), one.id) != first


# ==== update's row_check: the row as this write would keep it ========================


def test_a_row_check_sees_the_row_this_write_would_keep_and_the_secret_it_would_hold(ring):
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=['docs', 'invoices'])
    ring.add_scopes(ORG, stored.id, ['reports'])
    seen = []

    def check(after, read_secret):
        seen.append((dict(after.fields), after.scopes, read_secret()))

    # A fields save with a scope edit, keeping the secret: the edit applied to what the file holds, the kept secret
    ring.update(
        stored.id,
        org_id=ORG,
        fields={'url': 'https://q'},
        scope_edit=ScopeEdit.between(['docs', 'invoices'], ['docs']),
        row_check=check,
    )
    # A rotation: the new secret, not the kept one
    ring.update(stored.id, org_id=ORG, secret=_sealed('rotated'), row_check=check)

    assert seen == [
        ({'url': 'https://q'}, ('docs', 'reports'), {'apikey': KEY}),
        ({'url': 'https://q'}, ('docs', 'reports'), {'apikey': 'rotated'}),
    ]


def test_a_row_check_that_refuses_leaves_the_file_as_it_was(ring, path):
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=['docs'])
    before = _load(path)

    def refuse(after, read_secret):
        raise ValueError('the connection would hold no group')

    with pytest.raises(ValueError, match='no group'):
        ring.update(stored.id, org_id=ORG, fields={'url': 'https://q'}, secret=_sealed('new'), row_check=refuse)

    assert _load(path) == before
    assert ring.get(stored.id).fields == {} and json.loads(ring.secret(stored.id)) == {'apikey': KEY}


# =============================================================================
# A secret edit: each given field replaces its own, every other held field kept
# =============================================================================

#: A database login's four optional secret fields, as one connection holds them
DB_SECRET = {
    'password': 'db-pass-0001',
    'readPassword': 'read-pass-0001',
    'sslkey': 'client-key-pem-0001',
    'sslpassword': 'key-pass-0001',
}


class _MovingGuard:
    """A key guard for an update that moves the row's host: the destination it states is the row's."""

    carries_key = True

    def check(self, row, holds_key):
        """The destination stated is where the row sends its key: nothing to refuse here."""

    def moved(self, row):
        """The sending field the update changes on the row."""
        return ('host',)


def test_changing_the_password_keeps_the_read_password_and_client_key(ring, path):
    # The form sends only the field typed: before, the file replaced the held fields with it and dropped the rest
    from ai.credentials.keyring import SecretEdit

    stored = ring.create(ORG, 'user', USER, 'postgres', 'db', json.dumps(DB_SECRET))
    before = _load(path)['accounts'][0]

    ring.update(stored.id, org_id=ORG, secret_edit=SecretEdit.of({'password': 'db-pass-0002'}))

    after = _load(path)['accounts'][0]
    assert json.loads(ring.secret(stored.id)) == {**DB_SECRET, 'password': 'db-pass-0002'}
    assert after['nonce'] != before['nonce'] and 'db-pass-0002' not in json.dumps(_load(path))


def test_two_saves_each_edit_the_secret_held_at_their_write(ring):
    # Two forms loaded together: each edit is applied to what the file holds when it writes, so neither undoes the other
    from ai.credentials.keyring import SecretEdit

    stored = ring.create(ORG, 'user', USER, 'postgres', 'db', json.dumps(DB_SECRET))

    ring.update(stored.id, org_id=ORG, secret_edit=SecretEdit.of({'password': 'db-pass-0002'}))
    ring.update(stored.id, org_id=ORG, secret_edit=SecretEdit.of({'readPassword': 'read-pass-0002'}))

    assert json.loads(ring.secret(stored.id)) == {
        **DB_SECRET,
        'password': 'db-pass-0002',
        'readPassword': 'read-pass-0002',
    }


def test_a_secret_edit_on_an_update_that_moves_the_key_is_refused_and_writes_nothing(ring, path):
    # The kept fields would go where the update moves the row: only a secret given whole may move it
    from ai.credentials.keyring import SecretEdit
    from ai.credentials.origins import KeyNotCarried

    stored = ring.create(ORG, 'user', USER, 'postgres', 'db', json.dumps(DB_SECRET), fields={'host': 'db.example'})
    before = _load(path)

    with pytest.raises(KeyNotCarried) as refused:
        ring.update(
            stored.id,
            org_id=ORG,
            fields={'host': 'elsewhere.example'},
            secret_edit=SecretEdit.of({'password': 'db-pass-0002'}),
            key_guard=_MovingGuard(),
        )

    assert refused.value.moved == ('host',)
    assert _load(path) == before


def test_a_secret_edit_beside_a_whole_secret_or_giving_no_field_is_refused(ring, path):
    from ai.credentials.keyring import SecretEdit

    stored = ring.create(ORG, 'user', USER, 'postgres', 'db', json.dumps(DB_SECRET))
    before = _load(path)

    for given, field in (
        ({'secret': _sealed('rotated'), 'secret_edit': SecretEdit.of({'password': 'db-pass-0002'})}, 'secret'),
        ({'secret_edit': SecretEdit()}, 'secretFields'),
        ({'secret_edit': SecretEdit.of({'password': ''})}, None),
    ):
        with pytest.raises(CredentialsInvalid) as refused:
            ring.update(stored.id, org_id=ORG, **given)
        if field is not None:
            assert refused.value.field == field
        assert 'db-pass' not in str(refused.value)
    assert _load(path) == before


def test_a_secret_edit_of_a_secret_that_does_not_open_writes_nothing(ring, path):
    # The fields left out cannot be read, so they cannot be kept: refused naming the file, never a value
    from ai.credentials.keyring import SecretEdit

    stored = ring.create(ORG, 'user', USER, 'postgres', 'db', json.dumps(DB_SECRET))
    content = _load(path)
    sealed = bytearray(base64.b64decode(content['accounts'][0]['ciphertext']))
    sealed[0] ^= 0x01
    content['accounts'][0]['ciphertext'] = base64.b64encode(bytes(sealed)).decode()
    _save(path, content)

    with pytest.raises(CredentialsFileError) as refused:
        ring.update(stored.id, org_id=ORG, secret_edit=SecretEdit.of({'password': 'db-pass-0002'}))

    assert path in str(refused.value) and 'db-pass' not in str(refused.value)
    assert _load(path) == content


def test_a_secret_edit_removes_the_fields_it_clears_and_keeps_the_others(ring):
    from ai.credentials.keyring import SecretEdit

    stored = ring.create(ORG, 'user', USER, 'postgres', 'db', json.dumps(DB_SECRET))

    ring.update(stored.id, org_id=ORG, secret_edit=SecretEdit.of({}, ['readPassword', 'sslpassword']))
    assert json.loads(ring.secret(stored.id)) == {'password': 'db-pass-0001', 'sslkey': 'client-key-pem-0001'}

    # Set and remove in one edit; removing one no longer held removes nothing
    ring.update(
        stored.id, org_id=ORG, secret_edit=SecretEdit.of({'password': 'db-pass-0002'}, ['sslkey', 'readPassword'])
    )
    assert json.loads(ring.secret(stored.id)) == {'password': 'db-pass-0002'}


def test_a_secret_edit_that_gives_and_removes_one_field_is_refused(ring, path):
    from ai.credentials.keyring import SecretEdit

    stored = ring.create(ORG, 'user', USER, 'postgres', 'db', json.dumps(DB_SECRET))
    before = _load(path)

    with pytest.raises(CredentialsInvalid) as refused:
        ring.update(
            stored.id, org_id=ORG, secret_edit=SecretEdit(fields=(('password', 'x' * 12),), clear=('password',))
        )

    assert refused.value.field == 'clearSecretFields' and 'x' * 12 not in str(refused.value)
    assert _load(path) == before


# =============================================================================
# The revision: every write of a row moves it by one
# =============================================================================


def _revision(path, index=0):
    # The row's revision as the file holds it: a disabled row's too, which get() does not answer
    return _load(path)['accounts'][index]['revision']


def test_a_new_row_is_revision_0_and_every_kind_of_write_moves_it_by_exactly_one(ring, path):
    # The server folds the revision into a node's resolved value, so a write that left it alone would leave
    # a node on the old secret: each kind of write is listed, a secret-only rotation and a status change included
    from ai.credentials.keyring import SecretEdit

    stored = ring.create(
        ORG, 'user', USER, 'postgres', 'db', json.dumps(DB_SECRET), fields={'host': 'db.example'}, scopes=['read']
    )
    assert ring.get(stored.id).revision == '0' and _revision(path) == 0

    writes = [
        ('fields', lambda: ring.update(stored.id, org_id=ORG, fields={'host': 'db2.example'})),
        ('a whole secret', lambda: ring.update(stored.id, org_id=ORG, secret=json.dumps(DB_SECRET))),
        (
            'a secret edit',
            lambda: ring.update(stored.id, org_id=ORG, secret_edit=SecretEdit.of({'password': 'db-pass-0002'})),
        ),
        (
            'a scope edit',
            lambda: ring.update(stored.id, org_id=ORG, scope_edit=ScopeEdit.between(['read'], ['read', 'write'])),
        ),
        ('scopes replaced', lambda: ring.update(stored.id, org_id=ORG, scopes=['read'])),
        ('a rename', lambda: ring.update(stored.id, org_id=ORG, name='renamed')),
        ('an origin', lambda: ring.update(stored.id, org_id=ORG, origin='https://db.example')),
        ('disabled', lambda: ring.update(stored.id, org_id=ORG, status='disabled')),
        ('enabled again', lambda: ring.update(stored.id, org_id=ORG, status='active')),
        ('add_scopes', lambda: ring.add_scopes(ORG, stored.id, ['docs'])),
    ]
    for expected, (what, write) in enumerate(writes, start=1):
        write()
        assert _revision(path) == expected, what
        # A disabled row is not answered; every other is, its revision as text
        ref = ring.get(stored.id)
        if what == 'disabled':
            assert ref is None
        else:
            assert ref.revision == str(expected), what

    # A refused write writes nothing, so it moves nothing
    with pytest.raises(CredentialsInvalid):
        ring.update(stored.id, org_id=ORG, status='paused')
    assert ring.get(stored.id).revision == str(len(writes))


def test_each_row_keeps_its_own_revision(ring, path):
    # A write of one row moves that row's alone: another row's nodes keep their IGlobals
    first = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    second = ring.create(ORG, 'user', USER, 'openai', 'other', SECRET)

    ring.update(first.id, org_id=ORG, fields={'region': 'eu'})

    assert (ring.get(first.id).revision, ring.get(second.id).revision) == ('1', '0')
    assert (_revision(path, 0), _revision(path, 1)) == (1, 0)


def test_a_row_written_before_revisions_reads_as_0_and_its_next_write_makes_it_1(ring, path):
    # A file an older server wrote has no revision on its rows: it opens, and the count starts from there
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    content = _load(path)
    del content['accounts'][0]['revision']
    _save(path, content)

    assert ring.get(stored.id).revision == '0'

    ring.update(stored.id, org_id=ORG, fields={'region': 'eu'})

    assert ring.get(stored.id).revision == '1' and _revision(path) == 1


def test_a_field_this_version_does_not_know_survives_every_rewrite(ring, path):
    # A newer server's field on a row: this version rewrites the whole file on every write, so a key it
    # dropped would be lost to the newer server for good. Read back from disk, never the cache
    first = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    second = ring.create(ORG, 'user', USER, 'openai', 'other', SECRET)
    content = _load(path)
    content['accounts'][0]['future_field'] = {'x': 1}
    _save(path, content)

    # A write of that very row, one that seals its secret again (a rename), and a write of another row
    ring.update(first.id, org_id=ORG, fields={'region': 'eu'})
    assert _load(path)['accounts'][0]['future_field'] == {'x': 1}
    ring.update(first.id, org_id=ORG, name='renamed')
    assert _load(path)['accounts'][0]['future_field'] == {'x': 1}
    ring.update(second.id, org_id=ORG, name='renamed-too')
    ring.add_scopes(ORG, second.id, ['docs'])

    on_disk = _load(path)['accounts']
    assert on_disk[0]['future_field'] == {'x': 1}
    assert 'future_field' not in on_disk[1]
    # The row it rides on still works as it did: its write landed and its secret opens
    assert dict(ring.get(first.id).fields) == {'region': 'eu'} and ring.get(first.id).name == 'renamed'
    assert ring.secret(first.id) == SECRET


@pytest.mark.parametrize('value', [True, -1, '3', 1.5, None], ids=['true', 'negative', 'text', 'fraction', 'null'])
def test_a_malformed_revision_is_corrupt_and_named(ring, path, value):
    # A bool is an int to Python: it is refused all the same, as a count of writes is never true
    os.makedirs(os.path.dirname(path))
    _save(path, _one_account(revision=value))
    with pytest.raises(CredentialsFileError) as caught:
        ring.list()
    assert str(caught.value) == f'The keyring file {path} is corrupt: account 0 has no valid revision'
