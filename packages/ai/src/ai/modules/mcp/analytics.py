# Copyright 2026 Aparavi Software AG. MIT License.
"""MCP usage analytics in PostHog: one event per completed tool call, and one per search.

``handlers._log_call`` hands :func:`record` each call's facts; ``search`` leaves its result counts
on the call (:func:`found`). Events use the names and fields PostHog's MCP Analytics view reads
(``$mcp_tool_call`` with ``$mcp_source``), plus our own ``rr_*`` fields. A call that ends in an
approval prompt goes out as ``rr_mcp_asked``, an unknown tool as ``rr_mcp_unknown_tool`` without
its name. A pipe run handed back as an MCP task goes out as ``rr_mcp_task`` (PostHog says not to
count a task handle as a tool call), then ``rr_mcp_task_done`` with its final status when the run
ends; ``upload_file``'s request for the file goes out as ``rr_mcp_upload_requested``, and the call
that confirms it carries ``rr_upload``.

Names, not content: an event holds the tool, the function, an ``@public`` pipe's address (any
other pipe is ``private pipe``), kind, permission, outcome and duration, the client's name, and the
org as a group. Never the user, an argument value, a result, query text or a credential. A failure
sends its type; only the server's own failures (``OWN_ERRORS``) send their message too, with every
argument value and every quoted or id-, path- or address-shaped word cut out and credentials
cleaned (``redact.py``), cut to 200 characters. ``distinct_id`` is the session id, with person
processing off.

Analytics can never break MCP. :func:`record` only reads a few values and puts one item on a
bounded queue without waiting; a full queue drops it and counts the drop. A daemon thread builds
the events and posts them in batches to PostHog's capture API with ``httpx``, which the engine
already has. A PostHog error is logged at most once a minute and never reaches a call.

It sends only when ``RR_POSTHOG_PUBLISHABLE_KEY`` and ``RR_POSTHOG_HOST`` are both set (Cloud
engines) and ``RR_MCP_ANALYTICS`` is not ``off``.
"""

import hashlib
import logging
import os
import queue
import re
import threading
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from . import identity
from .redact import clean_text

logger = logging.getLogger(__name__)

SERVER_NAME = 'rocketride'
# The engine version, set once by ``handlers.build_mcp_server``.
SERVER_VERSION = '0.0.0'

QUEUE_SIZE = 1000
BATCH_SIZE = 100
SEND_SECONDS = 10
SESSION_SECONDS = 30 * 60
REMEMBERED = 10_000
MESSAGE_CHARS = 200
NAME_CHARS = 256
WARN_SECONDS = 60
PRIVATE_PIPE = 'private pipe'
# The failures whose message is the server's own wording around names, ids and paths, which
# ``_scrubbed`` cuts out. Any other failure (an engine, node or provider error, or a message built
# from what the engine holds) is sent with its type only: its text can carry content.
# ``InvalidArguments`` is not one: its message names the argument keys a model chose.
OWN_ERRORS = frozenset(
    {
        'UnknownFunction',
        'WrongTool',
        'RateLimited',
        'Declined',
        'Timeout',
        'UsePipe',
        'TooManyRuns',
        'NotFound',
        'DownloadFailed',
    }
)

_PERMISSION_FOR_TOOL = {'execute_read': 'read', 'execute_write': 'write', 'execute_destructive': 'destructive'}

_queue: 'queue.Queue[Dict[str, Any]]' = queue.Queue(maxsize=QUEUE_SIZE)
_lock = threading.Lock()
_sender: Optional[threading.Thread] = None
_sessions: 'OrderedDict[str, Tuple[str, float]]' = OrderedDict()
_clients: 'OrderedDict[str, Tuple[str, str, float]]' = OrderedDict()
_grouped: set = set()
dropped = 0
_failed = 0
_warned = 0.0


def _keys() -> Optional[Tuple[str, str]]:
    """The project token and host, or None when either is unset or ``RR_MCP_ANALYTICS`` is ``off``."""
    if os.environ.get('RR_MCP_ANALYTICS', '').strip().lower() == 'off':
        return None
    key = os.environ.get('RR_POSTHOG_PUBLISHABLE_KEY', '').strip()
    host = os.environ.get('RR_POSTHOG_HOST', '').strip()
    return (key, host.rstrip('/')) if key and host else None


def enabled() -> bool:
    """Whether events are sent at all."""
    return _keys() is not None


# ==== The call path: read a few values, queue them, never wait ======================================


def found(call: Any, hits: List[Dict[str, Any]]) -> None:
    """Leave search's result counts on ``call`` for ``rr_mcp_search``: counts and kinds, never the query."""
    try:
        pipes = sum(hit.get('kind') == 'pipe' for hit in hits)
        call.facts['found'] = {'count': len(hits), 'functions': len(hits) - pipes, 'pipes': pipes}
    except Exception:  # noqa: BLE001 - analytics never fails a call
        logger.debug('search counts not recorded', exc_info=True)


def record(
    ctx: Any,
    listed: Any,
    call: Any,
    outcome: Any,
    message: Optional[str],
    *,
    org: Optional[str],
    started: float,
    ended: float,
) -> None:
    """Queue the events for one finished ``tools/call``. Never raises, never waits.

    Args:
        ctx: The MCP request context: protocol version, client info and the HTTP request.
        listed: The registered tool the call named, or None for a name the server does not have.
        call: The ``ToolCall``, or None for a call refused before one was built.
        outcome: ``ok``, an error type, ``asked``, or a result type (``task``, ``upload_required``).
        message: A failure's message, sent scrubbed (``_scrubbed``) for the server's own failures only.
        org: The caller's org id, the event's group.
        started: ``time.monotonic()`` when the call arrived.
        ended: ``time.monotonic()`` when it finished.
    """
    try:
        if not enabled():
            return
        seconds = max(0.0, ended - started)
        common = {
            'session': _session(ctx),
            'org': org,
            'timestamp': datetime.fromtimestamp(time.time() - seconds, timezone.utc).isoformat(),
            'properties': {
                '$mcp_source': 'posthog_mcp_analytics',
                '$mcp_server_name': SERVER_NAME,
                '$mcp_server_version': SERVER_VERSION,
                '$mcp_protocol_version': getattr(ctx, 'protocol_version', None),
                **_client(ctx),
                'rr_environment': _environment(),
            },
        }
        if listed is None:
            _enqueue({**common, 'event': 'rr_mcp_unknown_tool'})
            return
        facts = getattr(call, 'facts', None) or {}
        if outcome == 'upload_required':
            more = {'$mcp_tool_name': listed.name[:NAME_CHARS], '$mcp_duration_ms': round(seconds * 1000)}
            _enqueue({**common, 'event': 'rr_mcp_upload_requested', 'more': more})
            return
        properties = {
            '$mcp_tool_name': listed.name[:NAME_CHARS],
            '$mcp_duration_ms': round(seconds * 1000),
            'rr_outcome': outcome,
            'rr_permission': _permission(listed),
            **_called(call, facts),
            **({'rr_upload': facts['upload']} if 'upload' in facts else {}),
        }
        if outcome == 'task':
            _enqueue({**common, 'event': 'rr_mcp_task', 'more': properties})
            _when_done(facts.get('run'), common, properties, started)
            return
        if outcome == 'asked':
            _enqueue({**common, 'event': 'rr_mcp_asked', 'more': properties})
            return
        properties['$mcp_is_error'] = outcome != 'ok'
        item = {**common, 'event': '$mcp_tool_call', 'more': properties}
        if outcome != 'ok':
            properties['$mcp_error_type'] = str(outcome)
        if outcome in OWN_ERRORS:
            item['message'] = message
            item['arguments'] = getattr(getattr(call, 'params', None), 'arguments', None)
        _enqueue(item)
        if 'found' in facts:
            counts = {**facts['found'], 'empty': not facts['found']['count']}
            _enqueue(
                {**common, 'event': 'rr_mcp_search', 'more': {**counts, '$mcp_duration_ms': round(seconds * 1000)}}
            )
    except Exception:  # noqa: BLE001 - analytics never fails a call
        logger.debug('MCP analytics event not recorded', exc_info=True)


def _when_done(run: Any, common: Dict[str, Any], properties: Dict[str, Any], started: float) -> None:
    """Queue ``rr_mcp_task_done`` when ``run``'s runner ends: its final status and the time since the call."""
    worker = getattr(run, 'worker', None)
    if worker is None:
        return

    def done(task: Any) -> None:
        try:
            status = 'cancelled' if task.cancelled() else run.status
            payload = run.outcome.payload if run.outcome is not None else {}
            outcome = ('ok' if payload.get('ok') else payload.get('error_type')) if status == 'completed' else status
            seconds = max(0.0, time.monotonic() - started)
            more = {**properties, 'rr_status': status, 'rr_outcome': outcome, '$mcp_duration_ms': round(seconds * 1000)}
            now = datetime.now(timezone.utc).isoformat()
            _enqueue({**common, 'timestamp': now, 'event': 'rr_mcp_task_done', 'more': more})
        except Exception:  # noqa: BLE001 - analytics never fails a run
            logger.debug('MCP task end not recorded', exc_info=True)

    worker.add_done_callback(done)


async def remember_client(ctx: Any, call_next: Any) -> Any:
    """Server middleware that remembers an ``initialize``'s client name and version for its token.

    The server is stateless, so a 2025-11-25 client names itself only on ``initialize``; its later
    calls find the name here (per bearer token, 30 minutes, in memory). Nothing is sent from here.
    """
    if getattr(ctx, 'method', None) == 'initialize':
        try:
            if enabled():
                info = (ctx.params or {}).get('clientInfo') or {}
                if isinstance(info, dict) and info.get('name'):
                    with _lock:
                        _remember(
                            _clients,
                            _token_key(),
                            (str(info['name']), str(info.get('version') or ''), time.monotonic()),
                        )
        except Exception:  # noqa: BLE001 - analytics never fails a call
            logger.debug('MCP client info not remembered', exc_info=True)
    return await call_next(ctx)


def _called(call: Any, facts: Dict[str, Any]) -> Dict[str, Any]:
    """``rr_kind`` and ``rr_function`` for an execute call: the function, a public pipe's address, or ``private pipe``."""
    kind = getattr(getattr(call, 'args', None), 'kind', None)
    function = getattr(call, 'function', '') or ''
    if kind not in ('function', 'pipe'):
        return {}
    if kind == 'pipe':
        return {'rr_kind': 'pipe', 'rr_function': function[len('pipe ') :] if facts.get('public') else PRIVATE_PIPE}
    return {'rr_kind': 'function', **({'rr_function': function} if function else {})}


def _permission(listed: Any) -> str:
    """The level the tool runs at: the execute tool's own, else from its annotations."""
    if listed.name in _PERMISSION_FOR_TOOL:
        return _PERMISSION_FOR_TOOL[listed.name]
    hints = listed.hints
    return 'destructive' if hints.destructive else 'read' if hints.read_only else 'write'


def _header(ctx: Any, name: str) -> Optional[str]:
    headers = getattr(getattr(ctx, 'request', None), 'headers', None)
    value = headers.get(name) if headers is not None else None
    return str(value) if value else None


def _client(ctx: Any) -> Dict[str, Any]:
    """The client's name and version: from the request (2026-07-28), else its ``initialize``, else its user agent."""
    agent = _header(ctx, 'user-agent')
    info = getattr(getattr(getattr(ctx, 'session', None), 'client_params', None), 'client_info', None)
    name, version = (getattr(info, 'name', None), getattr(info, 'version', None)) if info else (None, None)
    if not name:
        key = _token_key()
        with _lock:
            remembered = _fresh(_clients, key)
            if remembered:
                _remember(_clients, key, (*remembered[:2], time.monotonic()))
        name, version = (remembered[0], remembered[1]) if remembered else (agent, None)
    shown = {'$mcp_client_name': name, '$mcp_client_version': version, '$mcp_client_user_agent': agent}
    return {key: str(value)[:NAME_CHARS] for key, value in shown.items() if value}


def _session(ctx: Any) -> str:
    """The client's own session id when it sends one, else a random id kept per bearer token for 30 minutes.

    Never derived from the user or the token: the token only finds the remembered random id.
    """
    sent = _header(ctx, 'mcp-session-id')
    if sent:
        return 'ses_' + hashlib.sha256(sent.encode()).hexdigest()[:32]
    key = _token_key()
    with _lock:
        kept = _fresh(_sessions, key)
        session = kept[0] if kept else f'ses_{uuid.uuid4().hex}'
        _remember(_sessions, key, (session, time.monotonic()))
    return session


def _token_key() -> str:
    """A digest of the caller's bearer credential, the key for what is remembered in memory. Never sent."""
    return hashlib.sha256((identity.CALLER_AUTH.get() or '').encode()).hexdigest()


def _fresh(store: 'OrderedDict[str, Any]', key: str) -> Optional[Tuple[Any, ...]]:
    kept = store.get(key)
    if kept is None or time.monotonic() - kept[-1] > SESSION_SECONDS:
        return None
    return kept


def _remember(store: 'OrderedDict[str, Any]', key: str, value: Tuple[Any, ...]) -> None:
    store[key] = value
    store.move_to_end(key)
    while len(store) > REMEMBERED:
        store.popitem(last=False)


def _environment() -> str:
    """develop, staging or prod, from this MCP server's public host."""
    host = urlparse(identity.MCP_ORIGIN.get() or '').hostname or ''
    if 'staging' in host:
        return 'staging'
    if (host == 'rocketride.ai' or host.endswith('.rocketride.ai')) and 'dev' not in host:
        return 'prod'
    return 'develop'


def _enqueue(item: Dict[str, Any]) -> None:
    global dropped
    _start()
    try:
        _queue.put_nowait(item)
    except queue.Full:
        dropped += 1


# ==== The sender thread =============================================================================


def _start() -> None:
    global _sender
    if _sender is not None and _sender.is_alive():
        return
    with _lock:
        if _sender is None or not _sender.is_alive():
            _sender = threading.Thread(target=_send_forever, args=(_queue,), name='mcp-analytics', daemon=True)
            _sender.start()


def _send_forever(items_queue: 'queue.Queue[Dict[str, Any]]') -> None:
    import httpx

    with httpx.Client(timeout=SEND_SECONDS) as client:
        while True:
            items = [items_queue.get()]
            while len(items) < BATCH_SIZE:
                try:
                    items.append(items_queue.get_nowait())
                except queue.Empty:
                    break
            try:
                _send(client, items)
            except Exception as exc:  # noqa: BLE001 - a PostHog failure only costs these events
                _warn(exc)
            finally:
                for _ in items:
                    items_queue.task_done()


def _send(client: Any, items: List[Dict[str, Any]]) -> None:
    keys = _keys()
    if keys is None:
        return
    key, host = keys
    batch: List[Dict[str, Any]] = []
    grouped: set = set()
    for item in items:
        batch.extend(_events(item, grouped))
    response = client.post(f'{host}/batch/', json={'api_key': key, 'batch': batch})
    response.raise_for_status()
    _grouped.update(grouped)


def _events(item: Dict[str, Any], grouped: set) -> List[Dict[str, Any]]:
    """The PostHog events for one queued item: the event, and ``$groupidentify`` the first time its org is sent."""
    properties = {**item['properties'], **item.get('more', {}), '$session_id': item['session']}
    properties = {name: value for name, value in properties.items() if value is not None}
    properties['$process_person_profile'] = False
    if 'message' in item:
        properties['$mcp_error_message'] = _scrubbed(item['message'], item.get('arguments'))
    events = []
    org = item.get('org')
    if org:
        properties['$groups'] = {'organization': str(org)}
        if org not in _grouped and org not in grouped:
            grouped.add(org)
            events.append(
                {
                    'event': '$groupidentify',
                    'distinct_id': f'$organization_{org}',
                    'timestamp': item['timestamp'],
                    'properties': {
                        '$group_type': 'organization',
                        '$group_key': str(org),
                        '$group_set': {},
                        '$process_person_profile': False,
                    },
                }
            )
    events.append(
        {
            'event': item['event'],
            'distinct_id': item['session'],
            'timestamp': item['timestamp'],
            'properties': properties,
        }
    )
    return events


# What a message names that is not an argument: a quoted value, or a word with a digit, a path, an
# address, an @ or a key=value in it, such as the user id in a store path or the pipe a run token
# resolved to.
_QUOTED = re.compile(r'"[^"]*"|(?<!\w)\'[^\']*\'(?!\w)')
_SHAPED = re.compile(r'[^\s,;:()\[\]{}]*(?:\d|[/@=\\]|\w\.\w)[^\s,;:()\[\]{}]*')


def _scrubbed(message: Any, arguments: Any) -> str:
    """``message`` with argument values and id-, path- and address-shaped words cut out, cleaned, cut to 200."""
    text = str(message or '')
    for value in sorted(_strings(arguments), key=len, reverse=True):
        text = text.replace(value, '[value]')
    text = _SHAPED.sub('[value]', _QUOTED.sub('[value]', clean_text(text)))
    return text[:MESSAGE_CHARS]


def _strings(value: Any) -> set:
    """Every string in ``value``, at any depth, of three or more characters; a path's last part too."""
    found = set()
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
        elif isinstance(item, str):
            for part in (item.strip(), item.rstrip('/').rsplit('/', 1)[-1].strip()):
                if len(part) >= 3:
                    found.add(part)
    return found


def _warn(exc: Exception) -> None:
    """Log a PostHog failure at most once a minute, with the count since the last one."""
    global _failed, _warned
    _failed += 1
    now = time.monotonic()
    if now - _warned >= WARN_SECONDS:
        _warned = now
        logger.warning(
            'MCP analytics: PostHog did not take events (%s); %d failed batches and %d dropped events so far',
            type(exc).__name__,
            _failed,
            dropped,
        )
