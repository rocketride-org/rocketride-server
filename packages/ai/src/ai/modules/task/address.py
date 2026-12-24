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
Task addresses — ``developerId.pipelineId[.source]``.

A task is addressed by a FIXED GRAMMAR of exactly 2 or 3 dot-free segments,
each ``[A-Za-z0-9_-]+``: ``acme.docBrain`` (the pipe's default source) or
``acme.docBrain.parsePDF`` (an explicit source). Component ids follow the
same rule, so a source segment is always one component id and the address
splits unambiguously on its dots — no prefix matching anywhere.

The address omits the owner on purpose: the server resolves WHOSE control
from the account on the request (the caller's own control on @me, which a
pipeline they sent runs on too, then team, then org, then public). It is public information — the
registry key, display id, monitor key and run-log path — never a secret.
The account API key (``rr_``) is the only credential; a key may carry an
``endpoints`` scope that pins it to a list of addresses, checked here.

A TARGET is what an address-taking verb is handed (plan 2.2, 2.5, 3.2):
``[<root>/]developerId.pipelineId[.source][:<version>]``, or a control id
``=control/<32 hex>`` as the whole token. A root narrows the walk to one
rung (``@me``, ``@<team>``, ``=team/<tid>``, ``@org``,
``=org/<oid>``, ``@public``); the version pins a registry version. Both are
selectors stripped at the door: registry rows, the ``endpoints`` scope
check, monitor keys and run-log paths see the dotted address alone.
``parse_target`` reads the root through ``roots.parse_root``, the one
parser of the root grammar.

Boundary validation for identities (userId / teamId) also lives here: an
id with ``/``, whitespace or ``~`` can never enter a registry key or a
storage path.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Mapping, NamedTuple, Optional

from ai.account.roots import (
    KIND_CONTROL,
    KIND_NONE,
    KIND_TEAM,
    KIND_USER,
    RetiredRootError,
    RootError,
    format_root,
    parse_root,
)

from .types import TaskError, TaskPermissionDenied

# =============================================================================
# GRAMMAR
# =============================================================================

# One address segment: developer id, pipe id, source (component id). Matched
# with fullmatch: a `$` anchor would accept a trailing newline ("acme\n"),
# which would then reach registry keys, display ids and run-log paths.
SEGMENT_PATTERN = re.compile(r'[A-Za-z0-9_-]+')

# Characters an ingested identity (userId / teamId) may never carry besides
# whitespace: the path separator and the personal-audience marker.
# Whitespace is rejected separately (str.isspace in validate_identity).
IDENTITY_FORBIDDEN = frozenset('/~')

# The one wildcard an endpoints scope accepts: every source of one pipe.
ENDPOINT_ANY_SOURCE = '*'


class Address(NamedTuple):
    """A parsed address; ``source`` is ``None`` for the two-segment form."""

    developer_id: str
    pipe_id: str
    source: Optional[str]


# =============================================================================
# SEGMENTS
# =============================================================================


def validate_segment(value: Any, field: str) -> str:
    """
    Require ``value`` to be one dot-free address segment.

    Args:
        value: The candidate (any type; only a matching ``str`` passes).
        field: What the value is, for the error (``'componentId'``,
            ``'project_id'``, ``'source'``, ``'developerId'``).

    Returns:
        The validated segment.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` with ``field`` set.
    """
    if not isinstance(value, str) or not SEGMENT_PATTERN.fullmatch(value):
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            f'{field} {value!r} is not a valid address segment: use only letters, digits, "_" and "-"',
            field=field,
        )
    return value


def validate_identity(value: Any, field: str) -> str:
    """
    Boundary validation for an ingested identity (userId / teamId).

    Rejects the empty string, ``/``, ``~`` and any whitespace — the
    characters that would let an id walk a path or forge an audience key.

    Args:
        value: The candidate identity.
        field: ``'userId'`` or ``'teamId'``, for the error.

    Returns:
        The validated identity.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` with ``field`` set.
    """
    if not isinstance(value, str) or not value or any(c in IDENTITY_FORBIDDEN or c.isspace() for c in value):
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            f'{field} {value!r} is not a valid identity: it must be non-empty and carry no "/", "~" or whitespace',
            field=field,
        )
    return value


def validate_component_ids(pipeline: Dict[str, Any]) -> None:
    """
    Require every component id in ``pipeline`` to be an address segment.

    A component id is the third coordinate of a task address (the source),
    so a dot or a space in one would make the address ambiguous. Checked at
    execute AND at publish.

    Args:
        pipeline: The flat pipeline dict (``components`` list).

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` naming the offending id.
    """
    components = pipeline.get('components') if isinstance(pipeline, dict) else None
    if not isinstance(components, list):
        raise TaskError(TaskError.INVALID_ARGUMENT, 'pipeline.components must be a list', field='components')
    for component in components:
        validate_segment(component.get('id') if isinstance(component, dict) else None, 'componentId')


# =============================================================================
# ADDRESSES
# =============================================================================


def build_address(developer_id: str, pipe_id: str, source: Optional[str] = None) -> str:
    """
    Build an address from validated segments.

    Args:
        developer_id: The owner org's developer id (``local``-style on OSS).
        pipe_id: The pipe's SHORT, dot-free project id.
        source: The source component id, or ``None`` for the two-segment form.

    Returns:
        ``developerId.pipeId`` or ``developerId.pipeId.source``.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` when a segment breaks the grammar.
    """
    parts = [validate_segment(developer_id, 'developerId'), validate_segment(pipe_id, 'project_id')]
    if source is not None:
        parts.append(validate_segment(source, 'source'))
    return '.'.join(parts)


def validate_pipe_name(value: Any, field: str = 'project_id') -> Address:
    """
    Require ``value`` to be a pipe's REGISTRY name: ``developerId.pipeId``.

    The ``.pipe`` file carries only the short, dot-free pipe id; the name a
    pipe is registered, published and resolved under is that id inside the
    publishing organization's developer namespace. Every registry row
    (``deployment_projects``, ``deployment_artifacts``,
    ``published_artifacts``, ``deployment_history``) stores this two-segment
    form, the same shape an app id has (plan 2.3, B37).

    Args:
        value: The candidate registry name.
        field: What the value is, for the error.

    Returns:
        The parsed name as an ``Address`` whose ``source`` is ``None``.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` unless the value is exactly two
            dot-free segments.
    """
    if not isinstance(value, str) or value.count('.') != 1:
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            f'{field} {value!r} is not a pipe registry name: expected developerId.pipeId',
            field=field,
        )
    developer_id, pipe_id = value.split('.')
    return Address(validate_segment(developer_id, 'developerId'), validate_segment(pipe_id, field), None)


def validate_app_id(value: Any, field: str = 'appId') -> str:
    """
    Require ``value`` to be an app's REGISTRY name: ``developerId.slug``.

    The id a spec call names its app by (``appId`` on ``execute`` and
    ``rrext_submit``). It is the full registry name, the developer namespace
    first: the namespace is what the spec runs under and what names the
    publisher, so a bare slug says neither and is refused. Every segment is
    held to the address grammar, because the first one becomes the first
    segment of the run's address and the whole id enters the control's index
    key and the usage key. The grammar is the whole check: the id is
    attribution, not a grant (the caller pays as without it), so whether
    such an app exists is never asked here.

    Args:
        value: The candidate app id.
        field: What the value is, for the error.

    Returns:
        The validated app id.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` unless the value is two or more
            dot-separated address segments.
    """
    if not isinstance(value, str) or value.count('.') < 1:
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            f'{field} {value!r} is not an app id: expected developerId.appSlug',
            field=field,
        )
    for segment in value.split('.'):
        validate_segment(segment, field)
    return value


from ai.common.retired_tokens import (
    RETIRED_TASK_TOKEN_MESSAGE as RETIRED_TASK_TOKEN_MESSAGE,
    RETIRED_TASK_TOKEN_PREFIXES as RETIRED_TASK_TOKEN_PREFIXES,
    is_retired_task_token as is_retired_task_token,
)


def parse_address(address: Any) -> Address:
    """
    Split an address into its 2 or 3 segments.

    Args:
        address: The candidate address string.

    Returns:
        The parsed ``Address``.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` unless the value is exactly two
            or three dot-free segments.
    """
    if not isinstance(address, str) or not address:
        raise TaskError(TaskError.INVALID_ARGUMENT, 'A task address is required', field='token')
    if is_retired_task_token(address):
        raise TaskError(TaskError.INVALID_ARGUMENT, RETIRED_TASK_TOKEN_MESSAGE, field='token')
    parts = address.split('.')
    if len(parts) not in (2, 3):
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            f'Address {address!r} is not developerId.pipelineId or developerId.pipelineId.source',
            field='token',
        )
    developer_id, pipe_id = parts[0], parts[1]
    source = parts[2] if len(parts) == 3 else None
    for segment, field in ((developer_id, 'developerId'), (pipe_id, 'project_id'), (source, 'source')):
        if segment is not None:
            validate_segment(segment, field)
    return Address(developer_id, pipe_id, source)


# =============================================================================
# TARGETS
# =============================================================================

# A registry version as a target pins it: a positive decimal integer, one
# spelling (no sign, no leading zero, no letters).
VERSION_PATTERN = re.compile(r'[1-9][0-9]*')

#: The refusal of the retired per-call ``team`` option (plan 11.1 B44).
TEAM_OPTION_RETIRED = 'team= is retired: write a rooted address, @<team>/... or =team/<tid>/...'

#: The same refusal for ``execute``, which takes no address itself: ``submit()`` does.
TEAM_OPTION_RETIRED_START = f'{TEAM_OPTION_RETIRED}, with submit(); a run started here is your own'

#: The same refusal for ``rrext_get_token``, which takes no address: its ``teamId`` names the team.
TEAM_OPTION_RETIRED_TOKEN = 'team= is retired: pass teamId (=team/<tid>, as a deployment row carries it)'


class Target(NamedTuple):
    """
    A parsed task target: the root that narrows the walk, the address, the version.

    Attributes:
        root: The root kind (``roots.KIND_*``): ``none`` (the ladder), ``spec``,
            ``me``, ``team``, ``org``, ``public`` or ``control``.
        ref: The team name (``@<team>``) or the id (an ``=`` root); ``''``
            for a root that carries neither.
        by_id: True for an ``=`` root.
        address: The parsed dotted address; ``None`` for a control id.
        version: The pinned registry version, or ``None``.
    """

    root: str
    ref: str
    by_id: bool
    address: Optional[Address]
    version: Optional[int]

    @property
    def dotted(self) -> str:
        """The dotted address alone (no root, no version); ``''`` for a control id."""
        return build_address(*self.address) if self.address is not None else ''

    @property
    def root_text(self) -> str:
        """The root as the server writes it (``@me``, ``@Development``, ``=team/<tid>``), ``''`` for none."""
        if self.root == KIND_NONE:
            return ''
        return format_root(self.root, self.ref, self.by_id)

    def with_source(self, source: Optional[str]) -> 'Target':
        """
        The same target with its source segment replaced (``submit``'s ``source=``).

        Args:
            source: The source component id; ``None`` or ``''`` keeps the target's own.

        Returns:
            The new target.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for a control id or a bad segment.
        """
        if not source:
            return self
        if self.address is None:
            raise TaskError(TaskError.INVALID_ARGUMENT, 'A control id names no source', field='source')
        address = Address(self.address.developer_id, self.address.pipe_id, validate_segment(source, 'source'))
        return self._replace(address=address)


def _refused(message: str, field: str = 'token') -> TaskError:
    """A grammar refusal of a target."""
    return TaskError(TaskError.INVALID_ARGUMENT, message, field=field)


def parse_target(text: Any) -> Target:
    """
    Read a task target: ``[<root>/]developerId.pipelineId[.source][:<version>]`` or a control id.

    The root goes through ``roots.parse_root`` (normalization first, an
    unknown form raises). The roots a task address takes are
    ``@me``, ``@<team>``, ``=team/<tid>``, ``@org``, ``=org/<oid>`` and
    ``@public``; ``=user/<uid>`` is refused (nobody names another user's
    control) and the retired ``@team/...``, ``@user/...`` and ``@spec/...``
    name their replacement. ``=control/<32 hex>`` is the whole token. Exactly one
    dotted address follows a root, and ``:<version>`` follows the address.

    Args:
        text: What the client sent in the address slot.

    Returns:
        The parsed ``Target``. Deciding who may walk the root, and what
        serves there, is ``TaskServer.resolve_target``'s work.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` (``field='token'``, or
            ``'version'`` for a bad version) for any other form.
    """
    # Step 1: the root, through the one parser of the grammar
    if not isinstance(text, str) or not text:
        raise _refused('A task address is required')
    if is_retired_task_token(text):
        raise _refused(RETIRED_TASK_TOKEN_MESSAGE)
    try:
        root = parse_root(text)
    except RetiredRootError as e:
        if e.word == KIND_TEAM:
            raise _refused('@team/ is retired: write @<team>/<address> or =team/<tid>/<address>') from e
        if e.word == KIND_USER:
            raise _refused('@user is retired: write @me/<address>') from e
        raise _refused('@spec is retired: a pipeline you send runs under @me; write @me/<address>') from e
    except RootError as e:
        raise _refused(f'{text!r} is not a task address: {e}') from e

    # Step 2: the roots a task address cannot take
    if root.kind == KIND_USER:
        raise _refused("=user/<uid> is not a task root: nobody can name another user's control; write @me/<address>")
    if root.kind == KIND_CONTROL:
        return Target(KIND_CONTROL, root.ref, True, None, None)

    # Step 3: exactly one dotted address after the root, then the version
    if not root.rest:
        raise _refused(f'{text!r} names no address: write {text.rstrip("/")}/developerId.pipelineId[.source]')
    if '/' in root.rest:
        raise _refused(f'{text!r} is not a task address: one dotted address follows the root')
    dotted, colon, version_text = root.rest.partition(':')
    version: Optional[int] = None
    if colon:
        if not VERSION_PATTERN.fullmatch(version_text):
            raise _refused(
                f'{text!r} has no valid version: write :<n> with n a registry version (1, 2, ...)', field='version'
            )
        version = int(version_text)
    return Target(root.kind, root.ref, root.by_id, parse_address(dotted), version)


def format_target(target: Target) -> str:
    """
    Write a target back in the one spelling the server uses (the inverse of ``parse_target``).

    Args:
        target: The target.

    Returns:
        ``[<root>/]developerId.pipelineId[.source][:<version>]``, or the control id.
    """
    if target.root == KIND_CONTROL:
        return format_root(KIND_CONTROL, target.ref, True)
    rest = target.dotted + (f':{target.version}' if target.version is not None else '')
    return format_root(target.root, target.ref, target.by_id, rest)


def refuse_team_option(arguments: Optional[Mapping[str, Any]], message: str = TEAM_OPTION_RETIRED) -> None:
    """
    Refuse the retired per-call ``team`` option (plan 11.1 B44).

    A rooted address names the rung now, so an older client still sending
    ``team`` is told what to write instead of landing on another rung.

    Args:
        arguments: The verb's arguments.
        message: What to write instead, for a verb that takes no address itself.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` (``field='team'``) when ``team`` is present.
    """
    if isinstance(arguments, Mapping) and arguments.get('team') not in (None, ''):
        raise TaskError(TaskError.INVALID_ARGUMENT, message, field='team')


# =============================================================================
# ENDPOINT SCOPE
# =============================================================================


def check_endpoint_scope(endpoints: Optional[Iterable[str]], address: str) -> None:
    """
    Enforce an API key's ``endpoints`` scope against a resolved address.

    ``None`` is an unscoped key (every address). A list allows exactly its
    entries: ``developerId.pipelineId.source`` matches that one address and
    ``developerId.pipelineId.*`` any source of that pipe — nothing broader.
    An empty list allows nothing.

    A TWO-segment address (``developerId.pipelineId``, no source yet) is
    admitted when the scope names SOME source of that pipe; the source the
    server picks is checked again once it is known.

    Args:
        endpoints: The key's scope as loaded onto ``AccountInfo.endpoints``.
        address: The address the request resolved to (three segments, or two
            while the source is still open).

    Raises:
        TaskPermissionDenied: The scope excludes the address
            (``TASK_PERMISSION_DENIED``, a ``PermissionError``).
    """
    if endpoints is None:
        return
    developer_id, pipe_id, source = parse_address(address)
    for entry in endpoints:
        parts = str(entry).split('.')
        if len(parts) != 3 or parts[0] != developer_id or parts[1] != pipe_id:
            continue
        if source is None or parts[2] == ENDPOINT_ANY_SOURCE or parts[2] == source:
            return
    raise TaskPermissionDenied(f'This API key is scoped to other endpoints; {address!r} is not among them')


def in_endpoint_scope(endpoints: Optional[Iterable[str]], address: str) -> bool:
    """
    Whether an API key's ``endpoints`` scope admits a live run's address.

    The non-raising form of ``check_endpoint_scope`` for the paths that walk
    many runs at once (task listings, the dashboard snapshot, monitor event
    delivery): a run outside the scope is skipped there exactly as a run the
    caller has no permission on is, so a scoped key never learns about a run
    it could not address directly. A run whose address does not parse is
    outside every scope.

    Args:
        endpoints: The key's scope as loaded onto ``AccountInfo.endpoints``.
        address: The run's full three-segment address.

    Returns:
        ``True`` for an unscoped key or an address the scope allows.
    """
    if endpoints is None:
        return True
    try:
        check_endpoint_scope(endpoints, address)
    except (PermissionError, TaskError):
        return False
    return True


def narrow_endpoint_scope(parent: Optional[Iterable[str]], child: Optional[Iterable[str]]) -> Optional[list[str]]:
    """
    The ``endpoints`` scope of a key minted BY another key (plan 2.4, P14).

    An unscoped parent (``None``) imposes nothing: the child's own list (or
    ``None``) is returned as given. A scoped parent is inherited when the child
    names no scope, and otherwise may only be NARROWED: every child entry must
    be covered by some parent entry — ``developerId.pipelineId.*`` covers that
    pipe's exact addresses and its own wildcard; an exact address covers only
    itself. The result is validated by ``validate_endpoint_patterns`` either
    way, so the caller stores exactly what the grammar accepts.

    Args:
        parent: The minting credential's scope (``AccountInfo.endpoints``).
        child: The requested scope for the new key, or ``None``.

    Returns:
        The new key's scope: ``None`` only when both are unscoped.

    Raises:
        PermissionError: A child entry lies outside the parent's scope.
        TaskError: ``TASK_INVALID_ARGUMENT`` for a malformed entry.
    """
    if parent is None:
        return validate_endpoint_patterns(child)
    parent_list = validate_endpoint_patterns(parent) or []
    if child is None:
        return list(parent_list)
    child_list = validate_endpoint_patterns(child) or []
    for entry in child_list:
        developer_id, pipe_id, source = entry.split('.')
        covered = any(
            p.split('.')[0] == developer_id
            and p.split('.')[1] == pipe_id
            and (p.split('.')[2] == ENDPOINT_ANY_SOURCE or p.split('.')[2] == source)
            for p in parent_list
        )
        if not covered:
            raise PermissionError(f'A scoped key may only narrow its own endpoints; {entry!r} is outside its scope')
    return child_list


def validate_endpoint_patterns(endpoints: Optional[Iterable[str]]) -> Optional[list[str]]:
    """
    Validate the ``endpoints`` list handed to key creation.

    Each entry is a full address (``developerId.pipelineId.source``) or the
    any-source form ``developerId.pipelineId.*``; two-segment entries and
    broader wildcards are refused so a scope can never widen by accident.

    Args:
        endpoints: The candidate list, or ``None`` for an unscoped key.

    Returns:
        The validated list (a fresh ``list[str]``), or ``None``.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` naming the offending entry.
    """
    if endpoints is None:
        return None
    validated: list[str] = []
    for entry in endpoints:
        parts = str(entry).split('.')
        if len(parts) != 3:
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                f'endpoint {entry!r} must be developerId.pipelineId.source or developerId.pipelineId.*',
                field='endpoints',
            )
        validate_segment(parts[0], 'developerId')
        validate_segment(parts[1], 'project_id')
        if parts[2] != ENDPOINT_ANY_SOURCE:
            validate_segment(parts[2], 'source')
        validated.append(str(entry))
    return validated
