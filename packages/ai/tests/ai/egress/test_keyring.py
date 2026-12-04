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
The keyring seam and the account store the proxy runs on (egress proxy plan §4).

``ai.egress.keyring`` registers one backend for the process; the
:class:`KeyringAccountStore` turns a label's node, through the live control's
entry for it, into a grant, decrypting the row's secret on the proxy's worker
pool. The last test runs the real service end to end: a node's client built
from its credential's resolved value reaches a stand-in provider with the real
key written in.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import threading

import pytest
from fastapi import FastAPI, Request

from ai.egress.client import PLACEHOLDER_KEY, NodeGateway
from ai.egress.core import ProxyCore
from ai.egress.identity import Grant, IdentityError
from ai.egress.keyring import AccountRef, keyring_backend, secret_fields, set_keyring_backend
from ai.egress.service import EgressService
from ai.egress.task_identity import KeyringAccountStore

from .types_fixture import arangoish, bearer, kind, types_of

CONTROL = '0123456789abcdef0123456789abcdef'
CONTROL_ID = f'=control/{CONTROL}'
SECRET = 'sk-REAL-keyring-secret'

#: How the keyring keeps it: every secret field of the credential, sealed as one JSON object.
SEALED = json.dumps({'apikey': SECRET})

#: A store whose connection names its origin (its url field) and allows
#: collections, under a client base; a fixed-origin type; another type whose
#: origin is its connection's url.
TYPES = types_of(
    qdrant=kind(
        [{'type': 'header', 'name': 'api-key', 'value': '$apikey'}],
        scoped=True,
        clientBase='/v1',
        allow=[{'url': '^/v1/collections/($scopes)(/|$)'}, {'url': '^/v1/collections/?$', 'method': 'GET'}],
    ),
    openai=bearer(origin='https://api.openai.com'),
    lan=bearer(),
)


def _row(
    row_id='row-1', provider='qdrant', origin='https://q.example.com', scopes=('read',), fields=None
) -> AccountRef:
    """A keyring row as a backend returns it: its origin in its url field (and its origin column, which the proxy does not read)."""
    if fields is None:
        fields = {'region': 'eu', 'url': origin} if origin else {'region': 'eu'}
    return AccountRef(row_id, 'user', provider, 'work', origin, fields, scopes)


class _Backend:
    """A keyring with rows and their secrets; records the thread every secret is read on."""

    def __init__(self, *rows: AccountRef, fail: bool = False) -> None:
        self.rows = {row.row_id: row for row in rows}
        self.secrets = {row.row_id: SEALED for row in rows}
        self.fail = fail
        self.read_on = []
        self.got = []

    def get(self, row_id):
        self.got.append(row_id)
        return self.rows.get(row_id)

    def usable(self, *, org_id, user_id, team_id, provider):
        return [row for row in self.rows.values() if row.provider == provider]

    def secret(self, row_id):
        self.read_on.append(threading.current_thread().name)
        if self.fail:
            raise RuntimeError(f'the database is down while opening {SECRET}')
        return self.secrets[row_id]

    def choice(self, *, org_id, owner_kind, owner_id, pipeline_key, node_id):
        return None

    def set_choice(self, *, org_id, owner_kind, owner_id, pipeline_key, node_id, row_id):
        pass

    def choices_of(self, *, org_id, row_id):
        return 0

    def put_requirements(self, *, org_id, pipeline_key, nodes, recorded_by=None):
        pass

    def requirements(self, *, org_id, pipeline_key=None):
        return []


@pytest.fixture
def backend():
    """One registered backend holding one qdrant row; removed after."""
    registered = _Backend(_row())
    set_keyring_backend(registered)
    yield registered
    set_keyring_backend(None)


def _store(entries):
    """A store over ``{(control_id, node_id): (row, names, targets)}``, as the server's live controls answer."""
    return KeyringAccountStore(lambda control_id, node_id: entries.get((control_id, node_id)), types=TYPES)


# ==== The seam ========================================================================


def test_a_registered_backend_is_the_one_read_until_replaced_or_removed():
    assert keyring_backend() is None
    first, second = _Backend(), _Backend()
    try:
        set_keyring_backend(first)
        assert keyring_backend() is first
        set_keyring_backend(second)
        assert keyring_backend() is second
    finally:
        set_keyring_backend(None)
    assert keyring_backend() is None


def test_an_account_ref_is_frozen_and_holds_no_secret():
    fields = {'region': 'eu'}
    ref = AccountRef('row-1', 'team', 'qdrant', 'work', '', fields, ['read'])

    # Its fields are a read-only copy and its scopes a tuple, so a ref handed
    # to the proxy's thread cannot change under it
    fields['region'] = 'us'
    assert ref.fields == {'region': 'eu'} and ref.scopes == ('read',)
    with pytest.raises(TypeError):
        ref.fields['region'] = 'us'
    with pytest.raises(AttributeError):
        ref.name = 'other'

    # Hashable despite its mapping, and nothing secret anywhere on it
    assert hash(ref) == hash(AccountRef('row-1', 'team', 'qdrant', 'work', '', {}, ('read',)))
    assert not hasattr(ref, 'secret')


# ==== The account store ===============================================================


async def test_a_grant_carries_the_rows_fields_and_origin_and_what_the_node_may_use_and_its_row_id(backend):
    backend.rows['row-1'] = _row(scopes=('read', 'docs'))
    store = _store({(CONTROL_ID, 'store_1'): (_row(scopes=('read', 'docs')), ('read',), ('docs', 'other'))})

    grant = await store.lookup(CONTROL_ID, 'store_1', 'qdrant')

    fields = {'region': 'eu', 'url': 'https://q.example.com'}
    assert grant == Grant(
        CONTROL_ID,
        'store_1',
        'qdrant',
        'https://q.example.com',
        {'apikey': SECRET},
        ('read',),
        fields,
        ('docs',),
        row_id='row-1',
    )
    # The row's id rides with the grant, so the row's deletion or change finds it (forget_row)
    assert grant.row_id == 'row-1'
    # a configured node's targets: its own, not the connection's whole list
    assert grant.whole_list is False
    # The row is read again at the lookup, not trusted from the control's
    # start: before its secret, and after it to prove the two are one revision
    assert backend.got == ['row-1', 'row-1']
    # The secret never shows in the grant's repr
    assert SECRET not in repr(grant)


async def test_a_per_call_nodes_grant_is_its_connections_whole_list_and_says_so(backend):
    # targets None (a per-call node): every target the connection lists, and whole_list, so a refused one is
    # named as the connection's to add
    backend.rows['row-1'] = _row(scopes=('read', 'docs', 'notes'))
    store = _store({(CONTROL_ID, 'store_1'): (_row(scopes=('read', 'docs', 'notes')), ('read',), None)})

    grant = await store.lookup(CONTROL_ID, 'store_1', 'qdrant')

    assert grant.targets == ('docs', 'notes') and grant.whole_list is True


def test_the_secret_is_read_on_the_loops_worker_pool_never_on_the_loop(backend):
    # A loop of its own, run as the proxy runs its: the worker pool is its default executor
    loop = asyncio.new_event_loop()
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix='egress-worker')
    loop.set_default_executor(pool)
    try:
        store = _store({(CONTROL_ID, 'store_1'): (_row(), (), ())})
        assert loop.run_until_complete(store.lookup(CONTROL_ID, 'store_1', 'qdrant')).secrets == {'apikey': SECRET}
    finally:
        loop.close()
        pool.shutdown(wait=True)

    assert len(backend.read_on) == 1
    assert backend.read_on[0].startswith('egress-worker')
    assert backend.read_on[0] != threading.current_thread().name


@pytest.mark.parametrize(
    'control_id, node_id',
    [('=control/' + 'f' * 32, 'store_1'), (CONTROL_ID, 'store_2')],
    ids=['a control that is gone', 'a node with no credential'],
)
async def test_what_no_live_control_resolved_is_refused_and_the_keyring_is_never_asked(backend, control_id, node_id):
    store = _store({(CONTROL_ID, 'store_1'): (_row(), (), ())})

    assert await store.lookup(control_id, node_id, 'qdrant') is None
    assert backend.got == [] and backend.read_on == []


async def test_another_type_is_refused_as_another_type_before_anything_is_decrypted(backend):
    # wrong_provider, not None (no_account): the CONNECT lane tells a node of another type
    # from a label naming no node (R295); a node with no credential is still None (above)
    store = _store({(CONTROL_ID, 'store_1'): (_row(), (), ())})

    with pytest.raises(IdentityError) as refused:
        await store.lookup(CONTROL_ID, 'store_1', 'openai')

    assert (refused.value.status, refused.value.code) == (403, 'wrong_provider')
    assert str(refused.value) == "The credential of node 'store_1' is not a openai one"
    assert backend.got == [] and backend.read_on == []


@pytest.mark.parametrize(
    'now',
    [None, _row(provider='openai')],
    ids=['deleted or inactive since the start', 'moved to another type since the start'],
)
async def test_a_row_changed_since_the_control_started_is_refused_without_its_secret(backend, now):
    backend.rows['row-1'] = now
    store = _store({(CONTROL_ID, 'store_1'): (_row(), (), ())})

    assert await store.lookup(CONTROL_ID, 'store_1', 'qdrant') is None
    assert backend.read_on == []


async def test_a_row_deleted_between_its_two_reads_is_refused(backend):
    del backend.secrets['row-1']
    store = _store({(CONTROL_ID, 'store_1'): (_row(), (), ())})

    assert await store.lookup(CONTROL_ID, 'store_1', 'qdrant') is None


def _update_during_the_secret_read(backend, row, sealed, *, commits_first):
    """Make the backend commit one update of row-1 while its secret is being read: before the read or after it."""
    read = backend.secret
    pending = [True]

    def secret(row_id):
        if commits_first and pending:
            backend.rows[row_id], backend.secrets[row_id] = row, sealed
            pending.clear()
        found = read(row_id)
        if pending:
            backend.rows[row_id], backend.secrets[row_id] = row, sealed
            pending.clear()
        return found

    backend.secret = secret


@pytest.mark.parametrize('commits_first', [True, False], ids=['before the secret is read', 'after it'])
async def test_an_update_between_the_rows_reads_never_pairs_one_revisions_origin_with_anothers_key(
    backend, commits_first
):
    # An operator moves the row to a new origin with a new key in one update,
    # which commits while the proxy is between the row and its secret
    new_key = 'sk-NEW-keyring-secret'
    _update_during_the_secret_read(
        backend, _row(origin='https://q2.example.com'), json.dumps({'apikey': new_key}), commits_first=commits_first
    )
    store = _store({(CONTROL_ID, 'store_1'): (_row(), (), ())})

    grant = await store.lookup(CONTROL_ID, 'store_1', 'qdrant')

    # The mixed pair was dropped and the row read again: the new origin with the new key
    assert (grant.origin, grant.secrets) == ('https://q2.example.com', {'apikey': new_key})
    assert len(backend.read_on) == 2


async def test_a_row_deactivated_after_its_secret_was_read_is_refused(backend):
    _update_during_the_secret_read(backend, None, SEALED, commits_first=False)
    store = _store({(CONTROL_ID, 'store_1'): (_row(), (), ())})

    assert await store.lookup(CONTROL_ID, 'store_1', 'qdrant') is None


async def test_a_row_that_changes_during_every_read_is_a_503_to_try_again(backend, caplog):
    # A new revision at every read: never one the proxy can pair, so it stops
    # after a bounded number of reads instead of trying for ever
    revisions = iter(range(1000))
    backend.get = lambda row_id: _row(origin=f'https://q{next(revisions)}.example.com')
    store = _store({(CONTROL_ID, 'store_1'): (_row(), (), ())})

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(IdentityError) as refused:
            await store.lookup(CONTROL_ID, 'store_1', 'qdrant')

    assert (refused.value.status, refused.value.code) == (503, 'keyring_unavailable')
    assert 1 < len(backend.read_on) < 10
    assert SECRET not in str(refused.value) and SECRET not in caplog.text


async def test_with_no_keyring_every_lookup_is_refused_and_one_registered_later_is_used():
    store = _store({(CONTROL_ID, 'store_1'): (_row(), (), ())})
    assert await store.lookup(CONTROL_ID, 'store_1', 'qdrant') is None

    # The SaaS extension may register its keyring after the server started
    set_keyring_backend(_Backend(_row()))
    try:
        assert (await store.lookup(CONTROL_ID, 'store_1', 'qdrant')).secrets == {'apikey': SECRET}
    finally:
        set_keyring_backend(None)


def _add(backend, row, sealed=SEALED):
    """Put a row and its secret in the backend; the row."""
    backend.rows[row.row_id], backend.secrets[row.row_id] = row, sealed
    return row


@pytest.mark.parametrize('saved', ['', 'https://api.openai.com', 'HTTPS://API.openai.com:443/v1'])
async def test_a_fixed_origin_serves_a_row_saved_with_none_or_its_own(backend, saved):
    # Compared as scheme://host[:port]: a row saved with the type's own address, written another way, is served
    row = _add(backend, _row('row-2', provider='openai', origin=saved, fields={}))
    store = _store({(CONTROL_ID, 'llm_1'): (row, (), ())})

    assert (await store.lookup(CONTROL_ID, 'llm_1', 'openai')).origin == 'https://api.openai.com'


@pytest.mark.parametrize(
    'saved', ['https://x.example', 'http://api.openai.com', 'https://api.openai.com:8443', 'nonsense']
)
async def test_a_row_saved_with_another_address_than_its_types_fixed_origin_is_refused(backend, saved):
    # R198: its key was given for that address, so it is never sent to the type's instead
    row = _add(backend, _row('row-2', provider='openai', origin=saved, fields={}))
    store = _store({(CONTROL_ID, 'llm_1'): (row, (), ())})

    with pytest.raises(IdentityError) as refused:
        await store.lookup(CONTROL_ID, 'llm_1', 'openai')

    assert (refused.value.status, refused.value.code) == (403, 'saved_origin')
    assert 'create it again' in str(refused.value) and saved not in str(refused.value)


async def test_a_connections_own_origin_is_read_from_the_field_its_type_names(backend):
    row = _add(backend, _row('row-2', provider='lan', origin='', fields={'url': 'http://10.0.0.7:8000/v1/'}))
    store = _store({(CONTROL_ID, 'llm_1'): (row, (), ())})

    assert (await store.lookup(CONTROL_ID, 'llm_1', 'lan')).origin == 'http://10.0.0.7:8000/v1'


@pytest.mark.parametrize('held', [None, '', '   '], ids=['missing', 'empty', 'blank'])
async def test_a_row_saved_with_its_own_origin_before_the_types_is_served_from_it(backend, held):
    # R198: its origin column is read into the field its type names, when that holds nothing; no row is migrated
    fields = {'region': 'eu'} if held is None else {'region': 'eu', 'url': held}
    row = _add(backend, _row('row-2', provider='lan', origin=' http://10.0.0.7:8000/v1 ', fields=fields))
    store = _store({(CONTROL_ID, 'llm_1'): (row, (), ())})

    grant = await store.lookup(CONTROL_ID, 'llm_1', 'lan')

    assert grant.origin == 'http://10.0.0.7:8000/v1'
    # Placements that name the field read it too, and the rest of the fields are kept
    assert grant.fields == {'region': 'eu', 'url': 'http://10.0.0.7:8000/v1'}
    assert grant.secrets == {'apikey': SECRET}
    # The row itself is not changed
    assert backend.rows['row-2'].fields == fields


async def test_a_value_in_the_field_wins_over_the_origin_a_row_was_saved_with(backend):
    row = _add(
        backend, _row('row-2', provider='lan', origin='https://old.example', fields={'url': 'https://new.example'})
    )
    store = _store({(CONTROL_ID, 'llm_1'): (row, (), ())})

    assert (await store.lookup(CONTROL_ID, 'llm_1', 'lan')).origin == 'https://new.example'


@pytest.mark.parametrize(
    'provider, origin, fields, code',
    [
        ('qdrant', '', {}, 'no_origin'),  # qdrant has no fixed origin: a row that names none has nowhere to go
        ('lan', '', {'url': 'ftp://files.example'}, 'bad_origin'),
        # A row saved with its own origin before the types: read into the url field, and checked there
        ('lan', 'ftp://files.example', {}, 'bad_origin'),
        ('lan', '', {'url': 'https://user:pw@lan.example'}, 'bad_origin'),
        ('lan', '', {'url': 'https://lan.example/?q=1'}, 'bad_origin'),
    ],
)
async def test_a_connection_whose_own_origin_cannot_be_used_is_refused_naming_the_field(
    backend, provider, origin, fields, code
):
    row = _add(backend, _row('row-2', provider=provider, origin=origin, fields=fields))
    store = _store({(CONTROL_ID, 'n_1'): (row, (), ())})

    with pytest.raises(IdentityError) as refused:
        await store.lookup(CONTROL_ID, 'n_1', provider)

    assert (refused.value.status, refused.value.code) == (403, code)
    assert 'pw' not in str(refused.value) and 'ftp' not in str(refused.value)


async def test_a_type_the_proxy_does_not_serve_is_refused_before_anything_is_decrypted(backend):
    row = _add(backend, _row('row-2', provider='s3'))
    store = _store({(CONTROL_ID, 'n_1'): (row, (), ())})

    assert await store.lookup(CONTROL_ID, 'n_1', 's3') is None
    assert backend.read_on == []


# ==== The grant: what the node asked for, within what its connection allows =========


async def test_a_label_asking_beyond_its_node_is_refused_before_anything_is_decrypted(backend):
    store = _store({(CONTROL_ID, 'store_1'): (_row(), ('read',), ())})

    with pytest.raises(IdentityError) as refused:
        await store.lookup(CONTROL_ID, 'store_1', 'qdrant', ('write',))

    assert (refused.value.status, refused.value.code) == (403, 'scope_not_granted')
    assert backend.read_on == []


async def test_the_connection_as_it_is_now_decides_what_is_allowed(backend):
    # the control started when the row allowed write; the row allows read only now
    started = _row(scopes=('read', 'write', 'docs'))
    backend.rows['row-1'] = _row(scopes=('read',))
    store = _store({(CONTROL_ID, 'store_1'): (started, ('read', 'write'), ('docs',))})

    with pytest.raises(IdentityError) as refused:
        await store.lookup(CONTROL_ID, 'store_1', 'qdrant')
    assert refused.value.code == 'scope_not_granted' and 'write' in str(refused.value)

    # the label asks for read alone: granted, and the collection it no longer allows is not a target
    grant = await store.lookup(CONTROL_ID, 'store_1', 'qdrant', ('read',))
    assert (grant.scopes, grant.targets) == (('read',), ())


async def test_a_connection_of_a_type_without_scopes_grants_no_name_and_no_target(backend):
    row = _add(backend, _row('row-2', provider='openai', origin='', scopes=('read',)))
    store = _store({(CONTROL_ID, 'llm_1'): (row, (), ('docs',))})

    grant = await store.lookup(CONTROL_ID, 'llm_1', 'openai')

    assert (grant.scopes, grant.targets) == ((), ())


async def test_a_credential_with_several_secret_fields_holds_them_all(backend):
    backend.secrets['row-1'] = json.dumps({'apikey': SECRET, 'signing': 'sig-REAL'})
    store = _store({(CONTROL_ID, 'store_1'): (_row(), (), ())})

    grant = await store.lookup(CONTROL_ID, 'store_1', 'qdrant')

    assert grant.secrets == {'apikey': SECRET, 'signing': 'sig-REAL'}


async def test_a_connection_holding_no_secret_is_granted_with_none(backend):
    # A keyless connection's row: placed or refused per placement at the request (http_relay.render_auth)
    backend.secrets['row-1'] = '{}'
    store = _store({(CONTROL_ID, 'store_1'): (_row(), (), ())})

    grant = await store.lookup(CONTROL_ID, 'store_1', 'qdrant')

    assert grant is not None and dict(grant.secrets) == {}


async def test_a_keyring_that_fails_is_a_503_that_never_quotes_it(caplog):
    set_keyring_backend(_Backend(_row(), fail=True))
    store = _store({(CONTROL_ID, 'store_1'): (_row(), (), ())})
    try:
        with caplog.at_level(logging.DEBUG):
            with pytest.raises(IdentityError) as refused:
                await store.lookup(CONTROL_ID, 'store_1', 'qdrant')
    finally:
        set_keyring_backend(None)

    assert (refused.value.status, refused.value.code) == (503, 'keyring_unavailable')
    assert refused.value.__cause__ is None
    assert SECRET not in str(refused.value) and SECRET not in caplog.text
    assert 'RuntimeError' in caplog.text


@pytest.mark.parametrize(
    'sealed, error',
    [
        (SECRET, 'not stored as the proxy reads it'),
        (json.dumps([SECRET]), 'not stored as the proxy reads it'),
        (json.dumps({'apikey': {'nested': SECRET}}), 'not stored as the proxy reads it'),
        ('{"apikey": "' + SECRET + '\\ud800"}', 'not stored as the proxy reads it'),  # gitleaks:allow (a fixture)
    ],
    ids=[
        'not JSON',
        'not an object',
        'a member that is not text',
        'a member no request can carry',
    ],
)
async def test_a_secret_the_proxy_cannot_place_is_refused_naming_the_type_and_never_the_secret(backend, sealed, error):
    backend.secrets['row-1'] = sealed
    store = _store({(CONTROL_ID, 'store_1'): (_row(), (), ())})

    with pytest.raises(IdentityError, match=error) as refused:
        await store.lookup(CONTROL_ID, 'store_1', 'qdrant')

    assert (refused.value.status, refused.value.code) == (403, 'unsupported_credential')
    assert 'qdrant' in str(refused.value)
    assert SECRET not in str(refused.value) and 'apikey' not in str(refused.value)
    assert refused.value.__cause__ is None and refused.value.__context__ is None


#: A type a connection holds a Basic user or a JWT of, never both (oneOf user or token).
ARANGO_TYPES = types_of(arangoish=arangoish())


def _arango_store(backend, fields, secrets):
    """A store over one arangoish row holding the given fields and secrets, for node graph_1."""
    row = _row('row-a', provider='arangoish', origin='', scopes=(), fields=fields)
    backend.rows['row-a'] = row
    backend.secrets['row-a'] = json.dumps(secrets)
    return KeyringAccountStore(
        lambda control_id, node_id: (row, (), ()) if node_id == 'graph_1' else None, types=ARANGO_TYPES
    )


async def test_a_row_holding_one_way_in_is_granted(backend):
    store = _arango_store(backend, {'url': 'https://arango.example.com', 'user': 'root'}, {'password': SECRET})

    grant = await store.lookup(CONTROL_ID, 'graph_1', 'arangoish')

    assert (grant.value('user'), grant.value('password'), grant.value('token')) == ('root', SECRET, None)


@pytest.mark.parametrize(
    'fields, secrets, said',
    [
        (
            {'url': 'https://arango.example.com', 'user': 'root'},
            {'password': SECRET, 'token': 'jwt-REAL-token'},
            'The arangoish connection holds user and token together: a connection holds exactly one of user or token',
        ),
        (
            {'url': 'https://arango.example.com', 'user': ''},
            {'password': SECRET},
            'The arangoish connection holds none of user or token: a connection holds exactly one of them',
        ),
        (
            {'url': 'https://arango.example.com', 'user': 'ro:ot'},
            {'password': SECRET},
            'The arangoish connection\'s user holds a ":", which the user of a Basic credential cannot hold',
        ),
    ],
    ids=['both groups', 'neither group', 'user holding a colon'],
)
async def test_a_row_its_placements_could_never_write_is_refused_as_its_grant_is_built(backend, fields, secrets, said):
    # A row saved before the rule, or written past the server's checks, is refused here and never sent half
    store = _arango_store(backend, fields, secrets)

    with pytest.raises(IdentityError) as refused:
        await store.lookup(CONTROL_ID, 'graph_1', 'arangoish')

    assert (refused.value.status, refused.value.code) == (403, 'unsupported_credential')
    assert str(refused.value) == said
    assert SECRET not in str(refused.value) and 'jwt-REAL-token' not in str(refused.value)
    assert 'ro:ot' not in str(refused.value)


# ==== The sealed form =================================================================


def test_the_sealed_form_is_one_json_object_of_non_empty_text():
    assert secret_fields(SEALED) == {'apikey': SECRET}
    assert secret_fields(json.dumps({'apikey': SECRET, 'signing': 'x'})) == {'apikey': SECRET, 'signing': 'x'}

    # A secret that is itself JSON (a service account's key file) is one
    # member's value, never the object: unwrapped, it reads as other fields
    key_file = json.dumps({'type': 'service_account', 'private_key': SECRET})
    assert secret_fields(json.dumps({'serviceKey': key_file})) == {'serviceKey': key_file}


def test_no_member_is_the_sealed_form_of_a_connection_holding_no_secret():
    # A keyless local server's connection: whether its type may go without a key is the type's, checked at save
    assert secret_fields('{}') == {}
    assert secret_fields(json.dumps({})) == {}
    assert secret_fields(' { } ') == {}


@pytest.mark.parametrize(
    'sealed',
    [
        SECRET,
        '12345',
        json.dumps(SECRET),
        json.dumps([SECRET]),
        json.dumps([]),
        '',
        json.dumps({'apikey': ''}),
        json.dumps({'': SECRET}),
        json.dumps({'apikey': 12345}),
        json.dumps({'apikey': {'nested': SECRET}}),
        '[' * 100_000,
        None,
        b'{"apikey": "x"}',
        # Plain ASCII text whose JSON escape decodes to an unpaired surrogate, which no request can carry
        '{"apikey": "' + SECRET + '\\ud800"}',  # gitleaks:allow (built from the SECRET fixture)
        '{"\\udfff": "' + SECRET + '"}',  # gitleaks:allow (built from the SECRET fixture)
    ],
    ids=[
        'a bare key',
        'a bare key that parses as a number',
        'a JSON string',
        'a JSON array',
        'an empty JSON array',
        'no text',
        'an empty member',
        'an unnamed member',
        'a member that is a number',
        'a member that is an object',
        'nesting deeper than the parser recurses',
        'not text',
        'bytes',
        'a member escaping to an unpaired surrogate',
        'a name escaping to an unpaired surrogate',
    ],
)
def test_anything_else_is_not_the_sealed_form(sealed):
    assert secret_fields(sealed) is None


# ==== End to end ======================================================================


def _upstream(state):
    """A stand-in provider under its client base, answering with the path and headers that reached it."""
    app = FastAPI()

    @app.get('/v1/{rest:path}')
    async def echo(request: Request, rest: str):
        state['paths'].append(request.url.path)
        return dict(request.headers.items())

    return app


@pytest.fixture(scope='module')
def provider():
    core = ProxyCore(workers=2, name='egress-keyring-upstream')
    core.start()
    state = {'paths': []}
    listener = core.add_http_app('upstream', _upstream(state), '127.0.0.1')
    try:
        yield {'origin': f'http://127.0.0.1:{listener.port}', 'state': state}
    finally:
        core.stop()


def test_a_node_client_built_from_its_resolved_value_reaches_the_provider_with_the_real_key(provider):
    """
    The real service and store, a keyring backend, and a node-shaped client built as rocketlib builds one.

    The control resolved row-1 for store_1 (as ``TaskControl.credentials``
    holds it); the node's config carries ``credential_value``'s result; the
    engine's gateway comes from the task file's block. The request reaches
    the provider with the row's secret, and nothing of the engine's proof.
    """
    # Step 1: the keyring, the live control's entries and the engines holding
    # it: the connection allows read and the docs collection, the node asks
    # for both. The stand-in provider is on loopback, so private addresses are allowed
    row = _row(origin=provider['origin'], scopes=('read', 'docs'))
    registered = _Backend(row)
    entries = {(CONTROL_ID, 'store_1'): (row, ('read',), ('docs',))}
    held = set()
    set_keyring_backend(registered)
    service = EgressService(
        holds=lambda engine, control: (engine, control) in held,
        accounts=KeyringAccountStore(lambda control_id, node_id: entries.get((control_id, node_id)), types=TYPES),
        types=TYPES,
        workers=2,
        allow_private=True,
    )
    service.start()
    try:
        # Step 2: what the server writes: the node's resolved value and the engine's task file block
        value = service.credential_value(CONTROL_ID, 'store_1', 'qdrant', ('read',))
        port = service.ports['http']
        assert value == {
            'node': 'store_1',
            'control': CONTROL_ID,
            'url': f'http://127.0.0.1:{port}/h/qdrant/v1',
            'host': '127.0.0.1',
            'port': port,
            'user': '',
            'verify': None,
            'scopes': ['read'],
        }
        held.add(('e1', CONTROL_ID))
        token = service.register_engine('e1')
        gateway = NodeGateway.from_task(json.loads(json.dumps({'egress': service.task_file_block(token)})))

        # Step 3: the node's side: the label names the control, the node and,
        # asked for nothing, the node's own scope names
        credential = gateway.credential(value)
        assert credential.key == f'{CONTROL}~store_1~read' and credential.url == value['url']
        assert gateway.credential(value, ['write']).key == f'{CONTROL}~store_1~write'
        with gateway.http(value, timeout=10) as client:
            response = client.get('/collections', headers={'api-key': PLACEHOLDER_KEY})
            # Its own collection, and one its connection does not allow
            points = client.get('/collections/docs/points')
            elsewhere = client.get('/collections/payroll/points')
            # A label asking for a name the node does not declare
            with gateway.http(value, ['write'], timeout=10) as greedy:
                beyond = greedy.get('/collections')

            # A node of the control that has no credential gets none
            other = dict(value, node='store_2')
            with gateway.http(other, timeout=10) as stranger:
                refused = stranger.get('/collections')

        # Step 4: the real key reached the provider, under its client base, and nothing else did
        assert response.status_code == 200 and points.status_code == 200
        seen = response.json()
        assert seen['api-key'] == SECRET
        assert 'x-rr-engine' not in seen and 'x-rr-credential' not in seen
        assert provider['state']['paths'] == ['/v1/collections', '/v1/collections/docs/points']
        assert elsewhere.status_code == 403 and elsewhere.json()['error'] == 'request_not_allowed'
        assert beyond.status_code == 403 and beyond.json()['error'] == 'scope_not_granted'
        assert refused.status_code == 403 and refused.json()['error'] == 'no_account'
        for answer in (refused, elsewhere, beyond):
            assert SECRET not in answer.text
    finally:
        service.stop()
        set_keyring_backend(None)


# ==== A secret of several fields (the read-only tier, an S3 session token) ===============


async def test_a_login_rows_two_passwords_are_both_read_and_each_tier_logs_in_with_its_own(backend):
    """A database connection with a read-only user holds password and readPassword in one secret."""
    from ai.egress.login.lane import LoginLane

    from .types_fixture import fixture_types

    types = fixture_types()
    fields = {'host': '127.0.0.1', 'port': '5432', 'user': 'app', 'readUser': 'reader'}
    row = _add(
        backend,
        AccountRef('row-pg', 'user', 'postgres', 'work', '', fields, ('read', 'write', 'sales')),
        sealed=json.dumps({'password': 'write-pass', 'readPassword': 'read-pass'}),
    )
    store = KeyringAccountStore(
        lambda control_id, node_id: {(CONTROL_ID, 'db_1'): (row, ('read', 'write'), ('sales',))}.get(
            (control_id, node_id)
        ),
        types=types,
    )

    grant = await store.lookup(CONTROL_ID, 'db_1', 'postgres')
    assert grant.secrets == {'password': 'write-pass', 'readPassword': 'read-pass'}

    lane = LoginLane(None, types, allow_private=True, hosted=False)  # type: ignore[arg-type]
    ctype = types.get('postgres')
    write = await lane.upstream_for(ctype, grant, 'postgres', 'sales', 'write')
    read = await lane.upstream_for(ctype, grant, 'postgres', 'sales', 'read')
    assert (write.user, write.password) == ('app', 'write-pass')
    assert (read.user, read.password) == ('reader', 'read-pass')


async def test_an_s3_rows_session_token_is_read_with_its_key_and_signs_the_request(backend):
    """An S3 connection with temporary credentials holds secretAccessKey and sessionToken in one secret."""
    import httpx

    from .types_fixture import fixture_types

    types = fixture_types()
    fields = {'endpoint': 'https://s3.us-east-1.amazonaws.com', 'region': 'us-east-1', 'accessKeyId': 'ASIAEXAMPLE'}
    row = _add(
        backend,
        AccountRef('row-s3', 'user', 's3', 'work', '', fields, ('reports',)),
        sealed=json.dumps({'secretAccessKey': 'secret-key', 'sessionToken': 'session-token'}),
    )
    store = KeyringAccountStore(
        lambda control_id, node_id: {(CONTROL_ID, 's3_1'): (row, (), ('reports',))}.get((control_id, node_id)),
        types=types,
    )

    grant = await store.lookup(CONTROL_ID, 's3_1', 's3')
    assert grant.secrets == {'secretAccessKey': 'secret-key', 'sessionToken': 'session-token'}

    # The signer's values, rendered from the grant as the relay renders them
    signing = types.get('s3').signing
    values = {name: template.render(grant.value) for name, template in signing.values}
    signed = signing.signer.sign('GET', httpx.URL('https://s3.us-east-1.amazonaws.com/reports/q1.csv'), [], values)
    headers = {name.lower(): value for name, value in signed}
    assert headers['x-amz-security-token'] == 'session-token'
    assert headers['authorization'].startswith('AWS4-HMAC-SHA256 Credential=ASIAEXAMPLE/')
    assert 'secret-key' not in json.dumps(signed)
