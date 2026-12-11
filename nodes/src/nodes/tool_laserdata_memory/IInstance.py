# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
LaserData memory node instance.

Exposes four agent tools backed by LaserData's Laser SDK ``memory`` primitive
(durable event streams on Apache Iggy):

  remember — append a statement to the durable memory topic; returns its id.
  recall   — fold the topic back and return the most relevant items.
  improve  — record positive/negative feedback on a recalled item.
  forget   — append a tombstone deleting one item.

Unlike the run-scoped ``memory_internal`` node, this store is persistent and
shared: every agent/run of one caller pointing at the same LaserData
deployment, stream and namespace reads and writes the same memory, so it is never
cleared on open. The topic is the caller's: the namespace a call names is
qualified by a prefix created once in the caller's ``.node-storage`` (the
files door's default scope: the caller of a request, the rung of a run with
no caller), so two callers naming one namespace on one deployment never meet.

The SDK is async (PyO3): each method resolves its inputs synchronously, then
submits one coroutine to the persistent bridge loop owned by ``IGlobal`` and
blocks on the result — the engine dispatches ``@tool_function`` methods
synchronously. Errors raise (``ValueError`` for bad input, ``RuntimeError``
for backend failures); they are never returned as error dicts.
"""

from __future__ import annotations

import math
import time
import uuid
from typing import Any, Dict, List

from rocketlib import IInstanceBase, tool_function, warning

from ai.common.utils import int_arg, normalize_tool_input, optional_str, require_str

from .IGlobal import MAX_RECALL_LIMIT, IGlobal, LaserdataError

# ==== Constants ==================================================================

#: Where the caller's namespace prefix in the LaserData deployment is kept: the
#: provider's own folder in the caller's ``.node-storage``.
NAMESPACE_PATH = 'tool_laserdata_memory/namespace.json'


class IInstance(IInstanceBase):
    """Node instance exposing LaserData memory as agent tools."""

    IGlobal: IGlobal

    # ------------------------------------------------------------------
    # Tools
    # ------------------------------------------------------------------

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['content'],
            'properties': {
                'content': {
                    'type': 'string',
                    'description': 'The statement to remember, stored verbatim.',
                },
                'conversation': {
                    'type': 'string',
                    'description': 'Optional conversation id scoping this memory to one session.',
                },
                'namespace': {
                    'type': 'string',
                    'description': 'Memory namespace to write to. Defaults to the node config value.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'memory_id': {'type': 'string', 'description': 'Time-ordered ULID of the stored item.'},
                'namespace': {'type': 'string'},
                'conversation': {'type': 'string'},
            },
        },
        description='Store a statement in durable, shared memory. Returns the memory id (a ULID) that later improve/forget calls reference. Use one namespace per subject (e.g. "customer:42") so this and other agents can recall it later.',
    )
    def remember(self, args):
        """Append a statement to the durable memory topic."""
        args = normalize_tool_input(args, tool_name='remember')

        # 1. The call's input, refused before any request when it is bad
        content = args.get('content')
        if not isinstance(content, str) or not content.strip():
            raise ValueError('laserdata.remember: "content" is required and must be a non-empty string')
        conversation = _opt_str(args, 'remember', 'conversation')

        # 2. The call's op_timeout starts before the scope's namespace is resolved: its file
        #    requests spend the same budget as the connect and the operation
        deadline = self._deadline()
        namespace = self._namespace(args, 'remember', deadline)

        # 3. The connect and the append, in what is left of it
        laser = self._laser('remember', deadline)
        memory_id = self._run('remember', _remember_op(laser, namespace, content, conversation), deadline)

        # The answer names the namespace as the caller knows it, so it can be
        # passed back to recall/improve/forget unchanged
        out: Dict[str, Any] = {'memory_id': str(memory_id), 'namespace': self._public_namespace(args, 'remember')}
        if conversation:
            out['conversation'] = conversation
        return out

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'query': {
                    'type': 'string',
                    'description': 'Optional text to rank by semantic similarity. Backends without an embedder ignore it and return the most recent items first.',
                },
                'limit': {
                    'type': 'integer',
                    'description': 'Max items to retrieve. Defaults to the node config value.',
                },
                'conversation': {
                    'type': 'string',
                    'description': 'Optional conversation id restricting recall to one session.',
                },
                'namespace': {
                    'type': 'string',
                    'description': 'Memory namespace to read. Defaults to the node config value.',
                },
                'strategy': {
                    'type': 'string',
                    'description': 'Optional backend ranking strategy, e.g. "recent".',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'results': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'id': {'type': 'string'},
                            'text': {'type': 'string'},
                            'score': {'type': 'number'},
                            'conversation': {'type': 'string'},
                            'kind': {'type': 'string'},
                        },
                    },
                },
                'count': {'type': 'integer'},
            },
        },
        description="Recall items from durable, shared memory (most recent first unless the backend ranks semantically). Returns each item's id — pass it to improve/forget — plus its text. Use before answering questions the memory may already cover.",
    )
    def recall(self, args):
        """Fold the memory topic back and return matching items."""
        args = normalize_tool_input(args, tool_name='recall')
        settings = self.settings  # this call's recall defaults

        # 1. The call's filters and its item limit, refused before any request when they are bad
        conversation = _opt_str(args, 'recall', 'conversation')
        query = _opt_str(args, 'recall', 'query')
        strategy = _opt_str(args, 'recall', 'strategy')
        limit = int_arg(
            args, 'limit', default=settings.recall_limit, lo=1, hi=MAX_RECALL_LIMIT, tool_name='laserdata.recall'
        )

        # 2. The call's op_timeout starts before the scope's namespace is resolved: its file
        #    requests spend the same budget as the connect and the operation
        deadline = self._deadline()
        namespace = self._namespace(args, 'recall', deadline)

        # 3. The connect and the fold, in what is left of it
        laser = self._laser('recall', deadline)
        items = self._run(
            'recall',
            _recall_op(
                laser,
                namespace,
                limit=limit,
                semantic=query,
                strategy=strategy,
                conversation=conversation,
                folded=settings.folded,
            ),
            deadline,
        )

        results = _shape_items(items)
        return {'results': results, 'count': len(results)}

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['memory_id', 'weight'],
            'properties': {
                'memory_id': {
                    'type': 'string',
                    'description': 'Id (ULID) of a previously remembered or recalled item.',
                },
                'weight': {
                    'type': 'number',
                    'description': 'Feedback strength: positive promotes the item in future recalls, negative demotes it (e.g. 1.0 / -1.0).',
                },
                'conversation': {
                    'type': 'string',
                    'description': 'Optional conversation id the feedback applies to.',
                },
                'namespace': {
                    'type': 'string',
                    'description': 'Memory namespace. Defaults to the node config value.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'feedback_id': {'type': 'string', 'description': 'Id of the recorded feedback signal.'},
                'memory_id': {'type': 'string'},
            },
        },
        description='Reinforce or demote a memory with feedback after using it: positive weight when it proved helpful, negative when it was wrong or stale. Ranking backends fold the signal into future recalls.',
    )
    def improve(self, args):
        """Record feedback on a memory item."""
        args = normalize_tool_input(args, tool_name='improve')

        # 1. The call's input, refused before any request when it is bad
        memory_id = require_str(args, 'memory_id', tool_name='laserdata.improve')
        weight = args.get('weight')
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(weight):
            raise ValueError('laserdata.improve: "weight" is required and must be a finite number')
        conversation = _opt_str(args, 'improve', 'conversation')

        # 2. The call's op_timeout starts before the scope's namespace is resolved: its file
        #    requests spend the same budget as the connect and the operation
        deadline = self._deadline()
        namespace = self._namespace(args, 'improve', deadline)

        # 3. The connect and the feedback, in what is left of it
        laser = self._laser('improve', deadline)
        feedback_id = self._run(
            'improve', _improve_op(laser, namespace, memory_id, float(weight), conversation), deadline
        )
        return {'feedback_id': str(feedback_id), 'memory_id': memory_id}

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['memory_id'],
            'properties': {
                'memory_id': {
                    'type': 'string',
                    'description': 'Id (ULID) of the item to forget.',
                },
                'conversation': {
                    'type': 'string',
                    'description': 'Optional conversation id the item belongs to.',
                },
                'namespace': {
                    'type': 'string',
                    'description': 'Memory namespace. Defaults to the node config value.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'forgotten': {'type': 'boolean'},
                'memory_id': {'type': 'string'},
            },
        },
        description='Delete one item from durable memory by id (appends a tombstone; the audit stream keeps its history). Use when a remembered fact is wrong or must no longer be recalled.',
    )
    def forget(self, args):
        """Append a tombstone for a memory item."""
        args = normalize_tool_input(args, tool_name='forget')

        # 1. The call's input, refused before any request when it is bad
        memory_id = require_str(args, 'memory_id', tool_name='laserdata.forget')
        conversation = _opt_str(args, 'forget', 'conversation')

        # 2. The call's op_timeout starts before the scope's namespace is resolved: its file
        #    requests spend the same budget as the connect and the operation
        deadline = self._deadline()
        namespace = self._namespace(args, 'forget', deadline)

        # 3. The connect and the tombstone, in what is left of it
        laser = self._laser('forget', deadline)
        self._run('forget', _forget_op(laser, namespace, memory_id, conversation), deadline)
        return {'forgotten': True, 'memory_id': memory_id}

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _namespace(self, args: Dict[str, Any], tool_name: str, deadline: float) -> str:
        """The BACKEND namespace: the public one (per-call override or config), qualified by the scope's prefix."""
        # 1. The namespace as the caller names it (validated first, so a bad
        #    call is refused before any request reaches the node storage)
        ns = self._public_namespace(args, tool_name)
        # 2. Qualify it by the prefix of the scope the files door reaches (the
        #    caller's own by default): two callers naming one namespace on one
        #    deployment never read or overwrite each other's memory. The prefix
        #    comes from the scope's files, never from the caller's identity,
        #    which is for the node's own decisions and logs only
        return f'{self._scope_namespace(tool_name, deadline)}:{ns}'

    def _scope_namespace(self, tool_name: str, deadline: float) -> str:
        """
        The scope's prefix in the LaserData deployment: one persisted value for every pipeline of the scope.

        A random id kept in the ``.node-storage`` of the scope the files door
        reaches (the caller's own for a request, the rung's for a run with no
        caller), under the provider's own folder, and read by every call on
        any replica. A file, not state: memory in LaserData outlives the state
        store's seven days.

        The first calls of the scope, from any of its pipelines on any
        replica, can all find no prefix. Each then proposes one with
        ``self.files.create_json``, which the file store's backend makes
        atomic (an exclusive link or rename on a filesystem, a conditional put
        on an object store): exactly one proposal is stored however the calls
        interleave and however late any of their writes lands, and a call
        whose proposal was not stored reads the one that was. So a call never
        stores under any value but the persisted one.

        Every step spends the call's ``op_timeout``: no request starts once it
        is spent.

        Args:
            tool_name: The tool, named in a timeout.
            deadline: The call's deadline (``time.monotonic()``).

        Returns:
            The prefix.

        Raises:
            RuntimeError: The op_timeout was spent first.
        """
        # 1. The prefix the scope's files hold: the usual case, a stat and a read
        stored = self._stored_namespace(tool_name, deadline)
        if stored:
            return stored

        # 2. None yet: propose one; the store creates the file for exactly one proposal of all
        #    that race, so the one this call created is the scope's
        files = self.files
        proposed = uuid.uuid4().hex
        if self._door(tool_name, deadline, files.create_json, NAMESPACE_PATH, {'namespace': proposed}):
            return proposed

        # 3. Another call's proposal stands (or this one's, when the store retried the create after
        #    it landed): the value is the one in the file
        return self._door(tool_name, deadline, files.get_json, NAMESPACE_PATH)['namespace']

    def _stored_namespace(self, tool_name: str, deadline: float) -> str:
        """The prefix the scope's ``.node-storage`` holds, or '' while it holds none."""
        # A stat first: the store answers a missing path there, where a read would refuse it
        files = self.files
        if not self._door(tool_name, deadline, files.stat, NAMESPACE_PATH).get('exists'):
            return ''
        return self._door(tool_name, deadline, files.get_json, NAMESPACE_PATH)['namespace']

    def _door(self, tool_name: str, deadline: float, request: Any, *args: Any) -> Any:
        """
        One ``self.files`` request of the namespace resolution, started only while the call's op_timeout lasts.

        The files door takes no timeout: a request that has started is bounded
        by the data channel's own exchange limit, not by this call's budget,
        so the budget is checked before each one and none starts after it.
        """
        # A spent budget fails the call here, before the request is sent; otherwise send it
        self._resolution_budget(tool_name, deadline)
        return request(*args)

    def _resolution_budget(self, tool_name: str, deadline: float) -> float:
        """What is left of the call's op_timeout for resolving the scope's namespace; a spent one fails the call."""
        # Nothing left means the next step would run past the op_timeout the caller set
        left = deadline - time.monotonic()
        if left <= 0:
            raise RuntimeError(
                f"laserdata.{tool_name}: operation timed out (the call's op_timeout was spent "
                "resolving the scope's namespace)"
            )
        return left

    def _public_namespace(self, args: Dict[str, Any], tool_name: str) -> str:
        """The namespace as the caller names it: per-call override falling back to config (what answers carry)."""
        settings = self.settings  # this call's namespace and its override gate
        configured = str(settings.namespace or '').strip()
        ns = _opt_str(args, tool_name, 'namespace')
        if ns and ns != configured and not settings.allow_namespace_override:
            raise ValueError(
                f'laserdata.{tool_name}: per-call namespace override is disabled — '
                'use the configured namespace or enable "Allow namespace override"'
            )
        ns = ns or configured
        if not ns:
            raise ValueError(
                f'laserdata.{tool_name}: a namespace is required — pass it on the call or set it in node config'
            )
        return ns

    def _deadline(self) -> float:
        """This tool call's deadline (``time.monotonic()``): its ``op_timeout`` from now, namespace and first connect included."""
        return time.monotonic() + self.settings.op_timeout

    def _laser(self, tool_name: str, deadline: float) -> Any:
        """Fetch the shared connection by this call's deadline, mapping connect failures to RuntimeError."""
        try:
            return self.IGlobal.get_laser(timeout=deadline - time.monotonic())
        except LaserdataError:
            raise
        except Exception as exc:
            raise _sdk_failure(self.IGlobal, f'laserdata.{tool_name}: connect failed', exc) from None

    def _run(self, tool_name: str, coro, deadline: float) -> Any:
        """Run one SDK coroutine on the bridge loop by this call's deadline, mapping failures to RuntimeError."""
        try:
            return self.IGlobal.run(coro, timeout=deadline - time.monotonic())
        except LaserdataError:
            raise
        except Exception as exc:
            raise _sdk_failure(self.IGlobal, f'laserdata.{tool_name}: the LaserData call failed', exc) from None


# ---------------------------------------------------------------------------
# Module helpers
# ---------------------------------------------------------------------------


def _sdk_failure(cfg: IGlobal, what: str, exc: BaseException) -> RuntimeError:
    """
    The error a caller gets for an exception out of the LaserData SDK: what failed and the exception's type, never
    its text.

    An SDK error may quote the connection string it was given, and a password in it, so its text, scrubbed of both,
    goes to the node's warning log only.

    Args:
        cfg: The node, whose connection string is scrubbed from the logged text.
        what: What failed, as the caller reads it (``laserdata.<tool>: connect failed``).
        exc: The SDK exception.

    Returns:
        The RuntimeError to raise.
    """
    warning(f'{what}: {_safe_error(cfg, exc)}')
    return RuntimeError(f"{what} ({type(exc).__name__}); the node's log has the reason")


def _safe_error(cfg: IGlobal, exc: BaseException) -> str:
    """Render an SDK exception without leaking connection-string credentials.

    The connection string is a secure field of the form ``user:password@host``;
    a native client error could echo the DSN it was given, so both the full
    string and the bare password are scrubbed before the text reaches tool
    results or logs.
    """
    msg = str(exc) or type(exc).__name__
    cs = getattr(cfg, 'connection_string', '') or ''
    if cs:
        msg = msg.replace(cs, '<connection-string>')
        userinfo = cs.split('@', 1)[0]
        if '@' in cs and ':' in userinfo:
            password = userinfo.split(':', 1)[1]
            if password:
                msg = msg.replace(password, '****')
    return msg


def _opt_str(args: Dict[str, Any], tool_name: str, key: str) -> str:
    """Optional identifier-like string arg via the shared validator, stripped.

    Thin wrapper over :func:`ai.common.utils.optional_str` that normalizes the
    absent/None case to ``''`` and strips — these args (namespace, conversation,
    query, strategy) are identifiers or search text where surrounding
    whitespace is never meaningful.
    """
    return (optional_str(args, key, default='', tool_name=f'laserdata.{tool_name}') or '').strip()


def _shape_items(items: Any) -> List[Dict[str, Any]]:
    """Map SDK MemoryItem objects into the tool's output rows."""
    out: List[Dict[str, Any]] = []
    for item in items or []:
        text = getattr(item, 'text', None)
        if text is None:
            # Binary payloads have no text projection; surface a decodable body
            # rather than dropping the row.
            payload = getattr(item, 'payload', None)
            if isinstance(payload, (bytes, bytearray)):
                text = payload.decode('utf-8', errors='replace')
            else:
                text = ''
        row: Dict[str, Any] = {
            'id': str(getattr(item, 'id', '') or ''),
            'text': str(text),
        }
        score = getattr(item, 'score', None)
        if isinstance(score, (int, float)) and not isinstance(score, bool):
            row['score'] = float(score)
        conversation = getattr(item, 'conversation_id', None)
        if conversation:
            row['conversation'] = str(conversation)
        kind = getattr(item, 'kind', None)
        if kind:
            row['kind'] = str(kind)
        out.append(row)
    return out


# ---------------------------------------------------------------------------
# SDK coroutines (run on the IGlobal bridge loop; laser-sdk objects must only
# be touched from the loop thread)
# ---------------------------------------------------------------------------


async def _remember_op(laser: Any, namespace: str, payload: str, conversation: str) -> Any:
    """Append `payload` to the namespace's memory topic; return the new id."""
    memory = laser.memory(namespace)
    kwargs: Dict[str, Any] = {}
    if conversation:
        kwargs['conversation'] = conversation
    return await memory.remember(payload, **kwargs)


async def _recall_op(
    laser: Any,
    namespace: str,
    *,
    limit: int,
    semantic: str,
    strategy: str,
    conversation: str,
    folded: bool,
) -> Any:
    """Recall up to `limit` items from the namespace."""
    memory = laser.memory(namespace)
    kwargs: Dict[str, Any] = {'limit': limit, 'folded': folded}
    if semantic:
        kwargs['semantic'] = semantic
    if strategy:
        kwargs['strategy'] = strategy
    if conversation:
        kwargs['conversation'] = conversation
    return await memory.recall(**kwargs)


async def _improve_op(laser: Any, namespace: str, memory_id: str, weight: float, conversation: str) -> Any:
    """Record feedback on `memory_id`; return the feedback record's id."""
    memory = laser.memory(namespace)
    kwargs: Dict[str, Any] = {}
    if conversation:
        kwargs['conversation'] = conversation
    return await memory.improve(memory_id, weight, **kwargs)


async def _forget_op(laser: Any, namespace: str, memory_id: str, conversation: str) -> Any:
    """Append a tombstone for `memory_id`."""
    memory = laser.memory(namespace)
    kwargs: Dict[str, Any] = {}
    if conversation:
        kwargs['conversation'] = conversation
    return await memory.forget(memory_id, **kwargs)
