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
connection is a keyring credential owned by one level (a person, a team or
the org); each level chooses one of its own connections per node of an agent
(a pipeline), and the ``.pipe`` names none. These are the shapes the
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
    ConnectionLevel: One level, addressed.
    NodeChoices: The choices made for one node, by level.
    NodeChoiceChange: One level's change to one node's choice.
    AgentNode: One node of an agent that needs a connection.
    AgentConnections: An agent with the nodes that need a connection.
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
        usedBy: How many node choices (any level's, in any agent) name it;
            ``list`` answers it.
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
        homeTeam: Their home team, whose choices their runs fall back to; None without one.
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


class ConnectionLevel(TypedDict):
    """
    One level, addressed: the person, a team or the workspace.

    Attributes:
        kind: ``user``, ``team`` or ``org``.
        teamId: The team, for ``team``.
    """

    kind: CredentialScope
    teamId: NotRequired[str]


class NodeChoices(TypedDict):
    """
    The choices made for one node, by level: connection ids. A level absent here chose none.

    Attributes:
        user: The person's own choice.
        teams: Each team's choice, by team id: their home team's and those of the teams they administer.
        org: The workspace's choice.
    """

    user: NotRequired[str]
    teams: dict[str, str]
    org: NotRequired[str]


class NodeChoiceChange(TypedDict):
    """
    One level's change to one node's choice (``choose``).

    Attributes:
        level: The level whose choice changes.
        connectionId: One of that level's own connections, or None to clear its choice.
    """

    level: ConnectionLevel
    connectionId: Optional[str]


class AgentNode(TypedDict):
    """
    One node of an agent that needs a connection.

    Attributes:
        nodeId: The node's component id in the ``.pipe``.
        title: Its display title, or its id when none is recorded.
        type: The credential type it declares.
        scopes: What it needs, resolved from its config: scope names and
            targets (a collection's name); a connection must allow each.
        choices: The choices made for it.
        provider: The node's component (``rocketride.postgres``), when the
            server records it: what a Test for the node checks it needs.
    """

    nodeId: str
    title: str
    type: str
    scopes: list[str]
    choices: NodeChoices
    provider: NotRequired[str]


class AgentConnections(TypedDict):
    """
    An agent (a pipeline) with the nodes that need a connection (``agents``).

    Attributes:
        key: The agent's key, as its run reads its choices.
        name: Its display name, or its key when none is recorded.
        nodes: Its credentialed nodes, in pipeline order.
    """

    key: str
    name: str
    nodes: list[AgentNode]
