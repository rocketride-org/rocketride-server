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
What a version uses: the connections its pipelines name, read from the pipelines themselves.

When a pipeline version is added or an app version is deployed, the server reads every pipeline it holds and
records, in the version's metadata under :data:`USES_KEY`, one entry per node that takes a connection
(:func:`uses_of`). The author never declares it and a client never sets it: the server writes it when the version
is created and never again. A version created before the record existed has none, and every reader takes a
missing record as "not recorded", never as "uses nothing" (:func:`recorded_uses`).

A node takes a connection when its service declares one and the declaration applies to its config: the start's own
decision (``task_credentials.node_credential``). A packaged or published pipeline in which such a node names no
connection is refused (:func:`unnamed_problems`), naming the node.

Publishing to a level warns of the connections nobody there has (:func:`unavailable_at`): each recorded use whose
type and name no connection provides at that level or above it (:func:`publication_levels`), with the reason the
start would give, and each one whose node is not a platform node that no grant of its connection's owner covers
yet, which a run with no person uses only once that owner allowed it. It never blocks. The same answer is read before a publish (:func:`audience_uses`).
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from rocketlib import warning

from ai.account.audience import parse_audience
from ai.account.roots import KIND_ORG, KIND_PUBLIC, KIND_TEAM, KIND_USER
from ai.common import node_config
from ai.credentials.consent import ConsentSubject, consent_backend
from ai.credentials.keyring import clean_name, is_internal_type, keyring_backend, name_key

from . import task_credentials
from .connection_scopes import typed_field
from .pipeline import without_notes
from .types import ADMIN_CONSENT_NEEDED, TaskError

#: The key of a version's metadata that holds what it uses; the server writes it, a client never does.
USES_KEY = 'uses'

#: The levels a lookup reads, in order: each ``(kind, owner id)``.
Levels = Tuple[Tuple[str, str], ...]


def is_platform_node(provider: str) -> bool:
    """
    Whether a node is one the platform ships: its provider's namespace is the platform's, which the node store
    serves to everyone.

    Args:
        provider: The component's provider, ``<namespace>.<name>``.

    Returns:
        True for a provider in ``node_deploy.PLATFORM_NAMESPACE``, written as it is.
    """
    # Imported here: the account layer imports the task package
    from ai.account.node_deploy import PLATFORM_NAMESPACE

    return provider.partition('.')[0] == PLATFORM_NAMESPACE


def _scoped_settings(decl: Any) -> List[str]:
    """
    The root settings of a node whose values its connection may narrow, in declaration order.

    Read from the declaration ``task_credentials.node_credential`` returns: each scope that names a setting (its
    ``field``).

    Args:
        decl: The node's declaration.

    Returns:
        The setting names, each once.
    """
    fields: List[str] = []
    for scope in decl.scopes:
        field = getattr(scope, 'field', None)
        if isinstance(field, str) and field and field not in fields:
            fields.append(field)
    return fields


def _name_of(node_id: str, stored: Mapping[str, Any]) -> Optional[str]:
    """The connection name a node's config gives, as the start reads it; None for none or one that is not text."""
    try:
        return task_credentials.connection_name(node_id, stored)
    except Exception:
        return None


def _connected(pipeline: Any) -> Iterable[Tuple[Mapping[str, Any], str, str, Mapping[str, Any], Any]]:
    """
    Each node of a pipeline that takes a connection: ``(component, id, provider, stored config, declaration)``.

    The start's own decision (``task_credentials.node_credential``): the service declares a credential and the
    declaration applies to the node's config. A note, a component that is not a node, and one whose declaration
    cannot be read are passed over: the start refuses the last in its own words.

    Args:
        pipeline: The flat pipeline (``components``).

    Yields:
        One tuple per such node, in the pipeline's order.
    """
    pipeline = without_notes(pipeline) if isinstance(pipeline, dict) else {}
    components = pipeline.get('components')
    for component in components if isinstance(components, list) else []:
        if not isinstance(component, Mapping):
            continue
        node_id, provider = component.get('id'), component.get('provider')
        if not isinstance(node_id, str) or not node_id or not isinstance(provider, str) or not provider:
            continue
        stored = component.get('config')
        if stored is not None and not isinstance(stored, Mapping):
            continue
        stored = stored or {}
        try:
            decl = task_credentials.node_credential(provider, stored)
        except ValueError:
            continue
        if decl is not None:
            yield component, node_id, provider, stored, decl


def _stored_settings(decl: Any, provider: str, stored: Mapping[str, Any]) -> Dict[str, Any]:
    """
    Each setting a node's connection may narrow that its config holds, with the value the node uses.

    A choice whose branch takes a typed value (the Custom model) is the id typed there, as the start checks it
    (``connection_scopes.typed_field``), never the choice's own word.

    Args:
        decl: The node's declaration.
        provider: The node's provider, for its schema.
        stored: The node's config as the pipeline stores it.

    Returns:
        The settings, by name.
    """
    schema = node_config.node_schema(provider)
    settings: Dict[str, Any] = {}
    for field in _scoped_settings(decl):
        if field not in stored:
            continue
        typed = typed_field(field, schema, stored[field])
        settings[field] = stored.get(typed) if typed is not None else stored[field]
    return settings


def uses_of(pipeline: Any) -> List[Dict[str, Any]]:
    """
    What one pipeline uses: an entry per node that takes a connection, in the pipeline's order.

    Each entry is ``{node, title, provider, type, label, name, settings, platformNode}``: the node's id, its title
    (the component's name, else its service's title), its provider, the connection type it declares and that type's
    label, the connection name its config gives (None when it gives none), each setting its connection may narrow
    that its config holds, with the value the node uses (:func:`_stored_settings`), and whether the node is one the
    platform ships
    (:func:`is_platform_node`).

    Args:
        pipeline: The flat pipeline (``components``).

    Returns:
        The entries; empty for a pipeline with no such node.
    """
    uses: List[Dict[str, Any]] = []
    for component, node_id, provider, stored, decl in _connected(pipeline):
        uses.append(
            {
                'node': node_id,
                'title': task_credentials.node_title(component, provider),
                'provider': provider,
                'type': decl.type,
                'label': task_credentials._type_label(decl.type),
                'name': _name_of(node_id, stored),
                'settings': _stored_settings(decl, provider, stored),
                'platformNode': is_platform_node(provider),
            }
        )
    return uses


def unnamed_problems(pipeline: Any) -> List[Dict[str, Any]]:
    """
    One ``{id, message}`` entry per node that takes a connection and names none, in the pipeline's order.

    The start refuses such a node (``no_connection_name``); a pipeline is refused for it before it becomes a
    version.

    Args:
        pipeline: The flat pipeline (``components``).

    Returns:
        The entries, each naming the node and its connection type.
    """
    return [
        {
            'id': node_id,
            'message': (
                f'Node "{node_id}" takes a {task_credentials._type_label(decl.type)} connection and names none: '
                'set the name of the connection it runs on'
            ),
        }
        for _component, node_id, _provider, stored, decl in _connected(pipeline)
        if _name_of(node_id, stored) is None
    ]


def scope_value_problems(pipeline: Any) -> List[Dict[str, Any]]:
    """
    One ``{id, message}`` entry per node whose scoped value its own rule refuses, whatever the connection.

    The start and validate read each node's scopes from the ``.pipe`` (``task_credentials.read_scopes``) and refuse a
    value no connection could allow: one that is not a name, or one holding what its rule refuses (a "/" in a
    bucket). A pipeline is refused for it before it becomes a version. A config that does not fit its schema is
    the component check's to name, and what a connection allows is decided at each start.

    Args:
        pipeline: The flat pipeline (``components``).

    Returns:
        The entries, in the refusal's words.
    """
    problems: List[Dict[str, Any]] = []
    for _component, node_id, provider, stored, decl in _connected(pipeline):
        try:
            task_credentials.read_scopes(decl, provider, stored, node_id)
        except TaskError as error:
            problems.append({'id': node_id, 'message': str(error)})
        except Exception:
            continue
    return problems


def unnamed_problem(pipeline: Any) -> Optional[str]:
    """
    Why a pipeline cannot be a version for a node that names no connection, or None.

    Args:
        pipeline: The flat pipeline (``components``).

    Returns:
        Each entry of :func:`unnamed_problems` joined by ``'; '``, or None when there is none.
    """
    problems = unnamed_problems(pipeline)
    return '; '.join(entry['message'] for entry in problems) if problems else None


def app_uses(pipes: Iterable[Tuple[str, Any]]) -> List[Dict[str, Any]]:
    """
    What an app version uses: :func:`uses_of` for each of its pipelines, each entry carrying ``pipe``.

    Args:
        pipes: ``(path, pipeline)`` for each pipeline of the version, ``path`` the file's path in the bundle and
            ``pipeline`` the flat pipeline.

    Returns:
        The entries of every pipeline, in the order given, each with ``pipe`` set to its file's path.
    """
    return [{**entry, 'pipe': path} for path, pipeline in pipes for entry in uses_of(pipeline)]


def recorded_uses(entry: Any) -> Optional[List[Dict[str, Any]]]:
    """
    What a registry version records it uses, or None for a version that records nothing (not "uses nothing").

    Args:
        entry: A registry entry (its ``metadata`` holds the record).

    Returns:
        The entries, or None when the version carries no record.
    """
    metadata = entry.get('metadata') if isinstance(entry, Mapping) else None
    uses = metadata.get(USES_KEY) if isinstance(metadata, Mapping) else None
    return list(uses) if isinstance(uses, list) else None


def with_uses(row: Dict[str, Any], entry: Any) -> Dict[str, Any]:
    """
    A row describing a version, with the version's record of what it uses under ``uses`` when it has one.

    Args:
        row: The answer's row.
        entry: The version's registry entry.

    Returns:
        A copy of ``row`` with ``uses``; ``row`` itself when the version records nothing.
    """
    uses = recorded_uses(entry)
    return row if uses is None else {**row, USES_KEY: uses}


def publication_levels(audience: str, *, org_id: str, user_id: str = '', home_team: str = '') -> Levels:
    """
    The levels whose connections the people a publication is for are offered: its own level and those above it.

    A team's publication: the team and the organization. An organization's or a public one: the organization. A
    personal one: the publisher's own three levels (theirs, their home team's and their organization's).

    Args:
        audience: The publication's audience (``=team/<tid>``, ``=org/<oid>``, ``@public``, ``=user/<uid>``).
        org_id: The publishing organization.
        user_id: The publisher, for a personal publication.
        home_team: The publisher's home team, for a personal publication ('' for none).

    Returns:
        ``(kind, owner id)`` for each level, in lookup order.
    """
    decoded = parse_audience(audience)
    if decoded.kind == KIND_TEAM:
        return ((KIND_TEAM, decoded.id), (KIND_ORG, org_id))
    if decoded.kind in (KIND_ORG, KIND_PUBLIC):
        return ((KIND_ORG, org_id),)
    if decoded.kind == KIND_USER:
        return task_credentials.person_levels(user_id or decoded.id, home_team, org_id)
    return ()


def _lacking(found: Any, kind: str) -> Optional[str]:
    """
    Why the connection a name found at a publication's levels does not provide its use, or None when it does.

    The reasons are the start's (``task_credentials.look_up``): nothing of the type by that name (an internal type
    counts as nothing), a connection that needs signing in again, one that is not active.

    Args:
        found: What ``KeyringBackend.named`` found, or None.
        kind: The connection type the use declares.

    Returns:
        ``name_not_found``, ``sign_in_needed`` or ``connection_disabled``; None for an active connection.
    """
    if found is None or found.provider != kind or is_internal_type(found.provider):
        return task_credentials.NAME_NOT_FOUND
    if found.status == 'auth_required':
        return task_credentials.SIGN_IN_NEEDED
    if found.status != 'active':
        return task_credentials.CONNECTION_DISABLED
    return None


async def unavailable_at(
    uses: Optional[List[Dict[str, Any]]],
    *,
    org_id: str,
    levels: Levels,
    subject: Optional[ConsentSubject],
    account_info: Any,
) -> Optional[List]:
    """
    The recorded uses whose connection no level of ``levels`` provides: what a publication's people will lack.

    A use is provided when the first level holding a connection of its type by its name (``KeyringBackend.named``,
    the start's own lookup) holds an active one. Each type and name is asked once. Each entry not provided carries
    ``reason``, the code the start refuses it with: ``no_connection_name`` for a use that names none,
    ``name_not_found``, ``connection_disabled`` or ``sign_in_needed`` (:func:`_lacking`). On a server that keeps
    consents, a use provided whose node is not a platform node is listed too, with ``admin_consent_needed``, unless
    a grant of the connection's owner already covers it (``task_consent.already_granted``, the start's own
    judgment): a run with no person behind it (a schedule, a webhook) hands it the connection only once that owner
    has allowed that node for the agent, and is refused until then.

    Args:
        uses: The version's record (:func:`recorded_uses`), or None for a version that records nothing.
        org_id: The publishing organization.
        levels: The publication's levels (:func:`publication_levels`).
        subject: What the publication's runs are, or None for a pipeline that is not published yet (no grant
            names it).
        account_info: The publisher, whose levels serve the nodes.

    Returns:
        The entries of ``uses`` not provided, or waiting for an owner's consent, in their order, each with its
        ``reason``; None when the version records nothing, the server has no keyring, or the keyring or the consent
        store did not answer (nothing can then be said).
    """
    # Imported here: task_consent imports this module
    from .task_consent import already_granted

    backend = keyring_backend()
    if uses is None or backend is None:
        return None
    asks = consent_backend() is not None
    lacking: Dict[Tuple[str, str], Optional[str]] = {}
    found_of: Dict[Tuple[str, str], Any] = {}
    judged: List[Tuple[Dict[str, Any], str]] = []
    # The uses waiting for consent: their places in judged, and each with the connection its name found
    waiting: List[int] = []
    waits: List[Tuple[Dict[str, Any], Any]] = []
    try:
        for use in uses:
            kind, name = use.get('type'), use.get('name')
            if not isinstance(kind, str) or not isinstance(name, str) or not name:
                judged.append((use, task_credentials.NO_CONNECTION_NAME))
                continue
            key = (kind, name_key(name))
            if key not in lacking:
                lacking[key] = task_credentials.NAME_NOT_FOUND
                # A name no connection can have finds nothing, and is never sent to the keyring
                if _clean(name) and org_id and levels:
                    found_of[key] = await asyncio.to_thread(
                        backend.named, org_id=org_id, levels=list(levels), provider=kind, name=name
                    )
                    lacking[key] = _lacking(found_of[key], kind)
            if lacking[key] is not None:
                judged.append((use, lacking[key]))
            elif asks and not use.get('platformNode'):
                waiting.append(len(judged))
                judged.append((use, ADMIN_CONSENT_NEEDED))
                waits.append((use, found_of[key]))
        granted = (
            await already_granted(waits, subject=subject, org_id=org_id, levels=levels, account_info=account_info)
            if subject is not None
            else [False] * len(waits)
        )
    except Exception as exc:
        # The type only: a keyring's or a consent store's error may name a row
        warning(f'The connections of a publication were not checked: {type(exc).__name__}')
        return None
    covered = {place for place, allowed in zip(waiting, granted) if allowed}
    return [{**use, 'reason': reason} for place, (use, reason) in enumerate(judged) if place not in covered]


def _clean(name: str) -> bool:
    """Whether a connection could have ``name`` (``keyring.clean_name``)."""
    try:
        clean_name(name)
    except ValueError:
        return False
    return True


async def publication_uses(
    entry: Any, audience: str, *, org_id: str, account_info: Any, subject: ConsentSubject
) -> Dict[str, Any]:
    """
    What a reply to publishing a version to an audience adds: ``uses``, and ``unavailable`` for that audience.

    Args:
        entry: The version's registry entry.
        audience: The audience published to.
        org_id: The organization whose people the audience holds (the publisher's).
        account_info: The publisher's session, whose own levels a personal publication reads.
        subject: What the publication's runs are: the pipeline by its registry name, or the app.

    Returns:
        :func:`audience_uses` of the version's record (:func:`recorded_uses`).
    """
    return await audience_uses(
        recorded_uses(entry), audience, org_id=org_id, account_info=account_info, subject=subject
    )


async def audience_uses(
    uses: Optional[List[Dict[str, Any]]],
    audience: str,
    *,
    org_id: str,
    account_info: Any,
    subject: Optional[ConsentSubject],
) -> Dict[str, Any]:
    """
    What a version that uses ``uses`` would answer once published to an audience: ``uses``, and ``unavailable``.

    The publish replies answer it (:func:`publication_uses`), and so does the check made before a publish, for a
    version or for a pipeline not yet one.

    Args:
        uses: What the version uses, or None for a version that records nothing.
        audience: The audience published to.
        org_id: The organization whose people the audience holds (the publisher's).
        account_info: The publisher's session, whose own levels a personal publication reads.
        subject: What the publication's runs are, or None for a pipeline that is not published yet.

    Returns:
        ``{uses, unavailable}``; no ``unavailable`` when nothing can be said of it (:func:`unavailable_at`), and
        neither key for a version that records nothing.
    """
    # Imported here: the account layer imports the task package
    from ai.account.models import home_team

    if uses is None:
        return {}
    levels = publication_levels(
        audience,
        org_id=org_id,
        user_id=str(getattr(account_info, 'userId', '') or ''),
        home_team=home_team(account_info) if account_info is not None else '',
    )
    answer: Dict[str, Any] = {USES_KEY: uses}
    unavailable = await unavailable_at(uses, org_id=org_id, levels=levels, subject=subject, account_info=account_info)
    if unavailable is not None:
        answer['unavailable'] = unavailable
    return answer
