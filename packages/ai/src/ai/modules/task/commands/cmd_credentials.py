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

# =============================================================================
# CMD CREDENTIALS — rrext_credentials, the keyring for the caller
#
# One command with subcommands: the Agent Connections screens' (context,
# types, agents, choose, allow; apps/shared agent-connections/api.ts) and the
# management of connections (create, test, list, get, update, delete). Each acts
# for the CALLER of the connection: the org, the person and their teams come
# from the session alone, never trusted from the arguments, so nothing
# crosses an org.
# =============================================================================

"""
CredentialsCommands: ``rrext_credentials``, the keyring for the caller (Agent Connections).

A CONNECTION is a keyring credential: a named row of one credential type,
owned by one LEVEL: the person (``user``), a team (``team``) or the
workspace (``org``). An AGENT is a pipeline; each of its nodes that reaches
a service needs a type and scopes (its REQUIREMENT, which the server records
when the pipeline is validated or run). Each level may CHOOSE, per (agent,
node), one of ITS OWN connections; a run resolves the node for its person by
the ladder: their own choice, else their home team's, else the workspace's
(``task_credentials.select_account``). The ``.pipe`` and the node's config
name no connection. One command, ``rrext_credentials``, whose ``subcommand``
says what to do, for the caller of the connection:

  - ``context``: who the caller is to these screens: ``{user, homeTeam,
    teamsAdministered, workspace, workspaceAdmin}``;
  - ``types``: the credential types, each with its label and resolved fields;
  - ``agents``: the agents with a credentialed node, each node with what it
    needs and the choices of the levels the caller sees: every published
    agent of the org, and the caller's own dev pipelines (never another
    person's);
  - ``choose`` ``{agentKey, nodeId, changes: [{level: {kind, teamId?},
    connectionId|null}]}``: set or clear a level's choice for one node; each
    level needs the right to set it, and takes only its own connections;
  - ``allow`` ``{credentialId, scopes}``: add scopes or targets (a
    collection) to a connection the caller may change;
  - ``create`` ``{type, scope, teamId?, name, fields?, secretFields?}``: add
    a connection at the caller's own level, a team's they administer or the
    workspace's; its secret fields are sealed together as one JSON object
    (``{}`` for none, where its type requires none);
  - ``test`` ``{credentialId}``: run a connection's test, answering
    ``available: False`` while its type has none;
  - ``list`` ``{type?, scope?, status?}``: every connection the caller can
    see (their own, their home team's, those of the teams they administer,
    the workspace's), whatever its status, with whether they may change it
    (``canEdit``) and how many choices name it (``usedBy``);
  - ``get`` ``{credentialId}``: one connection the caller can see, as
    ``list`` shows it, with the names of the secret fields it holds
    (``secretFieldsHeld``), or ``heldUnknown`` and why when that is not
    known here (not active, or a saved secret that does not open);
  - ``update`` ``{credentialId, name?, fields?, secretFields?,
    clearSecretFields?, destination?, status?, scopesLoaded?}``: rename it,
    seal new secret fields (each replacing its own, the others kept;
    stating where they go, ``destination``), remove held optional ones
    (``clearSecretFields``), change its fields,
    or set it ``active`` or ``disabled``; with ``scopesLoaded`` (what the
    form loaded) the scopes among the fields change only by this save's own
    removals and additions, applied to what the keyring holds then (R254);
  - ``delete`` ``{credentialId}``: remove it, and every choice of it.

Neither ``create`` nor ``update`` takes an origin of its own, and one a
client still sends is not read. Every text field, plain and secret, is saved
without the whitespace around it, but for a field its type keeps exactly
(``credential_types.trimmed_fields``). An ``update`` that changes any
non-secret field other than the scopes list
(``credential_types.sending_fields``) carries a new key
(``secretFields`` holding a field), checked on the row read
and again inside the keyring's write: a connection's key goes only where it
was entered for. An update carrying a key, or clearing it, states where the
person sees it go (``destination``: the sending fields as the form showed
them), and is refused when the connection will send it elsewhere, checked
again inside the keyring's write: a member who moved the connection after the
form loaded never receives its owner's next key (plant and wait). An update
carrying a key answers where it goes (``sendingTo``), and one moving a sending
field is recorded by field name.

A saved connection whose fields ask for something its node will not do
answers ``warnings`` beside it, one sentence each; the save stands and
nothing is refused. One today: a form with both a custom endpoint and a
region, saved with an endpoint and a region other than the form's default,
warns that the region is not used (the node sends to the custom endpoint
whenever one is set). With no warning the member is absent.

The org, the person and their teams are the session's (``_account_info``):
a request names a team only by id, checked against the session, so it
cannot reach another org's keyring, another person's connections or a team
the caller neither belongs to at home nor administers. Changing a level
(its connections and its choices) takes: nothing for the person's own,
``team.admin`` on the team for a team's, an org admin for the workspace's
(``account.credential_scope_refusal``). A connection the caller cannot see,
or may not change, is refused with one message whatever the reason, so no
answer tells another org's or person's connection from none. A role is
checked against the session that sent the request: one that signs in again,
or out, while the request waits is refused. No secret is logged, and none is
returned: an answer carries a connection's name, owner, origin, non-secret
fields and scopes only, and no error quotes a value. Which secret fields a
connection holds is not answered either: that is knowable only by opening
its secret, which ``list`` never does. ``update`` opens a kept secret only
to read its fields' names, so no field ends both secret and not.

A connection's fields and secret fields are named by the paths of its
type's fields, as ``types`` answers them (``url``, ``apikey``): the names
a node reads. ``create`` and ``update`` refuse any other name, a secret
field sent as a plain one or the reverse, and fields or secret fields
given without every required one, so no connection is kept that a node
cannot use.

A type with scopes (``<type>.scopes`` among its fields: Qdrant's
collections) keeps what a connection allows in the row's ``scopes``, the
one place a run's check reads. The form sends them as the field
``scopes``; ``create`` and ``update`` move that field into the row's scopes,
and ``list`` answers it both as ``scopes`` and under ``fields``.
"""

import asyncio
import copy
import inspect
import json
import secrets
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import (
    TYPE_CHECKING,
    Any,
    Awaitable,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    cast,
)

from rocketlib import warning

from ai.account import account
from ai.account.models import home_team, resolve_run_permissions, team_order
from ai.common.dap import DAPConn, TransportBase
from ai.common.utils.outbound import ca_problem
from ai.connections.catalogue import ca_field_paths, catalogue_types, field_paths, listing_entry
from ai.egress.credential_types import (
    CredentialType,
    credential_types,
    held_fields,
    one_of_problem,
    sending_fields,
    trimmed_fields,
)
from ai.egress.keyring import (
    AccountRef,
    KeyringAdmin,
    KeyringBackend,
    ScopeEdit,
    SecretEdit,
    StoredRow,
    is_internal_type,
    keyring_backend,
    secret_fields,
)
from ai.egress.login.lane import client_cert_problem, options_problem
from ai.egress.origins import KEY_AGAIN, KeyElsewhere, KeyGuard, KeyNotCarried, effective_fields
from ai.common.scopes import is_scope_pattern, scope_pattern_problem, target_refusal, usable_target

from ..address import in_endpoint_scope, validate_segment
from ..task_credentials import (
    MAX_PIPELINE_KEY,
    SHORT_NAME,
    is_dev_key,
    node_credential,
)
from ..types import SessionChanged, TaskError, session_standing

if TYPE_CHECKING:
    from ..task_server import TaskServer

#: Who a connection belongs to (its level), in the order the levels are listed and a run reads them.
SCOPE_KINDS = ('user', 'team', 'org')

#: Every status a credential may have. ``auth_required`` marks a sign-in to
#: renew (an OAuth refresh refused), never set by a person, who sets only
#: :data:`SETTABLE_STATUSES`.
STATUSES = ('active', 'disabled', 'auth_required')

#: The statuses ``update`` sets.
SETTABLE_STATUSES = ('active', 'disabled')

#: The one refusal for a credential the caller may not use: gone, disabled,
#: another org's, another person's or another team's are not told apart.
NOT_YOURS = 'No credential with that id is yours to use'

#: The one refusal for a credential the caller may not change or delete: gone,
#: another org's, another person's, another team's, or one they see but have
#: not the role to change, are not told apart.
NOT_YOURS_TO_CHANGE = 'No credential with that id is yours to change'

#: The refusal of a credential to add when the connection signed in again, or
#: out, while the role check ran: the check no longer speaks for the caller.
SESSION_CHANGED = 'The session changed while the request ran, so nothing was added'

#: The one refusal of a choice for a level the caller may not choose for: a
#: team they do not administer, a team of another org and no team at all are
#: not told apart.
NOT_YOUR_LEVEL = 'That level is not yours to choose for'

#: The field a type with scopes lists what a connection allows in
#: (``<type>.scopes``): kept in the row's scopes, never among its fields.
SCOPES_FIELD = 'scopes'

#: The longest credential id taken from a request.
_MAX_ID = 256

#: The longest agent key (``task_credentials.pipeline_key``) and node id a
#: choice is kept under: the tightest a keyring keeps (the SaaS store's
#: columns hold 255 and 128; the file keyring's, 512 and 256). The key's
#: limit is the run's own, so a key the run refuses is one no one can choose for
_MAX_AGENT_KEY = MAX_PIPELINE_KEY
_MAX_NODE_ID = 128

#: The request's argument for each field a keyring names in a refusal (the
#: file keyring's ``CredentialsInvalid.field``)
_KEYRING_ARGUMENTS = {
    'name': 'name',
    'secret': 'secretFields',
    'fields': 'fields',
    'scopes': 'scopes',
    'status': 'status',
    'pipeline_key': 'agentKey',
    'node_id': 'nodeId',
}

#: The longest scope or target, and the most of them one request names.
_MAX_SCOPE = 256
_MAX_SCOPES = 256

#: What ``update`` may change, as the request names it.
_UPDATABLE = ('name', 'fields', 'secretFields', 'clearSecretFields', 'status')

#: The refusal of a ``scopesLoaded`` with no scopes saved beside it.
_LOADED_ALONE = 'scopesLoaded goes with the scopes among the fields: what the form loaded beside what it saves'

#: The refusal of a key by a keyring whose update cannot check, inside its own write, where the key goes.
_NO_DESTINATION_GUARD = (
    "This server's keyring cannot check, inside its own write, where a connection's key goes, so it takes no key "
    'for a connection whose fields decide where it goes: update the keyring to this release'
)

#: The refusal of a key (or a key cleared) that states no destination, on a type whose sending fields decide where it goes.
_SAY_WHERE = (
    'Say where this key goes: read the connection (credentials list) and send destination with its sending fields '
    '(credentials types names them as sendingFields), as you checked them'
)


# =============================================================================
# THE CALLER
# =============================================================================


@dataclass(frozen=True)
class _Caller:
    """
    The person a request acts for, read from the connection's session.

    Attributes:
        org_id: Their org: the only one whose keyring the request reaches.
        user_id: The person.
        team_id: Their home team ('' when they have none).
        user_name: How the person is shown (their display name, else their id).
        org_name: How the org is shown (its name, else its id).
        teams: The session's teams, ``(id, name)``, in the person's team order (home first).
        standing: Who the session is and what it may do (``session_standing``),
            so a refresh that takes a right away is a change (R324).
    """

    org_id: str
    user_id: str
    team_id: str
    user_name: str
    org_name: str
    teams: Tuple[Tuple[str, str], ...] = ()
    standing: Tuple[Any, ...] = ()

    def team_name(self, team_id: str) -> str:
        """How one of the session's teams is shown: its name, else its id."""
        return dict(self.teams).get(team_id) or team_id

    def scope_name(self, scope: str, scope_id: str) -> str:
        """
        The display name of a connection's owner.

        A connection the caller sees is their own, a team's of their session
        or their org's, so the session names each owner.

        Args:
            scope: ``user``, ``team`` or ``org``.
            scope_id: The owner's id (a team's tells the teams apart).

        Returns:
            The name, or '' for a scope that is none of the three.
        """
        if scope == 'team':
            return self.team_name(scope_id)
        return {'user': self.user_name, 'org': self.org_name}.get(scope, '')


@dataclass(frozen=True)
class _Reach:
    """
    The levels a caller sees and those they may change, checked once per request.

    Attributes:
        caller: Whose reach.
        teams: The teams whose connections and choices they see: their home
            team, then the teams they administer, in their team order.
        admin_teams: The teams they administer (``team.admin``).
        org_admin: Whether they administer the org.
    """

    caller: _Caller
    teams: Tuple[str, ...] = ()
    admin_teams: FrozenSet[str] = frozenset()
    org_admin: bool = False

    def layers(self) -> List[Tuple[str, str]]:
        """The levels they see, ``(kind, owner id)``: their own, each team's, the org's."""
        return [('user', self.caller.user_id), *(('team', team) for team in self.teams), ('org', self.caller.org_id)]

    def may_change(self, scope_kind: str, scope_id: str) -> bool:
        """
        Whether they may change one level: its connections and its choices.

        Args:
            scope_kind: ``user``, ``team`` or ``org``.
            scope_id: The level's owner.

        Returns:
            True for their own, a team they administer, or their org as its admin.
        """
        if scope_kind == 'user':
            return bool(scope_id) and scope_id == self.caller.user_id
        if scope_kind == 'team':
            return scope_id in self.admin_teams
        return scope_kind == 'org' and self.org_admin and scope_id == self.caller.org_id


# =============================================================================
# ARGUMENTS
# =============================================================================


def _refuse(field: str, message: str) -> TaskError:
    """A ``TASK_INVALID_ARGUMENT`` naming the argument; the message never quotes its value."""
    return TaskError(TaskError.INVALID_ARGUMENT, message, field=field)


def _keyring_refusal(error: ValueError) -> TaskError:
    """
    A keyring's ``ValueError`` for what a request gave it, as the command's ``TASK_INVALID_ARGUMENT``.

    A store refuses what it does not keep: a name another connection of the
    type at that level has, or a value its own checks refuse. The refusal
    names the request's argument only when the store names its field (the
    file keyring's ``CredentialsInvalid.field``); one that names none, or a
    field the request has no argument for, gets a refusal that names no
    argument, rather than a guess that sends a person to change the wrong
    one. Its text is the command's own: a store's may quote a value.

    Args:
        error: The store's refusal.

    Returns:
        The refusal, to raise.
    """
    named = getattr(error, 'field', None)
    argument = _KEYRING_ARGUMENTS.get(named) if isinstance(named, str) else None
    if argument is None:
        return TaskError(TaskError.INVALID_ARGUMENT, 'The keyring does not keep a value this request gives it')
    if argument == 'name':
        return _refuse(
            'name',
            'The keyring does not keep the name given: a name is 1 to 64 letters, digits, "-" or "_", '
            'and not one another connection of the type at that level already has',
        )
    # Right for one argument and several alike: "the scopes given", "the secretFields given"
    return _refuse(argument, f'The keyring does not keep the {argument} given')


async def _audit(caller: _Caller, action: str, data: Dict[str, Any]) -> None:
    """
    Record a change to the keyring as a consent receipt (R76): who did what, and when.

    One entry per change made, written as soon as the keyring has made it, as
    the deploy commands record theirs: a request that fails AFTER a write stood
    (a later level of ``choose`` refused, the read-back of a new row) still leaves the entry of what stood, and a
    request refused before any write records nothing. The entry
    names ids and field NAMES only: never a secret, a field's value or a
    connection's name, which its owner may change and another may not see.
    The account keeps it where it keeps an audit log (the SaaS
    ``audit_logs``); one that keeps none (OSS) drops it.

    Args:
        caller: Who made the change.
        action: ``create``, ``update``, ``delete``, ``choose`` or ``allow``.
        data: The ids and names the change touched.
    """
    await account.audit(
        caller.user_id or None, 'credentials', f'credentials_{action}', request_data=data, org_id=caller.org_id
    )


def _credential_type(value: Any) -> str:
    """
    A credential type from a request: the rule a node's declared type follows.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not 1 to 64 lowercase letters, digits or "_".
    """
    if not isinstance(value, str) or not SHORT_NAME.fullmatch(value):
        raise _refuse('type', 'type is a credential type: 1 to 64 lowercase letters, digits or "_"')
    return value


def _credential_id(value: Any) -> str:
    """
    A credential id from a request.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not 1 to 256 printable characters.
    """
    if not isinstance(value, str) or not 0 < len(value) <= _MAX_ID or not value.isprintable():
        raise _refuse('credentialId', f'credentialId is 1 to {_MAX_ID} printable characters')
    return value


def _agent_key(value: Any) -> str:
    """
    An agent's key from a request: the key its run reads its choices under.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not 1 to 255 printable characters.
    """
    if not isinstance(value, str) or not 0 < len(value) <= _MAX_AGENT_KEY or not value.isprintable():
        raise _refuse('agentKey', f'agentKey is 1 to {_MAX_AGENT_KEY} printable characters')
    return value


def _scope_list(value: Any, field: str = 'scopes', *, least: int = 0, usable: bool = True) -> List[str]:
    """
    Scopes from a request: catalog short names and targets (a collection's name), each once, in the order given.

    A scope that is not one path segment (``scopes.usable_target``: ``/``,
    ``\\``, ``%``, a dot segment) is refused, so a connection never allows
    a target whose every request would be refused.

    Args:
        value: The request's list.
        field: The argument the refusal names.
        least: The fewest it must hold.
        usable: Whether each must be one path segment and each pattern well
            formed. False for a list that only says what a form loaded
            (``scopesLoaded``): a scope stored before those checks may be
            among them.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not a list of that many texts
            of 1 to 256 printable characters each, or a scope that is not
            one path segment (``scopes.target_refusal``), or a pattern that
            is not one (:func:`_check_patterns`).
    """
    if (
        not isinstance(value, list)
        or not least <= len(value) <= _MAX_SCOPES
        or not all(isinstance(scope, str) and 0 < len(scope) <= _MAX_SCOPE and scope.isprintable() for scope in value)
    ):
        raise _refuse(field, f'{field} is a list of names, each 1 to {_MAX_SCOPE} printable characters')
    if usable and not all(usable_target(scope) for scope in value):
        raise _refuse(field, target_refusal(field))
    if usable:
        _check_patterns(value, field)
    return list(dict.fromkeys(value))


def _check_patterns(scopes: List[str], field: str) -> None:
    """
    Refuse a scope written as a pattern that is not one, on every type: it would match nothing.

    A scope holding ``*``, ``?``, ``[`` or ``]`` is read as a pattern
    (``scopes.scopes_admit``), so one that is not well formed (``logs-[``)
    is refused as it is saved, with the reason, never kept to admit nothing.

    Args:
        scopes: The scopes given.
        field: The argument the refusal names.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``: ``fields.scopes holds a pattern
            where a "[" opens a class it never closes``.
    """
    for scope in scopes:
        if is_scope_pattern(scope):
            reason = scope_pattern_problem(scope)
            if reason is not None:
                raise _refuse(field, f'{field} holds a pattern where {reason}')


def _level(value: Any) -> Tuple[str, str]:
    """
    A level from a request: ``{kind: 'user'}``, ``{kind: 'team', teamId}`` or ``{kind: 'org'}``.

    Returns:
        ``(kind, team id)``; the team id is '' for a level that is no team.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not such an object.
    """
    kind = value.get('kind') if isinstance(value, dict) else None
    if kind not in SCOPE_KINDS:
        raise _refuse('level', 'level is {kind: user}, {kind: team, teamId} or {kind: org}')
    if kind != 'team':
        return kind, ''
    return kind, _team_id(value.get('teamId'))


def _team_id(value: Any) -> str:
    """
    A team's id from a request.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not 1 to 256 printable characters.
    """
    if not isinstance(value, str) or not 0 < len(value) <= _MAX_ID or not value.isprintable():
        raise _refuse('teamId', f'teamId is 1 to {_MAX_ID} printable characters')
    return value


def _name(value: Any) -> str:
    """
    A credential's name from a request, trimmed; the keyring checks its form.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not text or only blanks.
    """
    if not isinstance(value, str) or not value.strip():
        raise _refuse('name', 'name is required')
    return value.strip()


def _fields(value: Any) -> Dict[str, Any]:
    """
    A credential's non-secret fields from a request.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not an object.
    """
    if not isinstance(value, dict):
        raise _refuse('fields', 'fields is an object of the non-secret fields')
    return value


def _apart(fields: Iterable[str], secrets: Iterable[str], argument: str = 'fields') -> None:
    """
    Refuse a field that is both secret and not: a secret is never also stored in the clear.

    Args:
        fields: The non-secret fields' names (a mapping's keys).
        secrets: The secret fields' names (a mapping's keys).
        argument: The request's argument the refusal names.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` naming the fields, never a value.
    """
    both = sorted(set(fields) & set(secrets))
    if both:
        raise _refuse(argument, f'{", ".join(both)} cannot be both a secret field and a field')


def _timestamp(value: Any) -> Optional[str]:
    """
    A keyring time as the answers carry it: ISO 8601 in UTC to the second.

    Args:
        value: The keyring's: ISO 8601 text (the file keyring's; with an
            offset, a ``Z`` or none, which is UTC, and any fraction of a
            second), a datetime (the database's; naive is UTC), or None.

    Returns:
        The text (``2026-12-01T07:30:00Z``), or None when the keyring does
        not know or answers what is no time: never passed on as it came.
    """
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is not None:
        try:
            value = value.astimezone(timezone.utc)
        except OverflowError:
            # An offset that moves the time out of the calendar
            return None
    return value.strftime('%Y-%m-%dT%H:%M:%SZ')


def _sealed_secret(value: Any) -> str:
    """
    A credential's secret fields as the one form every keyring keeps them in: one JSON object's text.

    ``{}`` seals ``{}``: a connection holding no secret, which its type
    allows only when it requires none (:func:`_check_declared`).

    Args:
        value: The request's ``secretFields``: each secret field's name to its value.

    Returns:
        The JSON text, which ``keyring.secret_fields`` reads back as ``value``.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not an object of non-empty text
            values; the message never says which value or what it was.

    A credential's secret may hold several fields: a database login's
    password beside its read-only user's (``readPassword``), an S3 key's
    session token, a client key's password. A node is handed every secret
    field a row holds (``keyring.secret_fields``); which
    fields a type takes, and which it requires, is checked by
    :func:`_check_declared`.
    """
    sealed = json.dumps(value) if isinstance(value, dict) else ''
    if secret_fields(sealed) is None:
        raise _refuse(
            'secretFields', "secretFields is an object of the credential's secret fields, each non-empty text"
        )
    return sealed


# =============================================================================
# THE KEYRING, FOR THE CALLER
# =============================================================================


def _backend() -> KeyringBackend:
    """
    The registered keyring.

    Raises:
        RuntimeError: The server has none.
    """
    backend = keyring_backend()
    if backend is None:
        raise RuntimeError('This server has no keyring, so it holds no credentials')
    return backend


def _admin(verb: str, *calls: str) -> KeyringAdmin:
    """
    The registered keyring, as one that has every management call a subcommand makes.

    Checked per subcommand, not for :class:`~ai.egress.keyring.KeyringAdmin`
    as a whole: a store that has ``create`` alone (one registered before it
    implemented the rest) still adds credentials, and refuses the rest.

    Args:
        verb: What the request would do (``add``, ``list``, ``change``,
            ``delete``), for the refusal.
        calls: The ``KeyringAdmin`` calls the subcommand makes.

    Raises:
        RuntimeError: The server has no keyring, or one without one of those calls.
    """
    backend = _backend()
    if not all(callable(getattr(backend, call, None)) for call in calls):
        raise RuntimeError(f"This server's keyring cannot {verb} credentials")
    return cast(KeyringAdmin, backend)


#: The refusal of a fields update by a keyring whose update cannot check where a connection's key goes inside its
#: own write (a keyring of another release than the server's).
#: A keyring of an earlier release, whose update replaces a connection's secret fields whole
_NO_SECRET_EDIT = (
    "This server's keyring cannot change one secret field of a connection and keep the others, so it would drop "
    'every secret field this save leaves out: update the keyring to this release'
)


def _cleared_names(value: Any) -> Tuple[str, ...]:
    """
    An update's ``clearSecretFields``: the held optional secret fields it removes, by path.

    Args:
        value: The argument as sent.

    Returns:
        The names, each once, in name order.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` (``clearSecretFields``), not a
            list of at least one non-empty text.
    """
    if not isinstance(value, list) or not value or not all(isinstance(name, str) and name for name in value):
        raise _refuse(
            'clearSecretFields',
            'clearSecretFields is a list of the secret fields to remove, at least one, each by name',
        )
    return tuple(sorted(set(value)))


def _check_cleared(kind: str, cleared: Iterable[str]) -> None:
    """
    Refuse removing a secret field a connection of a type does not declare, or one it requires.

    Args:
        kind: The credential type.
        cleared: The names an update removes.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` (``clearSecretFields``), naming
            the fields, never a value.
    """
    resolved = catalogue_types().get(kind)
    sealed = field_paths(resolved)[1] if resolved is not None else {}
    unknown = sorted(name for name in cleared if name not in sealed)
    if unknown:
        raise _refuse(
            'clearSecretFields',
            f'clearSecretFields names {", ".join(unknown)}: no secret field of a {kind} connection, which takes '
            f'{", ".join(sealed) or "none"}',
        )
    required = sorted(name for name in cleared if sealed[name])
    if required:
        raise _refuse(
            'clearSecretFields',
            f'A {kind} connection requires {", ".join(required)}: a required secret field can be replaced, never removed',
        )


#: Why ``get`` does not say which secret fields a credential holds: it is not active, so its secret is not opened
_HELD_NOT_ACTIVE = 'A connection that is not active opens no secret: enable it to see which secret fields it holds'

#: ... its saved secret does not open (a damaged keyring file, or a key that no longer matches)
_HELD_DOES_NOT_OPEN = (
    "This connection's saved secret does not open, so which secret fields it holds is not known: enter every "
    'secret field again'
)

#: ... its saved secret is not kept as fields
_HELD_NOT_FIELDS = "This connection's saved secret is not kept as fields: enter every secret field again"

#: secretFields {} in an update: a field left out is kept, so it would change nothing
_NO_EMPTY_SECRET_FIELDS = (
    'secretFields names at least one secret field: a secret field left out of an update is kept. To remove a '
    "connection's secret, delete the connection"
)

_NO_KEY_GUARD = (
    "This server's keyring cannot check, inside its own write, where a connection's key goes, so it cannot change "
    'these fields without the key: enter the key again with the change, or update the keyring to this release'
)


def _takes_key_guard(backend: Any, name: str = 'key_guard') -> bool:
    """
    Whether a keyring's ``update`` takes ``key_guard`` (T1), or another check made inside its own write (``row_check``).

    A capability read from the call's signature, so a keyring of another
    release is refused in words rather than failing with a ``TypeError``.

    Args:
        backend: The registered keyring.
        name: The parameter asked about.

    Returns:
        True when its ``update`` names it or takes ``**kwargs``.
    """
    try:
        parameters = inspect.signature(backend.update).parameters
    except (TypeError, ValueError):
        return False
    return name in parameters or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values())


def _row_check(
    kind: str, ctype: Optional[CredentialType], secrets: Optional[Mapping[str, Any]]
) -> Callable[[Any, Callable[[], Mapping[str, Any]]], None]:
    """
    The update's checks of the connection as it will be stored, made again inside the keyring's write (``row_check``).

    The command checks them first, on the row it read (a refusal in words
    before the write is even asked for). A save between that read and the
    write can change what the connection holds: another form's scope edit,
    a rotation of its key. So the keyring calls this inside its write, on the
    row it would keep and the secret it would hold, and nothing is written
    when it refuses:

    - exactly one of the type's ``oneOf`` groups is held (a plain field not
      blank once trimmed, a secret field kept or given, a non-empty scopes
      list on a scoped type);
    - a client certificate and its key load together (``sslcert``,
      ``sslkey``, ``sslpassword``), when either is set.

    Args:
        kind: The credential type.
        ctype: Its form.
        secrets: The secret fields this save gives when they replace the kept ones whole (a move of where the
            key goes); None when it keeps them or edits them, and the check reads what the write would hold.

    Returns:
        The check, as :data:`ai.egress.keyring.RowCheck` takes it.
    """

    def check(after: Any, read_secret: Callable[[], Mapping[str, Any]]) -> None:
        plain = effective_fields(ctype, after)
        held_secret = dict(secrets if secrets is not None else (read_secret() or {}))
        # Held as the check before the write counts it: a kept secret trimmed (a value of spaces alone is none);
        # the raw values stay for loading the certificate pair
        held = _held_plain(ctype, plain) | held_fields(trimmed_fields(ctype, held_secret))
        if _scoped(kind) and list(getattr(after, 'scopes', None) or ()):
            held = held | {SCOPES_FIELD}
        _check_auth_fields(kind, plain, held_secret, held)
        cert, key = plain.get('sslcert'), held_secret.get('sslkey')
        if all(value is None or (isinstance(value, str) and not value.strip()) for value in (cert, key)):
            return
        problem = client_cert_problem(
            '' if cert is None else cert, '' if key is None else key, held_secret.get('sslpassword') or ''
        )
        if problem is not None:
            raise _refuse('secretFields', problem)

    return check


def _scoped(kind: str) -> bool:
    """Whether connections of a type hold scopes (the type has a ``scopes`` field): what each allows."""
    ctype = credential_types().get(kind)
    return ctype is not None and ctype.scoped


def _check_declared(
    kind: str,
    fields: Optional[Mapping[str, Any]],
    secrets: Optional[Mapping[str, Any]],
    *,
    field: str = 'type',
    secrets_whole: bool = True,
) -> Optional[Dict[str, Any]]:
    """
    Refuse fields a connection of a type does not declare, by the paths the type's fields have.

    A node reads a connection's fields and secret by those paths (Qdrant's
    ``url`` and ``apikey``), so a field kept under any other name
    (``qdrant.url``, ``token``) would be listed and chosen, and then missing
    when the node reads it. ``fields`` replaces what the connection held, so
    it holds every field the type requires; so does ``secretFields`` given
    whole (a create, or an update that moves where the key goes). Given as
    an edit (``secrets_whole`` False), each secret field replaces its own
    and the held ones are kept, so only its names are checked. One not given
    is kept (an update that sends only a rotation keeps the fields). The
    caller trims the values first (``credential_types.trimmed_fields``), so
    a value of spaces alone is an empty one.

    Args:
        kind: The credential type.
        fields: The non-secret fields given, by path, or None when not given.
        secrets: The secret fields given, by path, or None when not given.
        secrets_whole: Whether ``secrets`` replaces the held ones whole.
        field: The argument a type the server does not know is refused as
            (``type`` for a create, ``credentialId`` for an update).

    Returns:
        The fields to keep; None when ``fields`` was not given.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` for a type the server does not
            know; a name ``fields`` holds that is no non-secret field of the
            type, or one ``secretFields`` holds that is no secret field; or
            a required field of either kind left out or empty. The message
            names the fields, never a value.
    """
    if fields is None and secrets is None:
        return None
    resolved = catalogue_types().get(kind)
    if resolved is None:
        raise _refuse(field, f'{kind} is no credential type this server serves')

    # The type's fields by path, as ``types`` answers them: secret or not, required or not
    plain, sealed = field_paths(resolved)

    for argument, given, declared, what in (
        ('fields', fields, plain, 'field'),
        ('secretFields', secrets, sealed, 'secret field'),
    ):
        if given is None:
            continue
        unknown = sorted(str(name) for name in given if name not in declared)
        if unknown:
            takes = ', '.join(declared) or 'none'
            raise _refuse(
                argument,
                f'{argument} names {", ".join(unknown)}: no {what} of a {kind} connection, which takes {takes}',
            )
        if argument == 'secretFields' and not secrets_whole:
            # An edit: each given field replaces its own and the held ones are kept, so a required one is held
            continue
        missing = [name for name, required in declared.items() if required and given.get(name) in (None, '', [], {})]
        if missing:
            raise _refuse(argument, f'A {kind} connection needs {", ".join(missing)} in {argument}')

    # Each CA field the type marks (a connection's own CA, a database login's
    # root certificate): PEM that loads, at most 64 KB, refused here so the
    # form says so, not at the first login or call
    for path in ca_field_paths(resolved):
        value = (fields or {}).get(path)
        if value not in (None, ''):
            problem = ca_problem(value, path)
            if problem is not None:
                raise _refuse('fields', problem)
    # A postgres login's options (libpq's PGOPTIONS): the lane's own check, at
    # save, so the form says so, not the first login
    options = (fields or {}).get('options')
    if options not in (None, ''):
        problem = options_problem(options)
        if problem is not None:
            raise _refuse('fields', problem)
    # A database login's client certificate and key are loaded together once the
    # caller may make the change, on a worker (_check_client_cert), not here
    return None if fields is None else dict(fields)


def _key_guard(
    kind: str,
    stored: Mapping[str, Any],
    *,
    writes_fields: bool = True,
) -> Optional[KeyGuard]:
    """
    The rules an update is held to where its type's sending fields decide where a key goes, for its type.

    Built once per update and used twice: the command checks it on the row it
    read, and the keyring again inside its write (``KeyringAdmin.update``'s
    ``key_guard``), on the row it holds then. Its sending fields are its
    type's ``credential_types.sending_fields`` (every non-secret field but
    ``scopes``), with their declared defaults, so a form that sends a
    default the row never stored moves nothing.

    Args:
        kind: The credential type.
        stored: The fields the update writes, trimmed as it keeps them
            (``{}`` for none, to read where a row's key goes).
        writes_fields: Whether the update writes fields.

    Returns:
        The guard; None for a type the server does not serve, or one with
        no sending field.
    """
    ctype = credential_types().get(kind)
    resolved = catalogue_types().get(kind)
    if ctype is None or resolved is None:
        return None
    sending = sending_fields(ctype)
    names = tuple(name for name in ctype.fields if name in sending)
    if not names:
        return None
    defaults = {
        prop['path']: prop.get('default')
        for prop in resolved.get('properties') or []
        if isinstance(prop, Mapping) and prop.get('path') in sending
    }
    return KeyGuard(
        ctype=ctype,
        sending=names,
        defaults=tuple((name, defaults.get(name)) for name in names),
        stored=tuple((name, stored.get(name)) for name in names),
        writes_fields=writes_fields,
    )


def _destination(kind: str, guard: KeyGuard, value: Any) -> Dict[str, Any]:
    """
    Where an update carrying a key, or clearing it, says the key goes: its ``destination``, checked for shape.

    The sending fields as the form showed them (as ``sendingTo`` reports
    them: a declared default filled, a blank left out); a field left out is
    read as its default. Each value is compared as a save keeps it, trimmed
    (``KeyGuard``).

    Args:
        kind: The credential type.
        guard: Its guard (:func:`_key_guard`): which fields are sending ones.
        value: The request's ``destination``.

    Returns:
        The destination, by field.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` naming ``destination`` with
            ``requires: destination``: none given (:data:`_SAY_WHERE`); not
            an object; or naming a field that is no sending field. The
            message names fields, never a value.
    """
    if value is None:
        raise TaskError(TaskError.INVALID_ARGUMENT, _SAY_WHERE, field='destination', requires='destination')
    if not isinstance(value, Mapping) or not all(isinstance(name, str) for name in value):
        raise _refuse('destination', "destination is an object of the connection's sending fields by name")
    unknown = sorted(name for name in value if name not in guard.sending)
    if unknown:
        raise _refuse(
            'destination',
            f"destination names {', '.join(unknown)}: no field deciding where a {kind} connection's key goes, "
            f'which are {", ".join(guard.sending)}',
        )
    return dict(value)


def _key_elsewhere(differing: Sequence[str]) -> TaskError:
    """
    The refusal of a key whose stated destination is not where the connection will send it, naming the fields.

    Args:
        differing: The fields that differ, in the type's order.

    Returns:
        ``TASK_INVALID_ARGUMENT`` as ``destination.<first>``, with ``fields``
        (every one) and ``requires: destination``. Names only, never a value.
    """
    return TaskError(
        TaskError.INVALID_ARGUMENT,
        str(KeyElsewhere(differing)),
        field=f'destination.{differing[0]}',
        fields=[f'destination.{name}' for name in differing],
        requires='destination',
    )


def _key_again(moved: Sequence[str]) -> TaskError:
    """
    The refusal of an update that moves where a connection's key goes without the key, naming every field it moves.

    Args:
        moved: The fields moved, in the type's order.

    Returns:
        ``TASK_INVALID_ARGUMENT`` as ``fields.<first>``, with ``fields``
        (every one, so a form marks them all) and ``requires: secretFields``
        (the argument that answers it: a stable marker a form keys on, never
        the words).
    """
    return TaskError(
        TaskError.INVALID_ARGUMENT,
        KEY_AGAIN.format(' and '.join(moved)),
        field=f'fields.{moved[0]}',
        fields=[f'fields.{name}' for name in moved],
        requires='secretFields',
    )


def _held_plain(ctype: Optional[CredentialType], fields: Mapping[str, Any]) -> FrozenSet[str]:
    """
    The plain fields a connection holds, each value trimmed first (``credential_types.trimmed_fields``).

    A row saved before the uniform trim may hold a value of spaces alone,
    which holds nothing.

    Args:
        ctype: The connection's type; None (a type the server does not know) trims nothing.
        fields: The plain fields, by short name.

    Returns:
        The names of those not empty once trimmed (:func:`held_fields`).
    """
    return held_fields(trimmed_fields(ctype, fields))


def _check_auth_fields(kind: str, fields: Mapping[str, Any], secrets: Mapping[str, Any], held: Iterable[str]) -> None:
    """
    Refuse a connection that holds not exactly one of its type's ``oneOf`` groups.

    The form says so as it saves.

    Args:
        kind: The credential type.
        fields: The non-secret fields this save gives, by path.
        secrets: The secret fields this save gives, by path.
        held: The names of every field the connection will hold, kept ones
            included: a secret kept is held (the keyring keeps no empty one).

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, as ``fields`` for a connection holding
            none or two of the type's ``oneOf`` groups; naming the fields, never a value.
    """
    ctype = credential_types().get(kind)
    if ctype is None:
        return
    problem = one_of_problem(ctype, held)
    if problem is not None:
        raise _refuse('fields', problem)


async def _check_client_cert(
    cert: Any,
    secrets: Optional[Mapping[str, Any]],
    kept: Optional[Callable[[], Mapping[str, Any]]] = None,
) -> None:
    """
    Refuse a client certificate and key the connection would hold that do not load together (``sslcert``, ``sslkey``).

    The pair as the connection will hold it after this save: the certificate
    it will hold, and the key and its password from the secret fields this
    save gives, else from those it keeps. A login refuses one without the
    other (``lane.client_cert_of``), so the save does too; neither is no
    client certificate. Asked once the caller is known to be allowed the
    change, and on a worker thread, with the kept secret read there too:
    loading a key writes temporary files and takes some CPU, and the
    server's loop is not the place for it. The key is never returned or
    logged; the refusal names the fields only.

    Args:
        cert: The ``sslcert`` the connection will hold; None or blank for none.
        secrets: The secret fields this save gives; None when it keeps the connection's.
        kept: Reads the secret fields the connection keeps (an update giving
            none), called on the worker; None reads as none kept.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` naming ``secretFields`` and the
            rule, never a value.
        KeyError: From ``kept``, for a row gone or disabled since it was read.
    """

    def problem() -> Optional[str]:
        held = secrets if secrets is not None else (kept() if kept is not None else {})
        key, password = held.get('sslkey'), held.get('sslpassword')
        # Neither set, as a login reads them (blank is none): no client certificate to load
        if all(value is None or (isinstance(value, str) and not value.strip()) for value in (cert, key)):
            return None
        return client_cert_problem('' if cert is None else cert, '' if key is None else key, password or '')

    found = await asyncio.to_thread(problem)
    if found is not None:
        raise _refuse('secretFields', found)


def _split_scopes(kind: str, fields: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[List[str]]]:
    """
    A request's fields apart from the scopes among them, for a type with scopes.

    The form sends what a connection allows as the field ``scopes``; the row
    keeps it as its scopes, the one place a run's check reads.

    Args:
        kind: The credential type.
        fields: The request's non-secret fields.

    Returns:
        The fields without ``scopes``, and the scopes; None when the fields
        name none, or the type has no scopes (the field is then its own).

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` for scopes that are not a list of names.
    """
    if SCOPES_FIELD not in fields or not _scoped(kind):
        return fields, None
    rest = {name: value for name, value in fields.items() if name != SCOPES_FIELD}
    scopes = _scope_list(fields[SCOPES_FIELD], f'fields.{SCOPES_FIELD}')
    return rest, scopes


async def _owned(backend: KeyringBackend, reach: _Reach, row_id: str) -> AccountRef:
    """
    A connection the caller may use or sees as an admin, by its id: active, and of one of their levels.

    Read off the event loop: the keyring may block. One listing per team in
    reach, each also holding their own and the org's.

    Raises:
        PermissionError: :data:`NOT_YOURS`, for a row that is gone, inactive,
            or not among the rows of the caller's levels (another org's,
            another person's, a team's they neither have as home nor administer).
    """
    caller = reach.caller

    def find() -> Optional[AccountRef]:
        row = backend.get(row_id)
        # A row of the server's own internal type is never a caller's, even named by its id
        if row is None or is_internal_type(row.provider):
            return None
        for team in reach.teams or ('',):
            usable = backend.usable(
                org_id=caller.org_id, user_id=caller.user_id, team_id=team or None, provider=row.provider
            )
            for ref in usable:
                if ref.row_id == row_id and ref.provider == row.provider:
                    return ref
        return None

    found = await asyncio.to_thread(find)
    if found is None:
        raise PermissionError(NOT_YOURS)
    return found


def _summary(row: AccountRef, caller: _Caller, scope_id: str) -> Dict[str, Any]:
    """
    A connection as ``create`` answers it: everything but its fields and secret.

    The keyring's ``get`` answers active rows only, so the status is ``active``.
    """
    return {
        'id': row.row_id,
        'scope': row.scope,
        'scopeId': scope_id,
        'scopeName': caller.scope_name(row.scope, scope_id),
        'type': row.provider,
        'name': row.name,
        'origin': row.origin,
        'status': 'active',
    }


#: A form's field for the provider's API at another address, and its field picking one of the provider's regions:
#: a node with both sends to the custom endpoint whenever one is set (llamaparse, tool_xtrace_memory)
CUSTOM_ENDPOINT_FIELD = 'customEndpoint'
REGION_FIELD = 'region'


def _save_warnings(ctype: Optional[CredentialType], fields: Mapping[str, Any]) -> List[str]:
    """
    What a saved connection's fields ask for that its node will not do, one sentence each; the save stands.

    A form with both a custom endpoint and a region: with an endpoint set, the
    node never reads the region, so a region other than the form's default
    (one the person chose) is not used. The default is what the form fills in,
    so a connection keeping it chose nothing and is not warned.

    Args:
        ctype: The connection's type; None (a type the server does not know) warns of nothing.
        fields: Its non-secret fields as saved, by short name.

    Returns:
        The warnings; empty when there is none.
    """
    if ctype is None or not {CUSTOM_ENDPOINT_FIELD, REGION_FIELD} <= set(ctype.fields):
        return []
    endpoint, region = fields.get(CUSTOM_ENDPOINT_FIELD), fields.get(REGION_FIELD)
    # Judged as the node reads them: an endpoint of spaces alone is none (the node strips it and uses the
    # region), and a region equal to the form's default after trimming was not chosen
    if not isinstance(endpoint, str) or not endpoint.strip():
        return []
    if not isinstance(region, str) or region.strip() in ('', ctype.defaults.get(REGION_FIELD)):
        return []
    region = region.strip()
    return [
        f'The custom endpoint is used and the region "{region}" is not: requests go to the custom endpoint. '
        'Clear the custom endpoint to use the region.'
    ]


async def _visible(
    backend: KeyringAdmin, reach: _Reach, *, provider: Optional[str] = None, scope_kind: Optional[str] = None
) -> List[StoredRow]:
    """
    The connections the caller can see, whatever their status: their own, their teams', the org's.

    One keyring list per level in reach, each filtered by the caller's org
    and that level's owner, read off the event loop. A row the keyring
    answers beyond its filters is left out, so a store that over-answers
    shows nothing more.

    Args:
        backend: The keyring.
        reach: Whose connections, and of which teams.
        provider: Only this credential type, or None for every type.
        scope_kind: Only this kind of level, or None for all three.

    Returns:
        Their own first, then each team's (home first), then the org's;
        within each, by type and then name.
    """
    org_id = reach.caller.org_id
    found: List[StoredRow] = []
    for kind, owner in reach.layers():
        if not owner or (scope_kind is not None and kind != scope_kind):
            continue
        rows = await asyncio.to_thread(backend.list, org_id=org_id, scope_kind=kind, scope_id=owner, provider=provider)
        # A row of the server's own internal type (an org's run-log key) is never a caller's: never listed, so never
        # shown, changed, allowed, tested or deleted either (they reach rows through this listing)
        layer = [
            row
            for row in rows
            if row.org_id == org_id
            and row.scope_kind == kind
            and row.scope_id == owner
            and (provider is None or row.provider == provider)
            and not is_internal_type(row.provider)
        ]
        found.extend(sorted(layer, key=lambda row: (row.provider, row.name)))
    return found


async def _secret_names(
    backend: KeyringBackend, row: StoredRow, ctype: Optional[CredentialType]
) -> Tuple[Set[str], FrozenSet[str]]:
    """
    The names of the secret fields a credential keeps, and of those it holds, never their values.

    Read through the keyring's ``secret``, off the event loop. Only the names
    are kept: the text and its values are dropped in the expressions that
    read them, never logged, returned or quoted. One is held when it is not
    empty once its value is trimmed (``credential_types.trimmed_fields``),
    so a legacy row's key of spaces alone is kept but not held.

    Args:
        backend: The keyring.
        row: The credential, one the caller may change.
        ctype: Its type, whose ``untrimmed`` fields keep their whitespace.

    Returns:
        ``(every name, the names held)``; none for a secret that is not one JSON object of fields.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` (``fields``) for a credential
            that is not active: the keyring opens no such secret, so its
            fields change only with new ``secretFields``.
        PermissionError: :data:`NOT_YOURS_TO_CHANGE`, for one deleted or
            disabled since it was read.
    """
    # A credential that is not active is refused before its secret is asked
    # for: the protocol does not require a backend to refuse it there
    if row.status != 'active':
        raise _refuse(
            'fields', 'fields of a credential that is not active change only with secretFields: enable it first'
        )
    try:
        kept = secret_fields(await asyncio.to_thread(backend.secret, row.id)) or {}
        return set(kept), held_fields(trimmed_fields(ctype, kept))
    except KeyError:
        # Active when listed, gone or disabled by the time it was read
        raise PermissionError(NOT_YOURS_TO_CHANGE) from None


def _listed(row: StoredRow, reach: _Reach, used_by: Optional[int] = None) -> Dict[str, Any]:
    """
    A connection as ``list``, ``update`` and ``allow`` answer it: everything but its secret.

    Args:
        row: The keyring's row.
        reach: Who asked: they name the row's owner, and their reach says whether they may change it.
        used_by: How many choices name it, or None when not counted.

    Returns:
        ``{id, scope, scopeId, scopeName, type, name, origin, fields, scopes,
        status, createdAt, updatedAt, canEdit}`` and ``usedBy`` when
        counted; the fields and scopes are copies. For a type with scopes,
        the fields also hold them as ``scopes``, as the form sent them.
    """
    # As the node reads them: a row saved with an origin and no URL shows that origin as its URL
    fields = copy.deepcopy(effective_fields(credential_types().get(row.provider), row))
    scopes = list(row.scopes or ())
    if _scoped(row.provider):
        fields[SCOPES_FIELD] = list(scopes)
    listed = {
        'id': row.id,
        'scope': row.scope_kind,
        'scopeId': row.scope_id,
        'scopeName': reach.caller.scope_name(row.scope_kind, row.scope_id),
        'type': row.provider,
        'name': row.name,
        'origin': row.origin or '',
        'fields': fields,
        'scopes': scopes,
        'status': row.status,
        'createdAt': _timestamp(row.created_at),
        'updatedAt': _timestamp(row.updated_at),
        'canEdit': reach.may_change(row.scope_kind, row.scope_id),
    }
    if used_by is not None:
        listed['usedBy'] = used_by
    return listed


def _shown(row: Mapping[str, Any], caller: _Caller) -> bool:
    """
    Whether a requirement row is the caller's to see.

    A dev pipeline is one person's unpublished work: its rows are shown to
    the person they were recorded for and to nobody else, one recorded for
    nobody included. A published pipeline's are shown to everyone in the org,
    and so, on purpose, are an app's own pipe's (``app:<appId>/<project id>``,
    R252): they were recorded from the bytes the server loaded from the
    app's version, and the org chooses the app's connections together.

    Args:
        row: The keyring's requirement row (``pipeline_key``, ``recorded_by``).
        caller: Who asks.

    Returns:
        True when the caller is shown it.
    """
    if not is_dev_key(row.get('pipeline_key')):
        return True
    return row.get('recorded_by') == caller.user_id


def _node_choices(backend: KeyringBackend, reach: _Reach, key: str, node_id: str) -> Dict[str, Any]:
    """
    The choices made for one node by the levels the caller sees; called off the event loop.

    Args:
        backend: The keyring.
        reach: The caller's levels.
        key: The agent's key.
        node_id: The node's id.

    Returns:
        ``{user?, teams: {team id: connection id}, org?}``: a level that
        chose none is absent.
    """
    where = {'org_id': reach.caller.org_id, 'pipeline_key': key, 'node_id': node_id}
    choices: Dict[str, Any] = {'teams': {}}
    for kind, owner in reach.layers():
        chosen = backend.choice(owner_kind=kind, owner_id=owner, **where) if owner else None
        if chosen is None:
            continue
        if kind == 'team':
            choices['teams'][owner] = chosen
        else:
            choices[kind] = chosen
    return choices


#: The probe pipeline's own components, and the project id its runs are kept under
_PROBE_SOURCE = 'rr_connection_test_source'
_PROBE_NODE = 'rr_connection_test_node'
_PROBE_SINK = 'rr_connection_test_response'
_PROBE_PROJECT = 'rr-connection-test'


def _probe_pipeline(component: Mapping[str, Any]) -> Dict[str, Any]:
    """
    The pipeline a connection's Test runs: a webhook source, the node under test, a response.

    The source is a webhook because it scans nothing. Starting a run calls
    every node's ``beginGlobal``, which is where a node signs in to its
    connection, and the run then waits for a webhook call the Test never
    makes. So the sign-in is exercised and no work of the node's is: no
    listing, no read, nothing at the provider but the sign-in itself.

    The node is carried as the form holds it, so it signs in with exactly the
    configuration being edited. It keeps its own id when it has one, because
    a node's id is part of what its connection choice is recorded under.

    The project id carries a fresh token, so **every Test is its own run**. A
    start reuses the caller's live control of the same ``(rung, project_id,
    hash(config))`` and then waits on an engine that is already running, which
    returns at once without signing in again (``TaskServer.start_task``, the
    ``reused`` path). Under a fixed project id a second Test of the same node
    would therefore be answered "signed in" having signed in to nothing --
    which is the one answer a Test must never give wrongly.

    Args:
        component: The node under test (``{id, provider, config}``).

    Returns:
        The pipeline, with its format marker (``schema: 2``) and a project id of its own.
    """
    node_id = component.get('id')
    if not isinstance(node_id, str) or not node_id:
        node_id = _PROBE_NODE
    return {
        'schema': 2,
        'name': 'Connection test',
        'project_id': f'{_PROBE_PROJECT}-{secrets.token_hex(8)}',
        'source': _PROBE_SOURCE,
        'components': [
            {
                'id': _PROBE_SOURCE,
                'provider': 'webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'webhook'},
            },
            {**component, 'id': node_id, 'input': [{'lane': 'text', 'from': _PROBE_SOURCE}]},
            {
                'id': _PROBE_SINK,
                'provider': 'response',
                'config': {'lanes': []},
                'input': [{'lane': 'text', 'from': node_id}],
            },
        ],
    }


# =============================================================================
# CREDENTIALS COMMANDS MIXIN
# =============================================================================


class CredentialsCommands(DAPConn):
    """
    ``rrext_credentials``: the keyring for the caller, one subcommand per operation.

    Reads ``_account_info`` (the session) and the registered keyring
    (``ai.egress.keyring``); the role check for a team or org credential is
    the account's (``account.credential_scope_refusal``).
    """

    def __init__(
        self,
        connection_id: int,
        server: 'TaskServer',
        transport: TransportBase,
        **kwargs,
    ) -> None:
        """Initialise the subcommand lookup table; all other state lives on TaskConn via the other mixins."""
        # Each subcommand's handler, in the order an unknown subcommand's refusal names them
        self._credentials_subcommands: Dict[
            str, Callable[[Dict[str, Any], Dict[str, Any]], Awaitable[Dict[str, Any]]]
        ] = {
            'context': self._credentials_context,
            'types': self._credentials_types,
            'agents': self._credentials_agents,
            'choose': self._credentials_choose,
            'allow': self._credentials_allow,
            'create': self._credentials_create,
            'test': self._credentials_test,
            'list': self._credentials_list,
            'get': self._credentials_get,
            'update': self._credentials_update,
            'delete': self._credentials_delete,
        }

    # =========================================================================
    # DISPATCHER
    # =========================================================================

    async def on_rrext_credentials(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle ``rrext_credentials``: route ``arguments.subcommand`` to its handler.

        Args:
            request: The DAP request: ``arguments.subcommand`` and that
                subcommand's arguments (camelCase).

        Returns:
            The subcommand's response.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` (``field`` ``subcommand``) for
                a missing or unknown subcommand, naming the valid ones.
        """
        args = request.get('arguments') or {}
        subcommand = args.get('subcommand')
        handler = self._credentials_subcommands.get(subcommand) if isinstance(subcommand, str) else None
        if handler is None:
            raise _refuse(
                'subcommand', f'rrext_credentials takes a subcommand: {", ".join(self._credentials_subcommands)}'
            )
        return await handler(request, args)

    # =========================================================================
    # THE CALLER AND WHAT THEY MAY CHANGE
    # =========================================================================

    def _credentials_caller(self) -> _Caller:
        """
        The person this connection's requests act for, from its session alone.

        Raises:
            PermissionError: The session has no org or no person: a credential
                belongs to a person in an org.
        """
        info = getattr(self, '_account_info', None)
        org: Mapping[str, Any] = (getattr(info, 'organization', None) or {}) if info is not None else {}
        org_id = str(org.get('id') or '')
        user_id = str(getattr(info, 'userId', '') or '')
        if not org_id or not user_id:
            raise PermissionError('Credentials belong to a person in an org, and this session has no org or no person')
        team_id = home_team(info)
        names = {str(team.get('id') or ''): str(team.get('name') or '') for team in org.get('teams') or []}
        return _Caller(
            org_id=org_id,
            user_id=user_id,
            team_id=team_id,
            user_name=str(getattr(info, 'displayName', '') or '') or user_id,
            org_name=str(org.get('name') or '') or org_id,
            teams=tuple((team, names.get(team) or team) for team in team_order(info)),
            standing=session_standing(info),
        )

    def _credentials_acts_for(self, caller: _Caller) -> bool:
        """
        Whether the connection's session is still the caller's: the same person, org and home team, with the same rights.

        A connection may sign in again, or out, while a request waits
        (``task_conn`` replaces ``_account_info``), and the role check reads
        the session, so a request goes on past a role check, and on to a
        change, only while this holds. A refresh of the same person's
        session with the same rights still holds; one that took a right
        away (a team or org permission, a platform permission, a narrower
        key scope: ``session_standing``) does not, so a change the role
        check passed under the old rights is not made under the new (R324).
        A refusal made on its answer is raised as ``SessionChanged`` (a
        ``PermissionError``), so the dispatch's own check
        (``TaskConn._call_method``) sends it in its own words.

        Args:
            caller: Who the request began for.

        Returns:
            True while the session is theirs, with the rights it began with.
        """
        try:
            now = self._credentials_caller()
        except PermissionError:
            return False
        return (now.org_id, now.user_id, now.team_id, now.standing) == (
            caller.org_id,
            caller.user_id,
            caller.team_id,
            caller.standing,
        )

    async def _credentials_reach(self, caller: _Caller) -> _Reach:
        """
        The levels the caller sees and may change, by the account's rule, asked once per request.

        Their own needs no role; a team's needs ``team.admin`` on it; their
        org's an org admin (``account.credential_scope_refusal``, asked for
        each team of the session and for the org). The rule reads the
        session, so it counts only while the session is the caller's, before
        the checks and after them: a session that changed sees its own and
        its home team's and changes only its own.

        Args:
            caller: Who asks.

        Returns:
            Their reach.
        """
        home = (caller.team_id,) if caller.team_id else ()
        if not self._credentials_acts_for(caller):
            return _Reach(caller, home)
        admin = [team for team, _ in caller.teams if await account.credential_scope_refusal(self, 'team', team) is None]
        org_admin = await account.credential_scope_refusal(self, 'org', caller.org_id) is None
        if not self._credentials_acts_for(caller):
            return _Reach(caller, home)
        teams = tuple(team for team, _ in caller.teams if team == caller.team_id or team in admin)
        return _Reach(caller, teams, frozenset(admin), org_admin)

    async def _credentials_changeable(self, backend: KeyringAdmin, reach: _Reach, row_id: str) -> StoredRow:
        """
        A connection the caller may change or delete, by its id.

        Raises:
            PermissionError: :data:`NOT_YOURS_TO_CHANGE`, for a row that is
                gone, another org's, another person's, a team's out of their
                reach, or one they see but have not the role to change: one
                message for all, so none is told from another.
        """
        for row in await _visible(backend, reach):
            if row.id == row_id:
                if reach.may_change(row.scope_kind, row.scope_id):
                    return row
                break
        raise PermissionError(NOT_YOURS_TO_CHANGE)

    # =========================================================================
    # THE SCREENS: context, types, agents
    # =========================================================================

    async def _credentials_context(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``context``: who the caller is to the Agent Connections screens.

        Args:
            request: The DAP request.
            args: None read.

        Returns:
            ``{user: {id, name}, homeTeam: {id, name} | None,
            teamsAdministered: [{id, name}], workspace: {id, name},
            workspaceAdmin}``: the teams in the person's team order; an org
            admin administers every team of their session.
        """
        caller = self._credentials_caller()
        reach = await self._credentials_reach(caller)
        home = {'id': caller.team_id, 'name': caller.team_name(caller.team_id)} if caller.team_id else None
        return self.build_response(
            request,
            body={
                'user': {'id': caller.user_id, 'name': caller.user_name},
                'homeTeam': home,
                'teamsAdministered': [
                    {'id': team, 'name': name} for team, name in caller.teams if team in reach.admin_teams
                ],
                'workspace': {'id': caller.org_id, 'name': caller.org_name},
                'workspaceAdmin': reach.org_admin,
            },
        )

    async def _credentials_types(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``types``: the credential types a connection can be of, as the engine resolved them.

        Args:
            request: The DAP request.
            args: None read.

        Returns:
            ``{types: [{type, label, description, fields, sendingFields}]}``,
            by label: ``fields`` are the type's resolved property definitions
            (each with its ``name`` and ``path``; ``secret: true`` on a
            secret one); ``sendingFields`` the paths of every non-secret
            field but ``scopes`` (``credential_types.sending_fields``),
            sorted: an edit changing one asks for the key again, as
            ``update`` refuses it without. Every type the engine parsed
            (``ai.connections.catalogue``).
        """
        self._credentials_caller()
        proxy_types = credential_types()
        types = []
        for name, resolved in catalogue_types().items():
            ctype = proxy_types.get(name)
            entry = listing_entry(name, resolved)
            # The one list update's key-again rule reads, so a form asks for the key exactly when it would
            entry['sendingFields'] = sorted(sending_fields(ctype)) if ctype is not None else []
            types.append(entry)
        return self.build_response(request, body={'types': sorted(types, key=lambda kind: kind['label'].lower())})

    async def _credentials_agents(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``agents``: the agents with a credentialed node the caller is shown, from their recorded requirements.

        Every published agent of the org, and the dev pipelines recorded for
        the caller: another person's dev pipeline is never listed.

        Args:
            request: The DAP request.
            args: None read.

        Returns:
            ``{agents: [{key, name, nodes: [{nodeId, title, type, scopes,
            choices: {user?, teams: {teamId: id}, org?}}]}]}``: by key; an
            agent's name is its pipeline's display name, else its key; a
            node's title is its display title, else its id. ``choices`` holds
            the caller's own, their home team's, those of the teams they
            administer and the org's: a level that chose none is absent.
        """
        caller = self._credentials_caller()
        backend = _backend()
        reach = await self._credentials_reach(caller)

        def read() -> List[Dict[str, Any]]:
            agents: Dict[str, Dict[str, Any]] = {}
            for row in backend.requirements(org_id=caller.org_id):
                key, node_id, kind = row.get('pipeline_key'), row.get('node_id'), row.get('type')
                if not all(isinstance(value, str) and value for value in (key, node_id, kind)):
                    continue
                if not _shown(row, caller):
                    continue
                agent = agents.setdefault(key, {'key': key, 'name': '', 'nodes': []})
                agent['name'] = agent['name'] or str(row.get('pipeline') or '')
                scopes = row.get('scopes')
                agent['nodes'].append(
                    {
                        'nodeId': node_id,
                        'title': str(row.get('title') or '') or node_id,
                        'type': kind,
                        'scopes': [scope for scope in scopes if isinstance(scope, str)]
                        if isinstance(scopes, list)
                        else [],
                        'choices': _node_choices(backend, reach, key, node_id),
                    }
                )
            for agent in agents.values():
                agent['name'] = agent['name'] or agent['key']
            return sorted(agents.values(), key=lambda agent: agent['key'])

        return self.build_response(request, body={'agents': await asyncio.to_thread(read)})

    # =========================================================================
    # CHOOSING: choose, allow, test
    # =========================================================================

    async def _credentials_choose(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``choose``: set or clear the choices of one node of one agent, one change per level.

        Args:
            request: The DAP request.
            args: ``agentKey`` (the agent's key, as ``agents`` lists it),
                ``nodeId`` and ``changes``: ``[{level: {kind, teamId?},
                connectionId}]``, each level once. ``connectionId`` is one of
                THAT level's own connections, of the node's type and active,
                or None to clear the level's choice.

        Returns:
            ``{agentKey, nodeId, choices}``: the node's choices now, as
            ``agents`` answers them.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for an argument that is not
                well formed (an ``agentKey`` over 255 characters or a
                ``nodeId`` over 128, the tightest a keyring keeps, among
                them), or that the keyring does not keep.
            PermissionError: :data:`NOT_YOUR_LEVEL` for a level the caller
                may not choose for (their own: themselves; a team's: its
                admin; the org's: an org admin), also when the session
                changed while the request ran; :data:`NOT_YOURS` for a
                connection that is not that level's own (another org's,
                another person's, another team's), not active or not of the
                node's type. Every level and connection is checked before any
                choice is kept; a connection that stops being the level's
                between the check and the write is refused then, with the
                changes before it kept.
        """
        caller = self._credentials_caller()

        # Step 1: the arguments, each checked before anything is read
        key = _agent_key(args.get('agentKey'))
        node_id = validate_segment(args.get('nodeId'), 'nodeId')
        if len(node_id) > _MAX_NODE_ID:
            raise _refuse('nodeId', f'nodeId is at most {_MAX_NODE_ID} characters')
        listed = args.get('changes')
        if not isinstance(listed, list) or not listed or len(listed) > _MAX_SCOPES:
            raise _refuse('changes', 'changes is a list of {level, connectionId}, at least one')
        changes: List[Tuple[str, str, Optional[str]]] = []
        for change in listed:
            if not isinstance(change, dict) or 'connectionId' not in change:
                raise _refuse('changes', 'each change is {level, connectionId}; connectionId null clears the choice')
            kind, team = _level(change.get('level'))
            chosen = change['connectionId']
            changes.append((kind, team, None if chosen is None else _credential_id(chosen)))
        if len({(kind, team) for kind, team, _ in changes}) != len(changes):
            raise _refuse('changes', 'changes names each level once')

        # Step 2: the right to set each level: one refusal for every level that is not the caller's
        backend = _backend()
        reach = await self._credentials_reach(caller)
        owners = {'user': caller.user_id, 'org': caller.org_id}
        writes = [(kind, owners.get(kind) or team, chosen) for kind, team, chosen in changes]
        if not all(reach.may_change(kind, owner) for kind, owner, _ in writes):
            raise PermissionError(NOT_YOUR_LEVEL)

        # Step 3: each connection: active, this very level's own (its org,
        # kind of level and owner) and, when the node's requirement is
        # recorded (as the caller is shown it), of its type. All are checked
        # before any is kept, so a request with one connection that is not
        # its level's changes nothing; the keyring checks the owner again in
        # the write that keeps each choice
        def check() -> None:
            needs = {
                row.get('node_id'): row.get('type')
                for row in backend.requirements(org_id=caller.org_id, pipeline_key=key)
                if _shown(row, caller)
            }
            for kind, owner, chosen in writes:
                if chosen is None:
                    continue
                row = backend.get(chosen)
                # A row of the server's own internal type is no caller's to choose, whatever a node declares
                if row is None or is_internal_type(row.provider):
                    raise PermissionError(NOT_YOURS)
                if row.scope != kind or needs.get(node_id, row.provider) != row.provider:
                    raise PermissionError(NOT_YOURS)
                # The level's own active rows of the type, in the caller's org: only that layer is asked for
                own = backend.usable(
                    org_id=caller.org_id,
                    user_id=owner if kind == 'user' else None,
                    team_id=owner if kind == 'team' else None,
                    provider=row.provider,
                )
                if not any(ref.row_id == chosen and ref.scope == kind for ref in own):
                    raise PermissionError(NOT_YOURS)

        await asyncio.to_thread(check)

        # Step 4: keep them, each only while the session is still the caller's. The
        # receipt names each level's choice that was kept, as ids: a level refused
        # after earlier ones were kept still leaves the receipt of those that stand
        kept: List[Dict[str, Any]] = []
        try:
            for kind, owner, chosen in writes:
                if not self._credentials_acts_for(caller):
                    raise SessionChanged(NOT_YOUR_LEVEL)
                try:
                    await asyncio.to_thread(
                        backend.set_choice,
                        org_id=caller.org_id,
                        owner_kind=kind,
                        owner_id=owner,
                        pipeline_key=key,
                        node_id=node_id,
                        row_id=chosen,
                    )
                except KeyError:
                    # Another owner's, deleted or disabled: not told apart
                    raise PermissionError(NOT_YOURS) from None
                except ValueError as error:
                    # A key or node id the store does not keep, past the checks above
                    raise _keyring_refusal(error) from None
                kept.append({'level': kind, 'ownerId': owner, 'connectionId': chosen})
        finally:
            if kept:
                await _audit(caller, 'choose', {'agentKey': key, 'nodeId': node_id, 'changes': kept})

        # Step 5: the node's choices as the keyring holds them now
        choices = await asyncio.to_thread(_node_choices, backend, reach, key, node_id)
        return self.build_response(request, body={'agentKey': key, 'nodeId': node_id, 'choices': choices})

    async def _credentials_allow(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``allow``: add scopes or targets (a collection) to what a connection allows.

        What a refused run names as ``needs additional access`` (its
        ``scopes`` and ``credentialId``) is what this takes. The scopes are
        added to the connection's own; none is removed (``update`` with the
        ``scopes`` field replaces them). TODO: a sign-in connection's scopes
        are granted by its provider's consent, not here.

        Args:
            request: The DAP request.
            args: ``credentialId``, one the caller may change, of a type
                with scopes; ``scopes``, at least one name or target.

        Returns:
            The connection as it is now, as ``list`` shows it.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for scopes that are not a
                list of names (or hold ``%``), a connection whose type holds
                no scopes, scopes that with its own would be more than
                ``update`` takes (256), or scopes the keyring does not keep;
                nothing changes.
            PermissionError: :data:`NOT_YOURS_TO_CHANGE`, also when the
                session changed while the request ran; nothing changes.
            RuntimeError: The keyring cannot manage credentials.
        """
        caller = self._credentials_caller()
        row_id = _credential_id(args.get('credentialId'))
        scopes = _scope_list(args.get('scopes'), least=1)

        # Step 1: only a connection the caller may change, whatever else it is
        backend = _admin('change', 'list', 'add_scopes')
        reach = await self._credentials_reach(caller)
        row = await self._credentials_changeable(backend, reach, row_id)
        if not _scoped(row.provider):
            raise _refuse('credentialId', f'A {row.provider} connection holds no scopes to add to')

        # Step 2: within the limit ``update`` holds a list to, so what
        # ``list`` answers can be sent back whole. Refused here, saying how
        # many, from the row as read; the keyring holds the limit again
        # inside its write, where a change made meanwhile counts too
        merged = list(dict.fromkeys([*(row.scopes or ()), *scopes]))
        if len(merged) > _MAX_SCOPES:
            raise _refuse(
                'scopes', f'A connection allows at most {_MAX_SCOPES} scopes, and this would make it {len(merged)}'
            )

        # Step 3: added in one keyring write, merged there with the scopes it
        # holds then, so a scope removed meanwhile stays removed and two
        # allows at once both land. Only while the session is still the caller's
        if not self._credentials_acts_for(caller):
            raise SessionChanged(NOT_YOURS_TO_CHANGE)
        try:
            updated = await asyncio.to_thread(
                backend.add_scopes, org_id=caller.org_id, row_id=row.id, scopes=scopes, max_scopes=_MAX_SCOPES
            )
        except KeyError:
            raise PermissionError(NOT_YOURS_TO_CHANGE) from None
        except ValueError as error:
            raise _keyring_refusal(error) from None
        # Every write of a row reaches the live controls on it, as an update's does, before anything that can fail
        live = self._reach_live_controls(row.id, revoked=False)
        # The scopes given are the caller's own words, now on a connection they may change
        await _audit(caller, 'allow', {'credentialId': row.id, 'type': row.provider, 'scopes': list(scopes)})
        body = _listed(updated, reach)
        if live is not None:
            body.update(live)
        return self.build_response(request, body=body)

    async def _credentials_test(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``test``: sign in to a connection, as the node that uses it, by running that node for the caller.

        The server does not reach a provider itself. Only the node knows how
        to sign in to one -- the sign-in is its ``beginGlobal`` -- and a
        connection's secret reaches node code only with a run behind it
        (``node_credentials``, whose lookup is a control's). So the Test is an
        ordinary dev run of the caller's own: a webhook source, the node under
        test, a response (:func:`_probe_pipeline`). Starting it calls every
        node's ``beginGlobal``, and the start answers only once the run is
        running or raises the run's own failure
        (``TaskServer.start_task(wait_for_running=True)``), so the start IS the
        verdict. The webhook scans nothing, so nothing else of the node runs,
        and the run is stopped as soon as it has answered.

        It goes through the ``execute`` and ``terminate`` doors rather than
        reaching the server itself: those doors own the plans, the attribution,
        the rung and the session check, and a Test must not be a second way in.

        Args:
            request: The DAP request.
            args: ``credentialId``, an active one of the caller's levels;
                ``component``, the node the Test is for as the form holds it
                (``{id, provider, config}``).

        Returns:
            ``{ok, available, message}``. ``available`` False means no run
            could be made (no node named, a node declaring no connection of
            this type, no server here), and ``ok`` is then no verdict on the
            connection. With ``available`` True, ``ok`` says whether the node
            signed in.

        Raises:
            PermissionError: :data:`NOT_YOURS`, and whatever the ``execute``
                door refuses the caller's own run with (``SessionChanged``
                among them): neither is a verdict on the connection, so
                neither is answered as one.
        """
        caller = self._credentials_caller()
        row_id = _credential_id(args.get('credentialId'))
        row = await _owned(_backend(), await self._credentials_reach(caller), row_id)

        def answer(ok: bool, available: bool, message: str) -> Dict[str, Any]:
            return self.build_response(request, body={'ok': ok, 'available': available, 'message': message})

        # Step 1: a Test with no node is no Test. The server cannot sign in for
        # any type, so without a node there is nothing to run and nothing to say.
        # The provider must be a node's own short name, which is also what bounds
        # it: the answers below name it back, and only a name of that shape is
        # named back
        component = args.get('component')
        provider = component.get('provider') if isinstance(component, Mapping) else None
        if not isinstance(provider, str) or not SHORT_NAME.fullmatch(provider):
            return answer(
                False,
                False,
                'Name the node this connection is tested for: a node signs in to a connection, not the server',
            )

        # Step 2: the node must declare a connection of this row's type, or a
        # run of it would never read the row and the run would test nothing
        try:
            decl = node_credential(provider, component.get('config'))
        except Exception:  # noqa: BLE001 - a declaration that cannot be read is one the node does not have
            decl = None
        if decl is None or decl.type != row.provider:
            return answer(
                False,
                False,
                f'{provider} declares no {row.provider} connection, so a run of it would not use this one',
            )

        # Step 3: a node that is its own source cannot be fed by the webhook, so there is no probe to build.
        # Read as the server reads it: a component whose config says ``mode: Source`` IS the source
        # (``resolve_implied_source``). Answered before a run rather than by letting the start refuse one,
        # so this case is told apart from a configuration that is simply not finished
        config = component.get('config')
        if isinstance(config, Mapping) and config.get('mode') == 'Source':
            return answer(
                False,
                False,
                f'{provider} is its own source, so the Test cannot run it on its own: run the pipeline instead',
            )

        # Step 4: the run needs the server this connection is served by
        if getattr(self, '_server', None) is None:
            return answer(False, False, 'A connection is tested by running its node, which this server cannot do')

        # Step 4: the run, through the execute door, which waits for it to be
        # running and raises its failure. A failure is a verdict on the
        # connection; the run's own words are NOT forwarded, because they are
        # the node's and may quote what it was handed. They are in the run's
        # log, where they are masked as every run's text is
        probe = _probe_pipeline(component)
        try:
            started = await self.on_execute({'type': 'request', 'command': 'execute', 'arguments': {'pipeline': probe}})
        except PermissionError:
            # The caller may not run at all (``SessionChanged`` among these): not a verdict on the connection
            raise
        except TaskError:
            # The probe itself was refused, so no sign-in was ever attempted: a node that is its own source
            # cannot be fed by the webhook, and nothing here may read that as the connection failing
            return answer(
                False,
                False,
                f'{provider} cannot be tested on its own: a run of it is not a run the Test can make',
            )
        except Exception:  # noqa: BLE001 - every other failure of the start is the sign-in's verdict
            # Neither failure is logged here. The execute door logs its own ('Failed to execute task'), and the
            # run's text is the node's: it may quote what the node was handed, so this adds no second copy of it
            # to the server's log. The detail is in the run's log, masked as every run's text is
            return answer(
                False, True, f'{provider} did not sign in with "{row.name}". Its run says why in that run\'s log.'
            )

        # Step 5: a control this start REUSED was already running, so its wait returned without signing in
        # again. The probe's project id carries a fresh token so that cannot happen; this is the guard that
        # keeps it from being answered as a sign-in if it ever does, because a false yes is the one answer
        # here that costs something
        body = (started or {}).get('body') or {}
        await self._stop_probe(body.get('token'))
        if body.get('reused'):
            return answer(False, False, f'A run of {provider} was already live, so nothing signed in: test it again')
        return answer(True, True, f'{provider} signed in with "{row.name}".')

    async def _stop_probe(self, token: Any) -> None:
        """
        Stop the run a Test started, through the ``terminate`` door.

        A stop that fails is logged and never raised: the verdict is already
        in, and the run is the caller's own, which its ttl ends in any case.

        Args:
            token: The control id the start answered with, or None.
        """
        if not isinstance(token, str) or not token:
            return
        try:
            await self.on_terminate({'type': 'request', 'command': 'terminate', 'arguments': {'token': token}})
        except Exception as e:  # noqa: BLE001 - best effort: the Test has its answer either way
            self.debug_message(f'The connection test run {token} did not stop: {e}')

    # =========================================================================
    # MANAGING: create, list, get, update, delete
    # =========================================================================

    async def _credentials_create(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``create``: add a connection at the caller's own level, a team's they administer or their org's.

        Args:
            request: The DAP request.
            args: ``type``; ``scope`` (``user``, ``team`` or ``org``);
                ``teamId`` (for ``team``: a team of the caller's session they
                administer; their home team when omitted); ``name``;
                ``fields`` (the non-secret fields by the paths ``types``
                answers, every required one included; for a type with
                scopes, ``scopes`` among them is what the connection
                allows); ``secretFields`` (the secret fields by path, every
                required one included, each non-empty text, sealed together
                as one JSON object, as many as the type declares (a node
                reads every one); omitted or ``{}`` seals ``{}``, which only
                a type requiring no secret field takes: a keyless local
                server's).

        Returns:
            The new connection's summary: ``{id, scope, scopeId, scopeName,
            type, name, origin, status}``.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for an argument that is not
                well formed, a field that is both secret and not, a type the
                server does not know, a field the type does not declare under
                that path and kind, a required field left out, a Basic user
                holding ":" or none or two of the type's ``oneOf`` groups
                (:func:`_check_auth_fields`), or an argument the keyring
                refuses (a name taken among them).
            PermissionError: The caller has no home team (``team`` with no
                ``teamId``), may not add a connection at that level (the
                account's refusal; a team that is not of their session reads
                as one they do not administer), or the session changed
                during the check (:data:`SESSION_CHANGED`).
            RuntimeError: The keyring cannot add credentials.
        """
        caller = self._credentials_caller()

        # Step 1: the arguments, each checked before anything is stored. The server's own internal type is refused
        # first, whatever a node declares: no caller may make a row the run-log writer could take for an org's key
        kind = _credential_type(args.get('type'))
        if is_internal_type(kind):
            raise _refuse('type', f'{kind} is no connection type')
        scope_kind = args.get('scope')
        if scope_kind not in SCOPE_KINDS:
            raise _refuse('scope', 'scope is user, team or org')
        team_id = caller.team_id
        if scope_kind == 'team' and args.get('teamId') is not None:
            team_id = _team_id(args['teamId'])
        name = _name(args.get('name'))
        fields = _fields(args.get('fields') or {})
        # A connection with no secret sends none or {}: either seals {}. Made
        # {} here, before the checks, so a type that requires a secret field
        # still refuses it as missing (_check_declared reads no secret as "not given")
        secrets = args.get('secretFields')
        if secrets is None:
            secrets = {}
        # Each text value, plain and secret, without the whitespace around it, but a
        # field its type keeps exactly; one left empty is refused as an empty one is
        ctype = credential_types().get(kind)
        fields = trimmed_fields(ctype, fields)
        if isinstance(secrets, dict):
            secrets = trimmed_fields(ctype, secrets)
        sealed = _sealed_secret(secrets)

        # Step 2: a field is secret or not, never both; each is one the type
        # declares, under its path, and every required one is there; a scoped
        # type's scopes are the row's, not a field
        _apart(fields, secrets)
        fields = _check_declared(kind, fields, secrets)
        # Exactly one of its type's oneOf groups
        held = _held_plain(ctype, fields or {}) | held_fields(secrets)
        _check_auth_fields(kind, fields or {}, secrets, held)
        fields, scopes = _split_scopes(kind, fields)

        # Step 3: whose it becomes: the caller, a team of their session or their org
        scope_id = {'user': caller.user_id, 'team': team_id, 'org': caller.org_id}[scope_kind]
        if not scope_id:
            raise PermissionError('You have no home team to add a credential for')
        refusal = await account.credential_scope_refusal(self, scope_kind, scope_id)
        if scope_kind == 'team' and scope_id not in dict(caller.teams):
            # A team the session does not hold reads as one the caller does not administer
            refusal = refusal or 'Only a team admin adds a credential for the team'
        if refusal:
            raise PermissionError(refusal)
        # The check read the session: it speaks for the caller only while that is still theirs
        if not self._credentials_acts_for(caller):
            raise SessionChanged(SESSION_CHANGED)

        # A secret the type's token flow reads (a key file), checked once the
        # caller may add it: never parsed for a caller who may not
        # A database login's client certificate and key, loaded together as a login would, on a worker
        await _check_client_cert(fields.get('sslcert'), secrets)
        # The key checks awaited on a worker thread: the write goes ahead only
        # while the session is still the caller's
        if not self._credentials_acts_for(caller):
            raise SessionChanged(SESSION_CHANGED)

        # Step 4: add it, to a keyring that can add credentials
        backend = _admin('add', 'create')
        try:
            created = await asyncio.to_thread(
                backend.create,
                org_id=caller.org_id,
                scope_kind=scope_kind,
                scope_id=scope_id,
                provider=kind,
                name=name,
                secret=sealed,
                fields=fields,
                scopes=tuple(scopes or ()),
                # Who added it, for a store that records it (R126)
                created_by=caller.user_id or None,
            )
        except ValueError as error:
            # A name the store refuses or another connection has, among others
            raise _keyring_refusal(error) from None

        # Step 5: the receipt, as soon as the row exists (before the read-back can fail)
        await _audit(
            caller,
            'create',
            {
                'credentialId': created.id,
                'type': kind,
                'scope': scope_kind,
                'scopeId': scope_id,
                'fields': sorted(fields),
                'secretFields': sorted(secrets),
                # What the connection allows from the start: the caller's own words, as allow records them
                'scopes': list(scopes or ()),
            },
        )

        # Step 6: the summary, as the keyring holds the row now
        row = await asyncio.to_thread(backend.get, created.id)
        if row is None:
            raise RuntimeError('The credential was added, but the keyring no longer lists it')
        body = _summary(row, caller, scope_id)
        # What its fields ask for that its node will not do: said, never refused
        warnings = _save_warnings(ctype, row.fields)
        if warnings:
            body['warnings'] = warnings
        return self.build_response(request, body=body)

    async def _credentials_list(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``list``: every credential the caller can see, whatever its status, never a secret.

        Args:
            request: The DAP request.
            args: Each optional: ``type`` (only this credential type),
                ``scope`` (only ``user``, ``team`` or ``org``) and ``status``
                (only ``active``, ``disabled`` or ``auth_required``).

        Returns:
            ``{credentials: [{id, scope, scopeId, scopeName, type, name,
            origin, fields, scopes, status, createdAt, updatedAt, canEdit,
            usedBy}]}``: their own first, then each team's (their home
            team's, then those of the teams they administer), then the
            org's; within each, by type and then name. ``scopeId`` is the
            owner's id (which team). ``canEdit`` is whether they may change
            or delete it, by the rule ``create`` follows. ``usedBy`` is how
            many node choices name it, any level's in any agent. Which
            secret fields it holds is not answered: only opening its secret
            tells, and a listing opens none.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for a filter that is not well formed.
            RuntimeError: The keyring cannot manage credentials.
        """
        caller = self._credentials_caller()

        # Step 1: the filters, each optional
        kind = None if args.get('type') is None else _credential_type(args.get('type'))
        scope_kind = args.get('scope')
        if scope_kind is not None and scope_kind not in SCOPE_KINDS:
            raise _refuse('scope', 'scope is user, team or org')
        status = args.get('status')
        if status is not None and status not in STATUSES:
            raise _refuse('status', f'status is {", ".join(STATUSES)}')

        # Step 2: the caller's levels, then the status asked for
        backend = _admin('list', 'list')
        reach = await self._credentials_reach(caller)
        rows = await _visible(backend, reach, provider=kind, scope_kind=scope_kind)
        if status is not None:
            rows = [row for row in rows if row.status == status]

        # Step 3: how many choices name each, counted off the loop in one pass
        def count() -> List[int]:
            return [int(backend.choices_of(org_id=caller.org_id, row_id=row.id)) for row in rows]

        used = await asyncio.to_thread(count)
        return self.build_response(
            request, body={'credentials': [_listed(row, reach, used_by) for row, used_by in zip(rows, used)]}
        )

    async def _credentials_get(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``get``: one credential the caller can see, as ``list`` shows it, with the names of the secret fields it holds.

        The form that edits a connection asks this when it opens one: which
        optional secret fields it holds decides where it offers Remove. The
        secret is opened only to read its fields' names, and only for an
        active credential; no value is answered, logged or quoted.

        Args:
            request: The DAP request.
            args: ``credentialId``.

        Returns:
            The credential as ``list`` shows it (``usedBy`` included), and
            either ``secretFieldsHeld`` (the names of the secret fields it
            holds, a field of spaces alone not held, sorted) or, when which
            ones it holds is not known here, ``heldUnknown: true`` with
            ``heldUnknownReason`` (a credential not active, whose secret is
            not opened, or a saved secret that does not open or is not kept
            as fields): never both, so "holds nothing" is never read from an
            unknown.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for an id that is not well formed.
            PermissionError: :data:`NOT_YOURS`, for a credential that is
                gone, another org's or out of the caller's reach: one answer
                for all, as for an id no credential has.
            RuntimeError: The keyring cannot manage credentials.
        """
        caller = self._credentials_caller()
        row_id = _credential_id(args.get('credentialId'))

        # Step 1: the row among those the caller can see, as list finds them
        backend = _admin('list', 'list', 'secret')
        reach = await self._credentials_reach(caller)
        row = next((found for found in await _visible(backend, reach) if found.id == row_id), None)
        if row is None:
            raise PermissionError(NOT_YOURS)
        used = await asyncio.to_thread(lambda: int(backend.choices_of(org_id=caller.org_id, row_id=row.id)))
        body = _listed(row, reach, used)

        # Step 2: the names of the secret fields it holds, its secret opened only for that and only when active
        unknown = None
        if row.status != 'active':
            unknown = _HELD_NOT_ACTIVE
        else:
            try:
                kept = secret_fields(await asyncio.to_thread(backend.secret, row.id))
            except KeyError:
                # Active when listed, gone or disabled by the time its secret was asked for
                raise PermissionError(NOT_YOURS) from None
            except Exception:  # noqa: BLE001 - a seal that does not open answers unknown, never blocks the form
                kept, unknown = None, _HELD_DOES_NOT_OPEN
            if kept is None and unknown is None:
                unknown = _HELD_NOT_FIELDS
            if kept is not None:
                body['secretFieldsHeld'] = sorted(
                    held_fields(trimmed_fields(credential_types().get(row.provider), kept))
                )
        if unknown is not None:
            body['heldUnknown'] = True
            body['heldUnknownReason'] = unknown

        # The secret was read: answered only while the session is still the caller's
        if not self._credentials_acts_for(caller):
            raise PermissionError(NOT_YOURS)
        return self.build_response(request, body=body)

    def _reach_live_controls(self, row_id: str, *, revoked: bool) -> Optional[Dict[str, Any]]:
        """
        After a connection's write has committed, make it reach the live controls that run on it.

        Their IGlobals are ended and their next request fetches the row again; on a disable or a delete, a control
        whose work still holds the old secret is stopped too (``TaskServer.connection_changed``). The row is not
        read again: the write that committed says whether it was revoked. Then every other server process is told
        (``TaskServer.publish_connection_changed``), so its controls on the row are reached the same way; the counts
        returned are this process's own.

        Args:
            row_id: The row written.
            revoked: The write disabled or deleted the row.

        Returns:
            ``released``, ``stillHeld``, ``ended`` and the ``controls`` the caller may see, or None when no task
            server is attached (a reply then carries none of them). Never raises: the write stands either way, and a
            failure here is logged.
        """
        server = getattr(self, '_server', None)
        if server is None or not hasattr(server, 'connection_changed'):
            return None
        info = getattr(self, '_account_info', None)
        endpoints = getattr(info, 'endpoints', None)

        def may_see(control: Any) -> bool:
            try:
                return 'task.monitor' in resolve_run_permissions(info, control) and in_endpoint_scope(
                    endpoints, control.address
                )
            except Exception:  # noqa: BLE001 - a control the check cannot read is one the caller is not shown
                return False

        try:
            return server.connection_changed(row_id, revoked=revoked, may_see=may_see)
        except Exception as error:  # noqa: BLE001 - the write stands; its reach is reported in the log
            # The exception's type only: its text could carry what the row holds
            warning(f'The connection change could not reach its live controls ({type(error).__name__})')
            return None
        finally:
            # The other processes' controls on the row, whatever this process's reach came to
            publish = getattr(server, 'publish_connection_changed', None)
            if callable(publish):
                try:
                    publish(row_id, revoked=revoked)
                except Exception as error:  # noqa: BLE001 - the write stands; its reach is reported in the log
                    warning(
                        f'The connection change could not be sent to the other server processes ({type(error).__name__})'
                    )

    async def _credentials_update(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``update``: change a credential the caller may change.

        Args:
            request: The DAP request.
            args: ``credentialId``, and at least one of: ``name`` (a new name);
                ``fields`` (new non-secret fields by path, replacing the old,
                so every required one included; for a type with scopes,
                ``scopes`` among them replaces what the connection allows,
                and without it that is kept; one that changes where the
                connection's secret goes, or how safely, comes with a new
                key: ``secretFields`` holding a field);
                ``secretFields`` (new secret fields by path, sealed as
                ``create`` seals them: each replaces the field it names and
                every other held field is kept, applied in the keyring's write
                to the secret it holds then; on an update that moves where the
                key goes they replace the held ones whole instead, every
                required one included, so no held field reaches the new
                place; ``{}`` is refused, since it would change nothing;
                omitted keeps the secret); ``clearSecretFields`` (the held
                optional secret fields to remove, by path, at least one, none
                of them in ``secretFields``: removed in the same edit, the
                others kept; a required one is refused, since it can only be
                replaced, and one not held removes nothing); ``destination`` (beside
                ``secretFields``, on a type whose sending
                fields decide where its key goes: those fields as the person
                entering the key sees them, ``{"url": "https://..."}``, as
                ``sendingTo`` reports them; it must be where the connection
                will send the key after this update); ``status`` (``active`` or
                ``disabled``). What is not given is kept. Beside ``fields``
                holding ``scopes``, ``scopesLoaded`` (R254): the scopes the
                form loaded. Then only what this save changed (the loaded
                scopes it dropped, the ones it added) is applied, to the
                scopes stored at the write, in the same write: a scope
                another call allowed since the form loaded stays allowed.

        Returns:
            The credential as it is now, as ``list`` shows it; for an
            update carrying a new key, also ``sendingTo``: where that key
            goes, each plain sending field's value as a node reads it
            (``{"url": "https://..."}``), never a secret.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for an argument that is not
                well formed, nothing to change, a field its type does not
                declare under that path and kind (or a type the server no
                longer knows, as ``credentialId``), a required field left
                out of the ``fields`` given or of ``secretFields`` given
                whole (a move), ``secretFields`` ``{}``, or a field
                both secret and not as the credential would be: the fields
                given, else those it keeps, against the secret fields given
                with those it keeps (whose names alone are read, so
                ``fields`` without ``secretFields`` is refused for a
                credential not active), a Basic user holding ":" or none or
                two of the type's ``oneOf`` groups as the credential would be
                (:func:`_check_auth_fields`), ``fields`` that change where a
                connection holding a secret sends it, or how safely (a
                field of ``credential_types.sending_fields``: any
                non-secret field but the scopes list), without a new
                key (as ``fields.<field>``: "Changing
                <field> needs the key entered again ..."), checked on the
                row read and again inside the keyring's write; for
                ``secretFields`` on a type with sending fields, no
                ``destination`` (as ``destination``, ``requires:
                destination``: "Say where this key goes ...") or one that is
                not where the connection will send the key (as
                ``destination.<field>``: "This key would go elsewhere than
                you see ..."), also checked inside the write; or an
                argument the keyring refuses (a new name taken among them).
            PermissionError: :data:`NOT_YOURS_TO_CHANGE`, also when the
                session changed while the request ran; nothing changes.
            RuntimeError: The keyring cannot manage credentials.
        """
        caller = self._credentials_caller()
        row_id = _credential_id(args.get('credentialId'))

        # Step 1: every argument given, checked before any credential is
        # looked up, so a malformed request is refused alike for every id
        changes: Dict[str, Any] = {}
        if args.get('name') is not None:
            changes['name'] = _name(args['name'])
        if args.get('fields') is not None:
            changes['fields'] = _fields(args['fields'])
        if args.get('status') is not None:
            if args['status'] not in SETTABLE_STATUSES:
                raise _refuse('status', f'status is {" or ".join(SETTABLE_STATUSES)}')
            changes['status'] = args['status']
        secrets = args.get('secretFields')
        if isinstance(secrets, dict) and not secrets:
            # Once the way to clear every optional key; a field left out is now kept, so {} would change nothing
            raise _refuse('secretFields', _NO_EMPTY_SECRET_FIELDS)
        if secrets is not None:
            changes['secret'] = _sealed_secret(secrets)
            _apart(changes.get('fields') or {}, secrets)
        # The held optional secret fields this update removes, by name, never one it also gives
        cleared = None if args.get('clearSecretFields') is None else _cleared_names(args['clearSecretFields'])
        if cleared is not None:
            both = sorted(set(cleared) & set(secrets or {}))
            if both:
                raise _refuse(
                    'clearSecretFields', f'{", ".join(both)} cannot be both given in secretFields and removed'
                )
        if not changes and cleared is None:
            raise TaskError(TaskError.INVALID_ARGUMENT, f'update changes at least one of {", ".join(_UPDATABLE)}')
        # What the form loaded, only beside the fields that carry what it saves
        loaded = None
        if args.get('scopesLoaded') is not None:
            loaded = _scope_list(args['scopesLoaded'], 'scopesLoaded', usable=False)
            if 'fields' not in changes:
                raise _refuse('scopesLoaded', _LOADED_ALONE)

        # Step 2: only a credential the caller may change, whatever else it is
        backend = _admin('change', 'list', 'update')
        reach = await self._credentials_reach(caller)
        row = await self._credentials_changeable(backend, reach, row_id)
        # The row lookup awaited: no key is parsed for a session that is no longer the caller's
        if not self._credentials_acts_for(caller):
            raise SessionChanged(NOT_YOURS_TO_CHANGE)

        # Only fields its type declares, under their paths: new fields replace
        # those held, so they hold the required ones; secret fields each replace
        # their own, the held ones kept; one not given is kept. A scoped type's
        # scopes are the row's, not a field
        ctype = credential_types().get(row.provider)
        # Each text value, plain and secret, without the whitespace around it, now its
        # type is known; one left empty is refused as an empty one is
        if 'fields' in changes:
            changes['fields'] = trimmed_fields(ctype, changes['fields'])
        if isinstance(secrets, dict):
            secrets = trimmed_fields(ctype, secrets)
            changes['secret'] = _sealed_secret(secrets)
        normalized = _check_declared(
            row.provider, changes.get('fields'), secrets, field='credentialId', secrets_whole=False
        )
        # Whether the secret fields given replace the held ones whole: on an update that moves where the
        # connection's key goes, so no held field reaches the new place (origins.KeyGuard), and when they are
        # every secret field the type declares, so nothing held is left to keep (and a seal that no longer opens
        # is still replaced, never opened). Any other save edits them in the keyring's write: each given field
        # replaces its own and every other held one is kept
        whole = False
        if secrets is not None:
            resolved = catalogue_types().get(row.provider)
            declared_secrets = set(field_paths(resolved)[1]) if resolved is not None else set()
            whole = bool(declared_secrets) and declared_secrets <= set(secrets)
        if secrets is not None and normalized is not None and not whole:
            moving = _key_guard(row.provider, normalized, writes_fields=True)
            whole = moving is not None and bool(moving.moved(row))
        if whole:
            # Replaced whole, so every required secret field is among those given
            _check_declared(row.provider, None, secrets, field='credentialId')
        if cleared is not None:
            # Only an optional secret field the type declares is removed; a required one is only ever replaced
            _check_cleared(row.provider, cleared)
        removed = set(cleared or ())
        if 'fields' in changes:
            changes['fields'], scopes = _split_scopes(row.provider, normalized)
            if scopes is not None and loaded is not None:
                # Only this save's changes, applied in the keyring's write to what it holds then (R254)
                changes['scope_edit'] = ScopeEdit.between(loaded, scopes, _MAX_SCOPES)
            elif scopes is not None:
                changes['scopes'] = scopes
            elif loaded is not None:
                raise _refuse('scopesLoaded', _LOADED_ALONE)

        # Step 3: a field is secret or not, never both, as the credential will
        # be: the fields given, else those it keeps; the secret fields given
        # (with those it keeps, for an edit), else the names of those it keeps,
        # read without their values. A credential not active opens no secret
        # here: an edit of its fields is checked on the given ones, and the
        # keyring's own check (row_check) reads what its write would hold
        secret_names: Iterable[str] = ()
        names_known = True
        if 'fields' in changes or secrets is not None or cleared is not None:
            plain = changes['fields'] if 'fields' in changes else effective_fields(ctype, row)
            given_secrets = secrets or {}
            if (secrets is not None or cleared is not None) and (whole or row.status != 'active'):
                secret_names, secrets_held = set(given_secrets), held_fields(given_secrets)
                names_known = whole
            elif secrets is not None or cleared is not None:
                kept_names, kept_held = await _secret_names(backend, row, ctype)
                if not self._credentials_acts_for(caller):
                    raise PermissionError(NOT_YOURS_TO_CHANGE)
                # The kept ones less those removed, and those given
                secret_names = (set(kept_names) - removed) | set(given_secrets)
                secrets_held = frozenset(kept_held - removed) | held_fields(given_secrets)
            else:
                secret_names, secrets_held = await _secret_names(backend, row, ctype)
            _apart(plain, secret_names, 'fields' if 'fields' in changes else 'secretFields')
            # Exactly one of its type's oneOf groups as the connection will be: a kept secret,
            # or a plain field, held when not blank once trimmed
            held = _held_plain(ctype, plain) | secrets_held
            # A scoped type's scopes are the row's, not a field: as on create, they count as held
            # when the connection keeps a non-empty list after this save (a oneOf group may name them)
            if _scoped(row.provider):
                kept_scopes = changes.get('scopes')
                if 'scope_edit' in changes:
                    # The edit as the write applies it: to the scopes the row holds, not the list the
                    # form saves, which another save may have changed since the form loaded
                    try:
                        kept_scopes = changes['scope_edit'].apply(row.scopes or ())
                    except ValueError:
                        # Beyond the limit: the write refuses it, naming the limit
                        kept_scopes = list(changes['scope_edit'].added)
                if kept_scopes is None:
                    kept_scopes = list(row.scopes or ())
                if kept_scopes:
                    held = held | {SCOPES_FIELD}
            if names_known:
                # An edit of a credential not active is checked on the row its write would keep (row_check)
                _check_auth_fields(row.provider, changes.get('fields') or {}, secrets or {}, held)
            # A database login's client certificate and key as the connection will hold them, loaded
            # together on a worker: when this save gives secret fields or changes the certificate, the
            # side it does not give read from the row there (a kept key never returned or logged)
            cert = plain.get('sslcert')
            if names_known and (
                secrets is not None or cleared is not None or cert != (row.fields or {}).get('sslcert')
            ):
                # Given whole, the secret fields are the pair's; an edit's are applied to the kept ones
                given = secrets if whole else None

                def kept_secret() -> Dict[str, Any]:
                    kept = secret_fields(backend.secret(row.id)) or {}
                    if whole:
                        return kept
                    return {**{name: value for name, value in kept.items() if name not in removed}, **(secrets or {})}

                try:
                    await _check_client_cert(cert, given, kept_secret)
                except KeyError:
                    # Active when read, gone or disabled by the time its key was
                    raise PermissionError(NOT_YOURS_TO_CHANGE) from None

        # Step 4: the role was checked before that read: changed only while the session is still the caller's
        if not self._credentials_acts_for(caller):
            raise SessionChanged(NOT_YOURS_TO_CHANGE)

        # Step 4b: where the key goes, or how safely, changes only with the key
        # itself. A new key (secretFields holding a field) on an update that
        # moves replaces the kept secret whole (whole, above; both keyrings),
        # so no kept field reaches the new place; one that moves nothing edits
        # it, and the keyring refuses that edit if a write between makes it a
        # move (KeyNotCarried). Without a key, a connection holding one keeps
        # it, and a change to any non-secret field but the scopes list could
        # send it somewhere it was not entered for (a team member pointing an
        # org connection's key at their own server). A connection holding no
        # key has none to move. Checked here on the row read, and again inside
        # the keyring's write (key_guard), on the row as it holds it then: no
        # write between the two slips past
        #
        # A key carried states its destination: the sending fields the person
        # entering it sees. Where the row will send it after this update must
        # be that, here and again inside the write: a member who moved the
        # connection after the owner's form loaded never receives the owner's
        # next key
        moved: Tuple[str, ...] = ()
        guard = _key_guard(row.provider, normalized or {}, writes_fields=normalized is not None)
        handed = False
        if guard is not None and secrets is not None:
            stated = _destination(row.provider, guard, args.get('destination'))
            guard = replace(
                guard,
                carries_key=bool(secrets),
                stated=tuple((name, stated.get(name)) for name in guard.sending),
            )
            differing = guard.differs(row)
            if differing:
                raise _key_elsewhere(differing)
            handed = True
        if guard is not None and normalized is not None:
            moved = guard.moved(row)
            if secrets is None:
                # No key carried: one the row holds (Step 3 read its names) must not move
                handed = True
                if set(secret_names) and moved:
                    raise _key_again(moved)
        if handed:
            # A keyring that cannot take the guard is refused in words, never a TypeError: the server and
            # a keyring of another release (saas's, before its pointer passes this) are not hard-coupled
            if not _takes_key_guard(backend):
                raise RuntimeError(_NO_KEY_GUARD if not secrets else _NO_DESTINATION_GUARD)
            changes['key_guard'] = guard

        # Step 4c: the oneOf groups and the client certificate's pair, checked above on the row as read,
        # are checked again inside the keyring's write on the row it would keep: a save in between (another
        # form's scope edit, a rotation of the key) cannot leave the connection holding no group or a pair
        # that does not load. A keyring of an earlier release, which cannot take the check, keeps the one
        # above alone
        if ('fields' in changes or secrets is not None or cleared is not None) and _takes_key_guard(
            backend, 'row_check'
        ):
            changes['row_check'] = _row_check(row.provider, ctype, secrets if whole else None)

        # Step 4d: secret fields that do not replace the held ones whole, and those removed, go as an edit,
        # applied in the keyring's write to the secret it holds then, so a field another save set meanwhile is
        # kept too. A keyring that cannot apply one is refused in words: sealing the given fields whole would drop
        # every other held one. On a whole replacement the fields removed are among those it drops
        if (secrets is not None and not whole) or (cleared is not None and secrets is None):
            if not _takes_key_guard(backend, 'secret_edit'):
                raise RuntimeError(_NO_SECRET_EDIT)
            changes.pop('secret', None)
            changes['secret_edit'] = SecretEdit.of(secrets or {}, cleared or ())

        # Step 5: change it in the caller's org; one deleted meanwhile is the protocol's KeyError
        try:
            updated = await asyncio.to_thread(backend.update, row.id, org_id=caller.org_id, **changes)
        except KeyError:
            raise PermissionError(NOT_YOURS_TO_CHANGE) from None
        except KeyNotCarried as refused:
            # T1 inside the write: another write between the read and this one gave the row a key, or moved it
            raise _key_again(refused.moved) from None
        except KeyElsewhere as refused:
            # Inside the write: another write between the read and this one moved where the key would go
            raise _key_elsewhere(refused.differing) from None
        except ValueError as error:
            # A new name the store refuses or another connection has, among others
            raise _keyring_refusal(error) from None

        # Step 6: the receipt, as soon as the change stands (before anything
        # after it can fail): what was changed, by name, and what the
        # connection now allows: this save's own scope changes, or the whole list it set.
        # What it moved is what the keyring's write found it moves on the row it held then:
        # another write since the read may have made the same move already
        if guard is not None and guard.moved_at_write:
            moved = guard.moved_at_write[-1]
        given = [name for name in _UPDATABLE if args.get(name) is not None]
        receipt: Dict[str, Any] = {
            'credentialId': row.id,
            'type': row.provider,
            'changed': given,
            'fields': sorted(changes['fields']) if 'fields' in changes else [],
            'secretFields': sorted(secrets) if secrets is not None else [],
        }
        if cleared is not None:
            # The secret fields removed, by name, never a value
            receipt['secretFieldsCleared'] = list(cleared)
        if moved:
            # Where its key goes, or how safely, changed: the fields by name, never a value (T1)
            receipt['moved'] = list(moved)
        edit = changes.get('scope_edit')
        if edit is not None:
            receipt['scopesAdded'], receipt['scopesRemoved'] = list(edit.added), list(edit.removed)
        elif changes.get('scopes') is not None:
            receipt['scopes'] = list(changes['scopes'])

        # The live controls on it pick the change up before anything that can fail (the audit write included): by
        # count, and by id only where the caller may see them
        live = self._reach_live_controls(row.id, revoked=updated.status != 'active')
        await _audit(caller, 'update', receipt)

        body = _listed(updated, reach)
        if live is not None:
            body.update(live)
        # A new key goes where the connection's sending fields say: the answer
        # says where, so the person entering it sees where it goes (a place
        # another member set, before the key, included)
        if secrets:
            where = _key_guard(updated.provider, {})
            body['sendingTo'] = where.values(updated) if where is not None else {}
        # What its fields, as this save left them, ask for that its node will not do: said, never refused
        warnings = _save_warnings(ctype, updated.fields)
        if warnings:
            body['warnings'] = warnings
        return self.build_response(request, body=body)

    async def _credentials_delete(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``delete``: remove a credential the caller may change, and every choice of it.

        Args:
            request: The DAP request.
            args: ``credentialId``.

        Returns:
            ``{id}``, the credential removed.

        Raises:
            PermissionError: :data:`NOT_YOURS_TO_CHANGE`; nothing is removed.
            RuntimeError: The keyring cannot manage credentials.
        """
        caller = self._credentials_caller()
        row_id = _credential_id(args.get('credentialId'))

        # Step 1: only a credential the caller may change, whatever else it is
        backend = _admin('delete', 'list', 'delete')
        row = await self._credentials_changeable(backend, await self._credentials_reach(caller), row_id)

        # Step 2: only while the session is still the caller's
        if not self._credentials_acts_for(caller):
            raise SessionChanged(NOT_YOURS_TO_CHANGE)

        # Step 3: remove it from the caller's org; its choices go with it (the keyring's rule)
        try:
            await asyncio.to_thread(backend.delete, row.id, org_id=caller.org_id)
        except KeyError:
            raise PermissionError(NOT_YOURS_TO_CHANGE) from None

        # Step 4: no live control keeps using it, before anything that can fail: their IGlobals are ended, and
        # work still holding it is stopped
        live = self._reach_live_controls(row.id, revoked=True)

        # Step 5: the receipt as soon as the row is gone
        await _audit(caller, 'delete', {'credentialId': row.id, 'type': row.provider, 'scope': row.scope_kind})
        body: Dict[str, Any] = {'id': row.id}
        if live is not None:
            body.update(live)
        return self.build_response(request, body=body)
