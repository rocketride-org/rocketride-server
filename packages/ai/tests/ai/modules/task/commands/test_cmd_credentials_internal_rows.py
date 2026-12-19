# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The server's own internal keyring rows (an org's run-log key) are never a caller's or a node's.

They are never listed, so never shown, changed, allowed, tested or deleted through ``rrext_credentials``; ``create``
refuses the type and ``choose`` refuses the row even by its id; a node's fetch of the type is refused before any row
is read, and a node whose services file declares the type reads as one that declares nothing.
"""

from __future__ import annotations

import pytest

from ai.credentials.keyring import RUN_LOG_KEY_TYPE, keyring_backend, set_keyring_backend
from ai.modules.task import node_credentials, task_credentials
from ai.modules.task.types import TaskError

from .test_cmd_credentials import ORG, ORG_ADMIN, USER, _AdminKeyring, _call, _conn, _ids, _info, _use

pytestmark = pytest.mark.asyncio


@pytest.fixture
def keyring():
    """The command tests' admin keyring with an org row and the caller's own, registered for the test."""
    ring = _AdminKeyring()
    ring.add('own', ORG, 'user', USER)
    ring.add('org-wide', ORG, 'org', ORG)
    before = keyring_backend()
    set_keyring_backend(ring)
    yield ring
    set_keyring_backend(before)


def _with_internal_row(ring) -> None:
    ring.add('run-log-key', ORG, 'org', ORG, provider=RUN_LOG_KEY_TYPE)


async def test_an_internal_row_is_never_listed_even_to_an_org_admin(keyring):
    _with_internal_row(keyring)
    body = await _call(_conn(_info(**ORG_ADMIN)), 'list')
    assert 'run-log-key' not in _ids(body)
    assert 'org-wide' in _ids(body)
    typed = await _call(_conn(_info(**ORG_ADMIN)), 'list', type=RUN_LOG_KEY_TYPE)
    assert _ids(typed) == []


async def test_creating_a_row_of_the_internal_type_is_refused(keyring):
    with pytest.raises(TaskError, match='no connection type'):
        await _call(
            _conn(_info(**ORG_ADMIN)), 'create', type=RUN_LOG_KEY_TYPE, scope='org', name='mine', secretFields={}
        )
    assert keyring.created == []


async def test_choosing_an_internal_row_by_its_id_is_refused(keyring):
    # One of the person's own, of the internal type, for a use recorded as that type: still never theirs to choose
    keyring.add('my-run-log-key', ORG, 'user', USER, provider=RUN_LOG_KEY_TYPE)
    keyring.need('qdrant_1', RUN_LOG_KEY_TYPE)
    with pytest.raises(PermissionError):
        await _use(_conn(_info(**ORG_ADMIN)), 'my-run-log-key')
    assert keyring.chosen() == {}


async def test_an_internal_row_is_never_made_a_default(keyring):
    _with_internal_row(keyring)
    with pytest.raises(PermissionError):
        await _call(_conn(_info(**ORG_ADMIN)), 'setDefault', credentialId='run-log-key')
    assert keyring.choices == {}


@pytest.mark.parametrize('subcommand', ['update', 'delete', 'allow', 'test'])
async def test_an_internal_row_named_by_its_id_is_no_callers_to_change(keyring, subcommand):
    _with_internal_row(keyring)
    with pytest.raises((PermissionError, TaskError)):
        await _call(_conn(_info(**ORG_ADMIN)), subcommand, credentialId='run-log-key', scopes=['x'], fields={})
    assert keyring.deleted == [] and keyring.updated == []


async def test_a_nodes_fetch_of_the_internal_type_is_refused_before_anything_is_read():
    with pytest.raises(Exception) as refused:
        await node_credentials._answer(None, {'node': 'node_1', 'type': RUN_LOG_KEY_TYPE})
    # The refusal's code rides its message, as the node reads it: "credential.get: <code>: <sentence>"
    assert str(refused.value).startswith('credential.get: not_declared: ')
    assert node_credentials._read_row('run-log-key', RUN_LOG_KEY_TYPE) is None


async def test_a_node_declaring_the_internal_type_reads_as_one_declaring_nothing(monkeypatch):
    declared = task_credentials.CredentialDecl.__new__(task_credentials.CredentialDecl)
    object.__setattr__(declared, 'type', RUN_LOG_KEY_TYPE)
    monkeypatch.setattr(task_credentials, 'service_credential', lambda provider: declared)
    monkeypatch.setattr(task_credentials, 'applies', lambda decl, provider, stored: True)
    assert task_credentials.node_credential('custom_node', {}) is None
