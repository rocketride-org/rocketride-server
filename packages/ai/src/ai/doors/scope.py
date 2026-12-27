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
vector and graph doors. A node names a scope WORD at most (none, ``@me``,
``@team``, ``@org``, ``@<team name>`` or ``=team/<tid>``; a team id is the one
identity a word may carry, never a person's, an org's or a control's), and
the server resolves the word from its own records, never from the request:
the control that owns the binding (``TaskEngine.binding_control``) and the
account recorded as the binding's caller when it was admitted
(``TaskEngine.binding_caller``). Nothing crosses an org boundary: a caller's
every scope is in the caller's own org, whichever org published what it
calls.

A REQUEST WITH A CALLER (a webhook, a chat, every request source), on any
rung (``@me``, where a pipeline the caller sends runs too, a team, ``@org``,
``@public``):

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
``=team/<tid>``       that team by id, by the same rule
                      (``team_root`` by id): a team of the caller's
                      session in the caller's own org (their member
                      teams, a team admin's included; every team of the
                      org for an org admin, whose session lists them
                      all); a scoped key's own team only
====================  =================================================

A RUN WITH NO CALLER (a listener, a scan: engine-level work, on demand or on
a schedule) reaches the rung it was started from, by its control's owner:

==================  ===========  ===========  ==============  ========  ===================
rung                (none)       ``@me``      ``@team``       ``@org``  ``=team/<tid>``
==================  ===========  ===========  ==============  ========  ===================
a person's (Play,   that person  that person  the run's team  the org   a team of the
``@me``)                                      layer                     person's (any team
                                                                        of the org for an
                                                                        org admin), read
                                                                        live
a team deployment   the team     refused      the team        the org   its own team only
an org deployment   the org      refused      refused         the org   refused (use
(or ``@public``)                                                        ``@org``)
==================  ===========  ===========  ==============  ========  ===================

The run's team layer is ``TaskControl.env_team``: the person's home team on
a Play, the publisher's development team (the billing stamp) on an ``@me``
deployment. A team name is refused on a run with no caller: there is no
caller whose membership could resolve it. A team id (``=team/<tid>``) on a
person's run with no caller is judged against the person's teams as their
session would list them (the teams they are a member of; every team of the
org for an org admin), which the run does not carry: ``resolve_door_scope_live``
reads them from the account (``AccountBase.person_teams``) at each door open
and passes them in, and ``resolve_door_scope`` given none refuses the id. An
edition that cannot answer (``NoAccountCheck``) refuses it too. A team
deployment names its own team only (the team, as ``@team``) and an org
deployment names no team, as on develop. A run with no caller whose control
names no org (an empty ``orgId``), or a person's run that names no person (an
empty owner id), is refused in words before anything is read.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable, Optional, Tuple

from rocketlib import warning

from ai.account.audience import AudienceError, compose_owner
from ai.account.models import home_team
from ai.account.pipe_deploy import team_root
from ai.account.roots import (
    KIND_CONTROL,
    KIND_ME,
    KIND_NONE,
    KIND_ORG,
    KIND_TEAM,
    KIND_USER,
    RootError,
    parse_root,
    team_name_key,
)

if TYPE_CHECKING:
    from ai.account.models import AccountInfo

    from ai.modules.task.task_control import TaskControl

# ==== Vocabulary =================================================================

#: The word kinds ``scope_word`` returns: none, ``@me``, ``@team`` (the
#: default team), ``@org``, a team by name and a team by id.
WORD_NONE = KIND_NONE
WORD_ME = KIND_ME
WORD_TEAM = KIND_TEAM
WORD_ORG = KIND_ORG
WORD_NAMED = 'named'
WORD_TEAM_ID = 'team_id'

#: What a refusal tells a node it may write.
_WORDS = '@me, @team, @org, @<team name> or =team/<tid>'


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
            ``@org`` or ``@<team name>`` (words in any case), or
            ``=team/<tid>`` (the kind in any case, the id exactly).

    Returns:
        ``(kind, ref)``: a ``WORD_*`` kind, the team name for ``WORD_NAMED``,
        the team id for ``WORD_TEAM_ID``.

    Raises:
        ScopeRefused: Not one of those words: another identity
            (``=user/<uid>``, ``=org/<oid>``, ``=control/<id>``), a team id
            with no id or with a path after it, a path, ``@spec``,
            ``@public``, or anything else.
    """
    # Step 1: the unscoped door
    if word is None or word == '':
        return WORD_NONE, ''
    if not isinstance(word, str):
        raise ScopeRefused(f'a scope is a word: {_WORDS}')

    # Step 2: an '=' word is a team by id, the one identity a word may name
    if word.startswith('='):
        return WORD_TEAM_ID, _team_id(word)

    # Step 3: one '@' segment; a path is never a scope word
    if not word.startswith('@') or '/' in word or '\\' in word:
        raise ScopeRefused(f'{word!r} is not a scope word: {_WORDS}')

    # Step 4: the default team, a word of the doors (no team may carry the name)
    if team_name_key(word[1:]) == KIND_TEAM:
        return WORD_TEAM, ''

    # Step 5: the rest through the root grammar: @me, @org, or a team by name;
    # @public is no storage scope, and the retired @spec and @user are no roots
    try:
        root = parse_root(word)
    except RootError as e:
        raise ScopeRefused(f'{word!r} is not a scope word ({e}): {_WORDS}') from None
    if root.kind in (KIND_ME, KIND_ORG):
        return root.kind, ''
    if root.kind == KIND_TEAM:
        return WORD_NAMED, root.ref
    raise ScopeRefused(f'{word} is no storage scope: {_WORDS}')


def _team_id(word: str) -> str:
    """
    The team id an ``=team/<tid>`` word names, or the refusal of any other ``=`` word.

    The kind is matched as the root grammar matches it (``parse_root``, in
    any case), and the id must be one segment ``check_id`` admits, with
    nothing after it: a word names a scope, never a path inside one.

    Args:
        word: A word that starts with ``=``.

    Returns:
        The team id, exactly as written.

    Raises:
        ScopeRefused: Another identity (a person's, an org's, a control's:
            no door reaches one by id, C16), no id, an unusable id, or
            anything after the id.
    """
    # Step 1: the kind; a team is the one identity a door reaches by id
    kind = word[1:].partition('/')[0].casefold()
    if kind not in (KIND_TEAM, KIND_USER, KIND_ORG, KIND_CONTROL):
        raise ScopeRefused(f'{word!r} is not a scope word: {_WORDS}')
    if kind != KIND_TEAM:
        raise ScopeRefused(
            f'{word!r} names an identity no door reaches by id (a person, an org or a control); '
            f"the one id a scope word names is a team's: {_WORDS}"
        )

    # Step 2: exactly the kind and one id, nothing after it
    if '\\' in word or word.count('/') != 1:
        raise ScopeRefused(f'{word!r} is not a scope word: a team id is =team/<tid>, one id with nothing after it')

    # Step 3: the id, through the root grammar (check_id refuses an unusable one)
    try:
        root = parse_root(word)
    except RootError as e:
        raise ScopeRefused(f'{word!r} is not a scope word ({e}): {_WORDS}') from None
    if root.kind != KIND_TEAM or not root.by_id or root.rest:
        raise ScopeRefused(f'{word!r} is not a scope word: {_WORDS}')
    return root.ref


def split_scope_word(normalized: str) -> Tuple[str, str]:
    """
    Split a NORMALIZED node path into the scope word it begins with and the rest.

    A first segment that starts with ``@`` or ``=`` is grammar, never a name
    (the root grammar's rule), so the path begins with a scope word, to be
    resolved (or refused) by ``scope_word``. An ``@`` word is that one
    segment; an ``=`` word is two, its kind and its id, as the root grammar
    reads an ``=`` root (``=team/<tid>/rest`` is ``=team/<tid>`` and ``rest``).

    Args:
        normalized: The path after ``file_store.normalize_path``.

    Returns:
        ``(word, rest)``: ``('', normalized)`` for a path with no scope word.
    """
    # Step 1: the first segment
    head, _, rest = normalized.partition('/')

    # Step 2: a name: no scope word
    if not head.startswith(('@', '=')):
        return '', normalized

    # Step 3: an '=' word carries its id in the next segment
    if head.startswith('=') and rest:
        ident, _, rest = rest.partition('/')
        return f'{head}/{ident}', rest
    return head, rest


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
        name: The team name of a ``WORD_NAMED`` word, the team id of a
            ``WORD_TEAM_ID`` one.
        word: The word as the node wrote it, for refusals.

    Returns:
        The resolved scope.

    Raises:
        ScopeRefused: The caller has no such scope (no default team, no org,
            a team, by name or by id, not of the caller's session in the
            caller's own org, a scoped key's other team).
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

    # Step 5: a team by name or by id, as the address grammar resolves a team
    # root: a team of the caller's session, which holds the caller's own org
    # only (the teams they are a member of, a team admin's among them; every
    # team of the org for an org admin), a scoped key's own team only
    try:
        team_id = team_root(caller, name, kind == WORD_TEAM_ID, word)
    except PermissionError as e:
        raise ScopeRefused(f'{word}: {e}') from None
    return DoorScope(org_id, _identity(KIND_TEAM, team_id, word))


def _check_rung(control: 'TaskControl', word: str) -> None:
    """
    Refuse a run with no caller whose control names no org, or a person's run that names no person.

    Every scope of such a run is in its control's org and a person's run is
    that person's, so an empty id would resolve a scope of no one (or, for a
    team id, ask for the teams of no one). Checked before any lookup.

    Args:
        control: The control that owns the run.
        word: The word as the node wrote it, for the refusal.

    Raises:
        ScopeRefused: The control's org id is empty, or the run is a
            person's and its owner id is empty.
    """
    door = word or 'the unscoped door'
    if not str(control.orgId or ''):
        raise ScopeRefused(f'{door}: no org to resolve: the control of this run with no caller names no organization')
    if control.owner_type == KIND_USER and not str(control.owner_id or ''):
        raise ScopeRefused(f"{door}: no user to resolve: this person's run with no caller names no person")


def _for_rung(
    control: 'TaskControl', kind: str, ref: str, word: str, person_teams: Optional[Tuple[str, ...]]
) -> DoorScope:
    """
    The scope of a run with no caller: the rung it was started from, by its control's owner.

    Args:
        control: The control that owns the run.
        kind: The word's kind (``scope_word``).
        ref: The team id of a ``WORD_TEAM_ID`` word.
        word: The word as the node wrote it, for refusals.
        person_teams: On a person's run, the ids of the teams the person's
            session would list (``AccountBase.person_teams``); None when they
            were not read.

    Returns:
        The resolved scope.

    Raises:
        ScopeRefused: The control names no org, or a person's run names no
            person (``_check_rung``); or the rung has no such scope (``@me``
            on a team or org deployment, ``@team`` on an org deployment, any
            team name, a team id on an org deployment, a team id but its own
            on a team deployment, a team id not among the person's teams on
            a person's run, or any team id there when they were not read).
    """
    # Step 1: the rung's owner and its org, both named
    _check_rung(control, word)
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

    # Step 6: a team id: a team deployment's own team only; an org deployment
    # names no team; a person's run a team of the person's, as their session
    # lists them (read live by resolve_door_scope_live; not read, refused)
    if kind == WORD_TEAM_ID:
        if owner_kind == KIND_TEAM and ref == control.owner_id:
            return DoorScope(org_id, _identity(KIND_TEAM, ref, word))
        if owner_kind == KIND_TEAM:
            raise ScopeRefused(f'{word}: a team deployment run with no caller names its own team only; use @team')
        if owner_kind == KIND_ORG:
            raise ScopeRefused(f'{word}: {deployment} run with no caller names no team; use @org')
        if person_teams is None:
            raise ScopeRefused(
                f"{word}: the person's teams were not read for this run with no caller, so it names no team id; "
                'use @team'
            )
        if ref not in person_teams:
            raise ScopeRefused(
                f'{word}: the person whose run this is is not a member of team {ref!r}; '
                'name one of their teams or use @team'
            )
        return DoorScope(org_id, _identity(KIND_TEAM, ref, word))

    # Step 7: a team name needs a caller whose membership resolves it
    raise ScopeRefused(f'{word}: a run with no caller resolves no team name (no membership to check); use @team')


def resolve_door_scope(
    control: 'TaskControl',
    caller: Optional['AccountInfo'],
    word: Any,
    *,
    person_teams: Optional[Iterable[str]] = None,
) -> DoorScope:
    """
    Resolve the scope one door request reaches.

    Args:
        control: The control that owns the binding (``binding_control``).
        caller: The binding's caller (``binding_caller``); None for a run
            with no caller (engine-level work: a listener, a scan).
        word: The scope word the node named (None or ``''`` for the
            unscoped door).
        person_teams: For a person's run with no caller that names
            ``=team/<tid>``, the ids of the person's teams as their session
            would list them (``resolve_door_scope_live`` reads them); None
            when they were not read, which refuses such a word. Read for no
            other request.

    Returns:
        The scope: its org and its kind-qualified identity.

    Raises:
        ScopeRefused: The word is not a scope word, or this binding has no
            such scope (the module's tables).
    """
    # Step 1: the word, refused before any record is read
    kind, ref = scope_word(word)

    # Step 2: a request with a caller resolves through the caller
    if caller is not None:
        return _for_caller(caller, kind, ref, str(word or ''))

    # Step 3: a run with no caller resolves through its rung
    teams = None if person_teams is None else tuple(str(team) for team in person_teams)
    return _for_rung(control, kind, ref, str(word or ''), teams)


async def resolve_door_scope_live(
    control: 'TaskControl', caller: Optional['AccountInfo'], word: Any, *, account: Any = None
) -> DoorScope:
    """
    Resolve the scope one door request reaches, reading a person's teams when the word needs them.

    THE resolver every door awaits (``self.state``, ``self.files``, the
    database, vector and graph doors), so validation and a run never
    disagree. A person's own run with no caller (a schedule,
    a listener, a scan) that names ``=team/<tid>`` is judged against the
    person's teams as their session would list them, read live from the
    account (``AccountBase.person_teams``) at each call; every other request
    reads nothing and resolves as ``resolve_door_scope`` does.

    Args:
        control: The control that owns the binding (``binding_control``).
        caller: The binding's caller (``binding_caller``); None for a run
            with no caller.
        word: The scope word the node named (None or ``''`` for the
            unscoped door).
        account: The account layer to ask; None for the server's own.

    Returns:
        The scope: its org and its kind-qualified identity.

    Raises:
        ScopeRefused: The word is not a scope word, or a run with no
            caller names no org or (a person's) no person, all before
            anything is read; this binding has no such scope, or the person's teams
            could not be read (an edition with no account check of them,
            ``NoAccountCheck``, among them): the door does not open.
    """
    # Step 1: the word, and a run with no caller's org and person, refused before any record is read
    kind, _ = scope_word(word)
    if caller is None:
        _check_rung(control, str(word or ''))

    # Step 2: only a person's own run with no caller naming a team id needs the person's teams
    if caller is not None or control.owner_type != KIND_USER or kind != WORD_TEAM_ID:
        return resolve_door_scope(control, caller, word)

    # Step 3: the person's teams, read live; a failure to read them opens nothing
    from ai.account.base import NoAccountCheck

    layer = account
    if layer is None:
        from ai.account import account as layer
    try:
        teams = await layer.person_teams(str(control.orgId or ''), str(control.owner_id or ''))
    except NoAccountCheck:
        raise ScopeRefused(
            f"{word}: this server has no account check of a person's teams, so a run with no caller names no "
            'team id; use @team'
        ) from None
    except Exception as error:  # noqa: BLE001 - its type is logged; the door does not open
        warning(f"door scope: a person's teams could not be read ({type(error).__name__})")
        raise ScopeRefused(
            f"{word}: the person's teams could not be read, so the team id was not checked; use @team or try again"
        ) from None

    # Step 4: the word, judged against their ids
    ids = [str(team.get('id') or '') for team in teams or [] if isinstance(team, dict)]
    return resolve_door_scope(control, caller, word, person_teams=[team for team in ids if team])
