# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Normalized LLM provider interface: one Event shape for every provider.

ChatBase consumes Adapters and never touches provider-native content shapes.
Design: repo discussion #1679 (RFC — virtualized provider Adapter).
"""

import re
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Optional, Protocol, runtime_checkable

from ai.common.utils import flatten_content_blocks
from ai.llm_usage import llm_usage_name

# Per-turn LLM usage collector. Every model call appends one entry to the open turn's
# list; a scope (turn_usage) reads the entries added while it was open and hangs them on
# the Answer.
#
# The list lives in a ContextVar, but the VALUE is a mutable list appended IN PLACE —
# never re-``.set()``. That distinction is the whole design:
#   - Per-turn isolation: two turns that overlap in time each get their own list, so one
#     turn's Trace never shows another's tokens, and the list dies with its scope (no
#     global clear, no unbounded growth under load). Concurrent turns are normal here —
#     agent_rocketride/executor.py runs a tool wave on a ThreadPoolExecutor, and one
#     pipeline is started per inbound message via asyncio.to_thread.
#   - Cross-thread capture: contextvars.copy_context() copies the mapping, not the
#     values, so a worker thread that runs under copy_context().run(...) (CrewAI/deepagent
#     kickoffs; a ThreadPoolExecutor wave that submits copy_context().run) inherits the
#     SAME list object — its appends are visible to the reader that opened the turn.
# A lock keeps concurrent appends race-free with the reader's slice.
_USAGE_LOCK = threading.Lock()
_TURN_CALLS: ContextVar[Optional[list]] = ContextVar('llm_turn_calls', default=None)


def _record_usage(call: dict) -> None:
    """Append one model call's usage to the open turn's collector (thread-safe).

    A no-op when no turn is open (a bare LLM call outside any ``turn_usage`` scope): the
    call is simply not collected for a Trace. Billing is unaffected — ``report_llm_tokens``
    fires its counters regardless of whether a turn is open.
    """
    calls = _TURN_CALLS.get()
    if calls is None:
        return
    with _USAGE_LOCK:
        calls.append(call)


@contextmanager
def turn_usage():
    """Scope one Answer's model calls; yields a reader for the usage they produced.

    Every scope owns its OWN list and, on exit, extends its parent's list under the lock.
    A reader therefore sees exactly the calls made in its own scope, and nothing else:

    - Nesting-safe: an agent drives sub-agents (or per-call ``ask`` invokes), each a nested
      scope. The nested reader sees only its own calls; the parent, which reads after the
      child has exited and folded its calls in, sees the whole turn.
    - Concurrency-safe two ways: two independent turns never share a list (the ContextVar
      default is None outside any scope), AND two sibling scopes inside one turn — a
      parallel tool wave where each tool drives an LLM invoke — each get their own list, so
      neither per-invoke reader shows the other's tokens. A shared turn list sliced by an
      offset could not tell concurrent siblings apart (both would open at offset 0).

    The list is reachable only through its scope, so it is freed when the scope exits — no
    global clear and no depth counter.
    """
    parent = _TURN_CALLS.get()
    calls: list = []
    token = _TURN_CALLS.set(calls)
    try:
        yield lambda: aggregate_usage(calls)
    finally:
        _TURN_CALLS.reset(token)
        # Fold this scope's calls into the parent so the outer turn still sees them.
        if parent is not None:
            with _USAGE_LOCK:
                parent.extend(calls)


@dataclass
class Event:
    """One normalized streaming event: a display delta, or the terminal ``done``."""

    type: str  # "thinking" | "text" | "done"
    text: str = ''
    items: list[Any] = field(default_factory=list)


@runtime_checkable
class Adapter(Protocol):
    """Provider adapter: owns provider-native ``history``, streams normalized Events.

    Yields ``Event("thinking"|"text")`` deltas in order, then exactly one terminal
    ``Event("done", items=...)``. ``items`` is provider-native and OPAQUE: append it
    to ``history`` verbatim — never inspect, edit, reorder, or reserialize it.
    """

    history: list[Any]

    def stream(self, user_text: str) -> Iterator[Event]: ...


def drive_adapter(
    adapter: Adapter,
    user_text: str,
    on_text: Optional[Callable[[str], None]] = None,
    on_thinking: Optional[Callable[[str], None]] = None,
) -> tuple[str, list[Any]]:
    """Consume an adapter's Event stream: fan text/thinking deltas to the sinks,
    return the joined answer text and the terminal opaque ``done.items``.
    """
    parts: list[str] = []
    items: list[Any] = []
    for ev in adapter.stream(user_text):
        if ev.type == 'text':
            parts.append(ev.text)
            if on_text is not None:
                on_text(ev.text)
        elif ev.type == 'thinking':
            if on_thinking is not None:
                on_thinking(ev.text)
        elif ev.type == 'done':
            items = ev.items
    return ''.join(parts), items


def _make_think_tag_splitter():
    """Split ``<think>...</think>`` CoT out of the content stream (Ollama, Perplexity, MiniMax).

    Returns a ``feed(text) -> (visible, reasoning)`` closure; tags may span deltas.
    A block opens only before the answer starts, so a literal ``<think>`` inside the
    answer stays in it; the whitespace between a block and the answer is dropped.
    """
    OPEN, CLOSE = '<think>', '</think>'
    state = {'mode': 'visible', 'buf': '', 'answered': False, 'thought': False}

    def feed(text: str):
        if not text:
            return '', ''
        buf = state['buf'] + text
        visible_parts: list = []
        reasoning_parts: list = []
        while buf:
            if state['mode'] == 'visible':
                if not state['answered']:
                    idx = buf.find(OPEN)
                    rest = buf.lstrip()
                    lead = '' if state['thought'] else buf[: len(buf) - len(rest)]
                    if idx >= 0 and not buf[:idx].strip():
                        if lead:
                            visible_parts.append(lead)
                        buf = buf[idx + len(OPEN) :]
                        state['mode'] = 'thinking'
                        continue
                    if idx < 0 and OPEN.startswith(rest):
                        # Only whitespace so far, or what may be the start of '<think>': hold it back
                        if lead:
                            visible_parts.append(lead)
                        buf = rest
                        break
                    # The answer has started: a '<think>' from here on is part of it
                    state['answered'] = True
                    buf = lead + rest
                visible_parts.append(buf)
                buf = ''
                break
            else:
                idx = buf.find(CLOSE)
                if idx < 0:
                    safe = len(buf) - (len(CLOSE) - 1)
                    if safe > 0:
                        reasoning_parts.append(buf[:safe])
                        buf = buf[safe:]
                    break
                if idx:
                    reasoning_parts.append(buf[:idx])
                buf = buf[idx + len(CLOSE) :]
                state['mode'] = 'visible'
                state['thought'] = True
        state['buf'] = buf
        return ''.join(visible_parts), ''.join(reasoning_parts)

    def flush():
        """Emit anything buffered at end-of-stream (e.g. an unterminated tag)."""
        tail = state['buf']
        state['buf'] = ''
        if state['mode'] == 'thinking':
            return '', tail
        return tail, ''

    feed.flush = flush  # type: ignore[attr-defined]
    return feed


def _make_stream_content_parser(has_reasoning_sink: bool):
    """Split streamed content (str, or Anthropic/LangChain-v1 typed blocks) into
    (visible_text, reasoning_text); also strips inline ``<think>`` from str content.
    """
    think_split = _make_think_tag_splitter()
    state = {'signature_noted': False}

    def feed(content):
        # Inline `<think>` tags are a stateful concern owned by this streaming path;
        # the block vocabulary is not, so it stays in flatten_content_blocks.
        if isinstance(content, str):
            return think_split(content)
        text, thinking, sig_only = flatten_content_blocks(content)
        if sig_only and not state['signature_noted'] and has_reasoning_sink:
            thinking += (
                '_Extended thinking ran, but this stream only delivered the '
                'block verification signature, not the readable chain-of-thought '
                'text. The answer below still reflects internal reasoning._\n\n'
            )
            state['signature_noted'] = True
        return text, thinking

    feed.flush = think_split.flush  # type: ignore[attr-defined]
    return feed


def flatten_content_parts(content: Any) -> tuple[str, str]:
    """Collapse a full (non-streamed) message content into (visible_text, reasoning)."""
    parse = _make_stream_content_parser(False)
    text, thinking = parse(content)
    tail, tail_thinking = parse.flush()
    return text + tail, thinking + tail_thinking


def flatten_content(content: Any) -> str:
    """Collapse a full (non-streamed) message content to visible text, dropping thinking.

    Non-streaming callers (agents, expectJson) must get a string, never a block list.
    """
    return flatten_content_parts(content)[0]


# Word-boundary match so "stopped" / "nonstop" / "stop_reason" do not trip the heuristic.
# Anthropic names the parameter stop_sequences; `_` is a word char so `\bstop\b` misses it.
_STOP_WORD_RE = re.compile(r'\bstop(?:_sequences)?\b', re.IGNORECASE)


def is_stop_rejection(e: Exception, stop_sent: bool) -> bool:
    """Return True when ``e`` indicates the provider rejected a ``stop`` parameter.

    Prefers structured API error fields (``status_code`` / ``code`` / ``param``),
    including OpenAI's nested ``body['error']`` shape. Falls back to a
    word-boundary string match of ``stop`` / ``stop_sequences`` only when those
    structured fields are absent. If structured fields are present and clearly
    point at something else, the string heuristic is not consulted.

    A match of ``stop_sequences`` is enough on its own (Anthropic extra-field
    400s look like ``stop_sequences: Extra inputs are not permitted``). A match
    of ``stop`` still requires ``unsupported`` or ``invalid`` in the message.

    Callers that retry without ``stop`` accept that the model may emit past the
    stop sequence; agent-level truncation (``truncate_at_stop_words``) is the
    backstop.
    """
    if not stop_sent:
        return False

    status = getattr(e, 'status_code', None)
    code = getattr(e, 'code', None)
    param = getattr(e, 'param', None)
    nested_message = None

    body = getattr(e, 'body', None)
    if isinstance(body, dict):
        # OpenAI: {"error": {"message":…, "type":…, "param":…, "code":…}}
        # Anthropic: {"type": "error", "error": {"type":…, "message":…}} (often no code/param)
        nested = body.get('error')
        err = nested if isinstance(nested, dict) else body
        code = code or err.get('code')
        param = param or err.get('param')
        msg = err.get('message')
        if isinstance(msg, str):
            nested_message = msg

    if status == 400 and (code == 'unsupported_parameter' or param in ('stop', 'stop_sequences')):
        return True

    # Structured fields present and non-matching: do not fall through to substrings.
    if param is not None and param not in ('stop', 'stop_sequences'):
        return False
    if status is not None and status != 400:
        return False
    if code is not None and code != 'unsupported_parameter':
        return False

    haystack = str(e)
    if nested_message:
        haystack = f'{haystack} {nested_message}'
    err_str = haystack.lower()
    matched = _STOP_WORD_RE.search(err_str)
    if not matched:
        return False
    # Anthropic extra-field 400s are "stop_sequences: Extra inputs are not permitted"
    # with neither "unsupported" nor "invalid" in the message.
    if matched.group(0).lower() == 'stop_sequences':
        return True
    return 'unsupported' in err_str or 'invalid' in err_str


def is_usage_flag_rejection(e: Exception) -> bool:
    """True when an endpoint refused the request itself, so one retry without the flag pays off.

    Any 4xx means the endpoint rejected this request as written: 400 (BadRequestError) is
    what the openai SDK raises for an unknown ``stream_options.include_usage``, and 422
    (UnprocessableEntityError) is what a FastAPI-based server — vLLM's OpenAI-compatible
    server is one — answers request-validation failures with. Auth, timeout and rate-limit
    statuses say nothing about the flag, so they re-raise without a second round trip, and a
    transient connection failure carries no ``status_code`` at all.
    """
    status = getattr(e, 'status_code', None)
    return isinstance(status, int) and 400 <= status < 500 and status not in (401, 403, 408, 429)


def debug_usage_failure(exc: BaseException) -> None:
    """Leave an operational trace for a metering failure without ever raising.

    Every usage read is best-effort: accounting must not cost the user the answer they
    already paid for. Shared so the drivers that report from their own call site
    (they override the ``ChatBase`` seam and never reach the Adapter) fail the same way.
    """
    try:
        from rocketlib import debug

        debug(f'LLM token reporting failed: {type(exc).__name__}')
    except Exception:
        pass


#: LangChain packages that hold many providers' models, so their name names none
_GENERIC_LANGCHAIN_PACKAGES = frozenset({'core', 'community', 'experimental', 'classic'})


#: The kind a node's name opens with: what it takes or makes, never whose model it calls
_NODE_KINDS = ('llm_', 'image_', 'audio_', 'video_')

#: The part after the kind that says what the node does with the model: neither names the provider
_NODE_ROLES = ('vision_', 'generate_')


def usage_provider_name(node_provider: Any) -> str:
    """Return the provider a usage counter names for a call a node made: the node itself.

    The node's provider name (its protocol, as ``ChatBase`` is built with it,
    or a media node's ``settings.node.provider``) without its namespace, its
    kind (``llm_``, ``image_``, ``audio_`` or ``video_``) and its role
    (``vision_`` or ``generate_``): ``rocketride.llm_deepseek`` is
    ``deepseek``, ``rocketride.image_vision_openai`` is ``openai``,
    ``rocketride.llm_nebius`` is ``nebius``, ``rocketride.image_generate_openai``
    is ``openai`` and ``rocketride.audio_generate_gemini`` is ``gemini``. A
    node on another provider's client (the OpenAI-compatible ones on
    ``ChatOpenAI``) is named for itself, never for that client. Empty for no
    name.
    """
    name = str(node_provider or '').strip().rpartition('.')[2]
    for prefixes in (_NODE_KINDS, _NODE_ROLES):
        for prefix in prefixes:
            if name.startswith(prefix):
                name = name[len(prefix) :]
                break
    return name


def llm_provider_name(llm: Any) -> str:
    """Return the provider a LangChain chat model calls: the fallback for an adapter built with no node's chat.

    A call an LLM node makes is named for the node (``usage_provider_name``).
    With no node, the integration package names it: ``langchain_openai`` is
    ``openai``, ``langchain_anthropic`` is ``anthropic``. A binding
    (``llm.bind(...)``) names the model it wraps. Empty (booked as
    ``unknown``) for no model, one from no ``langchain_*`` package, or one
    from a package of many providers (``langchain_core``, ``langchain_community``).
    """
    target = getattr(llm, 'bound', None) or llm
    if target is None:
        return ''
    root = str(getattr(type(target), '__module__', '') or '').split('.')[0]
    if root.startswith('langchain_') and len(root) > len('langchain_'):
        name = root[len('langchain_') :]
        # A package of many providers names none of them
        return '' if name in _GENERIC_LANGCHAIN_PACKAGES else name
    return ''


def report_llm_tokens(
    input_tokens: int = 0,
    output_tokens: int = 0,
    *,
    model: str = '',
    provider: str = '',
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
) -> None:
    """Surface per-run LLM token usage to the metrics singleton.

    Reported in the subprocess via ``metrics.counter``; ``task_metrics`` accumulates
    it per ``client_id`` (>MET*). Each count is written twice: the plain total
    (``llm_input_tokens`` ...), recorded and never billed, and the named
    ``llm.<kind>`` counter for the provider and model, which the caller is shown as
    ``advisoryUsage`` (``task_metrics.CONST_ADVISORY_PREFIXES``). Neither is priced or
    charged, whatever the ``metrics_conversions`` table holds.

    ``input_tokens`` is fresh (non-cached) input. Cache-read and cache-creation tokens
    ride their own counters because providers bill them at rates distinct from fresh
    input; the four counters are disjoint. Best-effort: never break a chat turn.

    The same counts are also booked per provider and model,
    ``llm.{input,output,cache_read,cache_write}:<provider>:<model>``: the
    request's own control shows them as usage that is not charged
    (``advisoryUsage``). ``llm.`` is a name only the engine books, so
    node code cannot write those counters itself.
    """
    try:
        it = int(input_tokens or 0)
        ot = int(output_tokens or 0)
        cr = int(cache_read_tokens or 0)
        cc = int(cache_creation_tokens or 0)
        if not (it or ot or cr or cc):
            return
        # The engine's own reference: rebinding the public name redirects nothing
        from ai.web.metrics import _metrics

        for count, plain, named in (
            (it, 'llm_input_tokens', 'llm.input'),
            (ot, 'llm_output_tokens', 'llm.output'),
            (cr, 'llm_cache_read_tokens', 'llm.cache_read'),
            (cc, 'llm_cache_creation_tokens', 'llm.cache_write'),
        ):
            if count:
                _metrics._count_engine(plain, count)
                _metrics._count_engine(llm_usage_name(named, provider, model), count)
        # The counters (above) carry the totals; task_metrics rolls them up.
        # Record the per-call detail on the turn collector for the Trace instead of a
        # per-call metrics.event — that fed an unbounded events list re-serialized in
        # full after every object (multi-MB metric lines on long-lived chat tasks).
        _record_usage({'input': it, 'output': ot, 'cache_read': cr, 'cache_creation': cc, 'model': model})
    except Exception as exc:
        # Best-effort accounting: keep the chat turn alive, but leave an operational trace.
        debug_usage_failure(exc)


def aggregate_usage(calls: Optional[list] = None) -> Optional[dict]:
    """Aggregate one scope's model calls into the dict the Trace renders.

    ``calls`` is the scope's own collector — how a scope isolates itself from its
    concurrent siblings is that each owns its list (see ``turn_usage``), never an offset
    into a shared one. It defaults to the current context's list so a caller inside a
    ``turn_usage`` scope can read it without threading the list through. One call returns
    that call unchanged, so a single-call invoke renders as plain totals with no
    redundant breakdown.
    """
    if calls is None:
        calls = _TURN_CALLS.get() or []
    with _USAGE_LOCK:
        calls = list(calls)
    if not calls:
        return None
    if len(calls) == 1:
        return dict(calls[0])
    total = {k: sum(int(c.get(k, 0)) for c in calls) for k in ('input', 'output', 'cache_read', 'cache_creation')}
    return {**total, 'model': calls[-1].get('model', ''), 'calls': len(calls), 'breakdown': list(calls)}


def _split_input_cache(um: dict) -> tuple[int, int, int, int]:
    """From a LangChain ``usage_metadata`` dict, return
    ``(fresh_input, output, cache_read, cache_creation)``. LangChain reports
    ``input_tokens`` as the full prompt (cache included), so the cache detail is
    subtracted back out to keep the four counters disjoint.
    """
    out = int(um.get('output_tokens') or 0)
    total_in = int(um.get('input_tokens') or 0)
    det = um.get('input_token_details')
    det = det if isinstance(det, dict) else {}
    cr = int(det.get('cache_read') or 0)
    cc = _cache_creation_tokens(det)
    return max(0, total_in - cr - cc), out, cr, cc


def _cache_creation_tokens(details: dict) -> int:
    """Return the cache-write tokens in a LangChain ``input_token_details`` dict.

    When Anthropic's response breaks cache writes down by lifetime, langchain-anthropic
    reports ``cache_creation`` as 0 and the counts under ``ephemeral_5m_input_tokens``
    and ``ephemeral_1h_input_tokens``. Read either form.
    """
    total = int(details.get('cache_creation') or 0)
    if total:
        return total
    return int(details.get('ephemeral_5m_input_tokens') or 0) + int(details.get('ephemeral_1h_input_tokens') or 0)


def llm_model_name(llm: Any) -> str:
    """Return the model a LangChain object's request names, for metering.

    A binding (``llm.bind(model=...)``, how ChatBase sends a call's model) names
    its bound model; the object it wraps was built with a placeholder, which no
    provider bills. A plain object names the model it was built with.
    """
    bound = getattr(llm, 'kwargs', None)
    if isinstance(bound, dict) and bound.get('model'):
        return str(bound['model'])
    return str(getattr(llm, 'model', None) or getattr(llm, 'model_name', '') or '')


def report_usage_metadata(usage: Any, llm: Any, provider: str = '') -> None:
    """Extract LangChain ``usage_metadata`` and report it (fresh input + cache split).

    Public because a driver that overrides ``ChatBase._chat`` bypasses ``collect()``
    and has to report from its own call site to be metered at all. ``provider``
    is the calling node's (``ChatBase.usage_provider``); without one the model's
    package names it (``llm_provider_name``).
    """
    if not isinstance(usage, dict):
        return
    # Best-effort like report_llm_tokens itself: the split runs before that guard, so a
    # provider answering a non-numeric count would otherwise turn a paid, successful
    # response into a failed turn (a retry loop reads the raise as a provider error).
    try:
        model = llm_model_name(llm)
        provider = provider or llm_provider_name(llm)
        fresh, out, cr, cc = _split_input_cache(usage)
    except Exception as exc:
        debug_usage_failure(exc)
        return
    report_llm_tokens(fresh, out, model=str(model), provider=provider, cache_read_tokens=cr, cache_creation_tokens=cc)


class LangChainAdapter:
    """Wraps a LangChain chat model so non-reasoning providers speak the Event contract.

    ``done.items`` is the assistant text turn — LangChain carries no opaque reasoning state.
    Given ``user_text=None``, ``stream``/``collect`` send ``history`` as it is (a turn-mode
    message list) and keep the model's whole message, tool calls included, on ``message``.
    """

    def __init__(
        self, llm: Any, history: list[Any] | None = None, stream_kwargs: dict | None = None, provider: str = ''
    ):
        self.llm = llm
        # The node that makes the calls, named on its usage counters; '' falls back to the model's package
        self.provider = provider
        self.history: list[Any] = history if history is not None else []
        self.stream_kwargs = stream_kwargs or {}
        self.finish_reason: Optional[str] = None
        # Reasoning drained by the last collect(); kept off the visible text.
        self.reasoning: str = ''
        self.message: Any = None

    def stream(self, user_text: Optional[str]) -> Iterator[Event]:
        """Stream Events; retry once without ``stop`` if the provider rejects it at create time.

        Fallback applies only to stream creation / first chunk — never after output has
        already been yielded. On retry the model may emit past the stop sequence;
        agent-level truncation is the backstop.
        """
        if user_text is not None:
            self.history.append({'role': 'user', 'content': user_text})
        parse = _make_stream_content_parser(True)
        parts: list[str] = []
        # OpenAI-family models only emit streaming usage when asked. Ask whichever model
        # declares the flag rather than matching on the class name: ChatXAI inherits it
        # from BaseChatOpenAI without carrying 'OpenAI' in its name, and a model that
        # lacks it (ChatBedrock) would reject it as an unknown kwarg. langchain-openai
        # sends stream_options.include_usage only when this is on, so without it every
        # custom-base-URL provider (xAI, DeepSeek, Qwen, Together, Groq, self-hosted vLLM)
        # counts no tokens. So we ask unconditionally and RETRY once without it if the endpoint
        # rejects it before the first chunk — the old-vLLM/strict-proxy case. That makes
        # metering the default for the whole OpenAI-compatible family while the
        # incompatible minority still streams (it just goes unmetered). An explicit
        # stream_usage in stream_kwargs (a node/operator override) wins over this default.
        skw = dict(self.stream_kwargs)
        ask_usage = hasattr(self.llm, 'stream_usage') and 'stream_usage' not in skw
        if ask_usage:
            skw['stream_usage'] = True
        total_in = out_toks = cache_read = cache_creation = 0

        def _open(kw: dict):
            # Pull the first chunk here: a 400 on stream_options.include_usage raises on
            # this call, before anything has been yielded downstream, so the retry is safe.
            gen = self.llm.stream(self.history, **kw)
            return gen, next(gen)

        try:
            gen, piece = _open(skw)
        except StopIteration:
            gen, piece = None, None
        except Exception as e:
            # Retry without stop and/or stream_usage, at most once each, and only before
            # any chunk has been yielded. Same first-chunk gate as include_usage.
            dropped_stop = dropped_usage = False
            while True:
                if not dropped_stop and is_stop_rejection(e, 'stop' in skw):
                    # Local import avoids a rocketlib <-> ai.common cycle at module load.
                    from rocketlib import warning

                    from ai.common.egress_chat import sanitize_provider_message

                    warning(
                        f"LLM rejected 'stop' parameter: {sanitize_provider_message(str(e))}. Retrying stream without stop."
                    )
                    skw.pop('stop', None)
                    dropped_stop = True
                elif not dropped_usage and ask_usage and skw.get('stream_usage') and is_usage_flag_rejection(e):
                    from rocketlib import warning

                    warning(
                        f'LangChain stream rejected stream_usage ({type(e).__name__}); '
                        'retrying with include_usage off (this call is unmetered).'
                    )
                    # Off, not absent: langchain-openai reads the call's value first and
                    # falls back to the model's own, which a node's client may turn on
                    skw['stream_usage'] = False
                    dropped_usage = True
                else:
                    raise
                try:
                    gen, piece = _open(skw)
                    break
                except StopIteration:
                    gen, piece = None, None
                    break
                except Exception as retry_err:
                    e = retry_err

        # try/finally so a mid-stream raise still records the usage the chunks already
        # carried, matching the two native adapters.
        try:
            while piece is not None:
                um = getattr(piece, 'usage_metadata', None)
                if isinstance(um, dict):
                    # LangChain's usage_metadata is additive by contract (AIMessageChunk
                    # merges chunks with add_usage), but every provider we reach emits it
                    # on exactly one chunk, so max() == that single total. If one ever
                    # streams usage across chunks, switch these to summing the deltas.
                    total_in = max(total_in, int(um.get('input_tokens') or 0))
                    out_toks = max(out_toks, int(um.get('output_tokens') or 0))
                    det = um.get('input_token_details')
                    if isinstance(det, dict):
                        cache_read = max(cache_read, int(det.get('cache_read') or 0))
                        cache_creation = max(cache_creation, _cache_creation_tokens(det))
                if user_text is None:
                    self.message = piece if self.message is None else self.message + piece
                text, thinking = parse(piece.content)
                if thinking:
                    yield Event('thinking', thinking)
                if text:
                    parts.append(text)
                    yield Event('text', text)
                meta = getattr(piece, 'response_metadata', None) or {}
                # ChatBedrock (InvokeModel) reports the reason only as stop_reason
                reason = meta.get('finish_reason') or meta.get('stop_reason')
                if reason:
                    self.finish_reason = reason
                try:
                    piece = next(gen)
                except StopIteration:
                    break
            tail_text, tail_thinking = parse.flush()
            if tail_thinking:
                yield Event('thinking', tail_thinking)
            if tail_text:
                parts.append(tail_text)
                yield Event('text', tail_text)
        finally:
            report_llm_tokens(
                max(0, total_in - cache_read - cache_creation),
                out_toks,
                model=llm_model_name(self.llm),
                provider=self.provider or llm_provider_name(self.llm),
                cache_read_tokens=cache_read,
                cache_creation_tokens=cache_creation,
            )
        assistant = {'role': 'assistant', 'content': ''.join(parts)}
        self.history.append(assistant)
        yield Event('done', items=[assistant])

    def collect(self, user_text: Optional[str]) -> tuple[str, list[Any]]:
        """Non-streaming drain: invoke() + shared normalization. A genuinely different
        mechanism from stream(), so it can still recover when streaming fails.

        Retries once without ``stop`` if the provider rejects it. On retry the model may
        emit past the stop sequence; agent-level truncation is the backstop.
        """
        had_history = bool(self.history)
        if user_text is not None:
            self.history.append({'role': 'user', 'content': user_text})
        # Single-turn callers keep the historical contract: the backend is handed the
        # prompt string it was given, not a one-element message list.
        payload = self.history if had_history else user_text
        kwargs = dict(self.stream_kwargs)
        try:
            result = self.llm.invoke(payload, **kwargs)
        except Exception as e:
            if is_stop_rejection(e, 'stop' in kwargs):
                # Local import avoids a rocketlib <-> ai.common cycle at module load.
                from rocketlib import warning

                from ai.common.egress_chat import sanitize_provider_message

                warning(f"LLM rejected 'stop' parameter: {sanitize_provider_message(str(e))}. Retrying without stop.")
                kwargs.pop('stop', None)
                result = self.llm.invoke(payload, **kwargs)
            else:
                raise
        report_usage_metadata(getattr(result, 'usage_metadata', None), self.llm, provider=self.provider)
        meta = getattr(result, 'response_metadata', None) or {}
        self.finish_reason = meta.get('finish_reason') or meta.get('stop_reason')
        self.message = result
        text, self.reasoning = flatten_content_parts(getattr(result, 'content', ''))
        assistant = {'role': 'assistant', 'content': text}
        self.history.append(assistant)
        return text, [assistant]


class NativeOpenAIResponsesAdapter:
    """Bridges the OpenAI Responses reasoning stream (create/stream=True) to Events."""

    def __init__(self, chat: Any):
        # Single-turn: history is not accepted (the request is built from user_text, not history).
        self.chat = chat
        self.history: list[Any] = []
        self.finish_reason: Optional[str] = None

    def stream(self, user_text: str) -> Iterator[Event]:
        self.history.append({'role': 'user', 'content': user_text})
        chat = self.chat
        # The call this request serves: its model, and the window its reply may fill
        call = chat.call
        parts: list[str] = []
        input_tokens = output_tokens = cache_read = 0
        stream = chat._raw_client.responses.create(
            model=call.model,
            input=user_text,
            store=False,  # stateless: don't retain prompts/responses server-side (30-day default).
            reasoning={'summary': 'auto'},
            max_output_tokens=chat.getOutputTokens(),
            stream=True,
        )
        # try/finally + close() so a raise or early GeneratorExit releases the HTTP
        # stream, matching NativeAnthropicAdapter's cleanup.
        try:
            for event in stream:
                etype = getattr(event, 'type', '') or ''
                if etype == 'response.reasoning_summary_text.delta':
                    delta = getattr(event, 'delta', '') or ''
                    if delta:
                        yield Event('thinking', delta)
                elif etype == 'response.output_text.delta':
                    delta = getattr(event, 'delta', '') or ''
                    if delta:
                        parts.append(delta)
                        yield Event('text', delta)
                elif etype in ('response.completed', 'response.incomplete', 'response.failed', 'response.error'):
                    resp = getattr(event, 'response', None)
                    # Terminal events (success, incomplete, OR failure) can carry usage;
                    # a truncated or failed request may already be chargeable, so read it.
                    u = getattr(resp, 'usage', None) if resp is not None else None
                    if u is not None:
                        input_tokens = int(getattr(u, 'input_tokens', 0) or 0)
                        output_tokens = int(getattr(u, 'output_tokens', 0) or 0)
                        # cached_tokens are part of input_tokens; split them out.
                        cache_read = int(getattr(getattr(u, 'input_tokens_details', None), 'cached_tokens', 0) or 0)
                    if etype in ('response.failed', 'response.error'):
                        self.finish_reason = 'error'
                    elif etype == 'response.incomplete':
                        # Separate terminal event (e.g. max_output_tokens); map its reason.
                        details = getattr(resp, 'incomplete_details', None)
                        self.finish_reason = (getattr(details, 'reason', None) if details else None) or 'length'
                    else:  # response.completed
                        status = getattr(resp, 'status', None) if resp is not None else None
                        if status == 'incomplete':
                            details = getattr(resp, 'incomplete_details', None)
                            self.finish_reason = (getattr(details, 'reason', None) if details else None) or 'length'
                        else:
                            self.finish_reason = 'stop' if status == 'completed' else (status or 'stop')
        finally:
            closer = getattr(stream, 'close', None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass
            # Record usage even if the stream raised mid-way — a partial request
            # can already have provider-reported input/cache/output tokens.
            report_llm_tokens(
                max(0, input_tokens - cache_read),
                output_tokens,
                model=str(call.model or ''),
                provider=getattr(self.chat, 'usage_provider', '') or 'openai',
                cache_read_tokens=cache_read,
            )
        assistant = {'role': 'assistant', 'content': ''.join(parts)}
        self.history.append(assistant)
        yield Event('done', items=[assistant])
