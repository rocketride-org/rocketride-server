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
# One command with subcommands: who the caller is (context), the types a
# connection can be of (types), and the management of connections (list,
# get, create, update, delete, test). Each acts for the CALLER of the
# connection: the org, the person and their teams come from the session
# alone, never trusted from the arguments, so nothing crosses an org.
# =============================================================================

"""
CredentialsCommands: ``rrext_credentials``, the keyring for the caller (Agent Connections).

A CONNECTION is a keyring credential: a named row of one credential type,
owned by one LEVEL: the person (``user``), a team (``team``) or the
workspace (``org``). A node names the connection it runs on in its own
config (``"connection": "Sales DB"``), and a person's run looks that name up
for its type at their own level, then their home team's, then the
workspace's: the first found is the one used, whatever its status. A
connection of a team or the workspace is shared with every member of that
level; one of the person's own under the same name overrides it for them.
One command, ``rrext_credentials``, whose ``subcommand`` says what to do, for
the caller of the connection:

  - ``context``: who the caller is to these screens: ``{user, homeTeam,
    teamsAdministered, workspace, workspaceAdmin}``;
  - ``types``: the credential types, each with its label, its standard name
    (``standardName``: the label made a name, ``keyring.standard_name``) and
    its resolved fields;
  - ``list`` ``{type?, scope?, status?}``: every connection the caller can
    see (their own, their home team's, those of the teams they administer,
    the workspace's), whatever its status, with whether they may change it
    (``canEdit``) and whether their own lookup of its type and name finds it
    (``used``: a team's row the person has overridden is not used);
  - ``get`` ``{credentialId}``: one connection the caller can see, as
    ``list`` shows it, with the names of the secret fields it holds
    (``secretFieldsHeld``), or ``heldUnknown`` and why when that is not
    known here (not active, or a saved secret that does not open);
  - ``create`` ``{type, scope, teamId?, name, fields?, secretFields?, scopes?}``:
    add a connection at the caller's own level, a team's they administer or
    the workspace's; its secret fields are sealed together as one JSON object
    (``{}`` for none, where its type requires none); what it allows is
    ``scopes``, never a field;
  - ``update`` ``{credentialId, name?, fields?, secretFields?,
    clearSecretFields?, destination?, status?, scopes?, revision?}``:
    rename it, seal new secret fields (each replacing its own, the others
    kept; stating where they go, ``destination``), remove held optional ones
    (``clearSecretFields``), change its fields, change what it allows
    (``scopes``, replacing the whole map), or set it ``active`` or
    ``disabled``; refused, with nothing written, when ``revision`` (the one
    ``list`` or ``get`` answered) is not the row's any more, and the last
    write wins without it. It is the one way to change what a
    connection allows;
  - ``delete`` ``{credentialId}``: remove it; a person's lookup of its name
    then finds the level above, if that holds one;
  - ``test`` ``{credentialId}``: run a connection's test, answering
    ``available: False`` while its type has none.

Neither ``create`` nor ``update`` takes an origin of its own, and one a
client still sends is not read. Every text field, plain and secret, is saved
without the whitespace around it, but for a field its type keeps exactly
(``credential_types.trimmed_fields``). A boolean field the type declares
with a default and ``create`` is not given is stored with its default, as
the form shows it (a database connection's "May write" is on). An
``update`` that changes any non-secret field but one declaring
``"sending": false`` (``credential_types.sending_fields``) carries a new key
(``secretFields`` holding a field), checked on the row read
and again inside the keyring's write: a connection's key goes only where it
was entered for. An update carrying a key, or clearing it, states where the
person sees it go (``destination``: the sending fields as the form showed
them), and is refused when the connection will send it elsewhere, checked
again inside the keyring's write: a member who moved the connection after the
form loaded never receives its owner's next key (plant and wait). An update
carrying a key answers where it goes (``sendingTo``), and one moving a sending
field is recorded by field name. A sending field of a credential mode other
than the connection's, its default included, is no place its key goes: a
change of mode compares the row in its old mode with the new fields in theirs.

A saved connection whose fields ask for something its node will not do
answers ``warnings`` beside it, one sentence each; the save stands and
nothing is refused. One today: a form with both a custom endpoint and a
region, saved with an endpoint and a region other than the form's default,
warns that the region is not used (the node sends to the custom endpoint
whenever one is set). With no warning the member is absent.

The org, the person and their teams are the session's (``_account_info``):
a request names a team only by id, checked against the session, so it
cannot reach another org's keyring, another person's connections or a team
the caller neither belongs to at home nor administers. Changing a level's
connections (adding, changing, deleting) takes: nothing for the person's own,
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

What a connection allows is a map by the name of the node setting it
narrows (``{"model": "*"}``, ``{"database": ["sales"]}``), kept in the
row's ``scopes``, the one place a run's check and a node's fetch read. A
type holds scopes when some service of that type scopes a setting of its
own (``connection_scopes``); ``types`` describes each such setting, and
``create`` and ``update`` hold the map to them: a choice's values among
the choices its services declare, a text value one plain name or a
pattern, a range within the declared one. A connection created with no
``scopes``, or with a map that leaves a setting out, allows everything for
each setting left out: every choice, the whole range, every text value.
"""

import asyncio
import copy
import inspect
import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from urllib.parse import urlsplit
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
from ai.common.utils.outbound import ca_problem, carries_userinfo
from ai.connections.catalogue import (
    ca_field_paths,
    catalogue_types,
    field_paths,
    leaf_fields,
    listing_entry,
    url_field_paths,
)
from ai.credentials import signin
from ai.credentials.credential_types import (
    MODE_FIELD,
    CredentialType,
    credential_types,
    held_fields,
    in_mode,
    mode_problem,
    sending_fields,
    trimmed_fields,
)
from ai.credentials.keyring import (
    AccountRef,
    CredentialsFileError,
    KeyringAdmin,
    KeyringBackend,
    RevisionStale,
    SecretEdit,
    StoredRow,
    clean_name,
    is_internal_type,
    keyring_backend,
    name_key,
    secret_fields,
    standard_name,
)
from ai.credentials.login.lane import client_cert_problem, options_problem
from ai.credentials.origins import KEY_AGAIN, KeyElsewhere, KeyGuard, KeyNotCarried, effective_fields
from ai.common.scopes import map_problem, plain_map

from ..address import in_endpoint_scope
from ..connection_scopes import described, scope_settings, scopes_problem, starting_scopes, without_unknown
from ..task_credentials import SHORT_NAME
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

#: The refusal of an update whose editor loaded the connection before another write of it.
REVISION_STALE = 'This connection was changed by someone else since it was opened: reload it and make the change again'

#: The refusal of any credentials command the server's keyring file or key file cannot serve. The fault's own
#: words name host paths, so they go to the server log only.
KEYRING_FAULT_TEXT = 'The server keyring cannot be read; the server log says why'

#: The longest revision taken from a request.
_MAX_REVISION = 128

#: The name what a connection allows goes by: its own argument and the row's own map, never one of its fields.
SCOPES_FIELD = 'scopes'

#: The longest credential id taken from a request.
_MAX_ID = 256

#: The request's argument for each field a keyring names in a refusal (the
#: file keyring's ``CredentialsInvalid.field``)
_KEYRING_ARGUMENTS = {
    'name': 'name',
    'secret': 'secretFields',
    'fields': 'fields',
    'scopes': 'scopes',
    'status': 'status',
}

#: What ``update`` may change, as the request names it.
_UPDATABLE = ('name', 'fields', 'secretFields', 'clearSecretFields', 'status', 'scopes')

#: The refusal of ``status: 'active'`` alone on a sign-in connection that is signed out.
_SIGN_IN_AGAIN = 'This connection is signed out: sign in again to make it active, since its status alone cannot'

#: The refusal of scopes sent among the fields.
_SCOPES_AMONG_FIELDS = 'scopes is its own argument, never one of the fields'

#: The arguments ``test`` takes, beside the subcommand.
_TEST_ARGUMENTS = ('credentialId',)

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
        teams: The teams whose connections they see: their home team, then
            the teams they administer, in their team order.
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
        Whether they may change one level's connections: add, change and delete them.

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

    def own_levels(self) -> List[Tuple[str, str]]:
        """
        The levels a name is looked up at for the caller's own runs, in order: theirs, their home team's, their org's.

        Never another team's, even one they administer: their runs never look there.

        Returns:
            Each ``(kind, owner id)``; no team level when they have no home team.
        """
        caller = self.caller
        home = [('team', caller.team_id)] if caller.team_id else []
        return [('user', caller.user_id), *home, ('org', caller.org_id)]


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
        # The command has held the name to the rule (_name), so what the keyring refuses is a name taken
        return _refuse(
            'name',
            'The keyring does not keep the name given: another connection of the type at that level already has it '
            '(names ignore case)',
        )
    # Right for one argument and several alike: "the scopes given", "the secretFields given"
    return _refuse(argument, f'The keyring does not keep the {argument} given')


async def _audit(caller: _Caller, action: str, data: Dict[str, Any]) -> None:
    """
    Record a change to the keyring as a consent receipt (R76): who did what, and when.

    One entry per change made, written as soon as the keyring has made it, as
    the deploy commands record theirs: a request that fails AFTER a write stood
    (the read-back of a new row) still leaves the entry of what stood, and a
    request refused before any write records nothing. The entry
    names ids and field NAMES only: never a secret, a field's value or a
    connection's name, which its owner may change and another may not see.
    The account keeps it where it keeps an audit log (the SaaS
    ``audit_logs``); one that keeps none (OSS) drops it.

    Args:
        caller: Who made the change.
        action: ``create``, ``update`` or ``delete``.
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


def _revision(value: Any) -> Optional[str]:
    """
    The revision an update's editor loaded, from a request; None when the request gives none.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` (``revision``), not 1 to 128 printable characters.
    """
    if value is None:
        return None
    if not isinstance(value, str) or not 0 < len(value) <= _MAX_REVISION or not value.isprintable():
        raise _refuse('revision', f'revision is the text list or get answered, 1 to {_MAX_REVISION} characters')
    return value


async def _scope_map(
    kind: str, value: Any, account_info: Any, stored: Optional[Mapping[str, Any]] = None
) -> Tuple[Dict[str, Any], List[str]]:
    """
    What a request says a connection of a type allows, held to how the type's services declare each setting.

    Args:
        kind: The connection's type.
        value: The request's ``scopes``: a map of setting name to ``"*"``, a list of values or a range.
        account_info: The caller, whose served services declare the type's settings.
        stored: For an edit, the map the connection holds: a setting or a choice the type's services no longer
            know that it holds is dropped, not refused (``connection_scopes.without_unknown``).

    Returns:
        ``(map, warnings)``: the map, as plain JSON values, and one sentence for each entry dropped.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` naming ``scopes`` or ``scopes.<setting>``
            (``connection_scopes.scopes_problem``): not a map, over 256 values,
            a setting no service of the type scopes, a choice none declares,
            a text value that is not one plain name, a pattern that is not
            one, a range beyond the declared one.
    """
    settings = (await scope_settings(account_info)).get(kind, [])
    dropped: List[str] = []
    if stored is not None and isinstance(value, Mapping):
        value, dropped = without_unknown(value, settings, stored)
    problem = scopes_problem(kind, value, settings)
    if problem is not None:
        raise _refuse(*problem)
    return plain_map(value), dropped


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
    A credential's name from a request, as it is stored (``keyring.clean_name``).

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not 1 to 64 letters, digits,
            spaces, "-", "_" or "." once its spaces are tidied, with the
            rule's own message.
    """
    try:
        return clean_name(value)
    except ValueError as error:
        raise _refuse('name', str(error)) from None


def _fields(value: Any) -> Dict[str, Any]:
    """
    A credential's non-secret fields from a request.

    What a connection allows is the request's own ``scopes`` argument, so
    ``scopes`` among the fields is refused, on every type: no form has a
    field at ``scopes``.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not an object, or holding
            ``scopes`` (as ``fields.scopes``).
    """
    if not isinstance(value, dict):
        raise _refuse('fields', 'fields is an object of the non-secret fields')
    if SCOPES_FIELD in value:
        raise _refuse(f'fields.{SCOPES_FIELD}', _SCOPES_AMONG_FIELDS)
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


#: What the armour line of every PEM private key ends with: ``PRIVATE KEY``, ``RSA PRIVATE KEY``,
#: ``EC PRIVATE KEY``, ``ENCRYPTED PRIVATE KEY``, ``OPENSSH PRIVATE KEY``
_PRIVATE_KEY_MARK = 'PRIVATE KEY-----'


def _check_no_private_key(fields: Optional[Mapping[str, Any]]) -> None:
    """
    Refuse a plain field that holds private-key material: a plain field is stored unsealed.

    A certificate field (``sslcert``, ``sslrootcert``, ``caCertificate``) is
    plain, and a PEM bundle pasted there may carry the key beside the
    certificate; the certificate loads either way, so only the key's own
    armour tells them apart. It is refused rather than trimmed, as the
    operator's CA file is (``outbound._ca_pem``): the key was put there by
    mistake, and it belongs in the type's secret field, which is sealed.

    Args:
        fields: The non-secret fields given, by path, or None when not given.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` as ``fields``, naming the first
            such field, never its value.
    """
    for path, value in (fields or {}).items():
        # A text value is read as it is; any other (a list, an object) as its JSON, which keeps the armour intact
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        if _PRIVATE_KEY_MARK in text:
            raise _refuse(
                'fields',
                f'{path} holds a private key, and a plain field is stored unsealed: '
                'give only the certificate there, and the key in its secret field',
            )


def _check_no_url_userinfo(fields: Mapping[str, Any], url_fields: Iterable[str]) -> None:
    """
    Refuse a plain field holding a URL with userinfo (``user:password@``): a plain field is stored unsealed.

    Reuses :func:`ai.common.utils.outbound.carries_userinfo` (the same rule
    as task environment variables): any ``@`` after ``://`` counts, and on a
    field declared ``"format": "url"`` an ``@`` without a scheme counts too.
    Other plain fields (such as a login's ``user`` email) allow ``@`` without a
    scheme.

    Args:
        fields: The non-secret fields given, by path.
        url_fields: Plain field paths declared with ``"format": "url"``.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` as ``fields``, naming the first
            such field, never its value.
    """
    urls = set(url_fields)
    for path, value in fields.items():
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        if carries_userinfo(text, schemeless=path in urls):
            raise _refuse(
                'fields',
                f'{path} holds a URL with a user name or password in it, and a plain field is stored unsealed: '
                'give the URL without userinfo, and the password in its secret field',
            )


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

    Checked per subcommand, not for :class:`~ai.credentials.keyring.KeyringAdmin`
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


def _check_cleared(kind: str, cleared: Iterable[str], mode: Any = None) -> None:
    """
    Refuse removing a secret field a connection of a type does not declare, or one it requires.

    A field of a credential mode is required only of a connection in that
    mode: a connection that moves to another mode removes the old mode's
    key.

    Args:
        kind: The credential type.
        cleared: The names an update removes.
        mode: The credential mode the connection will be in.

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
    ctype = credential_types().get(kind)
    required = sorted(name for name in cleared if sealed[name] and (ctype is None or in_mode(ctype, name, mode)))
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
    write can change what the connection holds: another form's field edit,
    a rotation of its key. So the keyring calls this inside its write, on the
    row it would keep and the secret it would hold, and nothing is written
    when it refuses:

    - the connection holds what its credential mode says: the mode's
      required fields and no field of another mode (a plain field not
      blank once trimmed, a secret field kept or given);
    - a client certificate and its key load together (``sslcert``,
      ``sslkey``, ``sslpassword``), when either is set.

    Args:
        kind: The credential type.
        ctype: Its form.
        secrets: The secret fields this save gives when they replace the kept ones whole (a move of where the
            key goes); None when it keeps them or edits them, and the check reads what the write would hold.

    Returns:
        The check, as :data:`ai.credentials.keyring.RowCheck` takes it.
    """

    def check(after: Any, read_secret: Callable[[], Mapping[str, Any]]) -> None:
        plain = effective_fields(ctype, after)
        held_secret = dict(secrets if secrets is not None else (read_secret() or {}))
        # Held as the check before the write counts it: a kept secret trimmed (a value of spaces alone is none);
        # the raw values stay for loading the certificate pair
        held = _held_plain(ctype, plain) | held_fields(trimmed_fields(ctype, held_secret))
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


#: Allowed schemes for ``format: "url"`` fields whose protocol is not HTTP(S), keyed by ``(type, path)``.
_HTTP_SCHEMES: Tuple[str, ...] = ('http', 'https')
_URL_FIELD_SCHEMES: Dict[Tuple[str, str], Tuple[str, ...]] = {
    ('atlas', 'host'): ('mongodb', 'mongodb+srv'),
    ('falkordb', 'url.url'): ('redis', 'rediss', 'falkor', 'falkors'),
    ('neo4j', 'uri'): ('neo4j', 'neo4j+s', 'neo4j+ssc', 'bolt', 'bolt+s', 'bolt+ssc'),
    ('tenki', 'gateway_url'): ('ws', 'wss'),
}
#: ``format: "url"`` fields that accept comma-separated cluster endpoints.
_MULTI_URL_FIELDS: FrozenSet[Tuple[str, str]] = frozenset({('arangodb', 'endpoint')})
#: ``format: "url"`` fields that accept schemeless hosts (normalized to their default scheme by the node).
_SCHEMELESS_URL_DEFAULTS: Dict[Tuple[str, str], str] = {('opensearch', 'url'): 'https'}


def _mongodb_seed_list_valid(host_section: str) -> bool:
    """Validate comma-separated ``host[:port]`` seeds in a ``mongodb://`` authority."""
    seeds = host_section.split(',')
    if any(not seed for seed in seeds):
        return False
    for seed in seeds:
        try:
            seed_parsed = urlsplit(f'mongodb://{seed}')
            seed_port = seed_parsed.port
        except ValueError:
            return False
        if (
            seed_parsed.username is not None
            or seed_parsed.password is not None
            or seed_parsed.path
            or seed_parsed.query
            or seed_parsed.fragment
        ):
            return False
        seed_host = seed_parsed.hostname
        if not seed_host or any(ch in '${}' for ch in seed_host):
            return False
        if seed_port is not None and not (1 <= seed_port <= 65535):
            return False
    return True


def _url_problem(
    value: Any,
    field: str,
    *,
    schemes: Tuple[str, ...] = _HTTP_SCHEMES,
    multi: bool = False,
    default_scheme: Optional[str] = None,
) -> Optional[str]:
    """
    What is wrong with a ``format: "url"`` connection field, or None when valid.

    Refuses non-URLs, unsupported schemes, missing hosts, invalid ports, whitespace/control
    characters, and template placeholders such as ``${VAR}``. Names the field, never the value.
    """
    scheme_list = ' or '.join(f'{s}://' for s in schemes)
    hint = f'{field} must be a valid URL starting with {scheme_list}'
    if not isinstance(value, str):
        return hint
    parts = [part.strip() for part in value.split(',')] if multi else [value]
    if not parts or any(not part for part in parts):
        return hint
    for part in parts:
        if any(ch.isspace() or ord(ch) < 32 for ch in part):
            return hint
        candidate = f'{default_scheme}://{part}' if default_scheme and '://' not in part else part
        try:
            parsed = urlsplit(candidate)
        except ValueError:
            return hint
        scheme = parsed.scheme.lower()
        if scheme not in schemes:
            return hint
        # Standard MongoDB connection strings accept comma-separated seed lists in the authority
        # (e.g. mongodb://user:pass@db1:27017,db2:27017/db?replicaSet=rs0).
        host_section = parsed.netloc.split('@', 1)[-1]
        if scheme == 'mongodb' and ',' in host_section:
            if not _mongodb_seed_list_valid(host_section):
                return hint
            continue
        try:
            port = parsed.port
        except ValueError:
            return hint
        host = parsed.hostname
        if not host or any(ch in '${}' for ch in host):
            return hint
        if port is not None and not (1 <= port <= 65535):
            return hint
    return None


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
    is kept (an update that sends only a rotation keeps the fields). A
    field of a credential mode is required only of a connection in that
    mode, which is checked on the connection as it will be
    (:func:`_check_auth_fields`); here only the fields every mode shares
    are required. The caller trims the values first (``credential_types.trimmed_fields``), so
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
            a required field of either kind left out or empty; a plain field
            holding a private key (:func:`_check_no_private_key`); or a plain
            field holding a URL with userinfo (:func:`_check_no_url_userinfo`).
            The message names the fields, never a value.
    """
    if fields is None and secrets is None:
        return None
    resolved = catalogue_types().get(kind)
    if resolved is None:
        raise _refuse(field, f'{kind} is no credential type this server serves')

    # The type's fields by path, as ``types`` answers them: secret or not, required or not
    plain, sealed = field_paths(resolved)
    ctype = credential_types().get(kind)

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
        missing = [
            name
            for name, required in declared.items()
            if required and (ctype is None or name not in ctype.mode_of) and given.get(name) in (None, '', [], {})
        ]
        if missing:
            raise _refuse(argument, f'A {kind} connection needs {", ".join(missing)} in {argument}')

    # A plain field is stored unsealed, so one holding private-key material
    # (a key pasted beside a certificate) or a URL with userinfo is refused
    # before any other check
    _check_no_private_key(fields)
    if fields:
        url_fields = (
            prop['path']
            for prop in leaf_fields(resolved)
            if prop.get('format') == 'url' and prop.get('secret') is not True and isinstance(prop.get('path'), str)
        )
        _check_no_url_userinfo(fields, url_fields)

    # Each CA field the type marks (a connection's own CA, a database login's
    # root certificate): PEM that loads, at most 64 KB, refused here so the
    # form says so, not at the first login or call
    for path in ca_field_paths(resolved):
        value = (fields or {}).get(path)
        if value not in (None, ''):
            problem = ca_problem(value, path)
            if problem is not None:
                raise _refuse('fields', problem)
    # Each field the type marks ``format: "url"``: valid URL with an allowed
    # scheme and host, refused here so placeholders or typos fail at save
    plain_urls, secret_urls = url_field_paths(resolved)
    for argument, given, paths in (('fields', fields, plain_urls), ('secretFields', secrets, secret_urls)):
        if not given:
            continue
        for path in paths:
            value = given.get(path)
            if value not in (None, ''):
                problem = _url_problem(
                    value,
                    path,
                    schemes=_URL_FIELD_SCHEMES.get((kind, path), _HTTP_SCHEMES),
                    multi=(kind, path) in _MULTI_URL_FIELDS,
                    default_scheme=_SCHEMELESS_URL_DEFAULTS.get((kind, path)),
                )
                if problem is not None:
                    raise _refuse(argument, problem)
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
    one declaring ``"sending": false``), with their declared defaults, so a form that sends a
    default the row never stored moves nothing. A field's value or default counts only in the
    connection's own credential mode (``KeyGuard``): the row's in the mode it states, the update's
    in the mode its fields state.

    Args:
        kind: The credential type.
        stored: The fields the update writes, trimmed as it keeps them, the credential mode they
            state among them (``{}`` for none, to read where a row's key goes).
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
    defaults = {prop['path']: prop.get('default') for prop in leaf_fields(resolved) if prop.get('path') in sending}
    return KeyGuard(
        ctype=ctype,
        sending=names,
        defaults=tuple((name, defaults.get(name)) for name in names),
        stored=tuple((name, stored.get(name)) for name in names),
        mode=stored.get(MODE_FIELD),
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


def _shown_defaults(ctype: Optional[CredentialType], fields: Mapping[str, Any], *, switches: bool) -> Dict[str, Any]:
    """
    The plain fields a save stores: those given, and each one the form shows at its default that is left out.

    The form sends each field at its default, so one left out is stored as the form shows it: a database
    connection reaches its engine's port (3306, 5432) when none is given. A field of another credential mode
    than the connection's is never filled, and a secret field is never a plain one. A switch (a boolean field) is filled
    only when ``switches`` is true: a create, where a new database connection may write until its owner says
    otherwise. A replacement update leaves a switch it omits off, as it reads, so leaving one out never turns
    on what the connection had off ("May write").

    Args:
        ctype: The connection's type; None (a type the server does not know) adds nothing.
        fields: The plain fields given, by path; each one given is kept as given.
        switches: Whether a switch's default is filled too.

    Returns:
        The fields to store.
    """
    if ctype is None:
        return dict(fields)
    # The mode the connection will state: the one given, else the selector's own default
    mode = fields.get(MODE_FIELD, ctype.defaults.get(MODE_FIELD))
    shown = {
        name: value
        for name, value in ctype.defaults.items()
        if name not in ctype.secret and in_mode(ctype, name, mode) and (switches or not isinstance(value, bool))
    }
    return {**shown, **fields}


def _check_auth_fields(kind: str, fields: Mapping[str, Any], secrets: Mapping[str, Any], held: Iterable[str]) -> None:
    """
    Refuse a connection that does not hold what its credential mode says (``credential_types.mode_problem``).

    The form says so as it saves.

    Args:
        kind: The credential type.
        fields: The non-secret fields the connection will hold, by path: where its credential mode is.
        secrets: The secret fields this save gives, by path.
        held: The names of every field the connection will hold, kept ones
            included: a secret kept is held (the keyring keeps no empty one).

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, as ``fields``, for a connection of a type with credential
            modes that states none of them, lacks a field its mode requires, or holds a field of another
            mode; naming the fields, never a value.
    """
    ctype = credential_types().get(kind)
    if ctype is None:
        return
    problem = mode_problem(ctype, fields, held)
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


def _summary(row: AccountRef, caller: _Caller, scope_id: str) -> Dict[str, Any]:
    """
    A connection as ``create`` answers it: everything but its fields and secret, what it allows included.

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
        'scopes': plain_map(row.scopes),
        'status': 'active',
        'revision': row.revision,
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
    The connections the caller can see, whatever their status (:func:`_visible_rows`), read off the event loop.

    Args:
        backend: The keyring.
        reach: Whose connections, and of which teams.
        provider: Only this credential type, or None for every type.
        scope_kind: Only this kind of level, or None for all three.

    Returns:
        As :func:`_visible_rows`.
    """
    return await asyncio.to_thread(_visible_rows, backend, reach, provider=provider, scope_kind=scope_kind)


def _visible_rows(
    backend: Any, reach: _Reach, *, provider: Optional[str] = None, scope_kind: Optional[str] = None
) -> List[StoredRow]:
    """
    The connections the caller can see, whatever their status: their own, their teams', the org's; on a worker thread.

    One keyring list per level in reach, each filtered by the caller's org
    and that level's owner. A row the keyring answers beyond its filters is
    left out, so a store that over-answers shows nothing more.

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
        rows = backend.list(org_id=org_id, scope_kind=kind, scope_id=owner, provider=provider)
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


def _listed(row: StoredRow, reach: _Reach, used: bool) -> Dict[str, Any]:
    """
    A connection as ``list``, ``get`` and ``update`` answer it: everything but its secret.

    Args:
        row: The keyring's row.
        reach: Who asked: they name the row's owner, and their reach says whether they may change it.
        used: Whether the caller's own lookup of its type and name finds it (:func:`_used`).

    Returns:
        ``{id, scope, scopeId, scopeName, type, name, origin, fields, scopes,
        status, createdAt, updatedAt, canEdit, used, revision}``; the fields and scopes
        are copies, ``scopes`` the map of what it allows by setting name, ``revision`` what an ``update`` names
        to be refused when the row was written since.
    """
    # As the node reads them: a row saved with an origin and no URL shows that origin as its URL
    fields = copy.deepcopy(effective_fields(credential_types().get(row.provider), row))
    scopes = plain_map(row.scopes)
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
        'used': used,
        'revision': row.revision,
    }
    return listed


def _used(backend: KeyringBackend, reach: _Reach, rows: Iterable[StoredRow]) -> Set[str]:
    """
    Which of some connections the caller's own lookup of their type and name finds, on a worker thread.

    One ``named`` read per type and name (names compared as the lookup
    compares them), at the caller's own levels (:meth:`_Reach.own_levels`).
    The row it finds is the one a run of theirs naming it uses, whatever its
    status, so a team's row they have overridden with their own is not used,
    and neither is a row of a team they only administer.

    Args:
        backend: The keyring.
        reach: Whose lookup.
        rows: The connections.

    Returns:
        The ids of those it finds.
    """
    caller = reach.caller
    levels = reach.own_levels()
    found: Dict[Tuple[str, str], Optional[str]] = {}
    used: Set[str] = set()
    for row in rows:
        key = (row.provider, name_key(row.name))
        if key not in found:
            ref = backend.named(org_id=caller.org_id, levels=levels, provider=row.provider, name=row.name)
            found[key] = None if ref is None else ref.row_id
        if found[key] == row.id:
            used.add(row.id)
    return used


# =============================================================================
# CREDENTIALS COMMANDS MIXIN
# =============================================================================


class CredentialsCommands(DAPConn):
    """
    ``rrext_credentials``: the keyring for the caller, one subcommand per operation.

    Reads ``_account_info`` (the session) and the registered keyring
    (``ai.credentials.keyring``); the role check for a team or org credential is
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
            'list': self._credentials_list,
            'get': self._credentials_get,
            'create': self._credentials_create,
            'update': self._credentials_update,
            'delete': self._credentials_delete,
            'test': self._credentials_test,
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
            RuntimeError: :data:`KEYRING_FAULT_TEXT` when the keyring file or
                its key file cannot be read; the fault itself is logged.
        """
        args = request.get('arguments') or {}
        subcommand = args.get('subcommand')
        handler = self._credentials_subcommands.get(subcommand) if isinstance(subcommand, str) else None
        if handler is None:
            raise _refuse(
                'subcommand', f'rrext_credentials takes a subcommand: {", ".join(self._credentials_subcommands)}'
            )
        try:
            return await handler(request, args)
        except CredentialsFileError as exc:
            # The fault's own words name the keyring's files by their host paths: the server log has them, and
            # the caller is told only that the keyring cannot be read, as a start is (R05-C05-01-b1)
            warning(f'Server keyring fault during credentials.{subcommand}: {exc}')
            raise RuntimeError(KEYRING_FAULT_TEXT) from None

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
    # THE SCREENS: context, types
    # =========================================================================

    @staticmethod
    def _context_body(caller: _Caller, reach: _Reach) -> Dict[str, Any]:
        """``context``'s answer for a caller and their reach."""
        home = {'id': caller.team_id, 'name': caller.team_name(caller.team_id)} if caller.team_id else None
        return {
            'user': {'id': caller.user_id, 'name': caller.user_name},
            'homeTeam': home,
            'teamsAdministered': [
                {'id': team, 'name': name} for team, name in caller.teams if team in reach.admin_teams
            ],
            'workspace': {'id': caller.org_id, 'name': caller.org_name},
            'workspaceAdmin': reach.org_admin,
        }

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
        return self.build_response(request, body=self._context_body(caller, reach))

    async def _credentials_types(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``types``: the credential types a connection can be of, as the engine resolved them.

        Args:
            request: The DAP request.
            args: None read.

        Returns:
            ``{types: [{type, label, standardName, description, fields,
            sendingFields, scopes?}]}``, by label: ``standardName`` is the label made a
            name (``keyring.standard_name``: ``SharePoint (app)`` gives
            ``SharePoint app``), the name a connection of the type is offered
            under, or None for a label that holds no name; ``fields`` are the
            type's resolved property definitions
            (each with its ``name`` and ``path``; ``secret: true`` on a
            secret one); ``sendingFields`` the paths of every non-secret
            field (``credential_types.sending_fields``),
            sorted: an edit changing one asks for the key again, as
            ``update`` refuses it without; ``scopes``, on a type some service
            of which scopes a setting, each such setting as
            ``{field, kind, title, choices?, min?, max?}``: for a choice, the
            union of the choices every service of the type declares, each
            ``{value, title, service, serviceTitle, serviceKind?, deprecated?}``,
            ``serviceKind`` the first word of the service's catalog
            ``classType`` (``connection_scopes.described``). Every type the engine parsed
            (``ai.connections.catalogue``).
        """
        self._credentials_caller()
        proxy_types = credential_types()
        # The settings each type's services let a connection narrow, from the services the caller is served
        settings = await scope_settings(self._account_info)
        types = []
        for name, resolved in catalogue_types().items():
            ctype = proxy_types.get(name)
            entry = listing_entry(name, resolved)
            try:
                entry['standardName'] = standard_name(entry['label'])
            except ValueError:
                entry['standardName'] = None
            # The one list update's key-again rule reads, so a form asks for the key exactly when it would
            entry['sendingFields'] = sorted(sending_fields(ctype)) if ctype is not None else []
            if settings.get(name):
                entry['scopes'] = described(settings[name])
            types.append(entry)
        return self.build_response(request, body={'types': sorted(types, key=lambda kind: kind['label'].lower())})

    # =========================================================================
    # TESTING: test
    # =========================================================================

    async def _credentials_test(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``test``: a connection's Test, which no type has: a node reaches its provider itself with its fields.

        Args:
            request: The DAP request.
            args: ``credentialId``, an active one among those the caller can see (as ``list`` finds them), and
                nothing else.

        Returns:
            ``{ok: False, available: False, message}``: not a verdict on the connection.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for an id that is not well formed, or any other argument (named
                as its ``field``), before anything is read.
            PermissionError: :data:`NOT_YOURS`, for a connection that is gone, not active or not one the caller
                can see.
            RuntimeError: The keyring cannot list credentials.
        """
        caller = self._credentials_caller()
        row_id = _credential_id(args.get('credentialId'))
        others = sorted(name for name in args if name != 'subcommand' and name not in _TEST_ARGUMENTS)
        if others:
            raise _refuse(others[0], 'test takes credentialId alone')

        backend = _admin('list', 'list')
        reach = await self._credentials_reach(caller)
        row = next(
            (found for found in await _visible(backend, reach) if found.id == row_id and found.status == 'active'),
            None,
        )
        if row is None:
            raise PermissionError(NOT_YOURS)
        return self.build_response(
            request,
            body={'ok': False, 'available': False, 'message': f'Testing is not available for {row.provider}'},
        )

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
                answers, every required one included, never ``scopes``);
                ``scopes`` (what it allows: a map by the name of each
                setting the type's services scope, held to how they
                declare it; each setting it leaves out, every one when
                it is omitted, allows everything: every choice, the
                whole range, every text value (``["*"]``); an empty
                list allows nothing);
                ``secretFields`` (the secret fields by path, every
                required one included, each non-empty text, sealed together
                as one JSON object, as many as the type declares (a node
                reads every one); omitted or ``{}`` seals ``{}``, which only
                a type requiring no secret field takes: a keyless local
                server's).

        Returns:
            The new connection's summary: ``{id, scope, scopeId, scopeName,
            type, name, origin, scopes, status, canEdit, used}`` (``used`` as ``list``
            answers it: false when the caller's own lookup of the name finds
            another first), and ``warnings`` when its fields ask for something
            its node will not do.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for an argument that is not
                well formed, ``scopes`` among the fields (as
                ``fields.scopes``), scopes that do not fit the type's
                settings (named as ``scopes`` or ``scopes.<setting>``), a field
                that is both secret and not, a type the
                server does not know, a field the type does not declare under
                that path and kind, a required field left out, a Basic user
                holding ":" or a connection that does not hold what its credential
                mode says (:func:`_check_auth_fields`), or an argument the keyring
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
        # What the connection allows, held to how the type's services declare each setting. Each setting the map
        # leaves out (every one, with no map) starts allowing everything; an empty list given stays empty
        given = {} if args.get('scopes') is None else (await _scope_map(kind, args['scopes'], self._account_info))[0]
        scopes = {**starting_scopes((await scope_settings(self._account_info)).get(kind, [])), **given}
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
        # declares, under its path, and every required one is there
        _apart(fields, secrets)
        fields = _check_declared(kind, fields, secrets)
        # A plain field the form shows with its default, left out, is stored as the form shows it (the form sends
        # each at its default): a new database connection may write until its owner says otherwise, and reaches its
        # engine's port (3306, 5432) when none is given. A field of another credential mode than the connection's
        # is never filled
        fields = _shown_defaults(ctype, fields or {}, switches=True)
        # What its credential mode says: the mode's required fields, none of another mode
        held = _held_plain(ctype, fields or {}) | held_fields(secrets)
        _check_auth_fields(kind, fields or {}, secrets, held)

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
                scopes=scopes,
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
                # What the connection allows from the start, as update records it
                'scopes': scopes,
            },
        )

        # Step 6: the summary, as the keyring holds the row now
        row = await asyncio.to_thread(backend.get, created.id)
        if row is None:
            raise RuntimeError('The credential was added, but the keyring no longer lists it')
        # Whether the caller's own lookup of its name finds it: not when one of theirs, or their home team's,
        # of the same name is found first
        found = await asyncio.to_thread(
            backend.named, org_id=caller.org_id, levels=_Reach(caller).own_levels(), provider=kind, name=row.name
        )
        body = _summary(row, caller, scope_id)
        # The role check above passed for this level, so the caller may change it
        body['canEdit'] = True
        body['used'] = found is not None and found.row_id == row.row_id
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
            ``{credentials: [{id, scope, scopeId, scopeName, teamId?, type,
            name, origin, fields, scopes, status, createdAt, updatedAt,
            canEdit, used}]}``: their own first, then each team's (their home
            team's, then those of the teams they administer), then the
            org's; within each, by type and then name. ``scopeId`` is the
            owner's id, and a team's row carries it as ``teamId`` too.
            ``canEdit`` is whether they may change or delete it, by the rule
            ``create`` follows. ``used`` is whether their own lookup of its
            type and name finds it (:func:`_used`): false for a row their own
            or their home team's of the same name overrides, and for a row of
            a team they only administer. Which secret fields it holds is not
            answered: only opening its secret tells, and a listing opens none.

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

        # Step 2: the caller's levels, then the status asked for. Take one point-in-time snapshot when the
        # backend supports it so every visible layer and every ``used`` lookup come from the same keyring version.
        backend = _admin('list', 'list')
        reach = await self._credentials_reach(caller)
        snapshot_fn = getattr(backend, 'snapshot', None)
        reader: Any = await asyncio.to_thread(snapshot_fn) if callable(snapshot_fn) else backend
        rows = await _visible(reader, reach, provider=kind, scope_kind=scope_kind)
        if status is not None:
            rows = [row for row in rows if row.status == status]

        # Step 3: which of them the caller's own lookup by name finds, off the loop
        used = await asyncio.to_thread(_used, reader, reach, rows)
        return self.build_response(request, body={'credentials': [_listed(row, reach, row.id in used) for row in rows]})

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
            The credential as ``list`` shows it (``used`` included), and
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
        used = await asyncio.to_thread(_used, backend, reach, [row])
        body = _listed(row, reach, row.id in used)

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

    def _reach_live_controls(
        self, row_id: str, *, revoked: bool, _pending: Optional[List[Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """
        After a connection's write has committed, make it reach the live controls that run on it.

        On an edit their IGlobals are ended and their next request fetches the row again; on a disable or a delete,
        every live control the row's own start found is ended, so the caller's next start looks the name up again
        (``TaskServer.connection_changed``). The row is not
        read again: the write that committed says whether it was revoked. Then every other server process is told
        (``TaskServer.publish_connection_changed``), so its controls on the row are reached the same way; the counts
        returned are this process's own.

        Args:
            row_id: The row written.
            revoked: The write disabled or deleted the row.
            _pending: Optional list filled with the scheduled release tasks when the server supports awaiting them.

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
            if _pending is not None and callable(getattr(server, 'wait_connection_releases', None)):
                return server.connection_changed(row_id, revoked=revoked, may_see=may_see, _pending=_pending)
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

    async def _await_live_controls(self, row_id: str, *, revoked: bool) -> Optional[Dict[str, Any]]:
        """Reach live controls and wait for scheduled ``release_globals`` frames to finish before replying."""
        pending: List[Any] = []
        live = self._reach_live_controls(row_id, revoked=revoked, _pending=pending)
        if pending:
            server = getattr(self, '_server', None)
            wait_fn = getattr(server, 'wait_connection_releases', None)
            if callable(wait_fn):
                try:
                    await wait_fn(row_id, pending)
                except Exception as error:  # noqa: BLE001 - the write stands; its reach is reported in the log
                    warning(f'Waiting for live control releases failed ({type(error).__name__})')
        return live

    async def _credentials_update(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``update``: change a credential the caller may change.

        Args:
            request: The DAP request.
            args: ``credentialId``, and at least one of: ``name`` (a new name);
                ``fields`` (new non-secret fields by path, replacing the old,
                so every required one included, never ``scopes``; a field
                other than a switch that its type gives a default, left out,
                is stored at that default, as ``create`` stores it; one that
                changes where the connection's secret goes, or how safely,
                comes with a new key: ``secretFields`` holding a field);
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
                ``disabled``; without one, a new ``grant`` on a sign-in
                connection that needs signing in again makes it ``active`` in
                the same write, and ``active`` without such a grant is refused
                there); ``scopes`` (what it allows: a map by setting
                name, held as ``create`` holds it, replacing the whole map,
                with or without ``fields``; a setting or a choice no node of
                the type knows now is dropped, with a warning, when the row
                already holds it). What is not given is kept. Beside them,
                ``revision``: the row's revision the editor loaded (``list``
                and ``get`` answer it); when the row has been written since,
                nothing is written. Without it the last write wins.

        Returns:
            The credential as it is now, as ``list`` shows it; for an
            update carrying a new key, also ``sendingTo``: where that key
            goes, each plain sending field's value as a node reads it
            (``{"url": "https://..."}``), those of its own credential mode
            alone, never a secret.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for an argument that is not
                well formed, ``scopes`` among the fields (as
                ``fields.scopes``), scopes that do not fit the type's
                settings (as ``scopes`` or ``scopes.<setting>``),
                nothing to change, a field its type does not
                declare under that path and kind (or a type the server no
                longer knows, as ``credentialId``), a required field left
                out of the ``fields`` given or of ``secretFields`` given
                whole (a move), ``secretFields`` ``{}``, or a field
                both secret and not as the credential would be: the fields
                given, else those it keeps, against the secret fields given
                with those it keeps (whose names alone are read, so
                ``fields`` without ``secretFields`` is refused for a
                credential not active), a Basic user holding ":" or a
                credential that would not hold what its credential mode says
                (:func:`_check_auth_fields`), ``fields`` that change where a
                connection holding a secret sends it, or how safely (a
                field of ``credential_types.sending_fields``: any
                non-secret field but one declaring ``"sending": false``,
                such as "May write"), without a new
                key (as ``fields.<field>``: "Changing
                <field> needs the key entered again ..."), checked on the
                row read and again inside the keyring's write; for
                ``secretFields`` on a type with sending fields, no
                ``destination`` (as ``destination``, ``requires:
                destination``: "Say where this key goes ...") or one that is
                not where the connection will send the key (as
                ``destination.<field>``: "This key would go elsewhere than
                you see ..."), also checked inside the write; ``status``
                ``active`` without a new grant on a sign-in connection that is
                signed out (as ``status``: "This connection is signed out: sign
                in again ..."); a ``revision`` that is not one, or that the
                row no longer holds (as ``revision``: :data:`REVISION_STALE`,
                checked inside the keyring's write); or an argument the
                keyring refuses (a new name taken among them).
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
        # What the connection allows: the map's shape here, how the type's settings take it once the type is known
        if args.get('scopes') is not None:
            problem = map_problem(args['scopes'])
            if problem is not None:
                raise _refuse('scopes', problem)
            changes['scopes'] = args['scopes']
        if not changes and cleared is None:
            raise TaskError(TaskError.INVALID_ARGUMENT, f'update changes at least one of {", ".join(_UPDATABLE)}')
        # The revision the editor loaded, compared inside the keyring's write
        revision = _revision(args.get('revision'))

        # Step 2: only a credential the caller may change, whatever else it is
        backend = _admin('change', 'list', 'update')
        reach = await self._credentials_reach(caller)
        row = await self._credentials_changeable(backend, reach, row_id)
        # The row lookup awaited: no key is parsed for a session that is no longer the caller's
        if not self._credentials_acts_for(caller):
            raise SessionChanged(NOT_YOURS_TO_CHANGE)

        # A sign-in connection that is signed out is made active by a new grant alone (Step 4e), never by status
        # A sign-in connection is one whose credential mode holds a grant: read from the fields it will hold,
        # the mode its selector defaults to filled in as the save fills it (fields that state no mode and fields
        # that state the default one are the same connection)
        grant_path = signin.grant_path(
            row.provider,
            _shown_defaults(credential_types().get(row.provider), changes['fields'], switches=False)
            if 'fields' in changes
            else row.fields,
        )
        granted = grant_path is not None and isinstance(secrets, dict) and bool(secrets.get(grant_path))
        if (
            changes.get('status') == 'active'
            and row.status == signin.AUTH_REQUIRED
            and grant_path is not None
            and not granted
        ):
            raise _refuse('status', _SIGN_IN_AGAIN)
        # One an admin enables again is read once active: its grant says whether it still needs signing in (Step 5)
        enabled_sign_in = (
            changes.get('status') == 'active' and row.status == 'disabled' and grant_path is not None and not granted
        )

        # Only fields its type declares, under their paths: new fields replace
        # those held, so they hold the required ones; secret fields each replace
        # their own, the held ones kept; one not given is kept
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
        # New fields replace those held, so a plain field the form shows at its default, left out, is stored at it
        # as create stores it (a database connection keeps reaching its engine's port); one given is kept as given.
        # A switch left out stays off, as it reads: leaving out "May write" never turns writing on
        if normalized is not None:
            normalized = changes['fields'] = _shown_defaults(ctype, normalized, switches=False)
        # Whether the secret fields given replace the held ones whole: on an update that moves where the
        # connection's key goes, so no held field reaches the new place (origins.KeyGuard), and when they are
        # every secret field the type declares, so nothing held is left to keep (and a seal that no longer opens
        # is still replaced, never opened). Any other save edits them in the keyring's write: each given field
        # replaces its own and every other held one is kept
        whole = False
        if secrets is not None:
            resolved = catalogue_types().get(row.provider)
            # Every secret field a connection in its credential mode holds: another mode's is never given
            mode = (normalized if normalized is not None else row.fields).get(MODE_FIELD)
            declared_secrets = {
                name
                for name in (field_paths(resolved)[1] if resolved is not None else ())
                if ctype is None or in_mode(ctype, name, mode)
            }
            whole = bool(declared_secrets) and declared_secrets <= set(secrets)
        if secrets is not None and normalized is not None and not whole:
            moving = _key_guard(row.provider, normalized, writes_fields=True)
            whole = moving is not None and bool(moving.moved(row))
        if whole:
            # Replaced whole, so every required secret field is among those given
            _check_declared(row.provider, None, secrets, field='credentialId')
        if cleared is not None:
            # Only an optional secret field the type declares is removed; a required one is only ever replaced
            _check_cleared(
                row.provider, cleared, (normalized if normalized is not None else row.fields).get(MODE_FIELD)
            )
        removed = set(cleared or ())
        # What the catalog no longer knows and the row holds is dropped from the map, each drop said
        dropped: List[str] = []
        if 'scopes' in changes:
            changes['scopes'], dropped = await _scope_map(
                row.provider, changes['scopes'], self._account_info, stored=row.scopes
            )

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
            # What its credential mode says, as the connection will be: a kept secret,
            # or a plain field, held when not blank once trimmed
            held = _held_plain(ctype, plain) | secrets_held
            if names_known:
                # An edit of a credential not active is checked on the row its write would keep (row_check)
                _check_auth_fields(row.provider, plain, secrets or {}, held)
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
        # it, and a change to any non-secret field could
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

        # Step 4c: the credential mode's fields and the client certificate's pair, checked above on the row as
        # read, are checked again inside the keyring's write on the row it would keep: a save in between (another
        # form's field edit, a rotation of the key) cannot leave the connection without its mode's fields or
        # with a pair that does not load. A keyring of an earlier release, which cannot take the check, keeps the one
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

        # Step 4e: a new grant on a sign-in connection that needs signing in again signs it in: it becomes active in
        # the same write, unless the update sets a status of its own
        # So does a move to a credential mode that signs in to nothing (a service account's key): it has no
        # sign-in left to wait for
        left_sign_in = 'fields' in changes and grant_path is None
        if 'status' not in changes and row.status == signin.AUTH_REQUIRED and (granted or left_sign_in):
            changes['status'] = 'active'

        # Step 5: change it in the caller's org; one deleted meanwhile is the protocol's KeyError
        if revision is not None:
            changes['revision'] = revision
        try:
            updated = await asyncio.to_thread(backend.update, row.id, org_id=caller.org_id, **changes)
        except KeyError:
            raise PermissionError(NOT_YOURS_TO_CHANGE) from None
        except RevisionStale:
            # Written since the editor loaded it: this save would undo that write unseen
            raise _refuse('revision', REVISION_STALE) from None
        except KeyNotCarried as refused:
            # T1 inside the write: another write between the read and this one gave the row a key, or moved it
            raise _key_again(refused.moved) from None
        except KeyElsewhere as refused:
            # Inside the write: another write between the read and this one moved where the key would go
            raise _key_elsewhere(refused.differing) from None
        except ValueError as error:
            # A new name the store refuses or another connection has, among others
            raise _keyring_refusal(error) from None
        # A disabled row's secret is not read (the keyrings open an active row's alone): enabled, a sign-in
        # connection whose grant is gone or marked signed out goes back to needing a sign-in. The enable has
        # committed: a grant that cannot be read leaves the row active (a run on it is refused when its secret does
        # not open), and the receipt and the live controls below still run
        if enabled_sign_in:
            try:
                updated = (
                    await asyncio.to_thread(
                        signin.mark_if_signed_out, backend, row.id, caller.org_id, updated.revision, grant_path
                    )
                    or updated
                )
            except Exception as error:  # noqa: BLE001 - the enable stands; the unread grant is reported in the log
                warning(f'The sign-in of an enabled connection could not be read ({type(error).__name__})')

        # Step 6: the receipt, as soon as the change stands (before anything
        # after it can fail): what was changed, by name, and what the
        # connection now allows: the whole map it set.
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
        if changes.get('scopes') is not None:
            receipt['scopes'] = plain_map(changes['scopes'])

        # The live controls on it pick the change up before anything that can fail (the audit write included): by
        # count, and by id only where the caller may see them
        live = await self._await_live_controls(row.id, revoked=updated.status != 'active')
        await _audit(caller, 'update', receipt)

        used = await asyncio.to_thread(_used, backend, reach, [updated])
        body = _listed(updated, reach, updated.id in used)
        if live is not None:
            body.update(live)
        # A new key goes where the connection's sending fields say: the answer
        # says where, so the person entering it sees where it goes (a place
        # another member set, before the key, included)
        if secrets:
            where = _key_guard(updated.provider, {})
            body['sendingTo'] = where.values(updated) if where is not None else {}
        # What its fields, as this save left them, ask for that its node will not do, and what of its map the
        # catalog no longer knows and the save dropped: said, never refused
        warnings = _save_warnings(ctype, updated.fields) + dropped
        if warnings:
            body['warnings'] = warnings
        return self.build_response(request, body=body)

    async def _credentials_delete(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``delete``: remove a credential the caller may change.

        A connection of the same type and name at a level above is untouched: a person's lookup of the name finds
        it again.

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

        # Step 3: remove it from the caller's org
        try:
            await asyncio.to_thread(backend.delete, row.id, org_id=caller.org_id)
        except KeyError:
            raise PermissionError(NOT_YOURS_TO_CHANGE) from None

        # Step 4: no live control keeps using it, before anything that can fail: each one on it is ended, and the
        # reply waits for their scheduled releases
        live = await self._await_live_controls(row.id, revoked=True)

        # Step 5: the receipt as soon as the row is gone
        await _audit(caller, 'delete', {'credentialId': row.id, 'type': row.provider, 'scope': row.scope_kind})
        body: Dict[str, Any] = {'id': row.id}
        if live is not None:
            body.update(live)
        return self.build_response(request, body=body)
