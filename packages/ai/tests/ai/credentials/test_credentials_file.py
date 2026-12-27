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
where it was sealed, a lookup by name through the levels given in order,
writes that are whole or absent, and errors that name a file but never quote
it.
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
        scopes={'model': ['gpt-4o', 'gpt-4o-mini']},
    )
    assert isinstance(stored, StoredAccount)
    assert stored.status == 'active'
    assert stored.org_id == ORG
    assert dict(stored.scopes) == {'model': ('gpt-4o', 'gpt-4o-mini')}
    assert ring.secret(stored.id) == SECRET

    ref = ring.get(stored.id)
    assert ref.row_id == stored.id
    assert ref.scope == 'user'
    assert (ref.provider, ref.name, ref.origin) == ('openai', 'work', 'https://api.openai.com')
    assert dict(ref.fields) == {'region': 'us'}
    assert dict(ref.scopes) == {'model': ('gpt-4o', 'gpt-4o-mini')}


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
    assert ring.named(org_id=ORG, levels=[('user', USER)], provider='openai', name='work') is None
    assert ring.list() == []
    assert ring.get('0' * 32) is None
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
# Orgs and status
# =============================================================================


def test_nothing_crosses_an_org(ring):
    # A person's own account in org A, and one of the same person, type and name in org B
    own = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET).id
    in_b = ring.create('org-2', 'user', USER, 'openai', 'work', _sealed('org-b-key')).id

    # Each org's name finds that org's account alone, and each org lists its own
    levels = [('user', USER), ('team', TEAM)]
    assert ring.named(org_id='org-2', levels=levels, provider='openai', name='work').row_id == in_b
    assert ring.named(org_id=ORG, levels=levels, provider='openai', name='work').row_id == own
    assert [account.id for account in ring.list(org_id='org-2')] == [in_b]


def test_an_org_account_names_its_own_org(ring):
    with pytest.raises(CredentialsInvalid) as caught:
        ring.create(ORG, 'org', 'org-2', 'openai', 'shared', SECRET)
    assert caught.value.field == 'scope_id'


@pytest.mark.parametrize('status', ['disabled', 'auth_required'])
def test_an_inactive_account_is_skipped_everywhere(ring, status):
    stored = ring.create(ORG, 'user', USER, 'openai', 'a-personal', SECRET)
    ring.update(stored.id, org_id=ORG, status=status)
    assert ring.get(stored.id) is None
    with pytest.raises(AccountInactive):
        ring.secret(stored.id)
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


#: Calls a keyring has none of: a node names its connection, so no store keeps a choice of one or what a pipeline
#: needs, nor lists a type's rows to choose from (usable); what a connection allows changes by update (no add_scopes)
CHOOSING_CALLS = ('choice', 'set_choice', 'choices_of', 'put_requirements', 'requirements', 'usable', 'add_scopes')


def test_the_backend_meets_the_keyring_protocol(ring):
    from ai.credentials.keyring import AccountRef, KeyringBackend

    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    assert isinstance(ring.get(stored.id), AccountRef)
    for method in (name for name in vars(KeyringBackend) if not name.startswith('_')):
        assert callable(getattr(ring, method, None)), method
    assert [name for name in CHOOSING_CALLS if hasattr(ring, name)] == []


def test_the_fields_handed_out_cannot_change_the_keyring(ring):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET, fields={'nested': {'a': 1}})
    ref = ring.get(stored.id)
    with pytest.raises(TypeError):
        ref.fields['nested'] = 2
    ref.fields['nested']['a'] = 99
    assert ring.get(stored.id).fields['nested'] == {'a': 1}


# =============================================================================
# Delete, and what a file may hold beside its accounts
# =============================================================================


def test_snapshot_reads_consistent_accounts_and_name_lookups_across_concurrent_writes(ring):
    levels = [('user', USER)]
    first = ring.create(ORG, 'user', USER, 'openai', 'first', SECRET).id

    snap = ring.snapshot()

    # A write after the snapshot does not tear it: its rows and its lookups by name are one version
    ring.delete(first, org_id=ORG)
    second = ring.create(ORG, 'user', USER, 'openai', 'second', SECRET).id

    assert [row.id for row in snap.list(org_id=ORG)] == [first]
    assert snap.named(org_id=ORG, levels=levels, provider='openai', name='first').row_id == first
    assert snap.named(org_id=ORG, levels=levels, provider='openai', name='second') is None

    after = ring.snapshot()
    assert [row.id for row in after.list(org_id=ORG)] == [second]
    assert after.named(org_id=ORG, levels=levels, provider='openai', name='first') is None
    assert after.named(org_id=ORG, levels=levels, provider='openai', name='second').row_id == second


def test_deleting_an_account_removes_it_alone(ring):
    doomed = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET).id
    kept = ring.create(ORG, 'user', USER, 'openai', 'kept', SECRET).id

    ring.delete(doomed, org_id=ORG)
    assert [account.id for account in ring.list()] == [kept]
    assert ring.get(doomed) is None and ring.get(kept) is not None
    with pytest.raises(AccountNotFound):
        ring.delete(doomed, org_id=ORG)


def _choices_of(row_id):
    # A choice of the person's own account for one node, as a file written with choices holds it
    return [
        {
            'org_id': ORG,
            'owner_kind': 'user',
            'owner_id': USER,
            'pipeline_key': 'dev.pipe-1',
            'node_id': 'llm_1',
            'credential_id': row_id,
            'updated_at': '2026-11-29T09:10:11Z',
        }
    ]


def _requirements(row_id):
    # What one node of a pipeline needs, as a file written with requirements holds it
    return [
        {
            'org_id': ORG,
            'pipeline_key': 'dev.pipe-1',
            'node_id': 'llm_1',
            'type': 'openai',
            'scopes': ['read'],
            'title': 'Chat',
            'pipeline': 'Doc brain',
            'recorded_by': USER,
            'updated_at': '2026-11-29T09:10:11Z',
        }
    ]


@pytest.mark.parametrize(
    'choices, requirements',
    [
        (_choices_of, _requirements),
        (lambda row_id: {KEY: 1}, lambda row_id: KEY),
        (lambda row_id: [{'org_id': KEY}], lambda row_id: [{'org_id': ORG, 'pipeline_key': KEY}]),
    ],
    ids=['well-formed', 'not-lists', 'incomplete-entries'],
)
def test_a_file_holding_choices_and_requirements_opens_and_the_next_write_leaves_them_out(
    ring, path, choices, requirements
):
    mine = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET).id
    content = _load(path)
    content['choices'] = choices(mine)
    content['requirements'] = requirements(mine)
    _save(path, content)

    # Opens, whatever the two hold, and its accounts read as before
    try:
        listed = [account.id for account in FileKeyringBackend(path).list()]
    except CredentialsFileError as error:
        pytest.fail(f'a file holding choices and requirements was refused: {error}')
    assert listed == [mine] and ring.secret(mine) == SECRET

    # Any write: here an account added. The file keeps its version and its accounts, and neither array
    ring.create(ORG, 'user', USER, 'anthropic', 'work', SECRET)
    written = _load(path)
    assert sorted(written) == ['accounts', 'key_id', 'version']
    assert written['version'] == 1 and len(written['accounts']) == 2


# =============================================================================
# Scopes: what an account allows, by setting name
# =============================================================================

#: A map of every kind an account holds: all choices, choices holding "/", text values and a pattern, a range
ALLOWS = {
    'model': '*',
    'models': ['models/gemini-2.5-pro'],
    'database': ['sales', 'logs-*'],
    'size': {'min': 1, 'max': 8},
}


def test_an_accounts_map_of_what_it_allows_round_trips_through_the_file(ring, path):
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=ALLOWS)
    assert dict(stored.scopes) == {**ALLOWS, 'models': ('models/gemini-2.5-pro',), 'database': ('sales', 'logs-*')}
    assert _load(path)['accounts'][0]['scopes'] == ALLOWS
    # Read back by the resolver as the map it is, and replaced whole by an update
    assert dict(ring.get(stored.id).scopes['size']) == {'min': 1, 'max': 8}
    updated = ring.update(stored.id, org_id=ORG, scopes={'database': ['docs']})
    assert _load(path)['accounts'][0]['scopes'] == {'database': ['docs']}
    assert dict(updated.scopes) == {'database': ('docs',)}


def test_a_text_setting_allowing_every_value_round_trips_through_the_file(ring, path):
    """``["*"]``, what a new connection allows for a text setting, is stored and read back as it is."""
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes={'collection': ['*'], 'model': '*'})
    assert _load(path)['accounts'][0]['scopes'] == {'collection': ['*'], 'model': '*'}
    assert dict(ring.get(stored.id).scopes) == {'collection': ('*',), 'model': '*'}


@pytest.mark.parametrize(
    'scopes',
    [['docs'], {'model': 'all'}, {'model': [f'm{i}' for i in range(257)]}, {'size': {'min': 2, 'max': 1}}],
    ids=['a-flat-list', 'a-word', 'over-256', 'a-backwards-range'],
)
def test_a_map_the_keyring_does_not_store_is_refused_as_it_is_given(ring, scopes):
    with pytest.raises(CredentialsInvalid) as refused:
        ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes=scopes)
    assert refused.value.field == 'scopes'
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes={'collection': ['docs']})
    with pytest.raises(CredentialsInvalid):
        ring.update(stored.id, org_id=ORG, scopes=scopes)
    assert dict(ring.get(stored.id).scopes) == {'collection': ('docs',)}


def test_an_old_flat_list_in_the_file_reads_as_allowing_nothing_and_the_next_write_stores_the_map(ring, path):
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes={'collection': ['docs']})
    content = _load(path)
    content['accounts'][0]['scopes'] = ['write', 'docs']
    _save(path, content)

    # The keyring still opens, and the account allows nothing
    assert dict(ring.get(stored.id).scopes) == {}
    ring.update(stored.id, org_id=ORG, name='renamed')
    assert _load(path)['accounts'][0]['scopes'] == {}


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
        stored.id, org_id=ORG, name='personal', origin='https://example.test', fields={'a': 1}, scopes={'model': '*'}
    )
    assert (renamed.name, renamed.origin, dict(renamed.fields), dict(renamed.scopes)) == (
        'personal',
        'https://example.test',
        {'a': 1},
        {'model': '*'},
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


# =============================================================================
# Names: the one rule, and the lookup by name
# =============================================================================

#: The message a name the rule refuses is refused with
_BAD_NAME = 'A connection name is 1 to 64 letters, digits, spaces, "-", "_" or ".", not {!r}'

#: A person's levels, in the order a run looks a name up in
LEVELS = [('user', USER), ('team', TEAM), ('org', ORG)]


@pytest.mark.parametrize(
    'given, stored',
    [('Sales DB', 'Sales DB'), ('Sales  DB ', 'Sales DB'), ('  a . b_c-d  ', 'a . b_c-d'), ('x' * 64, 'x' * 64)],
)
def test_a_name_with_spaces_dots_dashes_and_underscores_is_stored_cleaned(ring, path, given, stored):
    created = ring.create(ORG, 'user', USER, 'openai', given, SECRET)
    assert created.name == stored
    assert _load(path)['accounts'][0]['name'] == stored
    # The cleaned name is the one the secret is sealed to
    assert ring.secret(created.id) == SECRET


def test_a_rename_is_stored_cleaned(ring):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    assert ring.update(stored.id, org_id=ORG, name=' Sales   DB').name == 'Sales DB'
    assert ring.secret(stored.id) == SECRET


@pytest.mark.parametrize('name', ['a/b', 'a~b', 'naïve', 'x' * 65, '', '    ', 'a\tb', None, 7])
def test_a_name_outside_the_rule_is_refused_with_its_message(ring, path, name):
    with pytest.raises(CredentialsInvalid) as caught:
        ring.create(ORG, 'user', USER, 'openai', name, SECRET)
    assert caught.value.field == 'name'
    assert str(caught.value) == _BAD_NAME.format(name)
    assert not os.path.exists(path)

    if name is None:
        # An update's None keeps the name
        return
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    with pytest.raises(CredentialsInvalid) as caught:
        ring.update(stored.id, org_id=ORG, name=name)
    assert (caught.value.field, str(caught.value)) == ('name', _BAD_NAME.format(name))
    assert ring.list()[0].name == 'work'


def test_names_differing_only_by_case_are_one_name_at_create(ring):
    ring.create(ORG, 'user', USER, 'openai', 'Work', SECRET)
    for name in ('work', 'WORK', ' wOrK '):
        with pytest.raises(AccountExists) as caught:
            ring.create(ORG, 'user', USER, 'openai', name, _sealed('again'))
        assert caught.value.field == 'name'
    assert [a.name for a in ring.list()] == ['Work']


def test_names_differing_only_by_case_are_one_name_at_rename(ring):
    ring.create(ORG, 'user', USER, 'openai', 'Work', SECRET)
    other = ring.create(ORG, 'user', USER, 'openai', 'home', SECRET)
    with pytest.raises(AccountExists):
        ring.update(other.id, org_id=ORG, name='work')
    assert sorted(a.name for a in ring.list()) == ['Work', 'home']


def test_a_connection_may_be_renamed_to_its_own_name_in_other_capitals(ring):
    stored = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    assert ring.update(stored.id, org_id=ORG, name='Work').name == 'Work'
    assert ring.secret(stored.id) == SECRET


def test_the_same_name_in_other_capitals_at_another_level_or_of_another_type_is_another_connection(ring):
    ring.create(ORG, 'user', USER, 'openai', 'Work', SECRET)
    ring.create(ORG, 'team', TEAM, 'openai', 'work', SECRET)
    ring.create(ORG, 'org', ORG, 'openai', 'WORK', SECRET)
    ring.create(ORG, 'user', USER, 'anthropic', 'work', SECRET)
    ring.create(ORG, 'user', 'user-2', 'openai', 'work', SECRET)
    ring.create('org-2', 'user', USER, 'openai', 'work', SECRET)
    assert len(ring.list()) == 6


def test_a_file_holding_two_names_differing_only_by_case_is_corrupt(ring, path):
    content = _one_account(name='Work')
    content['accounts'].append(dict(content['accounts'][0], id='1' * 32, name='work'))
    os.makedirs(os.path.dirname(path))
    _save(path, content)
    with pytest.raises(CredentialsFileError) as caught:
        ring.list()
    assert str(caught.value) == (
        f'The keyring file {path} is corrupt: two accounts have the same org, scope, provider and name'
    )


def test_a_file_holding_a_name_not_in_its_stored_form_is_corrupt(ring, path):
    os.makedirs(os.path.dirname(path))
    _save(path, _one_account(name='Sales  DB'))
    with pytest.raises(CredentialsFileError) as caught:
        ring.list()
    assert str(caught.value) == f'The keyring file {path} is corrupt: account 0 has no valid name'


def _named(ring, name, levels=LEVELS, provider='openai', org_id=ORG):
    # The lookup by name, asserted to exist first
    lookup = getattr(ring, 'named', None)
    assert callable(lookup), 'the file keyring looks a connection up by name'
    return lookup(org_id=org_id, levels=levels, provider=provider, name=name)


@pytest.mark.parametrize('asked', ['sales db', 'SALES DB', 'Sales DB', '  sales   DB '])
def test_named_finds_a_connection_whatever_the_capitals_and_spaces(ring, asked):
    stored = ring.create(ORG, 'user', USER, 'openai', 'Sales DB', SECRET)
    found = _named(ring, asked)
    assert found is not None and found.row_id == stored.id
    assert (found.scope, found.provider, found.name, found.status) == ('user', 'openai', 'Sales DB', 'active')


def test_named_answers_the_first_level_in_the_order_given_and_reads_no_later_one(ring):
    ids = {kind: ring.create(ORG, kind, owner, 'openai', 'Sales DB', SECRET).id for kind, owner in LEVELS}
    assert _named(ring, 'sales db').row_id == ids['user']
    assert _named(ring, 'sales db', levels=[('team', TEAM), ('org', ORG)]).row_id == ids['team']
    assert _named(ring, 'sales db', levels=[('org', ORG), ('user', USER)]).row_id == ids['org']
    # A level that holds no connection of the name is passed over
    assert _named(ring, 'sales db', levels=[('user', 'user-2'), ('org', ORG)]).row_id == ids['org']


@pytest.mark.parametrize('status', ['disabled', 'auth_required'])
def test_named_answers_a_connection_that_is_not_active_with_its_status_not_the_next_levels(ring, status):
    own = ring.create(ORG, 'user', USER, 'openai', 'Sales DB', SECRET).id
    ring.create(ORG, 'team', TEAM, 'openai', 'Sales DB', SECRET)
    ring.update(own, org_id=ORG, status=status)
    found = _named(ring, 'Sales DB')
    assert (found.row_id, found.status) == (own, status)


def test_named_finds_no_unknown_name_and_nothing_of_another_type_org_or_owner(ring):
    ring.create(ORG, 'user', USER, 'openai', 'Sales DB', SECRET)
    ring.create(ORG, 'user', 'user-2', 'openai', 'Other', SECRET)
    assert _named(ring, 'Marketing DB') is None
    assert _named(ring, 'Sales DB', provider='anthropic') is None
    assert _named(ring, 'Sales DB', org_id='org-2') is None
    assert _named(ring, 'Other') is None
    assert _named(ring, 'Sales DB', levels=[]) is None


def test_named_never_answers_an_internal_type(ring):
    from ai.credentials.keyring import RUN_LOG_KEY_TYPE

    ring.create(ORG, 'org', ORG, RUN_LOG_KEY_TYPE, 'run-log-key-g1', SECRET)
    assert _named(ring, 'run-log-key-g1', provider=RUN_LOG_KEY_TYPE) is None


@pytest.mark.parametrize('asked', ['Sales/DB', 'x' * 65, '', '   ', None, 7, 'STRAßE'])
def test_named_finds_nothing_for_a_name_that_could_never_be_stored(ring, asked):
    ring.create(ORG, 'user', USER, 'openai', 'x' * 64, SECRET)
    # Case-folded, "STRAßE" would read as "strasse"
    ring.create(ORG, 'user', USER, 'openai', 'STRASSE', SECRET)
    assert _named(ring, asked) is None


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
        {'name': 'a/b'},
        {'name': 'x' * 65},
        {'origin': 'a\nb'},
        {'fields': ['not', 'a', 'mapping']},
        {'fields': {1: 'x'}},
        {'fields': {'x': object()}},
        {'fields': {'x': float('nan')}},
        {'scopes': 'read'},
        {'scopes': ['read']},
        {'scopes': {'model': ['']}},
        {'scopes': {'model': ['a\nb']}},
        {'scopes': {'model': ['x' * 257]}},
        {'scopes': {'model': [7]}},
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
        _save(path, {'version': 1, 'accounts': [], 'key_id': None})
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


@pytest.mark.skipif(os.name == 'nt', reason='POSIX flock')
def test_a_held_write_lock_fails_after_the_wait_and_logs(ring, path, monkeypatch, caplog):
    import fcntl

    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path + '.lock', os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        monkeypatch.setattr(cf, '_LOCK_WAIT_SECS', 0.05)
        monkeypatch.setattr(cf, '_LOCK_PAUSE_SECS', 0.005)
        with caplog.at_level(logging.WARNING, logger=cf.__name__):
            with pytest.raises(CredentialsFileError, match='locked by another writer') as exc:
                ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
        assert path in str(exc.value)
        assert any(
            path in rec.getMessage() and 'locked by another writer' in rec.getMessage() for rec in caplog.records
        )
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    # A non-contention flock failure refuses right away instead of spinning until the deadline
    calls = []

    def fail_flock(_fd, _op):
        calls.append(1)
        raise OSError(errno.ENOLCK, 'no locks available')

    monkeypatch.setattr(cf, '_LOCK_WAIT_SECS', 10.0)
    monkeypatch.setattr(fcntl, 'flock', fail_flock)
    with pytest.raises(CredentialsFileError, match='cannot be locked for writing'):
        ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)
    assert len(calls) == 1


@pytest.mark.skipif(os.name == 'nt', reason='POSIX flock')
def test_a_waiting_write_does_not_block_reads_and_finishes_on_release(ring, path, monkeypatch):
    import fcntl

    existing = ring.create(ORG, 'user', USER, 'openai', 'first', SECRET)
    waiting = threading.Event()
    real_flock = fcntl.flock

    def tracked_flock(fd, op):
        try:
            return real_flock(fd, op)
        except BlockingIOError:
            waiting.set()
            raise

    monkeypatch.setattr(cf, '_LOCK_WAIT_SECS', 2.0)
    monkeypatch.setattr(cf, '_LOCK_PAUSE_SECS', 0.005)
    monkeypatch.setattr(fcntl, 'flock', tracked_flock)

    fd = os.open(path + '.lock', os.O_RDWR | os.O_CREAT, 0o600)
    real_flock(fd, fcntl.LOCK_EX)
    errors = []

    def write():
        try:
            ring.create(ORG, 'user', USER, 'openai', 'second', SECRET)
        except Exception as e:  # reported below
            errors.append(e)

    writer = threading.Thread(target=write)
    try:
        writer.start()
        assert waiting.wait(timeout=1.0), 'writer did not hit the held lock'
        # Reads on the same backend proceed while the writer waits for the file lock
        assert [a.name for a in ring.list()] == ['first']
        assert ring.get(existing.id) is not None
        assert writer.is_alive()
    finally:
        real_flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    writer.join(timeout=2.0)
    assert not writer.is_alive()
    assert errors == []
    assert [a.name for a in ring.list()] == ['first', 'second']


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
        'scopes': {'model': ['read']},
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
        # A complete entry, so the parser reaches the name; "!" is a character no name holds
        json.dumps(_one_account(name=KEY + '!')).encode(),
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
    assert (account.name, dict(account.scopes)) == ('work', {'model': ('read',)})


@pytest.mark.parametrize(
    'field, value',
    [('name', KEY + '!')],
    ids=['name-bad-character'],
)
def test_a_malformed_account_field_is_named_and_not_quoted(ring, path, field, value):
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
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes={'collection': ['docs', 'invoices']})
    seen = []

    def check(after, read_secret):
        seen.append((dict(after.fields), dict(after.scopes), read_secret()))

    # A fields save with a new map, keeping the secret
    ring.update(stored.id, org_id=ORG, fields={'url': 'https://q'}, scopes={'collection': ['docs']}, row_check=check)
    # A rotation: the new secret, not the kept one
    ring.update(stored.id, org_id=ORG, secret=_sealed('rotated'), row_check=check)

    assert seen == [
        ({'url': 'https://q'}, {'collection': ('docs',)}, {'apikey': KEY}),
        ({'url': 'https://q'}, {'collection': ('docs',)}, {'apikey': 'rotated'}),
    ]


def test_a_row_check_that_refuses_leaves_the_file_as_it_was(ring, path):
    stored = ring.create(ORG, 'user', USER, 'qdrant', 'work', SECRET, scopes={'collection': ['docs']})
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


def _keyless_move(host='elsewhere.example'):
    """The real guard of an update that moves the row's host and carries no key, as the command builds it."""
    from ai.credentials.credential_types import parse_type
    from ai.credentials.origins import KeyGuard

    from .types_fixture import field

    ctype = parse_type('db', {'label': 'Db', 'properties': [field('host'), *(field(name) for name in DB_SECRET)]})
    return KeyGuard(ctype, ('host',), (), (('host', host),), writes_fields=True)


def _held_db(ring):
    """A database connection at db.example holding two of the login's secret fields: its id."""
    secret = {'password': DB_SECRET['password'], 'sslkey': DB_SECRET['sslkey']}
    return ring.create(ORG, 'user', USER, 'postgres', 'db', json.dumps(secret), fields={'host': 'db.example'}).id


def test_a_move_whose_edit_removes_every_held_secret_field_is_written(ring):
    """A connection leaving a credential mode for one that holds no secret: it takes no key to the new place."""
    from ai.credentials.keyring import SecretEdit

    row_id = _held_db(ring)

    ring.update(
        row_id,
        org_id=ORG,
        fields={'host': 'elsewhere.example'},
        secret_edit=SecretEdit.of({}, ['password', 'sslkey']),
        key_guard=_keyless_move(),
    )

    assert ring.get(row_id).fields == {'host': 'elsewhere.example'}
    assert json.loads(ring.secret(row_id)) == {}


@pytest.mark.parametrize(
    'edit',
    [
        {'fields': {}, 'clear': ['password']},
        {'fields': {'readPassword': 'read-pass-0002'}, 'clear': ['password', 'sslkey']},
        {'fields': {'password': 'db-pass-0002'}, 'clear': []},
    ],
    ids=['clears only some held fields', 'gives a field beside clearing every held one', 'gives a field'],
)
def test_a_move_whose_edit_keeps_or_gives_a_secret_field_is_refused_and_writes_nothing(ring, path, edit):
    """A kept field would go where the update moves the row; a given one is an edit, never a key carried whole."""
    from ai.credentials.keyring import SecretEdit
    from ai.credentials.origins import KeyNotCarried

    row_id = _held_db(ring)
    before = _load(path)

    with pytest.raises(KeyNotCarried) as refused:
        ring.update(
            row_id,
            org_id=ORG,
            fields={'host': 'elsewhere.example'},
            secret_edit=SecretEdit.of(edit['fields'], edit['clear']),
            key_guard=_keyless_move(),
        )

    assert refused.value.moved == ('host',)
    assert _load(path) == before


def test_an_edit_removing_every_held_field_on_an_update_that_moves_nothing_is_written(ring):
    """The rule reads a move alone: the same clear with the host unchanged is the plain clear it always was."""
    from ai.credentials.keyring import SecretEdit

    row_id = _held_db(ring)

    ring.update(
        row_id, org_id=ORG, secret_edit=SecretEdit.of({}, ['password', 'sslkey']), key_guard=_keyless_move('db.example')
    )

    assert ring.get(row_id).fields == {'host': 'db.example'} and json.loads(ring.secret(row_id)) == {}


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
        ORG,
        'user',
        USER,
        'postgres',
        'db',
        json.dumps(DB_SECRET),
        fields={'host': 'db.example'},
        scopes={'database': ['sales']},
    )
    assert ring.get(stored.id).revision == '0' and _revision(path) == 0

    writes = [
        ('fields', lambda: ring.update(stored.id, org_id=ORG, fields={'host': 'db2.example'})),
        ('a whole secret', lambda: ring.update(stored.id, org_id=ORG, secret=json.dumps(DB_SECRET))),
        (
            'a secret edit',
            lambda: ring.update(stored.id, org_id=ORG, secret_edit=SecretEdit.of({'password': 'db-pass-0002'})),
        ),
        ('scopes replaced', lambda: ring.update(stored.id, org_id=ORG, scopes={'database': ['hr']})),
        ('a rename', lambda: ring.update(stored.id, org_id=ORG, name='renamed')),
        ('an origin', lambda: ring.update(stored.id, org_id=ORG, origin='https://db.example')),
        ('disabled', lambda: ring.update(stored.id, org_id=ORG, status='disabled')),
        ('enabled again', lambda: ring.update(stored.id, org_id=ORG, status='active')),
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
    ring.update(second.id, org_id=ORG, scopes={'collection': ['docs']})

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


def test_crash_left_temp_files_are_swept_on_start_and_on_next_write(path):
    """Leftover .credentials.json.*.tmp and .credentials.key.*.tmp files are removed on startup and on write."""
    folder = os.path.dirname(path)
    ring = FileKeyringBackend(path)
    created = ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)

    # Plant crash-left temp files for both the keyring and its key, plus an unrelated file
    # and a sibling backend's live temp file whose basename starts with credentials.json.
    json_tmp = os.path.join(folder, '.credentials.json.crash1.tmp')
    key_tmp = os.path.join(folder, '.credentials.key.crash2.tmp')
    sibling_tmp = os.path.join(folder, '.credentials.json.backup.live1234.tmp')
    unrelated = os.path.join(folder, '.other.tmp')
    for target in (json_tmp, key_tmp, sibling_tmp, unrelated):
        with open(target, 'wb') as f:
            f.write(b'leftover')

    # Swept on fresh startup (without needing a write)
    restarted = FileKeyringBackend(path)
    assert not os.path.exists(json_tmp)
    assert not os.path.exists(key_tmp)
    assert os.path.exists(sibling_tmp)
    assert os.path.exists(unrelated)

    # Plant again while running: swept on the next write under the exclusive lock
    with open(json_tmp, 'wb') as f:
        f.write(b'leftover-again')
    restarted.delete(created.id, org_id=ORG)
    assert not os.path.exists(json_tmp)
    assert os.path.exists(sibling_tmp)
    assert os.path.exists(unrelated)


def test_startup_temp_sweep_skips_without_blocking_when_lock_is_busy(path):
    """Constructor skips the startup temp-file sweep rather than blocking when another writer holds the lock."""
    from ai.credentials.credentials_file import _exclusive

    folder = os.path.dirname(path)
    ring = FileKeyringBackend(path)
    ring.create(ORG, 'user', USER, 'openai', 'work', SECRET)

    in_flight_tmp = os.path.join(folder, '.credentials.json.busy1234.tmp')
    with open(in_flight_tmp, 'wb') as f:
        f.write(b'in-flight')

    # Hold the exclusive lock file as another writer would; constructor must return immediately and leave the temp file.
    with _exclusive(path + '.lock', path):
        concurrent = FileKeyringBackend(path)
        assert concurrent.path == os.path.abspath(path)
        assert os.path.exists(in_flight_tmp)

    # Once the lock is released, a fresh startup sweeps it cleanly.
    FileKeyringBackend(path)
    assert not os.path.exists(in_flight_tmp)
