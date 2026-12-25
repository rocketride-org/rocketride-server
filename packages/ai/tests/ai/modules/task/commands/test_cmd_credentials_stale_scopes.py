# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A setting or a choice the catalog no longer knows never blocks an edit of what a connection allows.

A connection may hold a setting no node of its type narrows now, or a choice no service declares now (the catalog
moved, or the editor is not served the node that declared it). Such an entry allows nothing a node can ask for. An
update that sends it back as the row holds it saves: the entry is dropped, with a warning. A value the row does not
hold is still refused.
"""

import dataclasses

import pytest

from ai.modules.task.types import TaskError

from .test_cmd_credentials import (  # noqa: F401 - the fixtures apply
    ORG,
    USER,
    _call,
    _conn,
    keyring,
    served_scope_settings,
)

PRO = 'models/gemini-2.5-pro'
GONE = 'models/gemini-1.0-pro'


def _stored(ring, scopes):
    """A google connection of the caller's (a Gemini key), holding ``scopes``."""
    ring.add('own-gemini', ORG, 'user', USER, provider='google')
    ring.rows['own-gemini'] = dataclasses.replace(ring.rows['own-gemini'], scopes=scopes)
    return 'own-gemini'


async def _update(conn, row_id, scopes):
    """The update's answer, or the refusal it raised."""
    try:
        return await _call(conn, 'update', credentialId=row_id, scopes=scopes), None
    except TaskError as refused:
        return None, refused


@pytest.mark.asyncio
async def test_a_choice_no_service_declares_now_is_dropped_when_the_row_holds_it(keyring):  # noqa: F811
    row_id = _stored(keyring, {'model': [PRO, GONE]})

    answer, refused = await _update(_conn(), row_id, {'model': [PRO, GONE]})

    assert refused is None
    assert dict(keyring.rows[row_id].scopes) == {'model': [PRO]}
    assert answer['warnings'] == [f'"{GONE}" is no choice of Model now: it was dropped from what the connection allows']


@pytest.mark.asyncio
async def test_a_setting_no_node_narrows_now_is_dropped_when_the_row_holds_it(keyring):  # noqa: F811
    row_id = _stored(keyring, {'model': '*', 'deployment': ['east']})

    answer, refused = await _update(_conn(), row_id, {'model': [PRO], 'deployment': ['east']})

    assert refused is None
    assert dict(keyring.rows[row_id].scopes) == {'model': [PRO]}
    assert answer['warnings'] == [
        '"deployment" is no setting a node of this type narrows now: it was dropped from what the connection allows'
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('scopes', 'field'),
    [({'model': [PRO, 'models/never-declared']}, 'scopes.model'), ({'deployment': ['east']}, 'scopes.deployment')],
)
async def test_a_value_the_row_does_not_hold_is_still_refused(keyring, scopes, field):  # noqa: F811
    row_id = _stored(keyring, {'model': [PRO, GONE]})

    answer, refused = await _update(_conn(), row_id, scopes)

    assert answer is None and getattr(refused, 'field', None) == field
    assert dict(keyring.rows[row_id].scopes) == {'model': [PRO, GONE]}


@pytest.mark.asyncio
async def test_an_update_with_nothing_stale_answers_no_warning(keyring):  # noqa: F811
    row_id = _stored(keyring, {'model': [PRO]})

    answer, refused = await _update(_conn(), row_id, {'model': '*'})

    assert refused is None and 'warnings' not in answer
