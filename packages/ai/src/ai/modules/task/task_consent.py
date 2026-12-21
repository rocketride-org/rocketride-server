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
Consent before a run hands a connection over: when it is needed, what covers a use, and what the refusal says.

A start asks :func:`require_consent` once its nodes' connections are found (``TaskServer._build_spec``). For the
person who starts the run, a use needs its connection owner's consent when:

1. the run is a publication, or an app's packaged pipeline, whose publishing organization is neither the person's
   own nor the platform's (``account.platform_org_id()``): every use of it; or
2. the node that takes the connection is not a platform node (``connection_uses.is_platform_node``), whoever
   published the pipeline, the person included: that use.

A run with no person behind it (a schedule, a webhook, a run-now, and a person's restart of such a run) is judged
against whoever published it: the same uses need consent, and the grant must already exist from each connection's
owner for the run's subject. Nobody is there to answer, so such a run is refused with
:data:`~ai.modules.task.types.ADMIN_CONSENT_NEEDED` entries and no question. A server with no consent store
(``ai.credentials.consent``, the open-source server) never asks.

The publishing organization is read from what the server resolved, never from the request: a publication's
``DeploymentRef.org_id``, and for a run of an app (one sent from the app's client, or the app's own pipe loaded by
reference) the app's publisher as the run's origin records it (``task_origin.sent_from_app``). A pipeline the
person sent is their own organization's.

The subject asked about (:func:`subject_of`) is a pipeline publication (its registry name), an app as a whole (its
id; every use its version records, every pipeline of it), or, for a pipeline the person sent, its project id. A
use is covered (:func:`covered`) by a granted record of the connection's owner (``user``: the person;
``team``: their home team; ``org``: their organization) that lists the same connection type and id, either for
this subject with settings equal or narrower (:func:`_within` says what wider is), or for the whole publisher; a
trust of the publisher never covers a node that is not a platform node, and a grant for such a node covers that node
alone, as the node store knows it (:func:`node_level`): a new upload by the level that owns it keeps the grant, and
the same name served from another level asks again. The connection judged is the one the start found for the node
(``control.credentials``),
never a second lookup. A connection the name now finds that is not the one granted is not covered, so the question
comes again. A
use that an earlier grant of this subject allowed with narrower settings carries those settings (``grantedSettings``,
:func:`granted_before`), so a screen can show what was allowed against what is asked now; one a member already asked
the admins for carries that request (``requested``, :func:`requested_before`).

The refusal is ``TASK_AUTH_REQUIRED`` with ``consent`` and a ``missing`` entry per use not covered, by
:data:`~ai.modules.task.types.CONSENT_NEEDED` (the person may answer it) or
:data:`~ai.modules.task.types.ADMIN_CONSENT_NEEDED`. Who may answer is the rule of who may change the connection
(``CredentialsCommands._credentials_reach``, ``_Reach.may_change``), held for the consent command's own scoped-key
gate. Validation never asks this.

A grant is checked when the run starts; the node's credential fetch checks nothing again. A revoke ends the live runs
that rested on the grant (:func:`rests_on`, ``TaskServer.consent_revoked``) in every server process, so their next
start asks again. The check notes the grants it read and when (:class:`ConsentBasis`), so a revoke that lands
before the run is registered or its restart is put in place refuses it there (``TaskServer._refuse_if_revoked``).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Tuple

from rocketlib import warning

from ai.credentials.consent import (
    APP,
    PIPELINE,
    PUBLISHER,
    WAITING,
    ConsentRecord,
    ConsentSubject,
    consent_backend,
    iso_time,
    subject_key,
    use_key,
)
from ai.credentials.keyring import AccountRef, keyring_backend

from . import connection_uses, task_credentials
from .task_origin import origin_subject, sent_from_app
from .types import ADMIN_CONSENT_NEEDED, CONSENT_NEEDED, TaskError

if TYPE_CHECKING:
    from .task_control import TaskControl

#: The command a key must be able to send to answer a question.
CONSENT_COMMAND = 'rrext_consent'

#: The sentence of each reason, after the connection's name and whose it is.
_SENTENCES = {
    CONSENT_NEEDED: 'has not been allowed for this agent',
    ADMIN_CONSENT_NEEDED: "needs an admin's approval for this agent",
}


# ==== The subject ===============================================================


def _namespace(name: str) -> str:
    """The developer id a registry name or app id is in: its first segment, ``''`` for a name with none."""
    namespace, dot, _ = name.partition('.')
    return namespace if dot else ''


def publication_subject(org_id: str, name: str, version: Optional[int], *, kind: str = PIPELINE) -> ConsentSubject:
    """
    A publication as the subject consent asks about: a pipeline by its registry name, or an app by its id.

    Args:
        org_id: The publishing organization.
        name: The registry name (``developerId.pipeId``) or the app's id.
        version: The version, or None when none is meant.
        kind: :data:`~ai.credentials.consent.PIPELINE` or :data:`~ai.credentials.consent.APP`.

    Returns:
        The subject: its kind, the publisher's org id, its developer id, the name and the version.
    """
    return ConsentSubject(kind=kind, publisher_org_id=org_id, publisher=_namespace(name), name=name, version=version)


def subject_of(control: 'TaskControl') -> ConsentSubject:
    """
    What a run's person would allow, from what the server resolved for the run.

    Args:
        control: The control, its origin or publication set.

    Returns:
        An app (its id, its publisher's org as the server records it, the version it loaded), a publication (its
        registry name, the deployment's org, the version), or a pipeline the person sent (its project id, the
        run's org).
    """
    # A run sent from an app's client, or an app's own pipe: the app as a whole, its publisher the server's record
    origin = sent_from_app(control)
    if origin is not None:
        return origin_subject(origin)
    deployment = control.deployment
    if deployment is not None:
        return publication_subject(deployment.org_id, deployment.project_id, control.version)
    return ConsentSubject(
        kind=PIPELINE,
        publisher_org_id=str(control.orgId or ''),
        publisher=str(control.developer_id or ''),
        name=str(control.project_id or ''),
    )


def subject_answer(
    subject: ConsentSubject, *, publisher_name: Optional[str] = None, title: Optional[str] = None
) -> Dict[str, Any]:
    """
    A subject as a refusal and the consent commands carry it.

    Args:
        subject: The subject.
        publisher_name: The publishing organization's display name (:func:`display_names`), or None when unknown.
        title: The agent's or app's display name, or None when unknown.

    Returns:
        ``{kind, publisherOrgId, publisher, publisherName, name, title, version}``: the ids, and how a person is
        shown each.
    """
    return {
        'kind': subject.kind,
        'publisherOrgId': subject.publisher_org_id,
        'publisher': subject.publisher,
        'publisherName': publisher_name,
        'name': subject.name,
        'title': title,
        'version': subject.version,
    }


#: Subjects named for :func:`display_names`: ``(publisher org id, registry name, version)``
Named = Tuple[str, str, Optional[int]]


def _state_of(entry: Any) -> str:
    """A registry version's review state (``ready`` for one the store serves); ``''`` when it says none."""
    state = entry.get('state') if isinstance(entry, Mapping) else None
    return state if isinstance(state, str) else ''


def _registry_title(entry: Any) -> Optional[str]:
    """A registry version's display name: its manifest's name, else the pipeline's own; None for neither."""
    if not isinstance(entry, Mapping):
        return None
    metadata = entry.get('metadata')
    manifest = metadata.get('manifest') if isinstance(metadata, Mapping) else None
    name = manifest.get('name') if isinstance(manifest, Mapping) else None
    name = name or entry.get('pipelineName')
    return name if isinstance(name, str) and name.strip() else None


async def display_names(
    subjects: Iterable[Named], *, shown_to: Optional[str] = None
) -> Tuple[Dict[str, str], Dict[Tuple[str, str, int], str]]:
    """
    How a person is shown each subject: its publishing organization's name and its own display name.

    The organization's name is its record's (``AccountBase.org_names``); an agent's or an app's is its registry
    version's (its manifest's name), read in one registry read for every subject that names a version. A lookup
    that fails leaves its names out, and is logged by its type only.

    Args:
        subjects: ``(publisher org id, registry name, version)`` of each subject.
        shown_to: The organization of a person who named the subjects themself (a consent command's), or None
            for subjects the server resolved. When given, a version is named only when it is that organization's
            or one the store serves (its review state ``ready``): another organization's private version is not.

    Returns:
        ``({org id: name}, {(org id, registry name, version): title})``, each holding only what was found.
    """
    # Imported here: the account layer imports the task package
    from ai.account import account

    wanted = list(subjects)
    orgs = sorted({org for org, _, _ in wanted if org})
    versions = sorted(
        {(org, name, version) for org, name, version in wanted if org and name and isinstance(version, int)}
    )
    org_names: Dict[str, str] = {}
    titles: Dict[Tuple[str, str, int], str] = {}
    if orgs:
        try:
            org_names = dict(await account.org_names(orgs))
        except Exception as exc:  # noqa: BLE001 - the ids still name the publisher
            warning(f'The publishers of consents were not named: {type(exc).__name__}')
    if versions:
        try:
            entries = await account.deployments_version_entries(versions)
        except Exception as exc:  # noqa: BLE001 - the ids still name the agent
            warning(f'The agents of consents were not named: {type(exc).__name__}')
            entries = {}
        for key, entry in (entries or {}).items():
            if shown_to is not None and tuple(key)[0] != shown_to and _state_of(entry) != 'ready':
                continue
            title = _registry_title(entry)
            if title is not None:
                titles[tuple(key)] = title
    return org_names, titles


# ==== What a run uses ===========================================================


async def recorded_app_uses(ref: Any) -> Optional[List[Dict[str, Any]]]:
    """
    What an app version records it uses, every pipeline of it (``connection_uses.app_uses``), or None.

    Args:
        ref: The app pipe the run loaded (``AppPipeRef``).

    Returns:
        The recorded entries, each with its ``pipe``; None when the version records nothing or cannot be read.
    """
    # Imported here: the account layer imports the task package
    from ai.account.app_deploy import registry_entry_of

    entry = await registry_entry_of(ref.org_id, ref.app_id, ref.version)
    return connection_uses.recorded_uses(entry)


def node_level(row: Any) -> str:
    """
    Which node a use of a node that is not a platform node is, beside its provider: the level of the node store
    that serves it.

    The rule of consent for such a node: a node is its provider (its id, ``<developerId>.<name>``) and the level
    whose publish row serves it (``node_deploy._node_of_row``'s ``audience``: ``=user/<uid>``, ``=team/<tid>``,
    ``=org/<oid>``, or ``@public`` for the organization that owns the id's namespace). Its code is not part of it.
    So a grant keeps covering every new upload of the node by the level that owns it, and nobody is asked again;
    a member's own copy served from their personal level under the same name is another node, and so is one of
    another team or another organization, and each asks. A node the store serves no row of (one the engine has
    from its own sources) is ``''``.

    Args:
        row: The node store's row of the node (``node_store.resolve_kinds``), or None for none.

    Returns:
        The level, or ``''``.
    """
    level = row.get('audience') if isinstance(row, Mapping) else None
    return level if isinstance(level, str) else ''


async def node_levels(account_info: Any, providers: Iterable[str]) -> Dict[str, str]:
    """
    The level that serves each node to a person (:func:`node_level`), read from the node store as their run reads it.

    Args:
        account_info: The person whose levels serve the nodes.
        providers: The nodes' providers.

    Returns:
        provider (lower case) -> its level; a node the store does not serve is left out. Empty when the store
        cannot be read (logged by the error's type), so the uses name no level and a grant covers none of them.
    """
    # Imported here: the node store reads the account, which imports the task package
    from . import node_store

    named = sorted({str(provider) for provider in providers if provider})
    if not named:
        return {}
    try:
        published, seeded = await node_store.resolve_kinds(
            account_info, {'components': [{'id': provider, 'provider': provider} for provider in named]}, strict=False
        )
    except Exception as exc:  # noqa: BLE001 - the uses then name no level, so a grant covers none of them
        warning(f'The nodes a consent names were not read: {type(exc).__name__}')
        return {}
    return {str(name).lower(): node_level(row) for name, row in {**seeded, **published}.items()}


def _identified(control: 'TaskControl', uses: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    The uses, each whose node is not a platform node carrying which node it is (``nodeLevel``, :func:`node_level`).

    Read from the node versions the start resolved (``TaskControl.nodes`` and ``platform_nodes``, the node store's
    rows). A node the start resolved no row of (one the engine has from its own sources, or one only another
    pipeline of the run's app names) is ``''``.

    Args:
        control: The control, its nodes resolved.
        uses: The uses.

    Returns:
        New entries, in order.
    """
    served = {str(name).lower(): row for name, row in {**control.platform_nodes, **control.nodes}.items()}
    return [
        dict(use)
        if use.get('platformNode')
        else {**use, 'nodeLevel': node_level(served.get(str(use.get('provider') or '').lower()))}
        for use in uses
    ]


async def _described_uses(control: 'TaskControl') -> List[Dict[str, Any]]:
    """
    Each use a run's subject makes (``connection_uses.uses_of``): an app's every recorded use, else the run's own.

    Args:
        control: The control.

    Returns:
        The entries, each naming its connection; an app's each with its ``pipe``; each whose node is not a
        platform node with which node it is (:func:`_identified`).
    """
    ref = control.by_reference
    if ref is not None:
        recorded = await recorded_app_uses(ref)
        if recorded is not None:
            return _identified(control, [dict(entry) for entry in recorded if isinstance(entry, Mapping)])
        return _identified(
            control, [{**entry, 'pipe': ref.path} for entry in connection_uses.uses_of(control.pipeline)]
        )
    return _identified(control, connection_uses.uses_of(control.pipeline))


def _outside(control: 'TaskControl', subject: ConsentSubject) -> bool:
    """Whether a run is of an agent or app from outside: published by neither the run's organization nor the platform."""
    # Imported here: the account layer imports the task package
    from ai.account import account

    published = subject.kind == APP or control.deployment is not None
    return published and subject.publisher_org_id not in (str(control.orgId or ''), account.platform_org_id())


def _needs(use: Mapping[str, Any], outside: bool) -> bool:
    """Whether a use needs its owner's consent: every use of an outside subject, and a node that is not a platform node."""
    return isinstance(use.get('name'), str) and bool(use.get('name')) and (outside or not use.get('platformNode'))


async def _found(
    uses: Sequence[Dict[str, Any]], *, org_id: str, levels: task_credentials.Levels
) -> List[Tuple[Dict[str, Any], AccountRef]]:
    """
    The connection each use's name finds on the run's levels now (``KeyringBackend.named``): for a use the run's
    start found no connection for, such as one of another pipeline of the run's app (:func:`_run_connections`).

    A use whose name finds no active connection of its type is left out: its own node's start refuses it.

    Args:
        uses: The uses.
        org_id: The run's organization.
        levels: The run's levels.

    Returns:
        ``(use, connection)`` for each use found, in order.
    """
    backend = keyring_backend()
    if backend is None or not org_id or not levels:
        return []
    found: Dict[Tuple[str, str], Optional[AccountRef]] = {}
    pairs: List[Tuple[Dict[str, Any], AccountRef]] = []
    for use in uses:
        key = (str(use.get('type')), str(use.get('name')))
        if key not in found:
            found[key] = await asyncio.to_thread(
                backend.named, org_id=org_id, levels=list(levels), provider=key[0], name=key[1]
            )
        account = found[key]
        if account is not None and account.provider == key[0] and account.status == 'active':
            pairs.append((use, account))
    return pairs


# ==== What covers a use =========================================================


def _within(asked: Mapping[str, Any], granted: Mapping[str, Any]) -> bool:
    """
    Whether a use's settings are equal to or narrower than a grant's: every value it stores, the grant held.

    A value is compared as it is stored: one value (a choice, a text, a number) must be among the granted values,
    and each member of a list must be. So a different value, a value added to a list, and a number other than the
    granted one (no range is compared) are wider. A setting the node stores that the grant was not given for is
    wider, and so is a granted setting the node now leaves to its default: the default is not known to be among the
    granted values.

    Args:
        asked: The settings the node stores, by setting.
        granted: The settings the grant was given for.

    Returns:
        True when the node stores exactly the settings that were granted, and each of its values is among the
        granted ones.
    """
    if any(setting not in asked for setting in granted):
        return False
    for setting, value in asked.items():
        if setting not in granted:
            return False
        held = granted[setting]
        allowed = list(held) if isinstance(held, (list, tuple)) else [held]
        values = list(value) if isinstance(value, (list, tuple)) else [value]
        if any(member not in allowed for member in values):
            return False
    return True


def _same_node(use: Mapping[str, Any], granted: Mapping[str, Any]) -> bool:
    """Whether a grant names the node of a use that is not a platform node: its provider and level (:func:`node_level`)."""
    return not granted.get('platformNode') and use_key(granted)[2:] == use_key(use)[2:]


def covered(
    use: Mapping[str, Any], owner: Tuple[str, str], subject: ConsentSubject, records: Iterable[ConsentRecord]
) -> bool:
    """
    Whether a granted record of the connection's owner covers a use.

    Args:
        use: The use: its type, connection id, settings, provider and whether its node is a platform node.
        owner: ``(kind, id)`` of the connection's owner.
        subject: What the run is.
        records: The owner's granted records for the subject and its publisher (``ConsentBackend.covering``).

    Returns:
        True for a record of that owner, for the subject or (a platform node's use only) its publisher, listing
        the same type and connection id, and for this subject's grant settings equal or wider and, for a node
        that is not a platform node, the same node (:func:`_same_node`).
    """
    platform = bool(use.get('platformNode'))
    for record in records:
        if (record.owner_kind, record.owner_id) != owner or record.state != 'granted':
            continue
        if record.publisher_org_id != subject.publisher_org_id:
            continue
        own = (record.subject_kind, record.subject_name) == (subject.kind, subject.name)
        if not own and not (record.subject_kind == PUBLISHER and platform):
            continue
        for granted in record.grants:
            if (granted.get('type'), granted.get('connectionId')) != (use.get('type'), use.get('connectionId')):
                continue
            if not platform and not _same_node(use, granted):
                continue
            if own and not _within(use.get('settings') or {}, granted.get('settings') or {}):
                continue
            return True
    return False


def granted_before(
    use: Mapping[str, Any], owner: Tuple[str, str], subject: ConsentSubject, records: Iterable[ConsentRecord]
) -> Optional[Dict[str, Any]]:
    """
    The settings an earlier grant of this subject gave a use that now asks for more: what a screen shows as before.

    A grant of the connection's owner for this subject (a publisher's trust holds no settings), naming the same type
    and connection id and, for a node that is not a platform node, the same node, whose settings do
    not cover the use's (:func:`covered` refuses it for that reason alone).

    Args:
        use: The use: its type, connection id, settings, provider and whether its node is a platform node.
        owner: ``(kind, id)`` of the connection's owner.
        subject: What the run is.
        records: The owner's granted records for the subject and its publisher (``ConsentBackend.covering``).

    Returns:
        A copy of the settings granted then; None when no grant of this subject names the use's connection.
    """
    platform = bool(use.get('platformNode'))
    for record in records:
        if (record.owner_kind, record.owner_id) != owner or record.state != 'granted':
            continue
        if record.publisher_org_id != subject.publisher_org_id:
            continue
        if (record.subject_kind, record.subject_name) != (subject.kind, subject.name):
            continue
        for granted in record.grants:
            if (granted.get('type'), granted.get('connectionId')) != (use.get('type'), use.get('connectionId')):
                continue
            if not platform and not _same_node(use, granted):
                continue
            return dict(granted.get('settings') or {})
    return None


def requested_before(
    use: Mapping[str, Any], owner: Tuple[str, str], subject: ConsentSubject, records: Iterable[ConsentRecord]
) -> Optional[Dict[str, Any]]:
    """
    The request that waits for a use: one its owner's admins have not answered yet, whoever of the level asked.

    A waiting record of the connection's owner for this subject holding the same use (``use_key``: the type, the
    connection id and, for a node that is not a platform node, which node it is), whose settings take the use's:
    an admin's answer to it would cover the use. A use that asks for more than the request did is not waited for.

    Args:
        use: The use: its type, connection id, settings, provider and whether its node is a platform node.
        owner: ``(kind, id)`` of the connection's owner.
        subject: What the run is.
        records: The owner's records, waiting ones among them (``ConsentBackend.listing``).

    Returns:
        ``{at, of}``: when it was last asked (ISO 8601, None when the store does not say) and whose admins it waits
        for (the owner's level: ``team`` or ``org``); None when no request waits for the use.
    """
    for record in records:
        if (record.owner_kind, record.owner_id) != owner or record.state != WAITING:
            continue
        if record.publisher_org_id != subject.publisher_org_id:
            continue
        if (record.subject_kind, record.subject_name) != (subject.kind, subject.name):
            continue
        for asked in record.grants:
            if use_key(asked) == use_key(use) and _within(use.get('settings') or {}, asked.get('settings') or {}):
                return {'at': iso_time(record.updated_at), 'of': record.owner_kind}
    return None


async def _granted(
    backend: Any, org_id: str, owners: Sequence[Tuple[str, str]], subject: ConsentSubject
) -> List[ConsentRecord]:
    """The owners' granted records for a subject and its publisher (``ConsentBackend.covering``), read off the loop."""
    return list(
        await asyncio.to_thread(
            backend.covering,
            org_id=org_id,
            owners=list(owners),
            publisher_org_id=subject.publisher_org_id,
            subject_kind=subject.kind,
            subject_name=subject.name,
        )
    )


async def already_granted(
    pairs: Sequence[Tuple[Mapping[str, Any], AccountRef]],
    *,
    subject: ConsentSubject,
    org_id: str,
    levels: task_credentials.Levels,
    account_info: Any,
) -> List[bool]:
    """
    Whether a grant that exists now covers each use of a publication, judged as a run's start judges it.

    Each use is described as the start describes it (its connection's id, and which node it is as the publisher's
    levels serve it: :func:`node_levels`) and judged by :func:`covered` against the same records the start reads.

    Args:
        pairs: ``(use, connection)``: each use whose node is not a platform node, and the connection its name finds
            at the publication's levels.
        subject: What the publication's runs are.
        org_id: The publishing organization.
        levels: The publication's levels, each ``(kind, owner id)``.
        account_info: The publisher, whose levels serve the nodes.

    Returns:
        One flag per pair, in order; all False on a server with no consent store.
    """
    backend = consent_backend()
    if backend is None or not pairs:
        return [False] * len(pairs)
    owners_of = dict(levels)
    served = await node_levels(account_info, [str(use.get('provider') or '') for use, _ in pairs])
    judged: List[Tuple[Dict[str, Any], Tuple[str, str]]] = []
    for use, account_ref in pairs:
        level = served.get(str(use.get('provider') or '').lower(), '')
        described = {**use, 'connectionId': account_ref.row_id, 'nodeLevel': level}
        judged.append((described, (account_ref.scope, owners_of.get(account_ref.scope, ''))))
    records = await _granted(backend, org_id, sorted({owner for _, owner in judged}), subject)
    return [covered(described, owner, subject, records) for described, owner in judged]


async def _waiting(org_id: str, owners: Iterable[Tuple[str, str]]) -> List[ConsentRecord]:
    """
    The records of some owners (``ConsentBackend.listing``) the waiting requests are read from; none for none.

    A store that cannot be read leaves the question without them, logged by the error's type.
    """
    backend = consent_backend()
    owners = sorted(set(owners))
    if backend is None or not owners:
        return []
    try:
        return list(await asyncio.to_thread(backend.listing, org_id=org_id, owners=owners))
    except Exception as exc:  # noqa: BLE001 - the question still goes, without saying a request waits
        warning(f'Whether a request waits for an admin was not read: {type(exc).__name__}')
        return []


# ==== Who may answer ============================================================


async def answerer_reach(told: Any) -> Any:
    """
    The levels a person may answer for: the levels whose connections they may change (``_Reach``), or None.

    The credentials commands' own reach, read from the person's session (``CredentialsCommands._credentials_caller``
    and ``_credentials_reach``): their own; a team's or the organization's only as its admin, a delegated token or a
    key pinned elsewhere answering for none of those. A key whose endpoints scope may not send the consent command
    answers for nothing.

    Args:
        told: The person's session (``AccountInfo``).

    Returns:
        Their reach, or None when it cannot be read.
    """
    # Imported here: cmd_credentials (and task_conn through it) imports the task package
    from .commands.cmd_credentials import CredentialsCommands
    from .task_conn import scoped_key_commands

    allowed = scoped_key_commands(told)
    if allowed is not None and CONSENT_COMMAND not in allowed:
        return None

    class _Session:
        """The person's session as ``rrext_credentials`` reads a connection's, with its own methods."""

        _credentials_caller = CredentialsCommands._credentials_caller
        _credentials_acts_for = CredentialsCommands._credentials_acts_for
        _credentials_reach = CredentialsCommands._credentials_reach

        def __init__(self, info: Any) -> None:
            self._account_info = info

    session = _Session(told)
    try:
        return await session._credentials_reach(session._credentials_caller())
    except PermissionError:
        return None
    except Exception as exc:
        # The type only; the person then answers for nothing, which is the safe side
        warning(f'Who may answer for a connection was not read: {type(exc).__name__}')
        return None


# ==== The check =================================================================


def use_answer(
    use: Mapping[str, Any],
    account: AccountRef,
    *,
    answerable: bool,
    granted: bool,
    granted_settings: Optional[Mapping[str, Any]] = None,
    requested: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """
    One use as a refusal's ``consent`` lists it.

    Args:
        use: The use (``connection_uses.uses_of``'s entry).
        account: The connection its name found.
        answerable: The person starting the run may allow it.
        granted: Its owner allowed it.
        granted_settings: For a use not allowed that an earlier grant of the subject allowed with other settings,
            those settings (:func:`granted_before`); None for any other.
        requested: For a use not allowed that a request waits for, ``{at, of}`` (:func:`requested_before`); None
            for any other.

    Returns:
        ``{node, title, provider, type, label, name, level, connectionId, settings, platformNode, nodeLevel?,
        pipe?, answerable, granted, grantedSettings?, requested?}``: ``nodeLevel`` for a node that is not a
        platform node (:func:`_identified`).
    """
    answer: Dict[str, Any] = {
        'node': use.get('node'),
        'title': use.get('title'),
        'provider': use.get('provider'),
        'type': use.get('type'),
        'label': use.get('label'),
        'name': use.get('name'),
        'level': account.scope,
        'connectionId': account.row_id,
        'settings': dict(use.get('settings') or {}),
        'platformNode': bool(use.get('platformNode')),
    }
    if 'nodeLevel' in use:
        answer['nodeLevel'] = use['nodeLevel']
    if use.get('pipe') is not None:
        answer['pipe'] = use['pipe']
    answer['answerable'] = answerable
    answer['granted'] = granted
    if granted_settings is not None:
        answer['grantedSettings'] = dict(granted_settings)
    if requested is not None:
        answer['requested'] = dict(requested)
    return answer


def missing_entry(use: Mapping[str, Any], reason: str) -> Dict[str, Any]:
    """
    The ``missing`` entry of a use not allowed: its node, type, connection name, level, reason and sentence.

    Args:
        use: The use as the refusal lists it (:func:`use_answer`).
        reason: :data:`CONSENT_NEEDED` or :data:`ADMIN_CONSENT_NEEDED`.

    Returns:
        ``{node, title, type, label, name, reason, level, text, pipe?}``.
    """
    whose = task_credentials._WHOSE.get(str(use.get('level') or ''), 'whose it is not said')
    entry: Dict[str, Any] = {
        'node': use.get('node'),
        'title': use.get('title'),
        'type': use.get('type'),
        'label': use.get('label'),
        'name': use.get('name'),
        'reason': reason,
        'level': use.get('level'),
        'text': f'{use.get("name")} ({whose}) {_SENTENCES[reason]}',
    }
    if use.get('pipe') is not None:
        entry['pipe'] = use['pipe']
    return entry


async def require_consent(control: 'TaskControl', told: Any = None) -> None:
    """
    Refuse a run whose connections their owners have not allowed for it (module docstring).

    Asked once per start and restart, after the nodes' connections are found (``resolve_credentials``). A run that
    passes carries what it rested on (``control.consent_basis``, :class:`ConsentBasis`).

    Args:
        control: The control, its identity, pipeline and publication set, its credentials resolved.
        told: The person starting the run (``AccountInfo``); None for a run with no person. A run with no person
            (``control.caller_id`` empty) is judged with no person whoever restarts it.

    Raises:
        TaskError: TASK_AUTH_REQUIRED with ``consent`` ``{subject, uses}`` (each use the subject needs consent for,
            with ``answerable`` and ``granted``, and ``grantedSettings`` and ``requested`` where they apply) and a
            ``missing`` entry per use not granted; to a person other than the run's own, and for a run with no
            person, the ``missing`` entries alone.
    """
    # Step 1: a server with no consent store, and a run with no connection, never ask
    control.consent_basis = None
    backend = consent_backend()
    if backend is None or not control.credentials:
        return
    person = told if control.caller_id else None

    # Step 2: which uses need consent: every one of an outside subject, and a node that is not a platform node
    subject = subject_of(control)
    org_id = str(control.orgId or '')
    outside = _outside(control, subject)
    uses = [use for use in await _described_uses(control) if _needs(use, outside)]
    if not uses:
        return

    # Step 3: the connection each one is on: the one the start found for it (never a second lookup), and its owner
    levels = await task_credentials.run_levels(control)
    owners_of = dict(levels)
    found = await _run_connections(control, uses, org_id=org_id, levels=levels)
    if not found:
        return
    owners = sorted({(account_ref.scope, owners_of.get(account_ref.scope, '')) for _, account_ref in found})

    # Step 4: what the owners granted for the subject and its publisher, and when it was read: a revoke after that
    # moment refuses the run at its registration (ConsentBasis)
    read_at = time.monotonic()
    records = await _granted(backend, org_id, owners, subject)

    # Step 5: each use, covered or not. Only the run's own person is asked, and never about a publisher the server
    # cannot name: an answer could not be written for it
    own = (
        person is not None
        and bool(subject.publisher_org_id)
        and str(getattr(person, 'userId', '') or '') == str(control.userId or '')
        and task_credentials._org_of(person) == org_id
    )
    judged: List[Tuple[Dict[str, Any], AccountRef, Tuple[str, str], Dict[str, Any], bool]] = []
    for use, account_ref in found:
        owner = (account_ref.scope, owners_of.get(account_ref.scope, ''))
        described = {**use, 'connectionId': account_ref.row_id}
        judged.append((use, account_ref, owner, described, covered(described, owner, subject, records)))

    # Step 6: for the run's own person, who may answer each use, and the requests that wait for a team's or the
    # organization's admins, read only when a use is not covered
    reach = await answerer_reach(person) if own else None
    asked_of = {owner for _, _, owner, _, allowed in judged if not allowed and owner[0] != 'user'}
    waiting = await _waiting(org_id, asked_of) if own else []
    listed: List[Dict[str, Any]] = []
    for use, account_ref, owner, described, allowed in judged:
        listed.append(
            use_answer(
                use,
                account_ref,
                answerable=reach is not None and reach.may_change(*owner),
                granted=allowed,
                granted_settings=None if allowed else granted_before(described, owner, subject, records),
                requested=None if allowed else requested_before(described, owner, subject, waiting),
            )
        )
    missing = [
        missing_entry(use, CONSENT_NEEDED if use['answerable'] else ADMIN_CONSENT_NEEDED)
        for use in listed
        if not use['granted']
    ]
    if not missing:
        control.consent_basis = ConsentBasis.of(org_id, owners, subject, read_at)
        return

    # Step 7: one refusal naming every use not allowed; the question itself only to the run's own person
    nodes = ', '.join(task_credentials.node_refusal(entry) for entry in missing)
    fields: Dict[str, Any] = {'missing': missing}
    if own:
        # How the person is shown who asks: the publisher's organization and the agent or app by their names. A
        # pipeline's own name stands in for a version the registry does not name
        org_names, titles = await display_names([(subject.publisher_org_id, subject.name, subject.version)])
        title = titles.get((subject.publisher_org_id, subject.name, subject.version))
        if title is None and subject.kind == PIPELINE:
            name = (control.pipeline or {}).get('name')
            title = name if isinstance(name, str) and name.strip() else None
        named = subject_answer(subject, publisher_name=org_names.get(subject.publisher_org_id), title=title)
        fields['consent'] = {'subject': named, 'uses': listed}
    raise TaskError(TaskError.AUTH_REQUIRED, f'The agent needs consent to use {nodes}', **fields)


# ==== A revoke ==================================================================


@dataclass(frozen=True)
class Revoked:
    """
    A grant that was revoked: whose it was, in which organization, for which subject of which publisher.

    What a revoke tells every server process (``TaskServer.consent_revoked``); the server bus carries exactly these
    fields, never a use or a name.

    Attributes:
        org_id: The organization the owner is in.
        owner_kind: ``user``, ``team`` or ``org``.
        owner_id: The owner's id.
        publisher_org_id: The publishing organization the grant was for.
        subject_key: The key of what it was for (``consent.subject_key``): one agent or app, or, for a trust, the
            publisher.
    """

    org_id: str
    owner_kind: str
    owner_id: str
    publisher_org_id: str
    subject_key: str

    @classmethod
    def of(cls, record: ConsentRecord) -> 'Revoked':
        """
        What a granted record was, once it is revoked.

        Args:
            record: The record, as the store answered it before the revoke.

        Returns:
            Its owner, organization, publisher and subject key.
        """
        return cls(
            org_id=record.org_id,
            owner_kind=record.owner_kind,
            owner_id=record.owner_id,
            publisher_org_id=record.publisher_org_id,
            subject_key=subject_key(record.subject_kind, record.subject_name),
        )


@dataclass(frozen=True)
class ConsentBasis:
    """
    What a run's start rested on when its consent check passed: the grants it read, and when it read them.

    A revoke of one of these grants that lands after ``read_at`` and before the run is registered (or its restart
    is put in place) finds no control to end; the registration reads this and refuses the run instead
    (``TaskServer._refuse_if_revoked``), with no await and nothing read per request.

    Attributes:
        read_at: Monotonic time just before the grants were read.
        grants: Each grant that could have covered a use: every owner the run's uses are on, for the run's subject
            and for its publisher, as a revoke names it (:class:`Revoked`).
    """

    read_at: float
    grants: FrozenSet[Revoked]

    @classmethod
    def of(
        cls, org_id: str, owners: Iterable[Tuple[str, str]], subject: ConsentSubject, read_at: float
    ) -> 'ConsentBasis':
        """
        The basis of a check that read the owners' grants for a subject at ``read_at``.

        Args:
            org_id: The run's organization.
            owners: ``(kind, id)`` of each owner whose grants were read.
            subject: The run's subject.
            read_at: When they were read.

        Returns:
            The basis.
        """
        keys = (subject_key(subject.kind, subject.name), subject_key(PUBLISHER, ''))
        return cls(
            read_at=read_at,
            grants=frozenset(
                Revoked(org_id, kind, owner, subject.publisher_org_id, key) for kind, owner in owners for key in keys
            ),
        )


async def _run_connections(
    control: 'TaskControl', uses: Sequence[Dict[str, Any]], *, org_id: str, levels: task_credentials.Levels
) -> List[Tuple[Dict[str, Any], AccountRef]]:
    """
    The connection each use of a run is on: the one its start found for a node of the run's own pipeline, else
    the one the use's name finds now (another pipeline of its app, which the start asked about the same way).

    Args:
        control: The control, its credentials resolved.
        uses: The uses.
        org_id: The run's organization.
        levels: The run's levels.

    Returns:
        ``(use, connection)`` for each use on a connection.
    """
    ref = control.by_reference
    own_pipe = ref.path if ref is not None else None
    held = control.credentials or {}
    pairs: List[Tuple[Dict[str, Any], AccountRef]] = []
    rest: List[Dict[str, Any]] = []
    for use in uses:
        credential = held.get(str(use.get('node'))) if use.get('pipe') in (None, own_pipe) else None
        account_ref = getattr(credential, 'account', None)
        if account_ref is not None and account_ref.provider == use.get('type'):
            pairs.append((use, account_ref))
        else:
            rest.append(use)
    return pairs + await _found(rest, org_id=org_id, levels=levels)


def _undescribed(control: 'TaskControl', uses: Sequence[Dict[str, Any]], level: str) -> bool:
    """
    Whether a live run holds a connection of a level that none of its described uses names.

    Such a connection's use cannot be judged again (what its node declares is no longer read), and so cannot be
    left out of a revoke either. A held connection with no row recorded counts the same.

    Args:
        control: The live control, its credentials resolved.
        uses: The run's uses (:func:`_described_uses`).
        level: The kind of the grant's owner (``user``, ``team`` or ``org``).

    Returns:
        True when the run holds such a connection.
    """
    ref = control.by_reference
    own_pipe = ref.path if ref is not None else None
    described = {str(use.get('node')) for use in uses if use.get('pipe') in (None, own_pipe)}
    for node, credential in (control.credentials or {}).items():
        account_ref = getattr(credential, 'account', None)
        if account_ref is None or (account_ref.scope == level and node not in described):
            return True
    return False


async def rests_on(control: 'TaskControl', revoked: Revoked) -> bool:
    """
    Whether a live run rested on a revoked grant: a use its start asked about, now covered by nothing.

    The run is one in the grant's organization, a person's or one with no person, of the grant's subject (for a
    trust: of any agent of its publisher). Among the uses its start asks consent for
    (:func:`require_consent`), those on a connection of the grant's owner, the connection the run holds, are checked
    against the granted records that owner holds now: one no record covers (:func:`covered`) is what the run rested
    on. A use another grant still covers (a grant for the agent beside a revoked trust, or the reverse) leaves the run
    running. A person who overrides a team's name with their own connection runs on their own grant, which a revoke
    of the team's does not reach.

    The uses are read with the run's own nodes served (``TaskControl.own_nodes``): a node the rail serves is known
    only to the request that resolved it, and a revoke is another request. A connection of the owner the run holds
    that no use describes (:func:`_undescribed`) cannot be judged, so the run is taken as resting on the grant.

    Args:
        control: A live control.
        revoked: The grant revoked.

    Returns:
        True when the run rests on it, or holds a connection of the grant's owner that cannot be judged.

    Raises:
        Exception: The consent store or the registry could not be read; the caller decides.
    """
    backend = consent_backend()
    org_id = str(control.orgId or '')
    if backend is None or not control.credentials or org_id != revoked.org_id:
        return False

    # Step 1: the run is the grant's subject, or an agent of the trusted publisher
    subject = subject_of(control)
    if subject.publisher_org_id != revoked.publisher_org_id:
        return False
    if revoked.subject_key not in (subject_key(subject.kind, subject.name), subject_key(PUBLISHER, '')):
        return False

    # Step 2: the uses its start asks consent for, while the grant's owner is one of the run's levels, read with the
    # run's own nodes; a connection of the owner's level the run holds that no use describes ends the run
    owner = (revoked.owner_kind, revoked.owner_id)
    levels = await task_credentials.run_levels(control)
    if dict(levels).get(owner[0]) != owner[1]:
        return False
    with control.own_nodes():
        described = await _described_uses(control)
    if _undescribed(control, described, owner[0]):
        return True
    uses = [use for use in described if _needs(use, _outside(control, subject))]
    if not uses:
        return False

    # Step 3: those on a connection of the grant's owner, each against what that owner grants now
    owned = [
        (use, account_ref)
        for use, account_ref in await _run_connections(control, uses, org_id=org_id, levels=levels)
        if account_ref.scope == owner[0]
    ]
    if not owned:
        return False
    records = await asyncio.to_thread(
        backend.covering,
        org_id=org_id,
        owners=[owner],
        publisher_org_id=subject.publisher_org_id,
        subject_kind=subject.kind,
        subject_name=subject.name,
    )
    return any(not covered({**use, 'connectionId': ref.row_id}, owner, subject, records) for use, ref in owned)
