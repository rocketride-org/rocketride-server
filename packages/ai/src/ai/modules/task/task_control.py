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
TaskControl: the CALLER's view of a run.

A control is what a request resolves to: ONE per caller and pipe. A pipeline
the caller sends that differs from the one their control runs is put on that
control in place; a control of a publication given another pipeline moves to
the caller's sent-pipeline key (``sent_key``, ``take_identity``). Its HANDLE is
the ``control_id``, ``=control/<32 hex>`` minted when the
control is created, returned to the caller in the ``token`` slot and named by
every verb after that; it dies with the control and is never written to disk
(plan 15 item 20). A restart keeps both: the control takes the new spec in
place (``put_spec``). It carries everything that belongs to the caller rather
than to the running process: the address, the owner (a user, a team or the
org, never a service identity), the rung that answered, the resolved
component config, the run's place in the rung table (payer, ledger user and
team, environment, plan 8.3), the ``parameters`` admission map, the trace
level, the idle ttl, and exactly ONE hold on a ``TaskEngine``. The engine is the
process; many controls may hold one engine (plan section 1, 7.1). A hold
entitles the control to its engine but does not keep it running: an engine
that stopped on its own inactivity timer, or crashed after it had confirmed
running, leaves the control DORMANT, and the next request through it starts
the engine again under the same key (plan 7.2).

The registry key is the control id. ``control_key(rung, ownerId, address,
callerId, version)`` is the owner-filtered INDEX a name resolves through (on
the me, team and org rungs every caller has a control of their own, so the
caller is part of it). How the pipeline reached the control, sent in the call
or read from a publication (``deployment``), is fixed for the control's life;
``run_kind`` is read from it. ``control.task``
names the held engine, so the many ``control.task.<...>`` call sites read as
"the engine this control holds".
"""

import asyncio
import copy
import hashlib
import json
import math
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, ContextManager, Dict, List, Mapping, Optional, Set, Tuple

from rocketride.types.task import TASK_METRICS, TASK_STATE, TASK_STATUS, TASK_STATUS_FLOW, TASK_TOKENS

from ai.llm_usage import fold_llm_models
from rocketlib.config import CREDENTIAL_KEY

from ai.account.audience import compose_owner, parse_audience
from ai.account.roots import KIND_ORG, KIND_PUBLIC, KIND_TEAM, KIND_USER
from ai.common import node_config
from ai.common.parameters import resolve_call_params
from ai.constants import CONST_DEFAULT_MAX_THREADS, CONST_SPEND_ALLOW_SECONDS

from .engine_key import EngineContent, IndexMap, index_map_of
from . import state_key
from .state_key import STATE_KEY_FIELD
from .types import EngineState, LAUNCH_TYPE, TaskError

# The status field that marks a control a restart moved to another engine: it
# reads stopped (``state`` CANCELLED, ``completed``, no start time) because no
# request has started or joined the engine of its new spec yet, and its next
# request will. True on such a control's status (``TaskControl.status_view``)
# and absent from every other status body.
STATUS_AWAITING_REQUEST_AFTER_RESTART = 'awaitingRequestAfterRestart'

#: The status line of a run with published custom nodes until its engine says something itself (``project_status``)
STATUS_STARTING_CUSTOM_NODES = 'Starting the custom nodes. This can take a few seconds'
#: Its status line once its engine stopped and the next request starts it: idle, or after a crash (``project_status``)
STATUS_ASLEEP = 'Asleep. The next request starts it'
STATUS_DORMANT = '{ended}. The next request starts it again'


# ==== Status notes ============================================================


def expand_note(note: Any, address: str, project_id: str) -> Any:
    """
    Expand a status note's identity placeholders for ONE control.

    A node emits its readiness notes once per engine with the placeholders
    ``{token}`` / ``{address}`` (the control's address), ``{project_id}`` and
    ``{source}``; the engine stores them as emitted because it may serve
    several controls. Strings are expanded, dict values are expanded one
    level deep, anything else passes through.

    Args:
        note: One stored note (str, dict or other).
        address: The control's ``developerId.pipelineId.source``.
        project_id: The control's short pipeline id.

    Returns:
        The note with this control's identity in place of the placeholders.
    """
    source = address.rsplit('.', 1)[-1] if address else ''

    def fill(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        return (
            value.replace('{token}', address)
            .replace('{address}', address)
            .replace('{project_id}', project_id)
            .replace('{source}', source)
        )

    if isinstance(note, dict):
        return {key: fill(value) for key, value in note.items()}
    return fill(note)


# ==== The idle ttl ==============================================================


def parse_ttl(value: Any) -> float:
    """
    A ``ttl`` argument as the control's idle time-to-live: seconds, 0 for no idle limit.

    The value is kept as the caller sent it: the idle clock and its expiry
    schedule are monotonic floats, so a fraction of a second is a timeout of
    that length. Truncating it to whole seconds would turn every ttl under
    one second into 0, which means no timeout at all.

    Args:
        value: The ``ttl`` the request carries (the caller substitutes the
            default for an absent or null one before this).

    Returns:
        The ttl in seconds, as given: an int stays an int.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` (``field='ttl'``) when the value is
            not a number (a bool, a string, a list, ...), not finite (an
            integer too large for a float included), or negative.
    """
    # Step 1: a JSON number only; a bool is an int to Python, never a number of seconds
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TaskError(
            TaskError.INVALID_ARGUMENT, 'ttl must be a number of seconds (0 for no idle limit)', field='ttl'
        )

    # Step 2: inf and nan never compare as a deadline, and a negative ttl has already expired. An int too
    # large for a float (a JSON integer of any length reads as one) cannot be a deadline either:
    # math.isfinite raises OverflowError converting it, so it is refused as not finite
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite or value < 0:
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            'ttl must be a finite number of seconds, 0 or more (0: no idle limit)',
            field='ttl',
        )
    return value


def parse_threads(value: Any) -> int:
    """
    A ``threads`` argument as the engine's thread count: a whole number from 1 to ``CONST_DEFAULT_MAX_THREADS``.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` (``field='threads'``) when the value is
            not an integer (a bool, float, string, ...) or outside 1..CONST_DEFAULT_MAX_THREADS.
    """
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > CONST_DEFAULT_MAX_THREADS:
        raise TaskError(
            TaskError.INVALID_ARGUMENT,
            f'threads must be a whole number from 1 to {CONST_DEFAULT_MAX_THREADS}',
            field='threads',
        )
    return value


if TYPE_CHECKING:
    from ai.account.file_store import DeclaredRoot

    from .task_consent import ConsentBasis
    from .task_credentials import NodeCredential
    from .task_engine import TaskEngine


# ==== The control id ============================================================

#: What every control id starts with: the ``=`` id root of plan 2.5, naming
#: its kind. An address segment is ``[A-Za-z0-9_-]+``, so no address can
#: start with ``=`` and the token slot tells the two forms apart by
#: construction, not by a convention about dots.
CONTROL_ID_PREFIX = '=control/'

#: The shape of a control id: ``=control/`` and 32 lowercase hex characters.
CONTROL_ID = re.compile(r'^=control/[0-9a-f]{32}$')


def mint_control_id() -> str:
    """A fresh control id: random, transient, never a storage key (plan 15 item 20)."""
    return f'{CONTROL_ID_PREFIX}{uuid.uuid4().hex}'


def is_control_id(value: Any) -> bool:
    """
    Whether ``value`` is a control id.

    A control id is ``=control/`` and 32 lowercase hex characters (plan
    2.5): the prefix is a form no address can take, so the verbs that take
    either (a data ``open``, a standalone ``tool`` borrow, the monitor key
    builders) tell them apart by this test alone.

    Args:
        value: What the client put in the token slot.

    Returns:
        True for ``=control/`` followed by 32 lowercase hex characters.
    """
    return isinstance(value, str) and CONTROL_ID.match(value) is not None


def config_hash(content: EngineContent) -> str:
    """
    The configuration half of a control's identity (plan section 1).

    Hashes each component's RESOLVED config by stack index (defaults applied):
    a spelled-out default and an
    omitted one are one control, and so are two specs apart only in a key the
    resolver skips.

    Args:
        content: The spec's ``EngineContent``: its ``config_by_index`` is read.

    Returns:
        sha256 over the sort-keyed JSON of the list.
    """
    serialized = json.dumps(list(content.config_by_index), sort_keys=True, default=str)
    return hashlib.sha256(serialized.encode('utf-8')).hexdigest()


def global_key_of(resolved_config: List[Dict[str, Any]]) -> str:
    """
    The key the engine shares IGlobals by: one per resolved configuration, for the whole pipeline.

    The bytes hashed are ``TaskControl.resolved_caller_config()``: one entry
    per component, in stack index order, holding the component's config as
    the node's schema RESOLVES it (defaults applied, the active branch only,
    under the resolver's short names: the view ``config_hash`` hashes), and
    a credentialed node's resolved value. That list is serialised canonically: JSON with sorted keys at every
    depth, no whitespace (``,`` and ``:`` separators), ASCII escapes for
    anything else, encoded UTF-8. Nothing in it depends on the process (no
    dict order, no ``id()``, no ``repr`` of an object), nor on how the spec
    spells its config: a default written out and one left out resolve to
    the same entry. Two controls whose nodes resolve to the same values get
    the same key on every server, and so share one IGlobal per node on an
    engine; any value apart is another key. What an open CARRIES is still
    the stored config (``caller_config()``), which the engine resolves.

    Args:
        resolved_config: The resolved config by stack index, as
            ``resolved_caller_config()`` returns it.

    Returns:
        The SHA-256 of those bytes, as 64 lowercase hex characters.

    Raises:
        TypeError: A value JSON cannot carry (the open could not carry it either).
    """
    # Step 1: the canonical bytes of the resolved configuration
    content = json.dumps(list(resolved_config), sort_keys=True, separators=(',', ':'), ensure_ascii=True)

    # Step 2: its digest, as the hex the engine keys its slots by
    return hashlib.sha256(content.encode('utf-8')).hexdigest()


# ==== Rungs ====================================================================

#: The four rungs, in resolution order (plan section 1, 3.2). ``me`` is the
#: caller's own: their personal publication and every pipeline they send.
RUNGS = ('me', 'team', 'org', 'public')

#: The rungs whose controls run for ONE caller each under one owner (plan
#: 8.3): the caller is part of their index key (plan 7.5), so a person's own
#: call and a run with no caller (a schedule of their ``@me`` publication)
#: never share a control.
CALLER_RUNGS = ('me', 'team', 'org')

#: The rung a pipeline the caller SENDS runs on: the caller's own control of
#: the pipe, under ``sent_key``. A control of a publication that a request
#: gives another pipeline moves here.
SENT_RUNG = 'me'

#: The caller segment of an index key on a caller rung for a run with no caller (plan 7.5).
NO_CALLER = '-'

#: Who may own a run (plan 2.5, 8.3).
OWNER_KINDS = (KIND_USER, KIND_TEAM, KIND_ORG)

#: ``TaskServer.resolve_target`` acts on the first candidate: a publication starts its control.
RESOLVE_START = 'start'

#: ``TaskServer.resolve_target`` decides without acting: the first candidate, a control or a publication.
RESOLVE_READ = 'read'

#: ``TaskServer.resolve_target`` reads registered controls only and never starts one.
RESOLVE_ATTACH = 'attach'

#: The triggers of the DEPLOY RAIL: a schedule's fire and a run-now. Such a
#: run gets no client requests, so its hold does not age its engine; its run
#: window is its ttl.
DEPLOY_RAIL_TRIGGERS = frozenset({'schedule', 'manual'})

#: What sets the app of a sent pipeline's run apart in its index key
#: (``me.<ownerId>.<callerId>.<address>@<appId>``): a character no address
#: segment and no app id carries, so the last one in a key always starts the app.
APP_SEPARATOR = '@'

#: What follows the app in the index key of a BY-REFERENCE app pipe run
#: (``me.<ownerId>.<callerId>.<address>@<appId>#ref.<version>``, R252): a character no
#: address segment and no app id carries, so a body-sent run of the same app
#: and address never shares a key, and so never a control, with one the
#: server loaded from the app's version; the version after it makes each
#: version of the app's pipe a control of its own.
REF_SUFFIX = '#ref'


def control_key(
    rung: str,
    owner_id: str,
    address: str,
    caller_id: str = '',
    version: Optional[int] = None,
    app_id: str = '',
    ref_version: Optional[int] = None,
) -> str:
    """
    Build the owner-filtered index key a name resolves through (plan 7.5).

    ``<rung>.<ownerId>.<callerId>.<address>`` on the me, team and org rungs,
    where every caller has a control of their own under the one owner (``-``
    for a run with no caller); ``<rung>.<ownerId>.<address>`` on ``public``,
    whose owner is the caller. A PINNED version (one other than the rung's
    published version, plan 3.2) appends ``:<version>``, so a pinned run
    never shares an identity with the rung's published-version run. A
    pipeline sent for an app (``appId`` on the call), on ``me``, appends
    ``@<appId>``: the same pipeline sent for two apps, or for an app and for
    nobody, is two controls, so their usage never lands in one row, and a
    bare name never attaches to a run an app started. A run of the app's
    OWN pipe, loaded by the server from a version it serves the caller
    (R252), appends :data:`REF_SUFFIX` and the registry version it was
    loaded from (``ref_version``) after the app: a body-sent run of the
    same app and address is another control, so a ``useExisting`` body
    call never attaches to it and never runs the app's own pipe; and a run
    of another version of the app's pipe is another
    control too, so a ``useExisting`` call for one version never attaches
    to, and never runs the pipe of, another. The
    registry's primary key is the control id; this is the index a NAME
    resolves through. Internal only: clients send control ids or addresses,
    never this.

    Args:
        rung: One of :data:`RUNGS`.
        owner_id: The owning user, team or org id.
        address: ``developerId.pipelineId.source``.
        caller_id: The caller on the me, team and org rungs ('' for none);
            ignored on ``public``, where the owner is the caller.
        version: The pinned registry version, or None for the rung's
            published version (and for a sent pipeline, which has none).
        app_id: The app a pipeline was sent for, on ``me`` ('' for none,
            and on every other rung, where the publication is what earns).
        ref_version: The registry version a by-reference run loaded the
            app's own pipe from (R252); None for every other run. Only
            with ``app_id``.

    Returns:
        The index key.

    Raises:
        ValueError: ``rung`` is not one of :data:`RUNGS`, an app is named
            on a rung other than ``me`` or with a version, or a
            by-reference run names no app.
    """
    if rung not in RUNGS:
        raise ValueError(f'invalid rung: {rung!r}')
    if ref_version is not None and not app_id:
        raise ValueError("a by-reference run is an app's")
    key = (
        f'{rung}.{owner_id}.{caller_id or NO_CALLER}.{address}'
        if rung in CALLER_RUNGS
        else f'{rung}.{owner_id}.{address}'
    )
    if app_id:
        if rung != SENT_RUNG or version is not None:
            raise ValueError('only a pipeline the caller sends is run for an app')
        key = f'{key}{APP_SEPARATOR}{app_id}'
        return key if ref_version is None else f'{key}{REF_SUFFIX}.{ref_version}'
    return key if version is None else f'{key}:{version}'


def sent_key(user_id: str, address: str, *, app_id: str = '', ref_version: Optional[int] = None) -> str:
    """
    The index key of the caller's own control of a pipeline they send: the one control per caller and pipe.

    A control on :data:`SENT_RUNG` owned by its caller and run for them is indexed under exactly this key
    (its ``index_key``): a sent start registers there and looks there first, and a control of a publication
    that a request gives another pipeline is re-indexed there by taking the sent identity. The caller's own
    control of their ``@me`` publication's published version is under the same key: one control per caller
    and pipe.

    Args:
        user_id: The caller, who owns the control.
        address: ``developerId.pipelineId.source``.
        app_id: The app the pipeline is sent for ('' for none): its control is apart from every bare name.
        ref_version: The registry version an app's own pipe was loaded from (by reference), or None.

    Returns:
        The index key, on :data:`SENT_RUNG`.
    """
    return control_key(SENT_RUNG, user_id, address, user_id, app_id=app_id, ref_version=ref_version)


# ==== Billing attribution ======================================================


@dataclass(frozen=True)
class BillingAttribution:
    """
    Who pays for the work done under one control, and whom the ledger names (plan section 8.3).

    Per control, never per engine: two controls holding one engine are two
    attributions. Metering per binding fills the usage (C.13); this is the
    account side of it.

    Attributes:
        org_id: The paying org.
        team_id: The ledger team: the team whose publication served (the
            caller's home team for a pipeline they sent, the billing stamp of
            an ``@me`` publication, the serving team on a team rung); '' on
            ``@org`` and ``@public``.
        user_id: The ledger user: the caller, the publisher of an unattended
            ``@me`` run; '' for any other run with no caller.
    """

    org_id: str = ''
    team_id: str = ''
    user_id: str = ''


# ==== DeploymentRef reference ====================================================


@dataclass(frozen=True)
class DeploymentRef:
    """
    The deployment a control resolved through.

    Publisher disable/remove releases every hold whose control resolved
    through the same deployment (plan section 7.2); the reference is how the
    release finds them.

    Attributes:
        org_id: The deployment's org.
        team_id: The deployment's audience (plan 2.5): ``=user/<uid>``,
            ``=team/<tid>``, ``=org/<oid>`` or ``@public``. The field keeps
            the name the wire gives it (``teamId``).
        project_id: The deployed pipeline's short id.
    """

    org_id: str
    team_id: str
    project_id: str

    @property
    def team(self) -> str:
        """The team id of a team audience; ``''`` for every other audience."""
        decoded = parse_audience(self.team_id)
        return decoded.id if decoded.kind == 'team' else ''


# ==== Store listing ============================================================

#: The listing mode of a publication that charges no subscription, and of a
#: publication with no store block at all (plan 8.4, 9).
LISTING_FREE = 'free'


@dataclass(frozen=True)
class Listing:
    """
    The store listing facts of the publication a control serves through (plan 8.4).

    Read once from the version's ``metadata.manifest`` when the control is
    created: a version is immutable, so its listing never changes under a
    control. A pipeline the caller sent, and a publication with no store block, is ``free``.

    Attributes:
        mode: ``'free'``, ``'subscription'`` or ``'paywall'``.
        plan: The nickname of the listing's first plan ('' when it names
            none): what a refused caller is told to subscribe to.
    """

    mode: str = LISTING_FREE
    plan: str = ''

    @property
    def paid(self) -> bool:
        """True when calling the publication needs a subscription (any mode but ``free``)."""
        return self.mode != LISTING_FREE


@dataclass(frozen=True)
class AppPipeRef:
    """
    The app pipe a BY-REFERENCE run loaded (R252): which app, which version, which file.

    Set only by the server's own resolver (``app_pipe.resolve_app_pipe``),
    after it found the version in what the caller is served, the pipe in
    the version's ``metadata.pipes`` and the file's digest unchanged; never
    read from a request's arguments. A control that carries one runs
    exactly the bytes the app's version shipped, so the connection names its
    nodes give are the app's, and its index key is its own
    (:data:`REF_SUFFIX`).

    Attributes:
        app_id: The app's registry name.
        version: The registry version the pipe was loaded from.
        path: The pipe's zip-relative path in that version's source.
        project_id: The pipe's ``project_id``, as the version recorded it.
        org_id: The org whose store tree serves the version: the app's
            publisher, which may not be the caller's (a public app); ''
            when not known.
    """

    app_id: str
    version: int
    path: str
    project_id: str
    org_id: str = ''


@dataclass(frozen=True)
class AppOrigin:
    """
    The app a run was sent from, and the organization that publishes it (``task_origin.run_origin``).

    Set at the start of a pipeline the caller sent, from the call's ``sentFrom`` (which the shell sets on every run
    an app's client sends) or from the app pipe the server loaded for a by-reference run; never from ``appId``. The
    publisher is the server's own record: the org whose store tree serves a loaded version, else the org that owns
    the app's namespace. A control never changes its origin.

    Attributes:
        app_id: The app's registry name.
        publisher_org_id: The publishing organization's id; '' when no organization claims the app's namespace.
        version: The registry version a by-reference run loaded its pipe from; None for a pipeline the app sent.
    """

    app_id: str
    publisher_org_id: str
    version: Optional[int] = None


# ==== The rung table ===========================================================


@dataclass(frozen=True)
class Attribution:
    """
    One run's row of the rung table (plan 8.3): owner, payer, ledger user and team, environment.

    The environment's org is the payer, its user layer the ledger user (the
    two agree on every row of both tables), its team layer ``env_team``.

    Attributes:
        rung: The rung that serves the run (one of :data:`RUNGS`).
        owner_kind: ``'user'``, ``'team'`` or ``'org'``: where the run lives.
        owner_id: The owning user, team or org id.
        org_id: The paying org.
        user_id: The ledger user ('' none); the environment's user layer.
        team_id: The ledger team ('' none).
        env_team: The environment's team layer ('' none).
        caller_id: The caller ('' for a run with no caller: a schedule, a
            run-now, a listener).
    """

    rung: str
    owner_kind: str
    owner_id: str
    org_id: str
    user_id: str
    team_id: str
    env_team: str
    caller_id: str = ''


def caller_attribution(
    rung: str, account_info: Any, *, deployment: Optional[DeploymentRef] = None, billing_stamp: str = ''
) -> Attribution:
    """
    The rung table's row for a publication's run WITH a caller (plan 8.3, the first table).

    | Rung | Owner | Payer | User | Team | Environment |
    |---|---|---|---|---|---|
    | ``@me`` | the caller | the caller's org | the caller | the billing stamp | org, home team, user |
    | ``@<team>`` | the team | the caller's org | the caller | that team | org, home team, user |
    | ``@org`` | the org | the org | the caller | none | org, home team, user |
    | ``@public`` | the caller | the caller's org | the caller | none | org, home team, user |

    The home team is the first of the caller's team order (a scoped key's
    frozen team stands in for it); the environment is always the caller's,
    so a user whose keys are only at user level brings them to any pipe. A
    pipeline the caller sends has no publication: its row (``@me``, the
    caller, their org, the caller, their home team) is stamped by the start
    itself (``TaskCommands.on_execute``).

    Args:
        rung: The rung that answered.
        account_info: The caller's account.
        deployment: The publication that answered (team and org rungs).
        billing_stamp: The ``@me`` pointer's billing stamp.

    Returns:
        The attribution.

    Raises:
        ValueError: An unknown rung, a team rung without its team, or an
            ``@me`` pointer without its billing stamp.
    """
    from ai.account.models import home_team

    caller = str(getattr(account_info, 'userId', '') or '')
    organization = getattr(account_info, 'organization', None) or {}
    org_id = str(organization.get('id') or '')
    home = home_team(account_info)
    if rung == 'me':
        if not billing_stamp:
            raise ValueError('This deployment has no billing team; re-publish it')
        return Attribution(rung, KIND_USER, caller, org_id, caller, billing_stamp, home, caller)
    if rung == 'team':
        team = deployment.team if deployment is not None else ''
        if not team:
            raise ValueError('A team rung run needs the team whose publication answered')
        return Attribution(rung, KIND_TEAM, team, org_id, caller, team, home, caller)
    if rung == 'org':
        return Attribution(rung, KIND_ORG, org_id, org_id, caller, '', home, caller)
    if rung == 'public':
        return Attribution(rung, KIND_USER, caller, org_id, caller, '', home, caller)
    raise ValueError(f'invalid rung: {rung!r}')


def unattended_attribution(audience: str, *, org_id: str, billing_stamp: str = '') -> Attribution:
    """
    The rung table's row for a run with NO caller: a schedule, a run-now, a listener (plan 8.3, the second table).

    | Publication | Owner | Payer | User | Team | Environment |
    |---|---|---|---|---|---|
    | ``@me`` | the publisher | the publisher's org | the publisher | the billing stamp | org, the stamp, the publisher |
    | ``@<team>`` | the team | the org | none | that team | org, that team |
    | ``@org`` | the org | the org | none | none | org |
    | ``@public`` | the org | the org | none | none | org |

    A run with no caller never borrows a user layer but the publisher's own
    on ``@me``. The publisher's home team there is the billing stamp: the
    publisher's development team written on the pointer at publish and
    never resolved at fire time (the scheduler holds no session).

    Args:
        audience: The publication's audience (``=user/<uid>``, ``=team/<tid>``,
            ``=org/<oid>`` or ``@public``).
        org_id: The publishing org.
        billing_stamp: The pointer's billing stamp (``@me`` requires one).

    Returns:
        The attribution.

    Raises:
        AudienceError: The text is not an audience.
        ValueError: An ``@me`` pointer without its billing stamp, or an org
            audience naming another org.
    """
    decoded = parse_audience(audience)
    if decoded.kind == KIND_USER:
        if not billing_stamp:
            raise ValueError('This deployment has no billing team; re-publish it after setting your development team')
        return Attribution('me', KIND_USER, decoded.id, org_id, decoded.id, billing_stamp, billing_stamp)
    if decoded.kind == KIND_TEAM:
        return Attribution('team', KIND_TEAM, decoded.id, org_id, '', decoded.id, decoded.id)
    if decoded.kind == KIND_ORG:
        if decoded.id != org_id:
            raise ValueError(f"{audience!r} is another organization's publication")
        return Attribution('org', KIND_ORG, org_id, org_id, '', '', '')
    if decoded.kind == KIND_PUBLIC:
        return Attribution('public', KIND_ORG, org_id, org_id, '', '', '')
    raise ValueError(f'{audience!r} is no publication')


# ==== Per-control counts ===========================================================


@dataclass
class ControlStats:
    """
    What THIS control's own bindings did (plan 7.5): counts and bytes, summable, never rates.

    On a shared engine the engine-wide counters are other holders' work too;
    a holder's status carries these instead. Maintained by the data path as
    pipes open and close through the control.

    Attributes:
        totalCount: Bindings opened.
        completedCount: Bindings closed without failure.
        failedCount: Bindings closed failed.
        completedSize: Bytes written through bindings that completed.
        failedSize: Bytes written through bindings that failed.
        failedStreak: Bindings that failed since the last one that completed: the
            monitor reads a control as failing from it (``engine_map``).
    """

    totalCount: int = 0
    completedCount: int = 0
    failedCount: int = 0
    completedSize: int = 0
    failedSize: int = 0
    failedStreak: int = 0

    def completed(self, size: int = 0) -> None:
        """One binding closed without failure, having written ``size`` bytes."""
        self.completedCount += 1
        self.completedSize += size
        self.failedStreak = 0

    def failed(self, size: int = 0) -> None:
        """One binding closed failed, having written ``size`` bytes."""
        self.failedCount += 1
        self.failedSize += size
        self.failedStreak += 1

    @property
    def in_flight(self) -> int:
        """Bindings opened and not yet closed: the control's requests still in progress."""
        return max(0, self.totalCount - self.completedCount - self.failedCount)


# ==== The open-pipe record =======================================================


@dataclass
class OpenPipe:
    """
    One pipe a control has open on an engine (plan 3.1, P1/P2).

    The record is the OWNERSHIP check and the ENGINE PIN of the data path: a
    ``write``/``close``/``tool`` naming a slot that is not on the caller's
    control is refused before anything is forwarded (on a shared engine the
    slot number alone must never reach the subprocess), and the later frames
    of an open pipe go to the engine the pipe opened on, so an engine started
    again for a dormant control never receives another launch's slot numbers.
    Slots are numbered per engine, so the control keeps a list of records per
    slot (``TaskControl.open_pipes``): one per engine with that slot open.

    A pipe answers only the caller who opened it: a later frame (a write, a
    close, a cancel, a tool call on the pipe) is matched against ``opener``,
    and one from another caller finds no record, exactly as a frame naming a
    slot nobody opened (``DataCommands._attached_binding``). The opener is
    the account, not the connection, so the same caller reconnecting keeps
    their pipe (``caller_stamp.caller_identity``).

    Attributes:
        engine: The engine the pipe was opened on.
        trace_id: The request tree's wire ``traceId`` (``nodeId.engineId.n``).
        correlation_id: The server-minted request id the open carried.
        opener: Who opened the pipe: ``caller_stamp.caller_identity`` of the
            open's account.
        bytes: The bytes the pipe's writes carried.
        stream_high: The highest ``streamSeq`` among the stream frames sent
            to the engine as events; -1 before the first.
        stream_bracket: The in-flight bracket of those events while no
            acknowledged write after them has been answered
            (``DataCommands._stream_began``); None when none is open.
        stream_timer: The timer that ends that bracket when nothing ends it.
    """

    engine: 'TaskEngine'
    trace_id: str
    correlation_id: str
    opener: Tuple[str, str, str]
    bytes: int = 0
    stream_high: int = -1
    stream_bracket: Any = None
    stream_timer: Any = None
    last_activity: float = field(default_factory=lambda: time.monotonic())


# ==== The engine a spec runs on ==================================================


@dataclass(frozen=True)
class EngineShape:
    """
    The engine a control's spec runs on, as a start builds it (``TaskServer._engine_shape``).

    A restart that moves a control's spec to another engine keeps this on
    the control (``TaskControl.moved_to``): nothing is started then, and the
    control's next request starts or joins the engine of ``key`` with these
    properties through the start gate (``TaskServer.ensure_engine``).

    Attributes:
        key: The engine key (plan 7.2).
        shared: True for a shared engine (its key names no owner).
        threads: The engine's thread count.
        launch_args: The launch arguments the engine is built with (``name``,
            ``args``): an isolated run's own ``args``, the arguments the
            server set for a deployment's run, and none otherwise.
        self_driven: True when the entry source drives itself (its service
            declares ``sourceKind`` ``listener`` or ``scan``, or none:
            ``EngineContent.self_driven``): the engine runs work no caller
            sent, on the configs its task file carries. A ``request`` source (a
            webhook, a chat, the Pipeline Tool) is False. The engine key
            implies it (the source's provider is part of the shape), so it
            never decides equality.
        nodes: The published nodes the spec resolved, unpacked before the
            engine starts; their digests are in ``key``.
    """

    key: str
    shared: bool
    threads: int
    launch_args: Dict[str, Any] = field(default_factory=dict, compare=False)
    self_driven: bool = field(default=False, compare=False)
    # The published nodes it unpacks before it starts (``TaskControl.nodes``); the key holds their digests
    nodes: Dict[str, Dict[str, Any]] = field(default_factory=dict, compare=False)
    # The seeded nodes the rail serves its owner (``TaskControl.platform_nodes``), which the run asks for; the key
    # holds their digests too
    platform_nodes: Dict[str, Dict[str, Any]] = field(default_factory=dict, compare=False)
    # The published nodes that run in boxes of their own (``TaskControl.box_nodes``): it is handed their stand-ins.
    # The key holds their digests too
    box_nodes: Dict[str, Dict[str, Any]] = field(default_factory=dict, compare=False)
    # The requirement files of those nodes (``TaskControl.node_requirements``), which its task file carries.
    # Not in the key: they are part of the node versions the key and the rail already name
    node_requirements: Dict[str, Dict[str, str]] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class Drain:
    """
    An engine a control's spec moved off while requests through the control were still open there.

    The control keeps its hold on that engine for them alone: their frames
    still go to it (each open pipe's record names its engine), their pipe
    events still route to the control, and they finish on the IGlobals they
    opened on. The hold is released through the one hold rule when the last
    of them ends (``TaskServer.settle_drains``).

    Attributes:
        engine: The engine the requests are open on.
        global_key: The global key they opened under.
        index_map: Author id <-> stack index of the pipeline they opened
            under: their flow events name components as that pipeline did,
            whatever the control's new pipeline calls its stack indexes.
        since: When the drain began (``time.time()``): the monitor shows how
            long requests have been finishing there.
    """

    engine: 'TaskEngine'
    global_key: str
    index_map: Optional[IndexMap] = field(default=None, compare=False)
    release: Optional[Any] = field(default=None, compare=False)
    since: float = field(default_factory=time.time, compare=False)


# ==== The control ==============================================================


@dataclass
class TaskControl:
    """
    The caller's view of a run, holding exactly one engine.

    Attributes:
        id: Display id: the address.
        control_id: The handle (plan section 1): ``=control/<32 hex>`` minted at
            creation, what the caller gets in the ``token`` slot and names on
            every verb; the registry key. Transient, never persisted.
        key: The registry key: the control id.
        client_id: The launching user's id (equal to ``userId`` on every run of a sent pipeline).
        developer_id: The address namespace.
        address: ``developerId.pipelineId.source``: the public name a NAME
            call resolves through the caller's rungs.
        userId / teamId / orgId: The run's row of the rung table (plan 8.3):
            the ledger user (also the environment's user layer; '' for a run
            with no caller but the publisher of an unattended ``@me`` run),
            the ledger team ('' on ``@org`` and ``@public``) and the paying
            org (also the environment's org). The owner id is one of them:
            ``owner_id``.
        caller_id: The caller this control runs for ('' for a run with no
            caller: a schedule, a run-now, a listener). Every control runs
            for exactly one caller (plan 8.3); on the me, team and org rungs
            it is part of the index key.
        env_team: The environment's team layer: the caller's home team, the
            publication's team for a run with no caller ('' for none).
        run_kind: Read-only: ``'deploy'`` for a control that serves a
            publication (``deployment``), ``'dev'`` for one whose pipeline
            the call sent. Nothing decides on it; it names the run's
            continuum on the wire (task events, task rows, the run log, the
            monitor keys).
        owner_kind: ``'user'``, ``'team'`` or ``'org'``: who owns the run,
            where it lives (its log tree, its files) and who watches it.
        rung: ``'me'``, ``'team'``, ``'org'`` or ``'public'``: stamped from
            the audience that answered, never derived; a pipeline the caller
            sends is on ``'me'``.
        trigger: What fired a deployment run (``''``, ``'manual'``, ``'schedule'``, or
            ``'submit'`` for a name call started from a published artifact).
        launch_type: How it was started (execute: every start is).
        project_id / source / provider: The pipeline's short id, entry
            component and that component's provider.
        pipeline: The spec this control submitted.
        config: The component config AS THE SPEC STORES IT by STACK INDEX
            (``engine_key.stack_order``, the order the task file writes): what
            the frame that starts a binding carries to the engine as
            ``_caller.config`` (plan 5.3); the engine resolves it against the
            node schemas itself.
        config_hash: sha256 of the sort-keyed JSON of the RESOLVED config by
            stack index (defaults applied): the configuration half of the
            identity, so a spelled-out default is not another control.
        global_key: A fingerprint of this control's resolved configuration,
            stamped on every frame. The engine keys an IGlobal by control,
            org, user AND this, so a request always runs on one built from
            its own frame's configuration, and a changed configuration also
            releases every caller's IGlobal of the control (``global_key_of``
            over ``resolved_caller_config()``): two controls whose nodes
            resolve to the same values carry the same key
            however their specs spell them - and still never share an
            IGlobal, since the control is part of its key too. It rides
            every frame's ``_caller.globalKey``; ``refresh_global_key``
            recomputes it.
        credentials: Each node with a credential, by node id, resolved
            with the spec as one ``NodeCredential``: the
            keyring row it runs on, the connection the node's name finds on
            the run's levels (``task_credentials.look_up``); its scopes, the
            catalog names its label carries and the targets read from its
            config (a collection); and the value its config
            carries under the reserved key ``credential`` (``{node,
            control, url, host, port, user, verify, scopes}``, ``scopes``
            the catalog names). Not secret; the credential fetch reads the row
            and scopes for each node of this control. The value names
            this control, so the global key hashes a control of its own for
            a pipeline with one.
        consent_basis: The consent grants the spec's start rested on and
            when it read them (``task_consent.ConsentBasis``), or None.
        spec_checked_at: Monotonic time the spec's start began its checks.
        parameters: The pipeline's ``parameters`` admission map (plan 5.2).
        trace_level: The control's trace level (plan 7.4).
        ttl: The control's idle ttl in seconds; 0 means no idle limit.
        last_activity: Monotonic time of the last request through this
            control: the control's OWN idle clock (plan 7.1).
        last_pipeline_event: Monotonic time of the last pipeline event of
            THIS control's work on its engine (0.0 = none): an event of one of
            its request trees, or any event of a self-driven engine, which only
            its one control holds (``TaskEngine._credit_pipeline_event``). It
            counts as activity unless the run is on the deploy rail
            (``idle_seconds``).
        expiry_gen: The control's entry in the server's idle-expiry heap
            (0 = not scheduled); a heap entry with another value is stale.
        inflight: Requests running through this control right now. While
            one runs the idle clock is held: a call longer than the ttl is
            never expired mid-flight (``begin_request``/``end_request``).
        registered_at: Monotonic time the control was registered, or the
            earlier moment its deployment's state was read when a trusted
            dispatch started it: a deployment revoked after this moment makes
            the control unavailable (plan 7.2, the kill switch).
        deployment: The deployment this control resolved through, if any.
        version: The artifact version a published rung started from (None for a sent pipeline).
        pinned: True when ``version`` was named by the call (``:<version>``),
            the rung's published one included (plan 3.2): the index key, the
            monitor key and the run-log stream carry it, and a promotion never
            moves the control.
        roots: The physical roots the pipeline's declared ``roots`` resolved
            to through the run's OWNER when the control started (plan 2.5,
            ``file_store.declared_roots``). They are checked, not used: an
            entry the owner cannot reach refuses the start, and an existing
            control is reused only for the same roots. ``self.files`` does not
            reach them; a node's files live in ``.node-storage`` only.
        listing: The store listing of that version (``free`` for a sent
            pipeline and for a publication with no store block).
        app_id: The app a sent pipeline was started for (the call's
            ``appId``: attribution only, its grammar checked); '' for a run
            started for no app, and on every published rung, where the
            publication is what earns. It rides the trace owner and the
            usage rows (``app_id``), is part of the index key and of the
            usage key, and the run's ``developer_id`` is the app's
            namespace. A control never changes its app.
        by_reference: The app pipe this control's run loaded, when the
            server loaded it from a version it serves the caller (R252);
            None for every run whose pipeline the call sent. Set by the
            server's resolver only, never from arguments, and never
            changed: it puts :data:`REF_SUFFIX` and its version on the index key.
        sent_from: The app this control's run was sent from and its
            publisher (:class:`AppOrigin`); None for a run sent with no mark
            (the builder, the CLI, an SDK) and on every published rung.
            Never changed; a request with another origin never reuses the
            control. Consent reads it through ``task_origin.sent_from_app``.
        isolated: True when the call asked for an isolated run
            (``--isolated`` in its ``args``): its engine is the caller's own
            (``hash+<properties>:<callerId>``) and the caller's ``threads`` and
            ``args`` apply there. False runs on a shared engine, or on its
            control's own when the source drives itself, on standard settings.
        subscription_allowed_at: Monotonic time the caller's subscription to
            a paid listing was last confirmed (0.0 = never).
        task: The ONE engine this control holds. It may be an engine that
            stopped on its inactivity timer or crashed after it confirmed
            running; the next request starts it again under the same key.
            After a restart moved the spec to another engine (``moved_to``)
            it is the engine the control ran on before, held only while
            requests opened there are still open (``draining``).
        engine_starting: How many requests through this control wait in the
            start gate for its engine to start; nonzero reads 'starting'.
        moved_to: The engine a restart moved this control's spec to, or
            None. Nothing is started by the restart: the next request
            through the control starts or joins that engine.
        draining: The engines this control's spec moved off while requests
            through it were open there, each held until its last one ends.
        restarting: Set while a restart (or a submit's other values) puts its
            spec on the control and tells its listeners that the run moved; a
            request that would start or join the engine the restart moved it
            to waits for it, so the moved run's ``end`` reaches every listener
            before the new engine's ``begin`` can. Set too while a request
            that joined a running engine, or a new control's start that
            attached to one, tells the control's ``begin``, so a later move's
            ``end`` never overtakes it. Only whoever set it clears it: a later
            restart of the control waits for it before setting its own.
        restart_seq: Monotonic arrival counter bumped before a restart's first
            await so an earlier restart whose checks finish after a newer one
            already applied can tell it was superseded (``restart_applied``).
        restart_applied: Highest ``restart_seq`` whose spec was applied to this
            control.
        stopping: How many stops are ending the control
            (``TaskServer.stop_task``), set before a stop's first await. While
            it is nonzero a restart, or a submit's values, is refused
            (TASK_STOPPED): either could move the control onto a new engine
            the stop never stopped. A stop whose engine did not finish
            stopping in time leaves it set, for the cleanup pass.
        lifecycle: Held while one task-lifecycle event of the control
            (``apaevt_task`` begin, end or restart) goes out to every
            connection (``TaskServer.broadcast_task_event``). The server and
            the engine send them from separate tasks; under it the next one
            waits for the whole fan-out of the one before, so no connection
            hears them in another order, and one the control no longer takes
            is dropped there.
        run_ended: Whether the last lifecycle event delivered to the control
            was an ``end`` (its engine's or the server's), recorded under
            ``lifecycle``: a ``begin`` or ``restart`` clears it. The server's
            own ``end`` (a removal, a restart's move) goes out only while it
            is False, so no listener hears a run end twice, whatever state
            the engine is in.
        run_engine: The engine whose run the control's listeners last heard
            begin (its engine's ``begin``, or the server's for a join),
            recorded under ``lifecycle`` (R222). An engine's ``end`` reaches
            the control by it, not by the control's current hold: the run
            that began there ends there, even once a request moved the hold
            to a successor. A successor's ``begin`` reaching a control whose
            run there was never told ended tells that ``end`` first.
        run_version: The version that run was told with, by its ``begin`` or
            a ``restart``, recorded under ``lifecycle``: what its ``end``
            names (``ended_body``), since a move puts the new version on the
            control before its listeners hear that the old run ended.
        unlogged_moves: The version moves not yet written to the run's log,
            which was not open when they were made (``run_log.record_moves``).
    """

    # Display id: the address
    id: str = ''

    # The handle and the registry key (one and the same): minted at creation
    control_id: str = ''
    key: str = ''

    # Connection identifier (the launching user's id on every run of a sent pipeline)
    client_id: str = ''

    # The address. It omits the owner on purpose: the same address names
    # different controls for different callers, and the resolver picks the
    # caller's own through the owner-filtered index (``index_key``).
    developer_id: str = ''
    address: str = ''

    # The run's row of the rung table (plan 8.3): the ledger user, the
    # ledger team and the paying org; the caller it runs for and the team
    # layer of its environment
    userId: str = ''
    teamId: str = ''
    orgId: str = ''
    caller_id: str = ''
    env_team: str = ''

    # Owner scope ('user' | 'team' | 'org'), whatever the run serves: a sent
    # pipeline is user-owned, a publication's run may be user-owned (@me, a
    # caller's @public), team-owned (@team) or org-owned (@org, an unattended
    # @public). Every start stamps it; an unstamped one reads as a user's
    owner_kind: str = ''

    # The rung that answered (stamped from the audience, plan 8.3; ``me`` for
    # a sent pipeline) and what fired a deployment run
    rung: str = 'me'
    trigger: str = ''

    # Launch type: every start is execute
    launch_type: LAUNCH_TYPE = LAUNCH_TYPE.EXECUTE

    # The pipeline this control submitted
    project_id: Optional[str] = None
    source: Optional[str] = None
    provider: Optional[str] = None
    pipeline: Optional[Dict[str, Any]] = None

    # The stored component config by stack index (delivered to the engine on
    # the open, plan 5.3) and the hash of its resolved view: the configuration
    # half of the identity (plan section 1). Per control, never in the engine key
    config: List[Dict[str, Any]] = field(default_factory=list, repr=False, compare=False)
    config_hash: str = ''

    # The key of the IGlobals this control's bindings run on: the hash of
    # its resolved configuration (``resolved_caller_config()``), so every
    # control of the same resolved configuration shares them. Rides every
    # frame's _caller; recomputed by ``refresh_global_key`` whenever
    # ``config`` changes. Empty until the start computes it
    global_key: str = ''

    # Caller-side run settings: never part of the engine key
    parameters: Dict[str, Any] = field(default_factory=dict)
    trace_level: Optional[str] = None
    # Idle time-to-live in seconds, a fraction kept (parse_ttl); 0 is no idle limit
    ttl: float = 0

    # Each credentialed node's keyring row, scopes and resolved value, by node
    # id, resolved with the spec as one record. The map is replaced whole in
    # one assignment, never changed in place: the credential fetch reads a
    # node's row and scopes from it, and one record never pairs a row with
    # another spec's scopes
    credentials: Dict[str, 'NodeCredential'] = field(default_factory=dict, repr=False, compare=False)

    # The consent grants the spec's start rested on and when it read them (task_consent.require_consent); None when
    # it rested on none. Read once, when the control is registered or a restart puts the spec in place
    consent_basis: Optional['ConsentBasis'] = field(default=None, repr=False, compare=False)

    # Monotonic time the spec's start began its checks (TaskServer._build_spec): a release stamped after it (a
    # personal publication's publisher who left) refuses the control's registration or the restart's put-in-place
    spec_checked_at: float = field(default=0.0, repr=False, compare=False)

    # The pipes this control has open, by slot (plan 3.1 P1/P2), and what its
    # bindings did so far (plan 7.5). An engine numbers its own slots, so one
    # slot can name a pipe open on each engine the control holds (the engine
    # of its spec and one a restart moved it off): every record is kept until
    # its pipe ends, and a frame resolves to the one its tree names
    open_pipes: Dict[int, List[OpenPipe]] = field(default_factory=dict)
    # The pipes that ended when their engine gave their slot to a later open, by traceId, newest last (capped):
    # a late frame of one is answered by that engine, which knows whether it reaped the pipe idle
    handed_on: Dict[str, OpenPipe] = field(default_factory=dict, repr=False, compare=False)
    stats: ControlStats = field(default_factory=ControlStats)

    # The resolved config views of the components the parameters map targets,
    # built on first use and dropped when the pipeline changes: the schema is
    # resolved once per component for the control's life, not once per request
    param_views: Dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    # Author id <-> stack index for this control's pipeline (C.23), built on
    # first use and dropped when the pipeline changes (``index_map``)
    index_cache: Optional[IndexMap] = field(default=None, repr=False, compare=False)

    # When the caller's org was last confirmed to hold the subscription to a paid
    # listing (monotonic, plan 8.4): a request within CONST_SPEND_ALLOW_SECONDS of
    # it asks no question, and a refusal is never cached. (The paying org's credit
    # is not kept per control: the server's credit watch holds it per org.)
    subscription_allowed_at: float = 0.0

    # The control's own idle clock and its idle-expiry heap entry: activity
    # through one control never keeps another alive (plan 7.1)
    last_activity: float = field(default_factory=time.monotonic)
    # The last pipeline event of this control's own work: another holder's
    # events on the same engine never move it
    last_pipeline_event: float = 0.0
    expiry_gen: int = 0
    inflight: int = 0
    registered_at: float = 0.0

    # The deployment this control resolved through, if any, and its version
    deployment: Optional[DeploymentRef] = None
    version: Optional[int] = None
    pinned: bool = False

    # The published nodes the spec names, as the caller's rungs served them at its start
    # (node_store.resolve_kinds), each with its definition and schema unless the engine has it
    nodes: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    # The seeded nodes the spec names, as the caller's rungs served them at its start
    # (node_store.resolve_kinds): what the run is handed when it asks for its nodes (node_fetch), each with
    # its definition and schema unless the engine has it
    platform_nodes: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # The published nodes that run in boxes of their own; ``nodes`` holds the others (``node_bundle.split``)
    box_nodes: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    # The requirement and override files of the nodes above, published and seeded, by the node's folder
    # name: {module: {path inside the node: text}} (node_store.requirement_files). The run's task file
    # carries them, so the run installs before it has downloaded a node. A node with none has no entry
    node_requirements: Dict[str, Dict[str, str]] = field(default_factory=dict)

    # The keyring rows a node's fetch served to a caller other than the control's own (their own row, chosen at
    # fetch time): a write of one reaches this control's IGlobals too (TaskServer.connection_changed)
    caller_rows: Set[str] = field(default_factory=set, repr=False)

    # The declared roots, resolved through the owner when the control started
    # (plan 2.5): ``self.files`` reaches them and nothing else beyond its anchor
    roots: Tuple['DeclaredRoot', ...] = ()

    # The store listing of that version (plan 8.4); free for a sent pipeline
    listing: Listing = field(default_factory=Listing)

    # The app a sent pipeline was started for: who the usage is attributed to
    # beside the payer
    app_id: str = ''

    # The app pipe the server loaded for a by-reference run (R252); None
    # when the call sent the pipeline
    by_reference: Optional[AppPipeRef] = None

    # The app the run was sent from and its publisher; None for a run with no mark
    sent_from: Optional[AppOrigin] = None

    # The run asked for an engine of its caller's own (``--isolated`` in its
    # args): the caller's threads and args apply there. Otherwise the run is
    # on a shared engine (a self-driven source's is its control's), on
    # standard settings
    isolated: bool = False

    # The ONE engine this control holds
    task: Optional['TaskEngine'] = None

    # The engine carrying this control's active profiling session, if any
    profile_engine: Optional['TaskEngine'] = field(default=None, repr=False, compare=False)

    # The requests through this control starting its engine, counted so the
    # first to leave the start gate does not clear the state of the others
    engine_starting: int = 0

    # The engine a restart moved the spec to; the next request starts or
    # joins it (None while the control runs on the engine of its spec)
    moved_to: Optional[EngineShape] = field(default=None, repr=False, compare=False)

    # The engines the spec moved off while requests were still open there:
    # each keeps this control's hold until its last request ends
    draining: List[Drain] = field(default_factory=list, repr=False, compare=False)

    # Set while a restart applies its spec and announces the move, or while a
    # join tells the run began: the next engine's start waits for a move, so
    # the moved run's end is told first, and a later restart waits for either
    # before setting its own
    restarting: Optional[asyncio.Event] = field(default=None, repr=False, compare=False)
    restart_seq: int = field(default=0, repr=False, compare=False)
    restart_applied: int = field(default=0, repr=False, compare=False)

    # How many stops (a terminate, an idle expiry) are ending this control:
    # while any is, a restart or a submit's values are refused
    stopping: int = field(default=0, repr=False, compare=False)

    # Held while one task-lifecycle event of this control (begin, end,
    # restart) goes out to every connection, so the next one starts only
    # after it: no connection hears two of them in another order
    lifecycle: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)

    # Whether the last lifecycle event delivered to this control was an end
    run_ended: bool = field(default=False, repr=False, compare=False)

    # The engine whose run the control's listeners last heard begin
    run_engine: Optional['TaskEngine'] = field(default=None, repr=False, compare=False)

    # The version of the run the control's listeners last heard begin or restart
    run_version: Optional[int] = field(default=None, repr=False, compare=False)

    # The version moves its run log was not open to take (``run_log.record_moves`` writes them when it next opens)
    unlogged_moves: List[Dict[str, Any]] = field(default_factory=list, repr=False, compare=False)

    @property
    def run_kind(self) -> str:
        """
        ``'deploy'`` for a control that serves a publication, ``'dev'`` for one whose pipeline the call sent.

        Read from ``deployment``, which a control keeps for its life (a move
        to the caller's sent-pipeline key drops it with the rest of its
        identity). It names the run's continuum on the wire: task events,
        task and running rows, the run-log stream and the monitor keys.
        """
        return 'deploy' if self.deployment is not None else 'dev'

    @property
    def owner_type(self) -> str:
        """``'user'``, ``'team'`` or ``'org'``: who owns this control; a user when no start stamped it."""
        return self.owner_kind or 'user'

    @property
    def owner_id(self) -> str:
        """
        The identity that OWNS this control (plan 8.3): the user of a
        user-owned run, the team of a team-owned run (the ledger team there is
        always that team), the org of an org-owned run (the paying org there
        is always that org); never the attribution teamId of a user-owned
        run. Monitor keys, the registry key and identity lookups scope by it.
        """
        kind = self.owner_type
        if kind == 'team':
            return self.teamId
        if kind == 'org':
            return self.orgId
        return self.userId

    @property
    def pinned_version(self) -> Optional[int]:
        """The version a PINNED run serves, the one its call named (plan 3.2, C.36); None for a call that named none and a sent pipeline."""
        return self.version if self.pinned else None

    @property
    def index_key(self) -> str:
        """The owner-filtered index key a name resolves through (plan 7.5; see ``control_key``)."""
        return control_key(
            self.rung,
            self.owner_id,
            self.address,
            self.caller_id,
            self.pinned_version,
            self.app_id,
            ref_version=None if self.by_reference is None else self.by_reference.version,
        )

    @property
    def display_name(self) -> str:
        """What this control is called where a shared engine has no name of its own: its pipeline's name, else its address."""
        return str((self.pipeline or {}).get('name') or self.address or self.id)

    @property
    def index_map(self) -> IndexMap:
        """
        Author component id <-> stack index for this control's pipeline (C.23).

        The engine speaks stack indexes (a trace's component, the open's
        config, the status it aggregates); this control's user sees the ids
        THEY wrote, whatever ids the engine's first starter wrote. Built from
        the engine's canonical walk (``engine_key.index_map_of``), the same
        order the task file and ``config`` follow, once per pipeline.
        """
        if self.index_cache is None:
            self.index_cache = index_map_of(self.pipeline or {}, self.source)
        return self.index_cache

    def author_flow(
        self,
        body: Dict[str, Any],
        engine: Optional['TaskEngine'] = None,
        index_map: Optional[IndexMap] = None,
    ) -> Dict[str, Any]:
        """
        A flow event body as this control's user wrote the pipeline: stack indexes become author ids (C.23).

        ``component`` names a component on ``enter``/``leave`` and the object
        on ``begin``/``end``; ``pipes`` is the object name followed by the
        component stack. Only components are translated. An event from an
        engine a restart moved the control off (a request still open there,
        ``draining``) is named by the pipeline that request opened under.

        Args:
            body: This control's copy of an ``apaevt_flow`` body, updated in place.
            engine: The engine the event came from, or None for the control's own.
            index_map: The request's original component map, when retained past drain removal.

        Returns:
            The same body.
        """
        # Step 1: the names of the pipeline the event's request opened under: the trace's own map, a drained engine's, else this one's
        if index_map is not None:
            names = index_map
        else:
            drained = next((drain.index_map for drain in self.draining if drain.engine is engine), None)
            names = drained if drained is not None else self.index_map

        # Step 2: the components it names, by those names
        if body.get('op') in ('enter', 'leave'):
            body['component'] = names.author(body.get('component'))
        pipes = body.get('pipes')
        if isinstance(pipes, list) and pipes:
            body['pipes'] = pipes[:1] + [names.author(name) for name in pipes[1:]]
        return body

    def own_nodes(self) -> ContextManager[None]:
        """
        A block in which the node lookups see this control's own nodes: the ones its spec resolved at its start.

        The seeded nodes (``platform_nodes``) and the published ones (``nodes``) its pipeline names, each
        with its definition and schema (``node_store.resolve_kinds``), served to the lookups made inside the
        block whatever request the block runs in.
        """
        # Deferred: the node store reads the account, which this module's importers need not load
        from . import node_store

        return node_store.using({**self.platform_nodes, **self.box_nodes, **self.nodes})

    def caller_config(self) -> List[Dict[str, Any]]:
        """
        The config a binding's first frame carries to the engine: ``config`` by stack index, for THIS control (plan 5.3).

        Each component's config as the spec stores it, and a node with a
        credential carries its resolved value under ``credential``; the
        engine builds this control's IGlobal set from it and keeps nothing it
        cannot rebuild from the next open.

        Returns:
            A new list, one config per component in stack order.
        """
        entries = copy.deepcopy(list(self.config))
        components = self.index_map.order((self.pipeline or {}).get('components', []) or [])

        # The credentialed nodes' values, which the stored config never holds
        return self._with_credentials(entries, components)

    def caller_config_by_id(self) -> Dict[str, Any]:
        """
        ``caller_config`` by component id: what a self-driven source's engine writes for each component in its task file.

        A ``listener`` or ``scan`` source drives itself: its endpoint, and the
        IGlobals its own work runs on, are built from the task file, never
        from an open (``TaskEngine._build_task``). Keyed by id, so the writer
        puts each config on the very component it was resolved for.

        Returns:
            ``{component id: config}``, one entry per component of the spec.
        """
        # The same stack order caller_config follows, so entry i is component i's
        components = self.index_map.order((self.pipeline or {}).get('components', []) or [])
        return {
            str(component.get('id') or ''): entry
            for component, entry in zip(components, self.caller_config())
            if isinstance(component, dict)
        }

    def resolved_caller_config(self) -> List[Dict[str, Any]]:
        """
        What the global key hashes: each component's config as its node RESOLVES it, for THIS control.

        By stack index, the same order as ``config``. Each entry is the view
        the node's schema resolves from the stored config (defaults applied,
        the active branch only, under the resolver's short names: the view
        ``config_hash`` hashes); and, for a node with a credential, its
        resolved value under ``credential``, which names this control, so
        such a pipeline never shares an IGlobal with another control. Each
        view is resolved here from the stored config itself, never taken from
        the parameters map's cache. An entry that is not a config object keys
        as the open carries it. What an open carries is still
        ``caller_config()``.

        Returns:
            A new list, one entry per component in stack order.

        Raises:
            ConfigError: A component's config does not resolve (a start
                refuses such a spec before it computes any key).
        """
        # Step 1: the components in stack order, beside the stored configs
        components = self.index_map.order((self.pipeline or {}).get('components', []) or [])
        resolved: List[Dict[str, Any]] = []
        for index, stored in enumerate(self.config):
            # Step 2: an entry that is not a config object keys as carried
            if not isinstance(stored, dict):
                resolved.append(copy.deepcopy(stored))
                continue

            # Step 3: the node's view of this very config, its resolved values, by the node's schema as the
            # control resolved it at its start
            component = components[index] if index < len(components) else {}
            with self.own_nodes():
                view = node_config.resolve_node_config(str(component.get('provider') or ''), stored)
            resolved.append(copy.deepcopy(view.to_dict()))

        # Step 4: each credentialed node's value, as the open carries it: it
        # names this control, so such a pipeline keys an IGlobal of its own
        return self._with_credentials(resolved, components)

    def _with_credentials(self, entries: List[Any], components: List[Dict[str, Any]]) -> List[Any]:
        """
        Put each credentialed node's resolved value under ``credential`` in its entry; take the key out of every other.

        The key is the server's (``rocketlib.config.CREDENTIAL_KEY``): a start
        refuses a pipeline that writes it, and this keeps any entry from
        carrying one the server did not put there.

        Args:
            entries: Config entries by stack index (``caller_config``'s or
                ``resolved_caller_config``'s own copies), changed in place.
            components: The components in the same stack order.

        Returns:
            ``entries``.
        """
        for index, component in enumerate(components):
            if index >= len(entries):
                break
            credential = self.credentials.get(str(component.get('id') or ''))
            entry = entries[index]
            # A converted store node's pinned endpoint key (O14/A9) goes to the engine only as the
            # key its run's connection fills it to, never as stored (fill_state_key)
            pin = entry.pop(STATE_KEY_FIELD, None) if isinstance(entry, dict) else None
            if credential is None:
                if isinstance(entry, dict):
                    entry.pop(CREDENTIAL_KEY, None)
                continue
            # A component stored with no config still carries its credential
            if not isinstance(entry, dict):
                entry = entries[index] = {}
            entry[CREDENTIAL_KEY] = copy.deepcopy(credential.value)
            # Deferred: task_credentials reads the egress types, which this module's importers need not load
            from .task_credentials import fill_state_key

            if pin is not None:
                # The node's rule, from its definition as the control resolved it at its start
                with self.own_nodes():
                    rule = state_key.state_key_rule(component.get('provider'))
                key = fill_state_key(pin, credential.account, rule)
            else:
                key = None
            if key is not None:
                entry[STATE_KEY_FIELD] = key
        return entries

    def refresh_global_key(self) -> str:
        """
        Recompute ``global_key`` from this control's config as it is now.

        Called whenever ``config`` is assigned: the start, once it is set. The
        key is the hash of the RESOLVED configuration
        (``resolved_caller_config``, see ``global_key_of`` for the bytes), so
        a spec that writes a default out shares with one that leaves it out.
        The caller of a change on a running engine also tells the server
        (``TaskServer.global_key_changed``), so the old key's IGlobals are
        released there when no other control still uses them.

        Returns:
            The new key (also stored on the control).
        """
        # The canonical hash of the resolved configuration is the key the
        # engine shares IGlobals by
        self.global_key = global_key_of(self.resolved_caller_config())
        return self.global_key

    # ==== The spec and the engines it runs on ======================================

    def identity_copy(self) -> 'TaskControl':
        """
        A new, unregistered control with this control's identity and none of its spec.

        What a restart checks a new spec on: everything that names the run
        (its id, address, owner, rung, attribution, deployment, launch type,
        isolation) is this control's, and nothing pipeline-derived, held or cached is
        shared with it, so a check that fails leaves this control untouched.

        Returns:
            The copy, holding no engine.
        """
        # Step 1: the identity, field by field: a dataclass copy would share
        # the mutable caches and records (open pipes, views, stats)
        return TaskControl(
            id=self.id,
            control_id=self.control_id,
            key=self.key,
            client_id=self.client_id,
            developer_id=self.developer_id,
            address=self.address,
            userId=self.userId,
            teamId=self.teamId,
            orgId=self.orgId,
            caller_id=self.caller_id,
            env_team=self.env_team,
            owner_kind=self.owner_kind,
            rung=self.rung,
            trigger=self.trigger,
            launch_type=self.launch_type,
            project_id=self.project_id,
            source=self.source,
            deployment=self.deployment,
            version=self.version,
            pinned=self.pinned,
            listing=self.listing,
            app_id=self.app_id,
            by_reference=self.by_reference,
            sent_from=self.sent_from,
            isolated=self.isolated,
            ttl=self.ttl,
            trace_level=self.trace_level,
        )

    def take_identity(self, identity: 'TaskControl') -> None:
        """
        Take whom ``identity`` runs for and where it lives: its row of the rung table and its publication link.

        What a control of a publication takes when a request gives it another pipeline: the identity a start
        of that pipeline stamped (``TaskServer.start_task``), so the control becomes the caller's sent one in
        place. Its id, its address and its pipeline are its own and stay; the spec goes on by ``put_spec``.
        Only ``ControlRegistry.move`` calls it on a registered control, so every index follows.

        Args:
            identity: A control carrying the identity to take (the start's checked copy).
        """
        # Step 1: the run's row of the rung table: who it runs for, who pays, whom the ledger names
        self.client_id = identity.client_id
        self.userId = identity.userId
        self.teamId = identity.teamId
        self.orgId = identity.orgId
        self.caller_id = identity.caller_id
        self.env_team = identity.env_team

        # Step 2: where it lives: its owner, rung and what started it
        self.owner_kind = identity.owner_kind
        self.rung = identity.rung
        self.trigger = identity.trigger

        # Step 3: the publication it serves through, if any, and that publication's listing
        self.deployment = identity.deployment
        self.version = identity.version
        self.pinned = identity.pinned
        self.listing = identity.listing
        self.app_id = identity.app_id
        self.sent_from = identity.sent_from
        self.subscription_allowed_at = identity.subscription_allowed_at

    def put_spec(self, spec: 'TaskControl') -> None:
        """
        Put a checked spec on this control: every field derived from the pipeline, every cache reset.

        The ONE place a live control's spec changes (a restart). ``spec`` is
        a control the server checked the new spec on (``identity_copy``). The
        control keeps its id, its registry entry, its holds, its idle clock,
        its counts and its caller-side settings (ttl, trace level), which the
        caller updates itself.

        Args:
            spec: The checked control whose pipeline and config this control takes.
        """
        # Step 1: the pipeline and what is read straight off it; its parameters
        # map is set up again and the views and index cache built for the old
        # pipeline are dropped with it
        self.pipeline = spec.pipeline
        self.provider = spec.provider
        self.setup_declared_parameters()

        # Step 2: the configuration the opens carry, its identity and the key
        # the engine shares IGlobals by, all computed together by the check
        self.config = [dict(entry) for entry in spec.config]
        self.config_hash = spec.config_hash
        self.global_key = spec.global_key

        # Step 3: what the check resolved for the run: its declared roots,
        # whether it is isolated (its engine key was built on it), its node
        # versions and each node's credential. A spec checked on another control has
        # credential values that name that control: they are this one's from
        # here, and the key that hashes them is computed again. Each node's
        # row, scopes and value move as one record, in one assignment: the
        # credential fetch reads them
        self.roots = spec.roots
        self.isolated = spec.isolated
        self.nodes = dict(spec.nodes)
        self.platform_nodes = dict(spec.platform_nodes)
        self.box_nodes = dict(spec.box_nodes)
        self.node_requirements = dict(spec.node_requirements)
        self.credentials = {
            node: replace(credential, value={**copy.deepcopy(credential.value), 'control': self.control_id})
            for node, credential in spec.credentials.items()
        }
        self.consent_basis = spec.consent_basis
        self.spec_checked_at = spec.spec_checked_at
        if self.credentials and spec.control_id != self.control_id:
            self.global_key = global_key_of(self.resolved_caller_config())

    @property
    def moved(self) -> bool:
        """True when a restart moved this control's spec to another engine that no request has started or joined yet."""
        return self.moved_to is not None

    @property
    def spec_engine_key(self) -> str:
        """The engine key this control's spec runs on: the one it moved to, else its engine's ('' without one)."""
        # A moved spec runs on the engine its next request starts or joins
        if self.moved_to is not None:
            return self.moved_to.key
        return self.task.engine_key if self.task is not None else ''

    def finishing_on(self, engine: Optional['TaskEngine']) -> bool:
        """
        Whether this control holds ``engine`` only to finish requests opened there before its spec moved.

        Args:
            engine: An engine.

        Returns:
            True when ``engine`` is one of the control's drains.
        """
        return engine is not None and any(drain.engine is engine for drain in self.draining)

    def held_engines(self) -> List['TaskEngine']:
        """
        Every engine this control holds a hold on: its engine and each engine it drains, once each.

        Returns:
            The engines, its own first.
        """
        # Step 1: its own engine, when the hold is still there (an engine
        # it moved off and released is not held)
        held: List['TaskEngine'] = []
        if self.task is not None and self.key in self.task.holds:
            held.append(self.task)

        # Step 2: the engines it finishes requests on
        for drain in self.draining:
            if all(drain.engine is not engine for engine in held):
                held.append(drain.engine)
        return held

    @property
    def billing(self) -> BillingAttribution:
        """
        The paying unit and the ledger's user and team for this control (plan 8.3).

        Attribution rides the control, never the engine and never the
        request: every control runs for exactly one caller, so two callers of
        one team publication are two controls and two attributions.
        """
        return BillingAttribution(org_id=self.orgId, team_id=self.teamId, user_id=self.userId)

    def run_identity(self) -> Dict[str, Any]:
        """
        Where this run lives, as every task event and running-snapshot row tells it.

        The full address (``acme.myPipe.dropper_1``) is what a client matches
        a run to its own pipeline by: ``project_id`` and ``source`` alone are
        not unique across developers (``store.myPipe.dropper_1`` is another
        run). The rung says which ladder step serves it (``me`` for a
        pipeline the caller sent, as for their own publication), and a
        publication's run adds the registry version it serves and, for a
        ``:N`` call, that it is pinned.

        Returns:
            ``{address, rung, version?, pinned?}``.
        """
        identity: Dict[str, Any] = {'address': self.address or '', 'rung': self.rung or ''}
        if self.version is not None:
            identity['version'] = self.version
            if self.pinned:
                identity['pinned'] = True
        return identity

    @property
    def place(self) -> str:
        """
        Which copy answers through this run, for a sentence a caller reads.

        A publication's run names its rung and version (``@team team-1, version 3``); the caller's own sent
        pipeline, which answers their calls by name on ``@me`` too, says it is that.
        """
        if self.deployment is None:
            return 'your sent pipeline on @me'
        team = f' {self.teamId}' if self.rung == 'team' and self.teamId else ''
        version = f', version {self.version}' if self.version is not None else ''
        return f'@{self.rung}{team}{version}'

    def ended_body(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """
        An ``end`` body naming the version whose run ended, not the one the control has moved to since.

        A move puts the new version on the control before its listeners hear
        that the old run ended, and an engine's own end can arrive later still.

        Args:
            body: The ``apaevt_task`` ``end`` body.

        Returns:
            The body; a copy when it named another version.
        """
        if self.run_version is None or body.get('version', self.run_version) == self.run_version:
            return body
        return {**body, 'version': self.run_version}

    def connections(self) -> Dict[str, Dict[str, str]]:
        """
        The connection each credentialed node of the run resolved, by node id: its id, name and level, never a secret.

        Read from ``credentials``, the map the spec's checks resolved (a restart in place replaces it with its
        spec), so it names what the run runs on now.

        Returns:
            ``{node id: {id, name, level}}``: the keyring row's id, the connection's name as stored and whose it
            is (``user``, ``team`` or ``org``); empty when no node of the run is credentialed.
        """
        return {
            node_id: {
                'id': str(credential.account.row_id),
                'name': str(credential.account.name),
                'level': str(credential.account.scope),
            }
            for node_id, credential in self.credentials.items()
        }

    def publication(self) -> Tuple[str, Optional[int]]:
        """
        The publication this control serves through, for the usage row (plan 8.2).

        A request's usage row is keyed by the publication that answered it,
        so a caller who used Staging and then Production on one day holds two
        rows, not one with a flipping context. A sent pipeline's run serves
        through no publication and reports neither part.

        Returns:
            ``(audience, version)``: the deployment's audience
            (``=user/<uid>``, ``=team/<tid>``, ``=org/<oid>`` or ``@public``)
            or ``''``, and the artifact version or None.
        """
        return self.audience, self.version

    @property
    def audience(self) -> str:
        """The audience of the publication this control serves through; ``''`` for a sent pipeline's run."""
        return self.deployment.team_id if self.deployment is not None else ''

    @property
    def owner(self) -> str:
        """The owner string of this control (``=user/<uid>``, ``=team/<tid>`` or ``=org/<oid>``); ``''`` when it has no owner id."""
        owner_id = self.owner_id
        return compose_owner(self.owner_type, owner_id) if owner_id else ''

    # ==== Idle tracking ===========================================================

    @property
    def ages_engine(self) -> bool:
        """
        Whether this control's hold lets its engine age on the engine's inactivity timer.

        False on the deploy rail (``trigger`` ``schedule`` or ``manual``): a
        scheduled or run-now run receives no client requests, so nothing
        would restart the timer while its listener or its scan works inside
        the engine, and a run window longer than the timer would be cut
        short. Its own ttl (the run window) still ends it. A name call
        (``submit``, or no trigger) ages as any request-driven control does.
        The hold's ttl decides too: a ttl-0 hold never ages
        (``TaskEngine.acquire``).
        """
        return self.trigger not in DEPLOY_RAIL_TRIGGERS

    def touch(self) -> None:
        """
        Record a request through this control: O(1).

        Only the timestamp moves. The server's idle-expiry heap re-reads it
        when the control's scheduled deadline comes up, so activity never
        touches the heap. The engine notes the time too: it restarts the
        engine's own inactivity timer.
        """
        # Step 1: the control's own idle clock restarts
        now = time.monotonic()
        self.last_activity = now

        # Step 2: the held engine dates its idle time from its latest activity
        if self.task is not None:
            self.task.note_activity(now)

    def check_params(self, params: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
        """
        Admit per-call ``params`` by PUBLIC NAME against this control's ``parameters`` map.

        The map half of plan 5.4 item 5: a name the pipeline does not expose
        is refused here, never silently dropped, before anything reaches the
        engine. The descriptor half (type, bounds, an array's items, which
        branch a selector reaches) is ``resolve_params``.

        Args:
            params: The caller's ``params`` (public name -> value), or None.

        Returns:
            The admitted params, a copy; empty when none were given.

        Raises:
            TaskError: TASK_PARAM_REJECTED with ``errors=[{name, reason}]``
                for every unknown name, and for a value that is neither a
                scalar nor a whole list (an array parameter, plan 5.1).
        """
        if not params:
            return {}
        if not isinstance(params, Mapping):
            raise TaskError(
                TaskError.PARAM_REJECTED,
                f'params rejected on {self.address!r} ({self.place}): params must be a mapping of public name to value',
                address=self.address,
                errors=[{'name': '', 'reason': 'params is not a mapping'}],
            )
        errors = []
        for name, value in params.items():
            if name not in self.parameters:
                errors.append({'name': str(name), 'reason': 'not a parameter of this pipeline'})
            elif isinstance(value, (dict, tuple, set)):
                errors.append({'name': str(name), 'reason': 'a parameter value is a scalar or a whole list'})
        if errors:
            names = ', '.join(e['name'] for e in errors)
            raise TaskError(
                TaskError.PARAM_REJECTED,
                f'params rejected on {self.address!r} ({self.place}): {names}',
                address=self.address,
                errors=errors,
            )
        return dict(params)

    def resolve_params(self, admitted: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
        """
        The per-node map of admitted params the engine applies (plan 5.4 item 5, the descriptor half).

        Each value is validated against its leaf's descriptor through the
        node's resolver; a target that is not a ``param``-flagged key is
        refused. The result keys each node's values by the leaf's schema path,
        which ``IInstanceBase.settings`` overlays.

        The ``parameters`` map targets the ids THIS control's pipeline was
        written with (published maps stay in author ids); the engine knows
        the component at that STACK INDEX by the id its first starter wrote,
        which is what its node reads as ``config.node.id``. So each target
        goes author id -> stack index (this control's map) -> the engine's id
        at that index (C.23, ``engine_targets``); on one owner's private
        engine the two are the same id.

        Args:
            admitted: Params already admitted by name (``check_params``).

        Returns:
            ``{nodeId: {path: value}}`` keyed by the engine's ids; empty when
            none were given.

        Raises:
            TaskError: TASK_PARAM_REJECTED with ``errors=[{name, reason}]``.
        """
        if not admitted:
            return {}
        # Each target's leaf by its node's schema, as the control resolved the node at its start
        with self.own_nodes():
            per_node, errors = resolve_call_params(self.pipeline or {}, self.parameters, admitted, self.param_views)
        if errors:
            names = ', '.join(e['name'] for e in errors)
            raise TaskError(
                TaskError.PARAM_REJECTED,
                f'params rejected on {self.address!r} ({self.place}): {names}',
                address=self.address,
                errors=errors,
            )
        return self.engine_targets(per_node)

    def engine_targets(self, per_node: Mapping[str, Any]) -> Dict[str, Any]:
        """
        Re-key a per-node map from this control's author ids to the held engine's ids, through the stack index (C.23).

        Args:
            per_node: ``{authorId: values}``.

        Returns:
            ``{engineId: values}``; an id outside the stack, or no engine map
            to read, keeps its author id.
        """
        engine = self.task
        engine_map = getattr(engine, 'index_map', None) if engine is not None else None
        if not isinstance(engine_map, IndexMap):
            return dict(per_node)
        own = self.index_map
        out: Dict[str, Any] = {}
        for node_id, values in per_node.items():
            index = own.to_index(node_id)
            target = engine_map.to_id(index) if index is not None and index < own.stacked else None
            out[target or node_id] = values
        return out

    def project_status(
        self,
        status: Dict[str, Any],
        shared: bool,
        tokens: Optional[Dict[str, Any]] = None,
        advisory: Optional[Dict[str, int]] = None,
        in_flight: Optional[int] = None,
        notes: Optional[List[Any]] = None,
        *,
        multi_holder: bool = False,
    ) -> Dict[str, Any]:
        """
        The status body THIS control's holders may see (plan 7.5).

        Every holder gets the engine's availability, and a body named for its
        own pipeline (``display_name``), on a private engine too: two
        controls of one owner may hold one private engine, whose own name is
        only the first holder's. On a private engine the
        engine's counters are the owner's own work and pass through. On a
        shared engine they are every holder's work: the counts become this
        control's own (``requestsInFlight`` among them: this control's
        requests not answered yet), the tokens this control's own share (R107), rates and
        engine-level diagnostics (warnings, errors, component stats, slowest
        documents, metrics, the status message, the exit text) are scrubbed,
        the body names this control, and no holder count rides anywhere
        (``pipeflow`` is empty). A crashed listener's restart notice
        (``TaskEngine.listener_restart_notice``) names no holder's data, so
        it stays the status message (and at the cap the exit text).

        On every engine, private or shared, ``inFlightCount`` is how many of
        this control's own requests are still open (``ControlStats.in_flight``),
        and ``advisoryUsage`` is this control's own measured counts (R520): the engine keeps no engine-wide
        map, because a shared engine serves callers of other orgs and nothing
        crosses an org. On a shared engine, where the holder does not own the
        pipe, the counts are per provider (``llm.<kind>:<provider>``), the
        model ids folded away (D50); the owner of a private engine sees each
        model.

        Args:
            status: The engine's ``TASK_STATUS`` as a dict (not modified).
            shared: Whether the engine is shared (its key names no owner).
            tokens: On a shared engine, what this control was charged there
                (``TaskEngine.control_tokens``); None shows no tokens.
            advisory: What was measured for this control there
                (``TaskEngine.control_advisory``); None shows none.
            in_flight: On a shared engine, this control's requests the engine
                that produced ``status`` has not answered yet
                (``TaskEngine.control_in_flight``). The engine passes its own
                when it emits a status, because the control may have moved to
                another engine since; None reads the control's current engine.
            notes: Pre-merged notes list for this control on a private engine;
                None merges this control's per-control notes from its current engine.

        Returns:
            The projected status body.
        """
        body = dict(status)
        # Step 1: the availability projection every holder is entitled to
        body['engine'] = {'availability': self.engine_state}
        # Step 1e: this control's own requests still open on its engine, so a holder can tell a run
        # with nothing in progress from one that is working, on a shared engine too
        body['inFlightCount'] = self.stats.in_flight
        # Step 1c: this control's own measured counts, never another's (R520)
        body['advisoryUsage'] = dict(advisory) if isinstance(advisory, dict) else {}
        # Step 1a: the engine aggregates by STACK INDEX; this control's user
        # reads the component ids they wrote (C.23)
        self._author_status(body)
        # Step 1b: the notes name THIS control's identity. The engine stores
        # them as the node emitted them (placeholders intact) because two
        # controls of one owner may hold one private engine under different
        # addresses; each sees its own door, never the first holder's.
        if isinstance(body.get('notes'), list):
            raw_notes = notes
            if raw_notes is None:
                raw_notes = body['notes']
                if not shared and not self.moved:
                    merge_fn = getattr(self.task, 'notes_for_control', None)
                    if callable(merge_fn):
                        raw_notes = merge_fn(self.key, raw_notes)
            body['notes'] = [expand_note(note, self.address, self.project_id) for note in raw_notes]
        # Step 1d: the body names THIS control's pipeline on every engine. A
        # private engine's own name is the control that started it, and
        # another control of the owner may hold it under its own pipeline
        if 'name' in body:
            body['name'] = self.display_name
        if not shared and not multi_holder:
            return self._say_waiting(body)
        # Step 2: a shared engine's counters are replaced by this control's own
        body.update(
            totalCount=self.stats.totalCount,
            completedCount=self.stats.completedCount,
            failedCount=self.stats.failedCount,
            completedSize=self.stats.completedSize,
            failedSize=self.stats.failedSize,
            totalSize=self.stats.completedSize + self.stats.failedSize,
            rateCount=0,
            rateSize=0,
            wordsCount=0,
            wordsSize=0,
            currentObject='',
            currentSize=0,
        )
        # The engine's figure counts every holder's requests: this control reads its own
        if 'requestsInFlight' in body:
            body['requestsInFlight'] = in_flight if in_flight is not None else self.task.control_in_flight(self.key)
        # Step 2a: a shared engine names nobody; the body names this control
        # (its name already did, above)
        if 'project_id' in body:
            body['project_id'] = self.project_id or ''
        if 'source' in body:
            body['source'] = self.source or ''
        # Step 3: engine-level diagnostics, the engine's resource and token
        # totals, the pipes every holder has open (their object names with
        # them) and the engine's exit text belong to the ops stream (a
        # holder's own usage is C.13; its own pipes reach it as flow events)
        for key, empty in (
            ('warnings', []),
            ('errors', []),
            ('componentStats', {}),
            ('slowestDocs', []),
            ('metrics', TASK_METRICS().model_dump()),
            ('tokens', TASK_TOKENS().model_dump()),
            ('pipeflow', TASK_STATUS_FLOW().model_dump()),
            ('exitMessage', ''),
            # The engine's last status message (a node's monitor text, a
            # model download) names whatever work the engine did last, any
            # holder's; the availability says what the holder needs
            ('status', ''),
        ):
            if key in body:
                body[key] = empty
        if shared and 'notes' in body:
            body['notes'] = []
        # Step 3a: a crashed listener's automatic restart, scheduled or given up at the cap, names only the
        # engine's restart delay or count: every holder reads it; a private engine's own status says it only at the cap
        notice = getattr(self.task, 'listener_restart_notice', None)
        if isinstance(notice, dict) and isinstance(notice.get('message'), str) and notice['message']:
            if 'status' in body:
                body['status'] = notice['message']
            if notice.get('capped') and 'exitMessage' in body:
                body['exitMessage'] = notice['message']
        # Step 4: the tokens this control was charged, never the engine's sum (R107)
        if 'tokens' in body and isinstance(tokens, dict):
            body['tokens'] = tokens
        # Step 5: a shared engine's holder does not own the pipe: its measured counts per provider, the
        # model ids folded away (a model id can name the owner's fine-tune, account or deployment; D50)
        if shared:
            body['advisoryUsage'] = fold_llm_models(body['advisoryUsage'])
        return self._say_waiting(body)

    def _say_waiting(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """``body``, its status line saying what a run with published custom nodes waits for: its start, or a request."""
        if not getattr(self.task, 'nodes', None) or self.moved:
            return body
        if body.get('state') in (TASK_STATE.STARTING.value, TASK_STATE.INITIALIZING.value):
            body['status'] = body.get('status') or STATUS_STARTING_CUSTOM_NODES
        elif self.dormant and self.task.dormant_reason == 'ttl':
            body['status'] = STATUS_ASLEEP
        elif self.dormant and not body.get('status'):
            body['status'] = STATUS_DORMANT.format(ended=self.task.holder_exit_text())
        return body

    def status_view(self) -> Dict[str, Any]:
        """
        This control's view of its engine's current status: ``project_status`` of ``get_status()``.

        What every surface that shows a control's status to its caller reads
        (the status body, the task lists, the dashboard rows), so a holder of
        a shared engine never reads another holder's counts or the engine's
        totals through any of them.

        A control a restart moved to another engine holds no engine of its
        spec until its next request: it reads as a stopped control does,
        named for itself, never as the engine it moved off (which may still
        run for others, or for this control's own requests finishing there),
        and says so explicitly: ``awaitingRequestAfterRestart`` is true
        (:data:`STATUS_AWAITING_REQUEST_AFTER_RESTART`). The field is absent
        from every other status.

        Returns:
            The projected status body.
        """
        # Step 1: a moved spec has not run yet: a stopped status of its own,
        # marked as waiting for the request that starts the new engine
        if self.moved:
            stopped = TASK_STATUS(
                name=self.display_name,
                project_id=self.project_id or '',
                source=self.source or '',
                completed=True,
                state=TASK_STATE.CANCELLED.value,
                status='Stopped',
            )
            body = self.project_status(stopped.model_dump(), False)
            body[STATUS_AWAITING_REQUEST_AFTER_RESTART] = True
            return body

        # Step 2: otherwise its engine's status, projected to this control
        multi = getattr(self.task, 'multi_holder', False) is True
        return self.project_status(
            self.task.get_status().model_dump(),
            bool(self.task.shared),
            self.own_tokens(),
            self.own_advisory(),
            multi_holder=multi,
        )

    def own_tokens(self) -> Optional[Dict[str, Any]]:
        """What this control was charged on its engine (R107); None on a solo private engine, whose tokens pass through."""
        if not self.task.shared and getattr(self.task, 'multi_holder', False) is not True:
            return None
        return self.task.control_tokens(self.key)

    def own_advisory(self) -> Optional[Dict[str, int]]:
        """
        What was measured for this control on its engine, private or shared (R520); None when nothing is kept.

        A control a restart moved holds no engine of its spec yet: the engine
        it moved off is not its run any more, so nothing of it is shown (as
        ``status_view`` shows a moved control).
        """
        if self.moved:
            return None
        return self.task.control_advisory(self.key)

    def _author_status(self, body: Dict[str, Any]) -> None:
        """
        Translate the component names of an engine status body to this control's author ids (C.23).

        ``componentStats`` is keyed by component and ``pipeflow.byPipe`` holds
        each pipe's object name followed by its component stack; both come
        from traces that name components by stack index. ``slowestDocs``
        names objects, never components, so it passes through.

        Args:
            body: The projected copy of the status, updated in place.
        """
        names = self.index_map
        if not names.engine_indexes:
            return
        stats = body.get('componentStats')
        if isinstance(stats, dict):
            body['componentStats'] = {names.author(key): value for key, value in stats.items()}
        flow = body.get('pipeflow')
        if isinstance(flow, dict) and isinstance(flow.get('byPipe'), dict):
            body['pipeflow'] = {
                **flow,
                'byPipe': {
                    pipe: (stack[:1] + [names.author(name) for name in stack[1:]]) if isinstance(stack, list) else stack
                    for pipe, stack in flow['byPipe'].items()
                },
            }

    def setup_declared_parameters(self) -> None:
        """
        Set up the per-call parameters the control's current pipeline DECLARES (its ``parameters`` map).

        The map (public name -> ``nodeId.configKey``, plan 5.2) is the admission
        list for per-call ``params``; the resolved node views cached for it are
        dropped at the same time. Called where the control's pipeline is set
        (a start): the cached views describe components of the pipeline they
        were resolved from, so they go with it.
        """
        self.parameters = dict((self.pipeline or {}).get('parameters') or {})
        self.param_views.clear()
        self.index_cache = None

    def subscription_allowed(self, now: float) -> bool:
        """
        Whether the caller's subscription to this control's paid listing was confirmed recently.

        Args:
            now: ``time.monotonic()``.

        Returns:
            True within ``CONST_SPEND_ALLOW_SECONDS`` of the last confirmation.
        """
        return now - self.subscription_allowed_at < CONST_SPEND_ALLOW_SECONDS

    def begin_request(self) -> None:
        """
        A request starts running through this control: activity, and the idle clock is held.

        The server's TTL pass never releases a control with a request in
        flight, whatever its idle time says: the request may outlive the ttl
        without touching the control (a long write, a slow pipeline).
        """
        self.inflight += 1
        self.touch()

    def end_request(self) -> None:
        """The request finished (any way): activity again, and the idle clock runs from now."""
        self.inflight = max(0, self.inflight - 1)
        self.touch()

    @property
    def dormant(self) -> bool:
        """
        True when the held engine stopped and its next request restarts it.

        That is an engine stopped on its own inactivity timer
        (``dormant_reason == 'ttl'``) or one that crashed after it had
        confirmed running (``'crash'``), and a control a restart moved to
        another engine (``moved``). The control is still the caller's: the
        next request through it starts the engine again, or starts or joins
        the engine its spec moved to (``TaskServer.ensure_engine``).
        """
        # A moved spec waits for its next request like a stopped engine does
        if self.moved:
            return self.task is not None
        return self.task is not None and self.task.dormant_reason is not None and self.task.state is EngineState.STOPPED

    @property
    def live(self) -> bool:
        """True while the control can serve: not stopping, and its engine runs or it is dormant."""
        return not self.stopping and self.task is not None and (self.task.is_live or self.dormant)

    @property
    def engine_state(self) -> str:
        """
        The availability of the held engine (plan 7.5).

        - ``'starting'``: a request through this control waits in the start
          gate for its stopped engine, or the engine is starting and has not
          yet confirmed running;
        - ``'running'``: the engine confirmed running and has not stopped;
        - ``'stopped'``: no engine, a stopped or stopping one (a dormant
          control reads ``'stopped'`` until its next request, and so does a
          control a restart moved to another engine, whatever the engine it
          moved off is doing).

        Carried in every status body as ``engine.availability``
        (``project_status``) and in task lists as ``engineState``.
        """
        # A start through this control is in the start gate
        engine = self.task
        if engine is None:
            return 'stopped'
        if self.engine_starting:
            return 'starting'

        # A moved spec has no engine until its next request
        if self.moved:
            return 'stopped'

        # Otherwise the engine's own state, projected (plan 7.5)
        if engine.state is EngineState.RUNNING:
            return 'running'
        if engine.state in (EngineState.NEW, EngineState.STARTING):
            return 'starting'
        return 'stopped'

    def idle_seconds(self, now: Optional[float] = None) -> float:
        """
        Seconds since the last activity through this control.

        The pipeline events of its own work count as activity too
        (``last_pipeline_event``), never those of another holder of its
        engine. A run on the deploy rail (``DEPLOY_RAIL_TRIGGERS``: a
        schedule's fire, a run-now) counts its requests only: its ttl is its
        run window.

        Args:
            now: Monotonic time to measure at (default: now).

        Returns:
            The control's idle time in seconds (never negative).
        """
        # Step 1: the control's own last request
        last = self.last_activity

        # Step 2: its own pipeline events count as its activity, off the deploy rail
        if self.trigger not in DEPLOY_RAIL_TRIGGERS:
            last = max(last, self.last_pipeline_event)

        now = time.monotonic() if now is None else now
        return max(0.0, now - last)
