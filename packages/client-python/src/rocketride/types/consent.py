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
Consent type definitions for the RocketRide Python SDK.

Before a run hands a connection to an agent another organization published, or to a node that is not a platform
node, the connection's owner allows it. A start that needs it is refused with ``TASK_AUTH_REQUIRED`` carrying the
question (``DAPException.consent``); ``client.consent`` answers it. These mirror the TypeScript SDK's
``types/consent.ts``.

Types Defined:
    ConsentReason: Why a refusal's ``missing`` entry asks for consent.
    ConsentSubjectKind: What a question is about.
    ConsentSubject: What a person is asked to allow.
    ConsentUseAnswer: One use as an answer sends it back and a record keeps it.
    ConsentRequested: A request that waits for a level's admins.
    ConsentUse: One use a question lists.
    ConsentQuestion: The question a refusal carries.
    ConsentScope: How far an answer reaches.
    ConsentOwner: Whose connections a record answers for.
    ConsentRecordSubject: What a record is for.
    ConsentRecord: An owner's grant, or a member's request waiting for that level's admins.
    ConsentRefused: A use an answer or a request did not take.
    ConsentAnswerResult: What ``answer`` returns.
    ConsentRequestResult: What ``request`` returns.
    ConsentListing: What ``list`` returns.
"""

from typing import Any, Dict, List, Literal, Optional

# TypedDict comes with NotRequired: on Python 3.10, typing's TypedDict takes typing_extensions' NotRequired as required
from typing_extensions import NotRequired, TypedDict

from .credentials import CredentialScope

#: Why a run asks before it starts: the person may allow the use (``consent_needed``), or only an admin of the
#: connection's level may (``admin_consent_needed``). A refusal's reasons only, never a validation's.
ConsentReason = Literal['consent_needed', 'admin_consent_needed']

#: What a question is about: one pipeline publication (or a pipeline the person sent), or one app as a whole.
ConsentSubjectKind = Literal['pipeline', 'app']

#: How far an answer reaches: this agent, or every agent of its publisher (platform nodes only).
ConsentScope = Literal['subject', 'publisher']


class ConsentSubject(TypedDict):
    """
    What a person is asked to allow.

    Attributes:
        kind: ``pipeline`` or ``app``.
        publisherOrgId: The publishing organization: who the publisher is.
        publisher: The developer id the name is in.
        publisherName: The publishing organization's display name, None when it is not known; a question and a
            record carry it, an answer need not send it.
        name: The registry name (``developerId.pipeId``), the app's id, or a sent pipeline's project id.
        title: The agent's or the app's display name, None when it is not known; a question and a record carry
            it, an answer need not send it.
        version: The version the person meets; None for a pipeline they sent.
    """

    kind: ConsentSubjectKind
    publisherOrgId: str
    publisher: str
    publisherName: NotRequired[Optional[str]]
    name: str
    title: NotRequired[Optional[str]]
    version: Optional[int]


class ConsentUseAnswer(TypedDict):
    """
    One use as an answer or a request sends it back, and as a record keeps it.

    Attributes:
        type: The connection's type.
        name: The connection's name, as the node names it.
        connectionId: The connection's id: the one the name found for the question.
        settings: The node's scoped settings and the values it stores.
        node: The node's id.
        title: The node's title.
        label: The type's display name.
        provider: The node's provider.
        platformNode: Whether the node is a platform node; one that is not receives the key itself.
        nodeVersion: For a node that is not a platform node: the version of its code the node store served; None
            when it serves no row of it.
        nodeSha256: For a node that is not a platform node: the content digest of its code; an answer covers that
            code alone, so another upload asks again. Send it back as the question gave it.
        pipe: For an app: the pipeline file the node is in.
    """

    type: str
    name: str
    connectionId: str
    settings: NotRequired[Dict[str, Any]]
    node: NotRequired[str]
    title: NotRequired[str]
    label: NotRequired[str]
    provider: NotRequired[str]
    platformNode: NotRequired[bool]
    nodeVersion: NotRequired[Optional[int]]
    nodeSha256: NotRequired[str]
    pipe: NotRequired[str]


class ConsentRequested(TypedDict):
    """
    A request that waits for a level's admins to answer a use (``client.consent.request``).

    Attributes:
        at: When it was last asked (ISO 8601); None when the server does not say.
        of: Whose admins it waits for: the connection's level, ``team`` or ``org``.
    """

    at: Optional[str]
    of: CredentialScope


class ConsentUse(ConsentUseAnswer):
    """
    One use a question lists: what the node will use, whose it is, and where the answer stands.

    Attributes:
        level: Whose connection the name found.
        answerable: The person starting the run may allow it (their own, or a level they administer).
        granted: Its owner allowed it already.
        grantedSettings: For a use not allowed that an earlier grant of this agent allowed with other settings: the
            settings granted then, to show against ``settings``.
        requested: For a use not allowed that a member of the level already asked its admins for, and whose answer
            would cover it: that request, so a screen says it waits instead of offering to ask again.
    """

    level: CredentialScope
    answerable: bool
    granted: bool
    grantedSettings: NotRequired[Dict[str, Any]]
    requested: NotRequired[ConsentRequested]


class ConsentQuestion(TypedDict):
    """
    The question a ``TASK_AUTH_REQUIRED`` refusal carries (``DAPException.consent``).

    Attributes:
        subject: What is asked about.
        uses: Every use that needs its owner's consent, granted or not.
    """

    subject: ConsentSubject
    uses: List[ConsentUse]


class ConsentOwner(TypedDict):
    """
    Whose connections a record answers for.

    Attributes:
        kind: ``user``, ``team`` or ``org``.
        id: The person's, team's or organization's id.
        name: How the owner is shown.
    """

    kind: CredentialScope
    id: str
    name: str


class ConsentRecordSubject(TypedDict):
    """
    What a record is for.

    Attributes:
        kind: ``pipeline``, ``app``, or ``publisher`` for a trust of every agent of the publisher.
        publisherOrgId: The publishing organization.
        publisher: The developer id the name is in.
        publisherName: The publishing organization's display name, or None when it is not known.
        name: The pipeline's or app's registry name; empty for a publisher.
        title: The agent's or the app's display name, or None when it is not known.
        version: The version the answer or request was made at, or None.
    """

    kind: Literal['pipeline', 'app', 'publisher']
    publisherOrgId: str
    publisher: str
    publisherName: Optional[str]
    name: str
    title: Optional[str]
    version: Optional[int]


class ConsentRecord(TypedDict):
    """
    One record: an owner's grant, or a member's request waiting for that level's admins.

    Attributes:
        id: The record's id, which ``revoke`` and ``refuse`` take.
        state: ``granted`` or ``waiting``.
        owner: Whose connections it answers for.
        subject: What it is for.
        uses: The uses it holds.
        requestedBy: The member who asked, or None.
        requestedByName: How the member who asked is shown (their display name, else their email), or None.
        answeredBy: The person who granted it, or None while it waits.
        createdAt: When it was first written (ISO 8601).
        updatedAt: When it last changed (ISO 8601).
    """

    id: str
    state: Literal['granted', 'waiting']
    owner: ConsentOwner
    subject: ConsentRecordSubject
    uses: List[ConsentUseAnswer]
    requestedBy: Optional[str]
    requestedByName: NotRequired[Optional[str]]
    answeredBy: Optional[str]
    createdAt: Optional[str]
    updatedAt: Optional[str]


class ConsentRefused(TypedDict):
    """
    A use an answer or a request did not take, named, with why.

    Attributes:
        type: The connection's type.
        name: The connection's name.
        connectionId: The connection's id.
        text: Why, in the server's words.
    """

    type: str
    name: str
    connectionId: str
    text: str


class ConsentAnswerResult(TypedDict):
    """
    What ``answer`` returns.

    Attributes:
        grants: The grants written, one per owner.
        refused: The uses refused.
    """

    grants: List[ConsentRecord]
    refused: List[ConsentRefused]


class ConsentRequestResult(TypedDict):
    """
    What ``request`` returns.

    Attributes:
        requests: The waiting requests written, one per owner.
        refused: The uses refused.
    """

    requests: List[ConsentRecord]
    refused: List[ConsentRefused]


class ConsentRevokeResult(TypedDict):
    """
    What ``revoke`` returns.

    Attributes:
        id: The grant revoked.
        revoked: True.
        ended: How many live runs that rested on the grant the server process that took the revoke ended; the
            other processes end their own. Absent when its runs could not be reached.
    """

    id: str
    revoked: bool
    ended: NotRequired[int]


class ConsentListing(TypedDict):
    """
    What ``list`` returns.

    Attributes:
        grants: The grants the person may revoke, the newest change first.
        requests: The waiting requests they may answer, the newest change first.
    """

    grants: List[ConsentRecord]
    requests: List[ConsentRecord]
