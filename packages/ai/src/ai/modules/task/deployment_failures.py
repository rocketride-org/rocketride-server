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
A deployment's failure record: why a published pipe's shared engine ended, why one of its nodes could not start for a
request, or why its schedule was refused.

A shared engine runs a published pipe for callers who do not own it, so its holders read a fixed sentence for how it
ended and its real text goes to the operations stream (``TaskEngine.holder_exit_text``). The team that publishes the
pipe still needs to know why it failed. This module writes that, as one row of the deployment's own history (the
append-only stream both backends keep: OSS meta files, the saas ``deployment_history`` table), with the action
``engine_failed`` and the record in ``data``:

    kind:      failed_to_start, stopped_unexpectedly, exited_with_error or schedule_refused
    sentence:  the fixed sentence for the kind, or ``NODE_START_SENTENCE``
    text:      the real text, only where it is the publisher side's to read (``publisher_side``), at most 2 KB
    startedBy: set instead of ``text`` when a caller outside the publishing team started the engine
    audience:  the audience the run resolved through
    source:    the schedule's source, for a schedule refusal
    repeated:  how many rows like it (same version, kind and sentence, and both with or both without text) this process
               held back since the last one

Who reads it: the deploy door's ``failures`` read, under the rule that guards a version's artifact; the generic
history read shows the row without its ``data``.
"""

import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from rocketlib import debug, error

#: The history action of a failure row
FAILURE_ACTION = 'engine_failed'

#: The kinds of failure a row records
KIND_FAILED_TO_START = 'failed_to_start'
KIND_STOPPED_UNEXPECTEDLY = 'stopped_unexpectedly'
KIND_EXITED_WITH_ERROR = 'exited_with_error'
KIND_SCHEDULE_REFUSED = 'schedule_refused'

#: The fixed sentence for a schedule that was refused; an engine's end uses the engine's own sentences
SCHEDULE_REFUSED_SENTENCE = 'The scheduled run was refused'

#: The fixed sentence for a node of a running engine that could not start for a request (its ``beginGlobal`` raised)
NODE_START_SENTENCE = 'A node failed to start for a request'

#: At most one row of one version, kind and sentence, with or without text, in this many seconds: a crash loop, or a
#: schedule refused at every tick, writes one row, not one per end
REPEAT_WINDOW_S = 600

#: The most of a failed start's text a row keeps, in characters, cut at a line where one falls inside it
TEXT_LIMIT = 2048

#: The marker a cut text ends with
TEXT_CUT = ' … (cut)'

#: THE ONE SWITCH: whether a failed start's real text is kept when a caller outside the publishing team started the
#: engine. Off: the text can name that caller's connection (its host, database or user: plain fields the credential
#: masking does not cover), which is not the publisher's to read; the row then says who started it instead. The owner
#: asked for the real text of a failed start; this narrowing is reported to the owner, and turning it on keeps the
#: text in every case.
TEXT_WHEN_AN_OUTSIDE_CALLER_STARTED = False

#: What a row says, in place of the text, when an outside caller started the engine
STARTED_BY_OUTSIDE = 'a caller outside the publishing team'

#: The writer of every failure row: no user, a name the audit shows
SYSTEM_ACTOR: Dict[str, Any] = {'userId': None, 'display': 'RocketRide engine', 'email': ''}

#: The rows held back, by (org, project, version, kind, sentence, has text), counted into the next row of that key.
#: PER PROCESS: with several server processes each counts its own, so ``repeated`` is a floor, never the total; and a
#: process that ends loses its count (a count, never a first failure: the first row is always written)
_held_back: Dict[Tuple[str, str, Optional[int], str, str, bool], int] = {}

#: The keys being recorded now: many failures at once (every call failing at a node's start) write one row
_recording: Set[Tuple[str, str, Optional[int], str, str, bool]] = set()


def clip_text(text: Any) -> str:
    """
    A failure's text as a row keeps it: at most ``TEXT_LIMIT`` characters, cut at a line where one falls inside.

    Args:
        text: The text (anything; None is empty).

    Returns:
        The text, cut with ``TEXT_CUT`` when it was longer; the marker is counted inside the limit.
    """
    text = '' if text is None else str(text)
    if len(text) <= TEXT_LIMIT:
        return text
    head = text[: TEXT_LIMIT - len(TEXT_CUT)]
    line_end = head.rfind('\n')
    if line_end > 0:
        head = head[:line_end]
    return head + TEXT_CUT


async def publisher_side(account: Any, control: Any) -> bool:
    """
    Whether a control's run is the publishing side's own, so a failed start it caused may be read by the publisher.

    It is when the run has no caller (a schedule, a run-now, a listener), when its caller published the version it
    runs, or when its caller is a member of the team the deployment is published to, and in each case only when the
    run belongs to the deployment's own org: on ``@public`` a control takes its caller's org, so the publisher acting
    in a second org runs on that org's connections, which are not the deployment's to read. Anything that cannot be
    proven reads as outside.

    Args:
        account: The account module.
        control: The control (``TaskControl``).

    Returns:
        True for the publishing side's own run.
    """
    caller = str(getattr(control, 'caller_id', '') or '')
    if not caller:
        return True
    deployment = getattr(control, 'deployment', None)
    if deployment is None:
        return False
    # A run of another org than the deployment's (the publisher calling their own @public pipe from a second org)
    if str(getattr(control, 'orgId', '') or '') != str(deployment.org_id or ''):
        return False
    try:
        # The publisher of the version it runs
        for entry in await account.deployments_versions(deployment.org_id, deployment.project_id):
            if entry.get('version') != getattr(control, 'version', None):
                continue
            by = entry.get('publishedBy')
            if isinstance(by, dict) and str(by.get('userId') or '') == caller:
                return True
            break
        # A member of the team it is published to
        team = deployment.team
        if team:
            for row in await account.person_teams(deployment.org_id, caller):
                if str(row.get('id') or '') == team:
                    return True
    except Exception as e:
        debug(f'deployment_failures: who started {deployment.project_id} not proven: {e}')
    return False


async def record(
    account: Any,
    org_id: str,
    project_id: str,
    version: Optional[int],
    kind: str,
    sentence: str,
    **fields: Any,
) -> bool:
    """
    Write one failure row to a deployment's history, unless one like it is under 10 minutes old.

    Like it: the same version, kind and sentence, and both with or both without text. One being written now in this
    process holds this one back too.

    The last rows are read from the store (one query: this action, this version, newer than the window), so several
    server processes, or the bus, do not multiply rows. A row held back is counted (per process, see ``_held_back``)
    into the next one written. Best-effort: a failed read or write is logged, and never stops the caller.

    Args:
        account: The account module.
        org_id: The deployment's org.
        project_id: The deployment's registry name.
        version: The version that failed.
        kind: One of the ``KIND_`` values.
        sentence: The fixed sentence.
        **fields: More members of the row's ``data`` (``text``, ``startedBy``, ``audience``, ``source``).

    Returns:
        True when a row was written.
    """
    key = (org_id, project_id, version, kind, sentence, bool(fields.get('text')))
    if key in _recording:
        _held_back[key] = _held_back.get(key, 0) + 1
        return False
    _recording.add(key)
    try:
        # Step 1: a row like this one inside the window holds this one back
        since = time.time() - REPEAT_WINDOW_S
        filters: Dict[str, Any] = {'action': FAILURE_ACTION, 'at__gte': since}
        if version is not None:
            filters['version'] = version
        recent = await account.deployments_history(
            org_id, project_id, None, {'filters': filters, 'page': 1, 'page_size': 50}
        )
        for row in (recent or {}).get('rows') or []:
            data = row.get('data') if isinstance(row, dict) else None
            if not isinstance(data, dict) or row.get('version') != version or data.get('kind') != kind:
                continue
            if data.get('sentence', sentence) == sentence and bool(data.get('text')) == key[5]:
                _held_back[key] = _held_back.get(key, 0) + 1
                return False

        # Step 2: the row, with the count of those held back since the last one. The count is taken off only once the
        # row is written: a write that fails keeps it for the next row, and rows held back while this one was being
        # written stay counted
        data = {'kind': kind, 'sentence': sentence, **{k: v for k, v in fields.items() if v not in (None, '')}}
        repeated = _held_back.get(key, 0)
        if repeated:
            data['repeated'] = repeated
        await account.deployments_history_append(org_id, project_id, FAILURE_ACTION, SYSTEM_ACTOR, version, data)
        left = _held_back.get(key, 0) - repeated
        if left > 0:
            _held_back[key] = left
        else:
            _held_back.pop(key, None)
        return True
    except Exception as e:
        error(f'deployment_failures: {project_id} v{version} {kind}: not recorded: {e}')
        return False
    finally:
        _recording.discard(key)


def _requester_is_control_caller(control: Any, requester: Optional[Dict[str, Any]]) -> bool:
    """
    Whether the request's caller is the control's own caller in the control's org.

    The node started on the request's caller's connection, which is the control's only when they are the same person
    in the same org (``node_credentials._speaks_for_control``): the same person acting in another org, or anyone
    sending data to a run with no caller (a schedule, a run-now), is another caller. A frame the server sent itself
    (no stamp, or one with no user) is the control's own.

    Args:
        control: The control the request came through.
        requester: The frame's ``_caller`` stamp (``{userId, orgId, ...}``), or None.

    Returns:
        True when the request's caller is the control's own.
    """
    if not isinstance(requester, dict):
        return True
    user_id = str(requester.get('userId') or '')
    if not user_id:
        return True
    org_id = str(requester.get('orgId') or '')
    return user_id == str(getattr(control, 'caller_id', '') or '') and org_id == str(
        getattr(control, 'orgId', '') or ''
    )


async def record_node_start(account: Any, control: Any, text: str, requester: Optional[Dict[str, Any]] = None) -> bool:
    """
    Record that a node of a published pipe could not start for a request, while its engine runs on.

    The text goes as a failed start's does (``record_engine_end``): only for the publishing side's own run
    (``publisher_side``), or when ``TEXT_WHEN_AN_OUTSIDE_CALLER_STARTED`` is on; else ``startedBy``. The node started
    on the request's caller's connection, so the text also needs that caller to be the control's own caller in its org
    (``_requester_is_control_caller``): the text can name that connection's host and user. A control with no
    deployment (a development run) records nothing.

    Args:
        account: The account module.
        control: The control the request came through.
        text: The node's error, every handed-out credential masked.
        requester: The frame's ``_caller`` stamp, or None for a frame the server sent itself.

    Returns:
        True when a row was written.
    """
    deployment = getattr(control, 'deployment', None)
    if deployment is None:
        return False
    fields: Dict[str, Any] = {}
    if TEXT_WHEN_AN_OUTSIDE_CALLER_STARTED or (
        _requester_is_control_caller(control, requester) and await publisher_side(account, control)
    ):
        fields['text'] = clip_text(text)
    else:
        fields['startedBy'] = STARTED_BY_OUTSIDE
    return await record(
        account,
        deployment.org_id,
        deployment.project_id,
        getattr(control, 'version', None),
        KIND_FAILED_TO_START,
        NODE_START_SENTENCE,
        audience=deployment.team_id,
        **fields,
    )


async def record_engine_end(
    account: Any,
    controls: Iterable[Any],
    kind: str,
    sentence: str,
    text: str = '',
    starter: Any = None,
    *,
    signal: str = '',
) -> int:
    """
    Record a shared engine's failure on the deployment of each control that held it, once per deployment and version.

    The real text goes only with a failed start, and only when the control that started the engine was the publisher
    side's own (``publisher_side``), or ``TEXT_WHEN_AN_OUTSIDE_CALLER_STARTED`` is on. The text the engine sent has
    already had every handed-out credential masked on its way into the server (``credential_scrub``); here it is
    only cut to ``TEXT_LIMIT``. For a crash (``KIND_STOPPED_UNEXPECTEDLY``), the OS signal / crash reason is kept in
    ``signal`` when known (cut to ``TEXT_LIMIT``). A control with no deployment (a development run) records nothing.

    Args:
        account: The account module.
        controls: The controls that held the engine when it ended.
        kind: One of the engine ``KIND_`` values.
        sentence: The engine's fixed sentence for that kind.
        text: The engine's own exit text.
        starter: The control that started the engine, or None when it is gone.
        signal: The OS crash signal / crash reason on ``KIND_STOPPED_UNEXPECTEDLY``.

    Returns:
        How many rows were written.
    """
    # Step 1: the text, and whom it may go to: decided once, by who started the engine
    fields: Dict[str, Any] = {}
    if kind == KIND_FAILED_TO_START and text:
        if TEXT_WHEN_AN_OUTSIDE_CALLER_STARTED or (starter is not None and await publisher_side(account, starter)):
            fields['text'] = clip_text(text)
        else:
            fields['startedBy'] = STARTED_BY_OUTSIDE
    elif kind == KIND_STOPPED_UNEXPECTEDLY and signal:
        fields['signal'] = clip_text(signal)

    # Step 2: one row per deployment and version the engine served
    written = 0
    seen: List[Tuple[str, str, Optional[int]]] = []
    for control in controls:
        deployment = getattr(control, 'deployment', None)
        if deployment is None:
            continue
        version = getattr(control, 'version', None)
        target = (deployment.org_id, deployment.project_id, version)
        if target in seen:
            continue
        seen.append(target)
        if await record(
            account,
            deployment.org_id,
            deployment.project_id,
            version,
            kind,
            sentence,
            audience=deployment.team_id,
            **fields,
        ):
            written += 1
    return written
