# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
Whose data a node's door reaches: ONE resolver for every door (plan 5.7).

``self.state`` and ``self.files`` resolve here, and so will the database,
vector and graph doors. A node never names an identity: it names a scope
WORD at most (none, ``@me``, ``@team``, ``@org`` or ``@<team name>``), and
the server resolves the word from its own records, never from the request:
the control that owns the binding (``TaskEngine.binding_control``) and the
account recorded as the binding's caller when it was admitted
(``TaskEngine.binding_caller``). Nothing crosses an org boundary: a caller's
every scope is in the caller's own org, whichever org published what it
calls.

A REQUEST WITH A CALLER (a webhook, a chat, every request source), on any
rung (``@spec``, ``@me``, a team, ``@org``, ``@public``):

====================  =================================================
word                  scope
====================  =================================================
(none), ``@me``       the caller (``=user/<uid>``)
``@team``             the caller's default team, the first of the team
                      order (``models.home_team``); a scoped key's frozen
                      team
``@org``              the caller's org
``@<team name>``      that team of the caller's org, a member's only, as
                      a team root of the address grammar resolves
                      (``pipe_deploy.team_root``); a scoped key refuses
                      any team but its own
====================  =================================================

A RUN WITH NO CALLER (a listener, a scan: engine-level work, on demand or on
a schedule) reaches the rung it was started from, by its control's owner:

==================  =============  ============  ===============  =========
rung                (none)         ``@me``       ``@team``        ``@org``
==================  =============  ============  ===============  =========
a person's (Play,   that person    that person   the run's team   the org
``@me``)                                         layer
a team deployment   the team       refused       the team         the org
an org deployment   the org        refused       refused          the org
(or ``@public``)
==================  =============  ============  ===============  =========

The run's team layer is ``TaskControl.env_team``: the person's home team on
a Play, the publisher's development team (the billing stamp) on an ``@me``
deployment. A team name is refused on a run with no caller: there is no
caller whose membership could resolve it.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional, Tuple

from ai.account.audience import AudienceError, compose_owner
from ai.account.models import home_team
from ai.account.pipe_deploy import team_root
from ai.account.roots import KIND_ME, KIND_NONE, KIND_ORG, KIND_TEAM, KIND_USER, RootError, parse_root, team_name_key

if TYPE_CHECKING:
    from ai.account.models import AccountInfo

    from .task_control import TaskControl

# ==== Vocabulary =================================================================

#: The word kinds ``scope_word`` returns: none, ``@me``, ``@team`` (the
#: default team), ``@org``, and a team by name.
WORD_NONE = KIND_NONE
WORD_ME = KIND_ME
WORD_TEAM = KIND_TEAM
WORD_ORG = KIND_ORG
WORD_NAMED = 'named'

#: What a refusal tells a node it may write.
_WORDS = '@me, @team, @org or @<team name>'


# ==== Errors and the result ======================================================


class ScopeRefused(PermissionError):
    """A door's scope the server will not resolve: an unknown word, a scope this binding has not, a team it is no member of."""


@dataclass(frozen=True)
class DoorScope:
    """
    The scope one door request resolved to.

    Attributes:
        org_id: The organization the scope is in ('' on a server with none).
        owner: The scope identity, kind-qualified: ``=user/<uid>``,
            ``=team/<tid>`` or ``=org/<oid>``.
    """

    org_id: str
    owner: str


# ==== Words ======================================================================


def scope_word(word: Any) -> Tuple[str, str]:
    """
    Parse the scope word a node named.

    ``@team`` is a word here, the default team: the root grammar retires it
    as a ROOT (an address names its team), and no team may be called
    ``team``, so the word never shadows a team's name.

    Args:
        word: None or ``''`` for the unscoped door, else ``@me``, ``@team``,
            ``@org`` or ``@<team name>`` (words in any case).

    Returns:
        ``(kind, name)``: a ``WORD_*`` kind, and the team name for ``WORD_NAMED``.

    Raises:
        ScopeRefused: Not one of those words: an identity (``=team/<tid>``),
            a path, ``@spec``, ``@public``, or anything else.
    """
    # Step 1: the unscoped door
    if word is None or word == '':
        return WORD_NONE, ''

    # Step 2: one '@' segment; an identity or a path is never a scope word
    if not isinstance(word, str):
        raise ScopeRefused(f'a scope is a word: {_WORDS}')
    if word.startswith('='):
        raise ScopeRefused(f'{word!r} names an identity; a node names a scope word at most: {_WORDS}')
    if not word.startswith('@') or '/' in word or '\\' in word:
        raise ScopeRefused(f'{word!r} is not a scope word: {_WORDS}')

    # Step 3: the default team, a word of the doors (no team may carry the name)
    if team_name_key(word[1:]) == KIND_TEAM:
        return WORD_TEAM, ''

    # Step 4: the rest through the root grammar: @me, @org, or a team by name;
    # @spec and @public (and the retired @user) are no storage scopes
    try:
        root = parse_root(word)
    except RootError as e:
        raise ScopeRefused(f'{word!r} is not a scope word ({e}): {_WORDS}') from None
    if root.kind in (KIND_ME, KIND_ORG):
        return root.kind, ''
    if root.kind == KIND_TEAM and not root.by_id:
        return WORD_NAMED, root.ref
    raise ScopeRefused(f'{word} is no storage scope: {_WORDS}')


def split_scope_word(normalized: str) -> Tuple[str, str]:
    """
    Split a NORMALIZED node path into the scope word it begins with and the rest.

    A first segment that starts with ``@`` or ``=`` is grammar, never a name
    (the root grammar's rule), so it is the path's scope word, to be resolved
    (or refused) by ``scope_word``.

    Args:
        normalized: The path after ``file_store.normalize_path``.

    Returns:
        ``(word, rest)``: ``('', normalized)`` for a path with no scope word.
    """
    # Step 1: the first segment
    head, _, rest = normalized.partition('/')

    # Step 2: grammar or a name
    if head.startswith(('@', '=')):
        return head, rest
    return '', normalized


# ==== The resolver ===============================================================


def _identity(kind: str, ident: str, word: str) -> str:
    """
    Compose a scope identity, refusing one the grammar cannot carry.

    Args:
        kind: ``user``, ``team`` or ``org``.
        ident: Its id.
        word: The word being resolved, for the refusal.

    Returns:
        ``=user/<uid>``, ``=team/<tid>`` or ``=org/<oid>``.

    Raises:
        ScopeRefused: The id is missing or unusable.
    """
    try:
        return compose_owner(kind, ident)
    except AudienceError as e:
        raise ScopeRefused(f'{word or "the unscoped door"}: no {kind} to resolve ({e})') from None


def _for_caller(caller: 'AccountInfo', kind: str, name: str, word: str) -> DoorScope:
    """
    The scope of a request with a caller: always in the caller's own org.

    Args:
        caller: The binding's caller.
        kind: The word's kind (``scope_word``).
        name: The team name of a ``WORD_NAMED`` word.
        word: The word as the node wrote it, for refusals.

    Returns:
        The resolved scope.

    Raises:
        ScopeRefused: The caller has no such scope (no default team, no org,
            no membership in the named team, a scoped key's other team).
    """
    # Step 1: who the caller is and the one org every scope of theirs is in
    user_id = str(getattr(caller, 'userId', '') or '')
    organization = getattr(caller, 'organization', None) or {}
    org_id = str(organization.get('id') or '') if isinstance(organization, dict) else ''

    # Step 2: unscoped and @me are the caller's own
    if kind in (WORD_NONE, WORD_ME):
        return DoorScope(org_id, _identity(KIND_USER, user_id, word))

    # Step 3: @team is the caller's default team (a scoped key's frozen team)
    if kind == WORD_TEAM:
        home = home_team(caller)
        if not home:
            raise ScopeRefused(f'{word}: the caller has no default team')
        return DoorScope(org_id, _identity(KIND_TEAM, home, word))

    # Step 4: @org is the caller's org
    if kind == WORD_ORG:
        if not org_id:
            raise ScopeRefused(f'{word}: the caller belongs to no organization')
        return DoorScope(org_id, _identity(KIND_ORG, org_id, word))

    # Step 5: a team by name, as the address grammar resolves a team root:
    # inside the caller's own org, a member's only, a scoped key's own team only
    try:
        team_id = team_root(caller, name, False, word)
    except PermissionError as e:
        raise ScopeRefused(f'{word}: {e}') from None
    return DoorScope(org_id, _identity(KIND_TEAM, team_id, word))


def _for_rung(control: 'TaskControl', kind: str, word: str) -> DoorScope:
    """
    The scope of a run with no caller: the rung it was started from, by its control's owner.

    Args:
        control: The control that owns the run.
        kind: The word's kind (``scope_word``).
        word: The word as the node wrote it, for refusals.

    Returns:
        The resolved scope.

    Raises:
        ScopeRefused: The rung has no such scope (``@me`` on a team or org
            deployment, ``@team`` on an org deployment, any team name).
    """
    # Step 1: the rung's owner and its org
    owner_kind = control.owner_type
    org_id = str(control.orgId or '')
    deployment = 'an org deployment' if owner_kind == KIND_ORG else f'a {owner_kind} deployment'

    # Step 2: unscoped is the rung itself: the person, the team or the org
    if kind == WORD_NONE:
        return DoorScope(org_id, _identity(owner_kind, control.owner_id, word))

    # Step 3: @me only where the rung is a person's
    if kind == WORD_ME:
        if owner_kind != KIND_USER:
            raise ScopeRefused(f'{word}: {deployment} run with no caller has no user')
        return DoorScope(org_id, _identity(KIND_USER, control.owner_id, word))

    # Step 4: @team is a team deployment's own team, a person's run's team
    # layer; an org deployment has none
    if kind == WORD_TEAM:
        if owner_kind == KIND_ORG:
            raise ScopeRefused(f'{word}: {deployment} run with no caller has no team')
        team = control.owner_id if owner_kind == KIND_TEAM else str(control.env_team or '')
        return DoorScope(org_id, _identity(KIND_TEAM, team, word))

    # Step 5: @org is the rung's org
    if kind == WORD_ORG:
        return DoorScope(org_id, _identity(KIND_ORG, org_id, word))

    # Step 6: a team name needs a caller whose membership resolves it
    raise ScopeRefused(f'{word}: a run with no caller resolves no team name (no membership to check); use @team')


def resolve_door_scope(control: 'TaskControl', caller: Optional['AccountInfo'], word: Any) -> DoorScope:
    """
    Resolve the scope one door request reaches.

    Args:
        control: The control that owns the binding (``binding_control``).
        caller: The binding's caller (``binding_caller``); None for a run
            with no caller (engine-level work: a listener, a scan).
        word: The scope word the node named (None or ``''`` for the
            unscoped door).

    Returns:
        The scope: its org and its kind-qualified identity.

    Raises:
        ScopeRefused: The word is not a scope word, or this binding has no
            such scope (the module's tables).
    """
    # Step 1: the word, refused before any record is read
    kind, name = scope_word(word)

    # Step 2: a request with a caller resolves through the caller
    if caller is not None:
        return _for_caller(caller, kind, name, str(word or ''))

    # Step 3: a run with no caller resolves through its rung
    return _for_rung(control, kind, str(word or ''))
