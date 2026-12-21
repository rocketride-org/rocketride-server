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
Keyring credential type definitions for the RocketRide Python SDK.

A node that reaches an outside service declares a credential type. A
connection is a keyring credential of one type, owned by one level (a person,
a team or the org), with a name. A node names its connection in its config
(``"connection": "<name>"``); a run finds that name of the node's type as the
caller's own, else their home team's, else the organization's. A connection of
that name that is disabled, or does not allow what the node asks for, refuses
the run. These are the shapes the ``rrext_credentials`` command's subcommands
answer with, and they mirror the TypeScript SDK's ``types/credentials.ts``. No
shape here ever carries a secret.

Types Defined:
    CredentialScope: Whose credential it is.
    CredentialStatus: Whether a credential can be used now.
    CredentialScopeRange: What a connection allows for a number setting.
    CredentialScopes: What a connection allows, by setting name.
    ScopeShortfall: One setting a refused node asks for that its connection does not allow.
    CredentialSummary: A credential as a person may see it.
    CredentialRecord: A credential as the person's credential list shows it.
    CredentialTargetResult: One request of a credential's test.
    CredentialTestResult: The result of a credential's test.
    ConnectionsTeam: A team, by id and name.
    ConnectionsContext: Who the person is to the Agent Connections screens.
    CredentialScopeChoice: One choice of a setting a connection narrows.
    CredentialTypeScope: One setting a connection of a type narrows.
    CredentialTypeInfo: A credential type: its label, standard name and fields.
    NodeConnection: The connection one node of a run uses.
"""

from typing import Any, Literal, Optional, Union

# TypedDict comes with NotRequired: on Python 3.10, typing's TypedDict takes typing_extensions' NotRequired as required
from typing_extensions import NotRequired, TypedDict

#: Whose credential it is: the person's own, a team's, or the org's.
CredentialScope = Literal['user', 'team', 'org']

#: Whether a credential can be used now: an OAuth credential may need a new sign-in.
CredentialStatus = Literal['active', 'disabled', 'auth_required']


class CredentialScopeRange(TypedDict):
    """
    What a connection allows for a number setting: the values from ``min`` to ``max``.

    Attributes:
        min: The least value allowed.
        max: The greatest value allowed.
    """

    min: float
    max: float


#: What a connection allows, by setting name. ``'*'`` is every choice, those
#: added later included. A list holds choices' values, or text values; a text
#: value holding ``*``, ``?``, ``[`` or ``]`` is a pattern. A range is for a
#: number setting. A setting absent from the map allows nothing.
CredentialScopes = dict[str, Union[str, list[str], CredentialScopeRange]]


class ScopeShortfall(TypedDict):
    """
    One setting a refused node asks for that its connection does not allow.

    Attributes:
        field: The setting's name.
        value: The value the node asks for, as the server sends it (None when the node gives none).
    """

    field: str
    value: Any


class CredentialSummary(TypedDict):
    """
    A keyring credential as a person may see it: everything but its fields and secret.

    Attributes:
        id: The keyring row id; a rename keeps it.
        scope: Whose credential it is.
        scopeId: The owner's id: the person's, the team's (which team) or the org's.
        scopeName: The owner's display name (the person, the team or the
            org), or its id when the server has no name for it.
        type: The credential type (a provider of the egress catalog, such as ``qdrant``).
        name: Its name: what a node's config names (``"connection": "<name>"``) to use it.
        origin: The upstream origin it names, or '' when the provider's fixed origin applies.
        status: Whether it can be used now.
        canEdit: Whether the person may change or delete it: their own
            always, a team's as its team admin, the org's as an org admin.
        used: Whether it is the one its name finds for the person: their
            own of this type and name, else their home team's, else the
            organization's. A team's or the organization's that one of the
            person's own overrides is False.
        scopes: What it allows, by setting name (:data:`CredentialScopes`).
        revision: Which write of it this is: an editor sends it back with
            ``update``, which refuses a save once another write moved it.
        warnings: On a ``create`` or ``update`` answer, what the saved
            fields ask for that its node will not do, one sentence each (a
            region a custom endpoint replaces); absent when there is none.
            The save stands.
    """

    id: str
    scope: CredentialScope
    scopeId: str
    scopeName: str
    type: str
    name: str
    origin: str
    status: CredentialStatus
    canEdit: bool
    used: bool
    scopes: CredentialScopes
    revision: str
    warnings: NotRequired[list[str]]


class CredentialRecord(CredentialSummary):
    """
    A credential as the credential list shows it: its summary and non-secret fields.

    Attributes:
        fields: The non-secret fields, keyed by the field's path.
        createdAt: When it was added, ISO 8601 in UTC, or None when the keyring does not know.
        updatedAt: When it last changed, ISO 8601 in UTC, or None when the keyring does not know.
        problem: Why the proxy will not serve it as it was saved, in words a
            person reads; absent when it serves it. A credential saved with
            an address of its own before its type had a fixed one has it. It
            is still listed, and may still be changed or deleted.
        sendingTo: Where its key goes, on an ``update`` that carried the
            key: its plain sending fields (endpoint, region, host, port,
            TLS) as the proxy reads them, never a secret, so the person
            entering the key sees where it will go. Absent otherwise.
        secretFieldsHeld: On a ``get`` answer, the names of the secret
            fields it holds, sorted, never a value. Absent otherwise, and
            when the server cannot say (``heldUnknown``).
        heldUnknown: On a ``get`` answer, True when the server cannot say
            which secret fields it holds: not active, or a saved secret
            that does not open. Never beside ``secretFieldsHeld``.
        heldUnknownReason: Why ``heldUnknown``, in words a person reads.
    """

    fields: dict[str, Any]
    createdAt: Optional[str]
    updatedAt: Optional[str]
    problem: NotRequired[str]
    sendingTo: NotRequired[dict[str, Any]]
    secretFieldsHeld: NotRequired[list[str]]
    heldUnknown: NotRequired[bool]
    heldUnknownReason: NotRequired[str]


class CredentialTargetResult(TypedDict):
    """
    One request of a credential's test: for one target of a type with targets, else the one request.

    Attributes:
        scope: The target it was run for; absent for a type with no targets.
        ok: Whether it passed: the provider answered one of the statuses the type expects.
        status: The HTTP status the provider answered; absent when none came back.
        code: The provider's own error code (``ContainerNotFound``,
            ``NoSuchBucket``, a gRPC status's name such as ``NOT_FOUND``,
            ``status_field``), or ``timed_out`` / ``unreachable``.
        message: What it found, in words a person reads; never a body, a header's value or a secret.
        tier: A database login's user: the connection's (``write``) or
            its read-only user (``read``).
        pgvector: Whether pgvector is installed in the database (a
            Postgres connection's test).
    """

    scope: NotRequired[str]
    ok: bool
    status: NotRequired[int]
    code: NotRequired[str]
    message: str
    tier: NotRequired[Literal['write', 'read']]
    pgvector: NotRequired[bool]


class CredentialTestResult(TypedDict):
    """
    The result of a credential's test: one cheap request the keyring runs against the provider.

    Attributes:
        ok: Whether the provider accepted the credential (no verdict when
            ``available`` is False).
        available: Whether the credential's type has a test at all: False
            while the catalog names none, and ``ok`` then says nothing about
            the credential.
        message: What the test found or why it failed, in words a person reads.
        results: One per request sent, in order; absent when no request was sent.
        untested: The targets past the most one test runs for, which were not tested.
    """

    ok: bool
    available: bool
    message: NotRequired[str]
    results: NotRequired[list[CredentialTargetResult]]
    untested: NotRequired[list[str]]


class ConnectionsTeam(TypedDict):
    """
    A team, as the Agent Connections screens name it.

    Attributes:
        id: The team's id.
        name: Its display name, or its id when the server has no name for it.
    """

    id: str
    name: str


class ConnectionsContext(TypedDict):
    """
    Who the person is to the Agent Connections screens (``context``).

    Attributes:
        user: The person: ``{id, name}``.
        homeTeam: Their home team, whose connections a name a node gives is
            found among after their own; None without one.
        teamsAdministered: The teams they administer, in their team order.
        workspace: The workspace (the org): ``{id, name}``.
        workspaceAdmin: Whether they administer the workspace.
    """

    user: ConnectionsTeam
    homeTeam: Optional[ConnectionsTeam]
    teamsAdministered: list[ConnectionsTeam]
    workspace: ConnectionsTeam
    workspaceAdmin: bool


class CredentialScopeChoice(TypedDict):
    """
    One choice of a setting a connection narrows, as one service of the type declares it.

    Attributes:
        value: The value a node's config stores and a connection's map lists.
        title: Its display name.
        service: The service that declares it.
        serviceTitle: That service's display name.
        serviceKind: What kind of node that service is: the first word of its
            catalog ``classType`` (``llm``, ``image``, ``embedding``, ``audio``...);
            absent when it names none.
        deprecated: True on a choice its service marks deprecated; absent otherwise.
    """

    value: str
    title: str
    service: str
    serviceTitle: str
    serviceKind: NotRequired[str]
    deprecated: NotRequired[bool]


class CredentialTypeScope(TypedDict):
    """
    One setting a connection of a type narrows.

    A ``choice`` setting is allowed as ``'*'`` or a list of its choices'
    values, a ``number`` setting as a range inside ``min`` and ``max``, a
    ``text`` setting as a list of values and patterns.

    Attributes:
        field: The setting's name, as the node declares it.
        kind: How a connection allows it.
        title: Its display name.
        choices: For a ``choice``: every choice the type's services declare for it.
        typed: For a ``choice``: true when some service of the type also takes a
            value typed by hand (a selector's branch holding a free-text field,
            such as a model id the list does not hold). That branch is none of
            ``choices``, and only ``'*'`` allows what is typed there. Absent otherwise.
        min: For a ``number``: the least value the setting takes.
        max: For a ``number``: the greatest value the setting takes.
        segment: For a ``text``: true when some service of the type puts the
            value into a URL as one path segment, so a value holds no ``/`` and a
            pattern's ``*`` never crosses one. Absent otherwise.
    """

    field: str
    kind: Literal['choice', 'number', 'text']
    title: str
    choices: NotRequired[list[CredentialScopeChoice]]
    typed: NotRequired[bool]
    min: NotRequired[float]
    max: NotRequired[float]
    segment: NotRequired[bool]


class CredentialTypeInfo(TypedDict):
    """
    A credential type: what a connection of it is made of (``types``).

    Attributes:
        type: The type's id (``qdrant``).
        label: Its display name (``Qdrant``).
        standardName: Its label made a valid connection name (``SharePoint
            (app)`` gives ``SharePoint app``): the name offered when a
            connection of the type is added, and the one a node's config
            usually names. None for a type whose label holds no character a
            name may have.
        description: A sentence for people.
        fields: Its resolved property definitions, each with its ``name``
            and ``path``; ``secret`` is true on a secret one.
        scopes: The settings a connection of the type narrows, one entry
            each. For a choice, the union of the choices every service of
            the type declares for that setting, each tagged with the service
            it comes from. Absent on a type none of whose services scopes a
            setting.
        sendingFields: The paths of the fields that decide where its key
            goes, or how safely (its endpoint, region, host, port, TLS): an
            edit that changes one must send the key again, or ``update``
            refuses it. Absent from a server before it.
    """

    type: str
    label: str
    standardName: Optional[str]
    description: str
    fields: list[dict[str, Any]]
    scopes: NotRequired[list[CredentialTypeScope]]
    sendingFields: NotRequired[list[str]]


class NodeConnection(TypedDict):
    """
    The connection one node of a run uses: the start, ``use`` and ``submit`` results' ``credentials``, by node id.

    Never a secret.

    Attributes:
        id: The connection's id.
        name: Its name: the one the node's config names.
        level: Whose it is: the caller's own, their home team's or the organization's.
    """

    id: str
    name: str
    level: CredentialScope
