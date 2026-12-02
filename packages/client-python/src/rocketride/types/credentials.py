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

A node that reaches an outside service declares a credential type; each
person picks one keyring credential per node of a pipeline, and the ``.pipe``
names none. These are the shapes the ``rrext_credentials`` command's
subcommands answer with, and they mirror the TypeScript SDK's
``types/credentials.ts``. No shape here ever carries a secret.

Types Defined:
    CredentialScope: Whose credential it is.
    CredentialStatus: Whether a credential can be used now.
    CredentialSummary: A credential as a person may see it.
    CredentialRecord: A credential as the person's credential list shows it.
    NodeCredentialState: One node's credential for the calling person.
    CredentialTestResult: The result of a credential's test.
"""

from typing import Any, Literal, Optional, TypedDict

from typing_extensions import NotRequired

#: Whose credential it is: the person's own, their home team's, or the org's.
CredentialScope = Literal['user', 'team', 'org']

#: Whether a credential can be used now: an OAuth credential may need a new sign-in.
CredentialStatus = Literal['active', 'disabled', 'auth_required']


class CredentialSummary(TypedDict):
    """
    A keyring credential as a person may see it: everything but its fields and secret.

    Attributes:
        id: The keyring row id; picks point at it, so a rename changes nothing.
        scope: Whose credential it is.
        scopeName: The owner's display name (the person, the team or the
            org), or its id when the server has no name for it.
        type: The credential type (a provider of the egress catalog, such as ``qdrant``).
        name: The name its owner gave it.
        origin: The upstream origin it names, or '' when the provider's fixed origin applies.
        status: Whether it can be used now.
    """

    id: str
    scope: CredentialScope
    scopeName: str
    type: str
    name: str
    origin: str
    status: CredentialStatus


class CredentialRecord(CredentialSummary):
    """
    A credential as the credential list shows it: its summary, non-secret fields and whether the person may change it.

    Attributes:
        fields: The non-secret fields, keyed by the field's path.
        scopes: The scopes the credential holds (an OAuth grant's, a key's tier).
        createdAt: When it was added, ISO 8601 in UTC, or None when the keyring does not know.
        updatedAt: When it last changed, ISO 8601 in UTC, or None when the keyring does not know.
        canEdit: Whether the person may change or delete it: their own
            always, their home team's as its team admin, the org's as an org admin.
    """

    fields: dict[str, Any]
    scopes: list[str]
    createdAt: Optional[str]
    updatedAt: Optional[str]
    canEdit: bool


class NodeCredentialState(TypedDict):
    """
    One node's credential for the calling person, as the server resolves it.

    Attributes:
        nodeId: The node's component id in the ``.pipe``.
        type: The credential type the node declares.
        pickId: The credential the person picked for this node, when they
            picked one (``state`` says whether it is usable).
        scopes: The scopes the node asks for, resolved from its config (empty
            until approvals arrive).
        state: ``satisfied`` (picked and usable), ``missing`` (nothing usable
            picked) or ``scope_upgrade`` (picked with scopes beyond the approval).
    """

    nodeId: str
    type: str
    pickId: NotRequired[str]
    scopes: list[str]
    state: Literal['satisfied', 'missing', 'scope_upgrade']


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
    """

    ok: bool
    available: NotRequired[bool]
    message: NotRequired[str]
