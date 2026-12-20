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

A node that reaches an outside service declares a credential type; each such
node of an app or agent is a use. A connection is a keyring credential owned
by one level (a person, a team or the org), and each level has one default
connection per type. A person may choose, for one use, one of their own
connections; the ``.pipe`` names none. These are the shapes the
``rrext_credentials`` command's subcommands answer with, and they mirror the
TypeScript SDK's ``types/credentials.ts``. No shape here ever carries a secret.

Types Defined:
    CredentialScope: Whose credential it is.
    CredentialStatus: Whether a credential can be used now.
    CredentialSummary: A credential as a person may see it.
    CredentialRecord: A credential as the person's credential list shows it.
    CredentialTargetResult: One request of a credential's test.
    CredentialTestResult: The result of a credential's test.
    ConnectionsTeam: A team, by id and name.
    ConnectionsContext: Who the person is to the Agent Connections screens.
    CredentialTypeInfo: A credential type: its label and fields.
    CredentialUseKind: Whose a use is: an app's or an agent's.
    CredentialUsing: A connection a use resolves to, or may.
    CredentialUseOption: One line a use offers, and whether the person may choose it.
    CredentialUse: One use, as it resolves for the person now.
    CredentialsOverview: Everything the Agent Connections screens show.
    CredentialUseChoice: What the person's own runs now use for one use.
"""

from typing import Any, Literal, Optional

# TypedDict comes with NotRequired: on Python 3.10, typing's TypedDict takes typing_extensions' NotRequired as required
from typing_extensions import NotRequired, TypedDict

#: Whose credential it is: the person's own, a team's, or the org's.
CredentialScope = Literal['user', 'team', 'org']

#: Whether a credential can be used now: an OAuth credential may need a new sign-in.
CredentialStatus = Literal['active', 'disabled', 'auth_required']


class CredentialSummary(TypedDict):
    """
    A keyring credential as a person may see it: everything but its fields and secret.

    Attributes:
        id: The keyring row id; choices point at it, so a rename changes nothing.
        scope: Whose credential it is.
        scopeId: The owner's id: the person's, the team's (which team) or the org's.
        scopeName: The owner's display name (the person, the team or the
            org), or its id when the server has no name for it.
        type: The credential type (a provider of the egress catalog, such as ``qdrant``).
        name: The name its owner gave it.
        origin: The upstream origin it names, or '' when the provider's fixed origin applies.
        status: Whether it can be used now.
        isDefault: Whether it is its level's default for its type: the one
            the level set (``set_default``), else, with none set or the one
            set not usable, the level's oldest connection of the type that
            a run can use. Every answer that carries a connection
            (``create``, ``list``, ``get``, ``update``, ``allow``,
            ``set_default``, ``overview``) sets it.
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
    isDefault: NotRequired[bool]
    warnings: NotRequired[list[str]]


class CredentialRecord(CredentialSummary):
    """
    A credential as the credential list shows it: its summary, non-secret fields and whether the person may change it.

    Attributes:
        fields: The non-secret fields, keyed by the field's path; for a
            type with scopes they also hold them, as ``scopes``.
        scopes: What the credential allows: scope names and targets (a
            collection's name).
        createdAt: When it was added, ISO 8601 in UTC, or None when the keyring does not know.
        updatedAt: When it last changed, ISO 8601 in UTC, or None when the keyring does not know.
        canEdit: Whether the person may change or delete it: their own
            always, a team's as its team admin, the org's as an org admin.
        usedBy: How many uses name it: from ``list``, the node choices (in
            any agent) that name it; from ``overview``, how many of the
            person's uses resolve to it.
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
    scopes: list[str]
    createdAt: Optional[str]
    updatedAt: Optional[str]
    canEdit: bool
    usedBy: NotRequired[int]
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
        status: The HTTP status the provider answered, or, from an older
            server that refused the request before the provider was
            reached, the proxy's own HTTP status, with ``refusal`` set;
            absent when none came back.
        code: The provider's own error code (``ContainerNotFound``,
            ``NoSuchBucket``, a gRPC status's name such as ``NOT_FOUND``,
            ``status_field``), or ``timed_out`` / ``unreachable``.
        refusal: A refusal code an older server sent when it refused a
            request before the provider saw it; never set now.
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
    refusal: NotRequired[str]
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
            the credential. Absent from a server that predates it.
        message: What the test found or why it failed, in words a person reads.
        results: One per request sent, in order; absent from a server that predates them.
        untested: The targets past the most one test runs for, which were not tested.
    """

    ok: bool
    available: NotRequired[bool]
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
        homeTeam: Their home team, whose default connections their runs fall back to; None without one.
        teamsAdministered: The teams they administer, in their team order.
        workspace: The workspace (the org): ``{id, name}``.
        workspaceAdmin: Whether they administer the workspace.
    """

    user: ConnectionsTeam
    homeTeam: Optional[ConnectionsTeam]
    teamsAdministered: list[ConnectionsTeam]
    workspace: ConnectionsTeam
    workspaceAdmin: bool


class CredentialTypeInfo(TypedDict):
    """
    A credential type: what a connection of it is made of (``types``).

    Attributes:
        type: The type's id (``qdrant``).
        label: Its display name (``Qdrant``).
        description: A sentence for people.
        fields: Its resolved property definitions, each with its ``name``
            and ``path``; ``secret`` is true on a secret one.
        scopePatterns: True on a type whose scopes may be patterns (a
            storage type: ``*`` is every bucket in the account); absent
            otherwise.
        sendingFields: The paths of the fields that decide where its key
            goes, or how safely (its endpoint, region, host, port, TLS): an
            edit that changes one must send the key again, or ``update``
            refuses it. Absent from a server before it.
    """

    type: str
    label: str
    description: str
    fields: list[dict[str, Any]]
    scopePatterns: NotRequired[bool]
    sendingFields: NotRequired[list[str]]


#: Whose a use is: an app's (its key starts with ``app:``) or an agent's.
CredentialUseKind = Literal['app', 'agent']


class CredentialUsing(TypedDict):
    """
    A connection a use resolves to, or may: who owns it and what it is called.

    Attributes:
        credentialId: The connection's id.
        name: The name its owner gave it.
        scope: Whose it is: the person's own, their home team's or the workspace's.
        scopeId: The owner's id: the person's, the team's or the org's.
        scopeName: The owner's display name, or its id when the server has no name for it.
    """

    credentialId: str
    name: str
    scope: CredentialScope
    scopeId: str
    scopeName: str


class CredentialUseOption(CredentialUsing):
    """
    One line a use offers: a connection the ladder may reach for it, and whether the person may choose it.

    Attributes:
        selectable: Whether the person may choose it for the use: True only
            for their own connections.
        isDefault: Whether it is its level's default for the use's type.
        note: Why it is not used while it is listed, in words a person reads
            (``team connection is used``, ``your connection is used``);
            absent when nothing needs saying.
        canEdit: Whether the person may change or delete the connection.
    """

    selectable: bool
    isDefault: bool
    note: NotRequired[str]
    canEdit: bool


class CredentialUse(TypedDict):
    """
    One use: a node of an app or agent that reaches a service, as it resolves for the person now.

    The server walks the ladder (their own choice for the use, else their own
    default for the type, else their home team's default, else the
    workspace's) and answers the rung that won in ``using``.

    Attributes:
        agentKey: The app's or agent's key: ``<developerId>.<project_id>`` (a
            published pipe's registry name, and the key of a pipeline the
            caller sent, in their developer id or the namespace of the
            ``app_id`` it was labelled for) or ``app:<appId>/<project_id>`` (the
            pipe's ``project_id``, not its file path). Pass it back to
            ``credentials.use`` unchanged rather than building it.
        agentName: Its display name, or its key when none is recorded.
        kind: Whether it is an app's or an agent's.
        nodeId: The node's component id in the ``.pipe``.
        nodeTitle: The node's display title, or its id when none is recorded.
        type: The credential type the node declares.
        scopes: What the node needs: scope names and targets (a
            collection's name); a connection must allow each.
        using: The connection the use resolves to for the person now; None
            when none does, and the use needs their attention.
        missing: The scopes the use needs that ``using`` does not allow;
            empty when none, or when nothing resolves.
        choice: The person's own choice for this use, as stored: a
            connection id, or None when they chose none.
        options: What the use may reach: the workspace's default for the
            type, the home team's, then each of the person's own that a run
            can use, oldest first.
    """

    agentKey: str
    agentName: str
    kind: CredentialUseKind
    nodeId: str
    nodeTitle: str
    type: str
    scopes: list[str]
    using: Optional[CredentialUsing]
    missing: list[str]
    choice: Optional[str]
    options: list[CredentialUseOption]


class CredentialsOverview(TypedDict):
    """
    Everything the Agent Connections screens show, resolved for the person (``overview``).

    Attributes:
        ctx: Who the person is, as ``context`` answers it.
        connections: The person's own connections, their home team's and
            the workspace's, each with ``isDefault`` and ``usedBy`` (how
            many of the person's uses resolve to it).
        uses: Every use the person sees, one per node, sorted by agent key
            then position.
    """

    ctx: ConnectionsContext
    connections: list[CredentialRecord]
    uses: list[CredentialUse]


class CredentialUseChoice(TypedDict):
    """
    What the person's own runs now use for one use (``use``).

    Attributes:
        agentKey: The app's or agent's key.
        nodeId: The node's component id.
        choice: The person's stored choice for the use, or None when none is
            stored (the ladder answers from their default and up).
    """

    agentKey: str
    nodeId: str
    choice: Optional[str]
