# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================


"""
Planner for the RocketRide Wave execution loop.

Owns the single-phase planning cycle:

  **Wave planning** — present full tool descriptions (name, description,
  inputSchema) for all available tools.  The LLM replies with either
  concrete tool calls or a final answer in one shot:
    - ``{"thought": "...", "scratch": "...", "tool_calls": [{...}, ...]}``
    - ``{"thought": "...", "scratch": "...", "done": true, "answer": "..."}``

  With the node setting ``native_tools`` on, the tools go to the LLM node in a
  turn-mode Question instead, and the calls are read from the model's turn
  (``normalize_turn``). An LLM node without native tool calling falls back to
  the JSON replies above, with a warning.

Usage::

    from .planner import plan

    result = plan(
        agent_base=self,
        context=context,
        question=question,
        waves=waves,
        current_scratch=current_scratch,
    )
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from rocketlib import debug, warning

from ai.common.agent import AgentBase, AgentContext
from ai.common.llm_tools import is_tools_unsupported
from ai.common.schema import Question, TextBlock, Tool, ToolCallBlock, UserMessage

from ai.common.utils import safe_str


# ---------------------------------------------------------------------------
# System role
# ---------------------------------------------------------------------------

# This string is injected as the LLM's persona at the start of every prompt.
# Keeping it brief and declarative — the detailed instructions follow in the
# numbered sections — so the model internalizes its role without noise.
SYSTEM_ROLE = 'You are RocketRide Wave, a planning agent that solves tasks step-by-step. '

# The rule about checking work. Without a check tool the planner is told to trust
# tool results, since it has no way to verify them. With one (``verify_tool`` in the
# node config, e.g. a compiler), passing that check is the proof the work is done.
_TRUST_RULE = """\
        - Trust that, if a tool succeeds, it worked and gave you the correct answer.
        You do not need to verify, re-fetch, or confirm a tool's results. If the result
        is clearly wrong (e.g. wrong columns, wrong data entirely), you may retry once
        with a different approach — but never re-run the same request hoping for a
        different outcome."""

_CHECK_RULE = """\
        - After you change anything, call {tool} on its own, in a later step than the change,
        and fix every problem it reports before you set done=true. Its result is the proof
        that the work is finished: never report success it has not confirmed."""

# Added when the node fixes the check's arguments (``verify_args``): then only that
# exact call checks the work, and any other call to the same tool is a change.
_CHECK_ARGS_RULE = """
        - The check is {tool} called with exactly these arguments: {args}. A call to {tool}
        with any other arguments counts as a change, not a check."""

# memory.peek, described for the model. Both paths offer it: the JSON path writes it into
# the prompt, the native path sends it as a tool. The executor runs it locally.
_PEEK_DESCRIPTOR: Dict[str, Any] = {
    'name': 'memory.peek',
    'description': (
        'Extract data from a stored result using a JMESPath expression, or page through a large value in text chunks. Use the structural summary in Previous tool results to identify the path you need.'
    ),
    'inputSchema': {
        'type': 'object',
        'required': ['key'],
        'properties': {
            'key': {'type': 'string', 'description': 'Memory key to read from'},
            'path': {
                'type': 'string',
                'description': (
                    'JMESPath expression to extract a specific field or slice (e.g. "results[0].name", "rows[0:5].city", "postcodes[2]"). Arrays are capped at 50 items — use indexed paths for specific elements.'
                ),
            },
            # offset/length enable chunked reading of large raw values
            # when the LLM needs to page through data too large to load at once
            'offset': {
                'type': 'integer',
                'description': 'Character offset for chunk reading (default 0). Only when path is omitted.',
            },
            'length': {
                'type': 'integer',
                'description': 'Characters to return for chunk reading (default 8000). Only when path is omitted.',
            },
        },
    },
    'outputSchema': {
        'type': 'object',
        'properties': {
            'preview': {'type': 'string', 'description': 'The extracted data (JMESPath result or text chunk)'},
            'path': {'type': 'string', 'description': 'The JMESPath expression used, if any'},
            'offset': {'type': 'integer', 'description': 'Character offset used (chunk mode only)'},
            'total_chars': {'type': 'integer', 'description': 'Total length of the value (chunk mode only)'},
            'truncated': {'type': 'boolean', 'description': 'True if an array result was capped'},
            'returned_items': {
                'type': 'integer',
                'description': 'Number of array items returned when truncated',
            },
            'total_items': {'type': 'integer', 'description': 'Total array length when truncated'},
        },
    },
}

# ---------------------------------------------------------------------------
# Native tool calling (node setting ``native_tools``)
# ---------------------------------------------------------------------------

# The memory and reply-format texts of both paths. The native path sends the tools
# through a turn-mode Question, so its texts show no call written as JSON: a model shown
# one may answer in that shape instead of calling. What the two memory texts say in the
# same words is written once, in the _MEMORY_* pieces.
_MEMORY_INTRO = """\
        Every tool result is automatically stored in memory. All prior results appear in
        "Previous tool results" below, keyed by memory key. Each entry shows the arguments
        of the call that produced it and a structural summary — field names, array lengths,
        and sample values — so you can understand the data shape without loading it.

        There are three ways to use stored results. Use the right one:

"""

_MEMORY_ANSWERS = """\
        Do NOT use memory.peek to inspect or validate bulk data before answering.
        If the structural summary tells you what you need, that is enough.
        When a summary says it is showing fewer rows than the item count, what you
        are looking for may be in the rows it did not show: peek that key rather
        than repeating the call that produced it.

        - {{memory.ref:key:format}} (answer template)
        Use in the final answer to embed stored data. The system fetches, formats, and
        substitutes it at render time — no tool call, no context limit, no truncation.
          {{memory.ref:wave-1.r0:markdown_table}}
          {{memory.ref:wave-1.r0:markdown_table:rows[0:20]}}
          {{memory.ref:wave-1.r0:markdown_table:rows[0:20].cities[0].postal_code}}
          {{memory.ref:wave-1.r0:csv:rows}}

"""

_MEMORY_TOOL_ARGS = """\
        Available formats: markdown_table, html_table, csv, json, text

        - {{memory.ref:key}} (tool argument)
        Use as a whole argument value to hand a stored result to a tool without reading it
        yourself. The system substitutes the stored value before the tool runs, so large
        data goes from one tool to the next without passing through this prompt. Format and
        path work as in the answer template. If the key is not stored, the call fails without
        running."""

_NATIVE_MEMORY = (
    _MEMORY_INTRO
    + """\
        - memory.peek (a tool you can call)
        Use it to extract specific scalar values into scratch. Give it the memory key and a
        JMESPath path, such as "results[0].name", "rows[0:5].city" or "postcodes[2]".
        Arrays are capped at 50 items per call. Use indexed paths for specific elements.
        To page through a large raw value as text, leave out path and give offset and
        length (offset 0, length 8000 for the first chunk).
        Use total_chars to calculate how many more chunks remain.

"""
    + _MEMORY_ANSWERS
    + """\
        If the structural summary confirms the data exists and looks complete, write the
        final answer and embed it with {{memory.ref:key:format}} directly — do not peek it first.

"""
    + _MEMORY_TOOL_ARGS
    + """ For example, give a tool's data argument the value "{{memory.ref:wave-1.r0}}",
        or its content argument "{{memory.ref:wave-1.r0:text:content}}"."""
)

_JSON_MEMORY = (
    _MEMORY_INTRO
    + """\
        - memory.peek (tool call)
        Use during a wave to extract specific scalar values into scratch.
          {"tool": "memory.peek", "args": {"key": "<key>", "path": "results[0].name"}}
          {"tool": "memory.peek", "args": {"key": "<key>", "path": "rows[0:5].city"}}
          {"tool": "memory.peek", "args": {"key": "<key>", "path": "postcodes[2]"}}
        Arrays are capped at 50 items per call. Use indexed paths for specific elements.
        To page through a large raw value as text (no path), use offset/length:
          {"tool": "memory.peek", "args": {"key": "<key>", "offset": 0, "length": 8000}}
        Use total_chars to calculate how many more chunks remain.

"""
    + _MEMORY_ANSWERS
    + """\
        If the structural summary confirms the data exists and looks complete, write
        done=true and embed it with {{memory.ref:key:format}} directly — do not peek it first.

"""
    + _MEMORY_TOOL_ARGS
    + """
          {"tool": "<name>", "args": {"data": "{{memory.ref:wave-1.r0}}"}}
          {"tool": "<name>", "args": {"content": "{{memory.ref:wave-1.r0:text:content}}"}}"""
)

_NATIVE_FORMAT = """\
        Call tools through the tool-calling interface. Never write a tool call as text.
        All the calls in one reply run in parallel, so make several at once when they do
        not depend on each other.

        With your tool calls you may write notes, as one fenced JSON object and nothing else:
        ```json
        {"thought": "...", "scratch": "...", "remove": ["<key>"]}
        ```

        To finish, make no tool call and reply with the final answer itself, as plain text.
        A reply without a tool call ends the work: never reply with a plan or with a promise
        to call a tool. Elsewhere in these instructions, "set done=true" means to reply with
        the final answer and no tool call, and "Available Tools" means the tools you can call.

        Notes:
        - thought: one sentence — what you are doing this turn and why
        - scratch: working notes that persist across steps — store key names, intermediate
          calculations, observations. Keep it concise; it is not a data store.
          If a value is written in scratch, treat it as known — do not fetch it again.
        - remove: array of Previous tool result keys whose data has been fully extracted and will
          not be referenced again. The system clears them from memory and removes them from future
          context. Remove peek results (tool=memory.peek) as soon as their data is captured in
          scratch. Remove primary results once their data is no longer needed.

        The final answer is the user-facing response to their question. Write it as if speaking
        directly to the user — present the result clearly and naturally. Do not include
        planning notes, memory key references, or descriptions of what you intend to do.
        Scalar values (numbers, names, computed results) come from scratch — write them
        directly. Bulk or tabular data that was never loaded into scratch must be
        referenced with {{memory.ref:key:format}} or {{memory.ref:key:format:path}} —
        the system will fetch, extract, and format it before delivering the answer.
        When an Answer Format instruction is given, the final answer is that JSON array alone,
        in place of plain text; memory refs go inside its text items."""

# Added on the native path for a JSON question, whose final reply must be JSON. The JSON
# path's prompt is in expectJson mode, a turn may not be.
_NATIVE_JSON_ANSWER = """

        This question asks for JSON: the final answer is a JSON object or array, with nothing
        around it, in place of plain text."""

_JSON_FORMAT = """\
        Respond with one of these shapes (valid fenced JSON only):

        Invoke tools:
        ```json
        {"thought": "...", "scratch": "...", "remove": ["<key>"], "tool_calls": [{"tool": "<name>", "args": {...}}, ...]}
        ```

        Final answer:
        ```json
        {"thought": "...", "scratch": "...", "remove": ["<key>"], "done": true, "answer": "..."}
        ```

        Every response must either invoke at least one tool OR set done=true with an
        answer. An empty tool_calls list with no done/answer is never valid.

        Fields:
        - thought: one sentence — what you are doing this turn and why
        - scratch: working notes that persist across steps — store key names, intermediate
          calculations, observations. Keep it concise; it is not a data store.
          If a value is written in scratch, treat it as known — do not fetch it again.
        - remove: array of Previous tool result keys whose data has been fully extracted and will
          not be referenced again. The system clears them from memory and removes them from future
          context. Remove peek results (tool=memory.peek) as soon as their data is captured in
          scratch. Remove primary results once their data is no longer needed.
        - tool_calls: list of tool calls to execute in parallel
        - answer: the user-facing response to their question. Write this as if speaking
          directly to the user — present the result clearly and naturally. Do not include
          planning notes, memory key references, or descriptions of what you intend to do.
          Scalar values (numbers, names, computed results) come from scratch — write them
          directly. Bulk or tabular data that was never loaded into scratch must be
          referenced with {{memory.ref:key:format}} or {{memory.ref:key:format:path}} —
          the system will fetch, extract, and format it before delivering the answer.
          When an Answer Format instruction is given, answer is that JSON array itself
          (not a string holding it); memory refs go inside its text items."""

_NATIVE_QUESTION = 'Plan the next set of tool calls, or reply with the final answer if the goal is already met.'

# Reply problems, as normalize_plan and normalize_turn report them.
_NOTHING_TO_DO = 'it had neither done=true nor any tool_calls'
_NO_TURN = 'it made no tool call and wrote no final answer'

# ---------------------------------------------------------------------------
# Private helpers — formatting
# ---------------------------------------------------------------------------


def _field(td: Any, key: str) -> Any:
    """Read one field of a tool descriptor, which may be a dict or an object."""
    if isinstance(td, dict):
        return td.get(key)
    return getattr(td, key, None)


def _build_all_tool_descriptions(context: AgentContext) -> str:
    """
    Build full tool descriptor JSON for all available tools.

    Returns one compact JSON line per tool (json.dumps, no indentation).

    Memory tools are intentionally excluded here — the memory subsystem is
    a separate host service (classType 'memory') and does not appear in
    tool discovery.  memory.peek is injected separately by _build_wave_question
    so we can control its schema precisely (it has different runtime semantics
    from regular tools — it is executed locally, not through the tool pipeline).
    """
    lines: List[str] = []
    for td in context.tools.list:
        name = safe_str(_field(td, 'name') or '')
        if not name:
            continue
        # One JSON line per tool — compact (no indent) to save prompt tokens
        lines.append(json.dumps(td, ensure_ascii=False))

    return '\n'.join(lines) if lines else '(none)'


def _native_tools(context: AgentContext) -> List[Tool]:
    """Return the tools for a turn-mode Question: every connected tool, then memory.peek.

    The same tools, in the same order, that _build_all_tool_descriptions writes into the
    JSON path's prompt. A name seen twice is offered once: a turn needs unique names.
    """
    tools: List[Tool] = []
    seen = set()
    for td in [*context.tools.list, _PEEK_DESCRIPTOR]:
        name = safe_str(_field(td, 'name') or '')
        if not name or name in seen:
            continue
        seen.add(name)
        schema = _field(td, 'inputSchema')
        tool = Tool(name=name, description=safe_str(_field(td, 'description') or ''))
        if isinstance(schema, dict) and schema:
            tool.inputSchema = schema
        tools.append(tool)
    return tools


def _json_default(obj: Any) -> Any:
    """Fallback serializer for types json.dumps doesn't handle natively.

    Used when serializing wave results into the prompt context. Database drivers
    return Decimal and datetime values that the standard encoder rejects; we
    convert them to float and ISO-8601 strings respectively so the structural
    summary remains readable to the LLM.
    """
    if hasattr(obj, '__float__'):
        # Covers decimal.Decimal and any other numeric wrapper
        return float(obj)
    if hasattr(obj, 'isoformat'):
        # Covers datetime.datetime, datetime.date, datetime.time
        return obj.isoformat()
    return str(obj)


#: The keys a planning reply's schema has (see the module docstring and the prompt's two reply forms)
_REPLY_KEYS = frozenset({'thought', 'scratch', 'remove', 'tool_calls', 'done', 'answer'})


def _reply_shape(reply: Any) -> str:
    """Describe a planning reply for the debug log by its shape alone.

    The reply's answer, thought, scratch and call arguments can all repeat the
    caller's question, documents or tool results, and the engine log is read by
    people who may not see those. So the log gets the reply's key names, how many
    calls it asked for and how long its answer is, never the text itself.
    """
    if not isinstance(reply, dict):
        return f'a JSON {type(reply).__name__}'
    # Only the reply schema's own key names: a key the schema does not have is the model's text (a
    # credential it echoed, a sentence where a key belongs), so it is counted, never named
    keys = sorted(k for k in reply if k in _REPLY_KEYS)
    unknown = sum(1 for k in reply if k not in _REPLY_KEYS)
    calls = reply.get('tool_calls')
    count = len(calls) if isinstance(calls, list) else (1 if isinstance(calls, dict) else 0)
    answer = len(safe_str(reply.get('answer')))
    other = f' and {unknown} other' if unknown else ''
    return f'keys=[{", ".join(keys)}]{other}, {count} calls, answer {answer:,} chars'


# ---------------------------------------------------------------------------
# Private helpers — Question builder
# ---------------------------------------------------------------------------


def _has_items(question: Question) -> bool:
    """True when the question, or an entry of its history, carries items rather than only text."""
    return bool(question.items) or any(not isinstance(e.content, str) for e in question.history or [])


def _build_wave_question(
    *,
    context: AgentContext,
    question: Question,
    waves: List[Dict[str, Any]],
    scratch: str = '',
    verify_tool: str = '',
    verify_args: Optional[Dict[str, Any]] = None,
    native: bool = False,
) -> Question:
    """
    Build the wave-planning Question sent to the LLM each iteration.

    With ``native`` the Question is in turn mode: the tools go in ``tools`` for the
    LLM node to bind natively, the planning question is the one user message, and the
    prompt asks for tool calls instead of describing a JSON reply.

    Deep-copies the user's original question (preserving attached documents,
    context blocks, examples, etc.) then augments it with:
      - Tool descriptions for every connected node
      - Memory usage instructions
      - Response format specification
      - Behavioral rules
      - Persistent scratch notes from previous iterations
      - Structural summaries of all prior tool results
      - The planning question itself
    """
    # Deep-copy so we can mutate (add goals, clear questions) without touching
    # the original question that the outer loop holds across iterations.
    q = question.model_copy(deep=True)
    q.role = SYSTEM_ROLE
    # Instructs the schema layer to expect and parse a JSON response from the LLM.
    # A turn-mode Question may not set it: the model's turn comes back as is.
    q.expectJson = not native
    # Everything up to the context (role, tools, memory, format, rules) is the same
    # every round, so a provider with prompt caching may cache it.
    q.cachePrefix = True

    # Reframe the user's original questions as goals so the LLM treats them as
    # the objective to satisfy rather than questions it should answer literally
    # in the first response.  After promotion the questions list is cleared so
    # they don't also appear as literal questions at the end of the prompt.
    for qt in q.questions:
        q.addGoal(qt.text)
    q.questions = []

    if native and q.history:
        # A turn-mode Question may not carry history. The conversation so far goes in
        # the context instead, as the JSON path's prompt shows it.
        q.addContext('Conversation History:\n' + '\n'.join(f'{item.role}: {item.content}' for item in q.history))
        q.history = []

    # ------------------------------------------------------------------
    # Tool descriptions
    # ------------------------------------------------------------------

    # Collect all tool descriptors from connected nodes via the host's tool
    # discovery mechanism.  Each descriptor is one compact JSON line.
    tools_block = _build_all_tool_descriptions(context)

    # memory.peek is injected separately from regular tools because:
    # 1. It is executed locally in the executor (not routed through the tool
    #    pipeline), so it never appears in the host's tool registry.
    # 2. We need to document its JMESPath semantics precisely — the schema here
    #    is authoritative for what the LLM should emit when calling it.
    peek_descriptor = json.dumps(_PEEK_DESCRIPTOR, ensure_ascii=False)

    # Append memory.peek after the regular tools so the LLM sees it last —
    # it is a utility tool, not a primary data source, and ordering matters
    # for how prominently it registers in the model's attention.
    tools_block = (tools_block + '\n' + peek_descriptor) if tools_block != '(none)' else peek_descriptor
    if native:
        # The LLM node binds these to the provider (ai.common.llm_tools), so they are
        # not written into the prompt.
        q.tools = _native_tools(context)
    else:
        q.addInstruction('Available Tools', tools_block)

    # The node's configured instructions are not added here: AgentBase.run_agent
    # already added them to the question, and the deep copy above carries them.

    # ------------------------------------------------------------------
    # Memory usage instructions
    # ------------------------------------------------------------------

    # Teach the LLM how memory works: what it always sees, and three ways to use it:
    # 1. Structural summaries (always visible) — shape the LLM's awareness of
    #    what data exists without flooding the context with raw values.
    # 2. memory.peek (on demand) — lets the LLM pull specific values when the
    #    summary isn't enough.
    # 3. {{memory.ref:key:format:path}} (in final answer) — lets the LLM
    #    reference bulk data in the answer without ever loading it into context.
    # 4. {{memory.ref:...}} as a whole tool argument — hands stored data straight
    #    to the next tool. The executor always supported it; without this paragraph
    #    the model never used it and paged through large results instead.
    memory_text = _JSON_MEMORY
    if native:
        memory_text = _NATIVE_MEMORY
    q.addInstruction('Memory', memory_text)

    # ------------------------------------------------------------------
    # Response format
    # ------------------------------------------------------------------

    # The two valid response shapes (tool-calling and final-answer) are
    # shown as concrete JSON examples rather than abstract descriptions.
    # Concrete examples dramatically improve LLM compliance with structured
    # output formats compared to prose descriptions alone.
    #
    # Fields:
    # - thought: one sentence keeps output tokens low while still giving the
    #   LLM a place to articulate its current decision (useful for debugging).
    # - scratch: the LLM's persistent working memory across turns.  Values
    #   written here survive to the next iteration injected in Context.
    # - remove: lets the LLM signal which memory keys it's done with so the
    #   driver can clear them and keep the context lean.
    # - tool_calls: parallel tool invocations for this wave.
    # - answer: the final user-facing response — strict rules on what goes here
    #   prevent the LLM from leaking planning notes or raw data into the output.
    format_text = _JSON_FORMAT
    if native:
        format_text = _NATIVE_FORMAT
        if question.expectJson:
            format_text += _NATIVE_JSON_ANSWER
    q.addInstruction('Response Format', format_text)

    # ------------------------------------------------------------------
    # Behavioral rules
    # ------------------------------------------------------------------

    # These rules address specific failure modes observed in agent traces:
    # - "write the answer now": prevents the agent deferring the answer to a
    #   future turn after recognising it has all the data it needs.
    # - "No-progress": prevents infinite loops when tools return structurally
    #   similar results across repeated attempts.
    # - "Check before fetching": prevents redundant memory.peek calls when the
    #   structural summary already contains the needed values.
    # - "Remove peek results": keeps the context window lean by evicting
    #   transient peek results as soon as their data is captured in scratch.
    check_rule = _CHECK_RULE.format(tool=verify_tool) if verify_tool else _TRUST_RULE
    if verify_tool and verify_args is not None:
        check_rule += _CHECK_ARGS_RULE.format(tool=verify_tool, args=json.dumps(verify_args, ensure_ascii=False))
    q.addInstruction(
        'Rules',
        """\
        - Think things through thoroughly. Plan accordingly. Prefer the simplest
        approach that answers the question — do not over-analyze.
"""
        + check_rule
        + """
        - Once all the information needed to complete the goal is available in scratch or
        previous results, write the answer now and set done=true. Presenting the answer is
        not a future plan step — it happens in the same response where you recognize the
        data is ready.
        - Only use the tools listed in Available Tools. Do not invent or modify tool names.
        - Check before fetching: Before any tool call — including memory.peek — check scratch and
        the result previews first. If the values you need are already there, do not fetch them.
        Missing secondary fields (units, labels, timestamps) are not blockers; if the primary
        values are known, set done=true. A plan unchanged from the previous response means you
        are not making progress — stop or change approach.
        - Remove peek results in the same response you capture their data in scratch. Do not
        carry transient peek results forward into subsequent steps.""",
    )

    #    - No-progress: If you have made two or more tool calls that return structurally
    #    similar results (same shape, same row count, same sample values) and you are not
    #    closer to done than you were two steps ago, STOP. Do not retry with reworded inputs.
    #    Present the best data you already have using {{memory.ref:key:format}} with
    #    reasonable defaults — do not ask the user clarifying questions about formatting,
    #    filtering, or edge cases. Just deliver the result. Add a brief caveat only if you
    #    genuinely believe the data may be incomplete.

    # ------------------------------------------------------------------
    # Context: persistent scratch from previous iterations
    # ------------------------------------------------------------------

    # Scratch notes are the LLM's working memory.  They are emitted in the
    # JSON response each turn and re-injected here so the LLM can continue
    # exactly where it left off: remembered memory keys, extracted values,
    # intermediate calculations, observations about tool results.
    # Only injected when non-empty to avoid a meaningless empty context block.
    if scratch:
        q.addContext(f'Scratch (your working notes from previous steps):\n{scratch}')

    # ------------------------------------------------------------------
    # Context: prior tool results (structural summaries)
    # ------------------------------------------------------------------

    # Flatten all wave result entries from every prior iteration into a single
    # dict keyed by memory key (e.g. "wave-0.r0").  Each entry holds the tool
    # name, the memory key, and the structural summary produced by _describe().
    # The 'key' field itself is excluded from the value dict since it's already
    # the dict key — no need to repeat it.
    #
    # Why a flat dict rather than the original nested wave list?  The LLM only
    # needs to know what keys exist and what shape their data is — the wave
    # numbering and call ordering are irrelevant to the planning decision.
    all_results: Dict[str, Any] = {}
    for w in waves:
        for r in w.get('results', []):
            key = r.get('key')
            if key:
                all_results[key] = {k: v for k, v in r.items() if k != 'key'}
    if all_results:
        # indent=2 for readability in the prompt; _json_default handles any
        # non-serializable values that sneak through from tool result summaries
        q.addContext(
            'Previous tool results:\n' + json.dumps(all_results, ensure_ascii=False, indent=2, default=_json_default)
        )

    # This is the actual planning question — placed last so it is the freshest
    # thing in the LLM's context window when it generates its response. It names
    # both ways to reply, so it never argues against the rule to answer once the
    # data is ready.
    if native:
        # The last message of a turn must be the user's; the goals, context and
        # previous results are added to it when the turn is sent (getTurnMessages).
        q.addMessage(UserMessage(content=_NATIVE_QUESTION))
    else:
        q.addQuestion('Plan the next set of tool calls, or set done=true if the goal is already met.')
    return q


# ---------------------------------------------------------------------------
# Reply checking
# ---------------------------------------------------------------------------


def normalize_plan(reply: Any) -> Tuple[Dict[str, Any], List[str]]:
    """Check one planning reply and repair what can be repaired safely.

    Models get the reply format wrong in small, regular ways. Each is handled here,
    once, so the loop can trust what it receives:

    - ``done`` written as text counts by its meaning: ``"false"`` is not done, even
      though any non-empty string is truthy in Python.
    - A call in OpenAI's shapes, ``{"name", "arguments"}`` or
      ``{"function": {"name", "arguments"}}`` with the arguments as JSON text, is
      read as ``{"tool", "args"}``.
    - A single call object outside a list, and ``remove`` written as one key, are
      wrapped in a list.
    - A call that is not an object, names no tool, or has arguments that are not
      an object is dropped and reported. So is a ``remove`` entry that is not a key.
    - ``done`` is not done when the answer is blank, or when any of the reply's
      calls had to be dropped: the work it described did not all happen.

    Args:
        reply: The parsed JSON the model sent.

    Returns:
        ``(plan, problems)``. ``plan`` is a copy of the reply with a bool ``done``, a
        ``tool_calls`` list of ``{"tool": str, "args": dict}`` and a ``remove`` list of
        strings. ``asked_done`` records whether the reply asked to finish, even when
        ``done`` was then cleared: the loop keeps such a reply's results for the
        model to read. ``problems`` names each thing that was dropped, in words the
        model can act on.
    """
    problems: List[str] = []
    if not isinstance(reply, dict):
        empty = {'done': False, 'asked_done': False, 'tool_calls': [], 'remove': []}
        return empty, [f'the reply was a JSON {type(reply).__name__}, not an object']
    plan = dict(reply)

    done = plan.get('done')
    if isinstance(done, str):
        done = done.strip().lower() == 'true'
    plan['done'] = done is True
    plan['asked_done'] = plan['done']

    # Only a missing or null tool_calls means "no calls"; any other value, even an
    # empty object or an empty string, is checked like a call so it cannot vanish.
    raw_calls = plan.get('tool_calls')
    if raw_calls is None:
        raw_calls = []
    if isinstance(raw_calls, dict):
        raw_calls = [raw_calls]
    dropped = False
    if not isinstance(raw_calls, list):
        problems.append('tool_calls was not a list')
        raw_calls = []
        dropped = True
    calls: List[Dict[str, Any]] = []
    for i, entry in enumerate(raw_calls):
        if not isinstance(entry, dict):
            problems.append(f'tool_calls[{i}] was not an object')
            continue
        # OpenAI's nested shape keeps the name and arguments under "function".
        fn = entry.get('function') if isinstance(entry.get('function'), dict) else entry
        name = entry.get('tool') or fn.get('name')
        args = entry.get('args')
        if args is None:
            # "args": null beside OpenAI's arguments still means those arguments.
            args = fn.get('arguments')
        if args is None:
            args = {}
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except ValueError:
                problems.append(f'tool_calls[{i}] arguments were not valid JSON')
                continue
        if not isinstance(name, str) or not name:
            problems.append(f'tool_calls[{i}] named no tool')
            continue
        if not isinstance(args, dict):
            problems.append(f'tool_calls[{i}] args were not an object')
            continue
        calls.append({'tool': name, 'args': args})
    plan['tool_calls'] = calls
    dropped = dropped or len(calls) < len(raw_calls)

    # remove only tidies memory, so problems with it are reported but never block a reply.
    # As with tool_calls, only a missing or null remove means "nothing"; any other
    # value is checked, so a malformed one (even a blank key) is reported.
    remove = plan.get('remove')
    if remove is None:
        remove = []
    if isinstance(remove, str):
        remove = [remove]
    if not isinstance(remove, list):
        problems.append('remove was not a list of keys, so nothing was removed')
        remove = []
    # A blank key is dropped too: the memory node reads a clear without a key as
    # "clear everything", which would wipe the results this reply's calls store.
    plan['remove'] = [k for k in remove if isinstance(k, str) and k.strip()]
    for i, k in enumerate(remove):
        if not isinstance(k, str) or not k.strip():
            problems.append(f'remove[{i}] was not a key, so it was ignored')

    if plan['done'] and not safe_str(plan.get('answer', '')).strip():
        problems.append('it set done=true without an answer')
        plan['done'] = False
    if plan['done'] and dropped:
        # The reply described work that did not all happen, so its answer cannot stand.
        plan['done'] = False
    # A bad remove is reported but is never the reason a reply cannot be used, so it
    # must not hide the real one.
    if not plan['done'] and not calls and all(p.startswith('remove') for p in problems):
        problems.append(_NOTHING_TO_DO)
    return plan, problems


# A reply that is one fenced block, the JSON inside it in group 1.
_FENCE = re.compile(r'```(?:json)?[ \t]*\n(.*?)\n?```', re.DOTALL)


def _turn_notes(text: str) -> Optional[Dict[str, Any]]:
    """Read a native reply's text as notes: one JSON object (fenced or not) of reply fields only.

    Any other text is not notes. A final answer that is itself JSON (asked for by the
    user) is left alone unless every key in it is one of the reply's own fields.
    """
    body = text.strip()
    fence = _FENCE.fullmatch(body)
    if fence:
        body = fence.group(1)
    try:
        value = json.loads(body)
    except ValueError:
        return None
    if not isinstance(value, dict) or not value or not set(value) <= _REPLY_KEYS - {'tool_calls'}:
        return None
    return value


def _json_with_refs(text: str) -> Any:
    """The value of a JSON final answer that holds memory refs, else the text as written.

    The driver fills the refs of a JSON value string by string. Filled into the JSON text
    itself, a table's line breaks and quotes would leave it unreadable.
    """
    if '{{memory.ref:' not in text:
        return text
    body = text.strip()
    fence = _FENCE.fullmatch(body)
    try:
        value = json.loads(fence.group(1) if fence else body)
    except ValueError:
        return text
    return value if isinstance(value, (dict, list)) else text


def _read_calls(blocks: List[ToolCallBlock]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Read a turn's tool call blocks: the calls that can run, and why each other was dropped."""
    problems: List[str] = []
    calls: List[Dict[str, Any]] = []
    for block in blocks:
        args = block.args
        if isinstance(args, str):
            if not args.strip():
                problems.append(f'the call to {block.name} was dropped: it came without arguments')
                continue
            try:
                args = json.loads(args)
            except ValueError:
                problems.append(f'the call to {block.name} was dropped: its arguments were not valid JSON')
                continue
        if not isinstance(args, dict):
            problems.append(f'the call to {block.name} was dropped: its arguments were not an object')
            continue
        calls.append({'tool': block.name, 'args': args})
    return calls, problems


def _not_run(asked: List[ToolCallBlock]) -> str:
    """Say how many of a turn's calls were not run, or '' when it made none."""
    if not asked:
        return ''
    if len(asked) == 1:
        return 'its 1 tool call was not run'
    return f'its {len(asked)} tool calls were not run'


def normalize_turn(answer: Any) -> Tuple[Dict[str, Any], List[str]]:
    """Read the Answer to a turn-mode planning Question as a plan, like ``normalize_plan``.

    - Every native tool call in the turn becomes one call of the wave; they run in
      parallel, as the calls of a JSON reply do.
    - A call whose arguments are not a JSON object is dropped and reported by name.
      The provider passes such arguments as the raw text, which is never guessed at.
      A call that came without arguments at all is dropped too: a valid call always
      carries an object, so an absent one means the provider could not decode it, and
      running the tool on an empty object would be a guess.
    - Text beside the calls is the reply's notes when it is one JSON object of
      ``thought``, ``scratch`` and ``remove``, and its thought otherwise.
    - A turn with no tool call is the final answer: its text, or the ``answer`` of
      notes written in the JSON shape. A turn cut off at the output limit is not an
      answer, and nor is a blank one: both are reported, so the planner asks again.
    - A turn cut off at the output limit runs none of its calls, complete or not: the
      model did not finish what it meant to do, so the calls that arrived are not run
      and the planner asks again, saying how many were not run.
    - A turn the provider ended with a refusal or a content filter is not an answer:
      its text is not taken as a finished run, and none of its calls is run, even a
      valid one that came with it. The planner asks again, saying how many were not run.
    - A turn that made calls never finishes the run, even if its notes say done: the
      model has not seen what the calls returned.

    Args:
        answer: The Answer the LLM node returned, with ``message`` set.

    Returns:
        ``(plan, problems)``, as ``normalize_plan`` returns them.
    """
    content = answer.message.content
    blocks = [TextBlock(text=content)] if isinstance(content, str) else list(content)
    text = '\n'.join(block.text for block in blocks if isinstance(block, TextBlock)).strip()
    asked = [block for block in blocks if isinstance(block, ToolCallBlock)]

    cut_off = answer.stopReason == 'max_tokens'
    refused = answer.stopReason == 'refusal'
    runnable = asked
    if cut_off or refused:
        runnable = []
    calls, problems = _read_calls(runnable)

    notes = _turn_notes(text) if text else None
    reply: Dict[str, Any] = {k: notes[k] for k in ('thought', 'scratch', 'remove') if notes and k in notes}
    not_run = _not_run(asked)
    if cut_off:
        problem = 'it was cut off at the output limit before it finished'
        if not_run:
            problem += f', so {not_run}'
        problems.append(problem)
    elif refused:
        problem = 'the provider ended it with a refusal, so its text is not taken as the final answer'
        if not_run:
            problem += f' and {not_run}'
        problems.append(problem)
    elif asked:
        reply['tool_calls'] = calls
        if notes is None and text:
            reply['thought'] = text
    else:
        final = notes.get('answer') if notes is not None else text
        reply['done'] = True
        reply['answer'] = _json_with_refs(final) if isinstance(final, str) else ''

    plan, more = normalize_plan(reply)
    problems += [_NO_TURN if p == 'it set done=true without an answer' else p for p in more if p != _NOTHING_TO_DO]
    if not plan['done'] and not plan['tool_calls'] and all(p.startswith('remove') for p in problems):
        problems.append(_NO_TURN)
    return plan, problems


# ---------------------------------------------------------------------------
# Asking the model
# ---------------------------------------------------------------------------


class _NoNativeTools(Exception):
    """The LLM node cannot take a turn-mode Question, so this run plans with JSON replies."""


def _ask_json(
    agent_base: AgentBase, context: AgentContext, q: Question, label: str
) -> Tuple[Dict[str, Any], List[str]]:
    """Ask for a JSON reply (the default path) and check it."""
    reply = agent_base.call_llm_json(context, q)
    debug(f'plan: {label} {_reply_shape(reply)}')
    return normalize_plan(reply)


def _ask_turn(
    agent_base: AgentBase, context: AgentContext, q: Question, label: str
) -> Tuple[Dict[str, Any], List[str]]:
    """Ask with a turn-mode Question (native tool calling) and read the turn.

    Raises _NoNativeTools when the LLM node refuses turns, or answers one with text
    (a node that predates turn mode). Any other failure is raised as it came, as on
    the JSON path.
    """
    try:
        answer = agent_base.call_llm_turn(context, q)
    except Exception as exc:
        if is_tools_unsupported(exc) or getattr(exc, 'code', None) == 'tools_unsupported':
            raise _NoNativeTools(str(exc)) from exc
        raise
    if getattr(answer, 'message', None) is None:
        raise _NoNativeTools('the LLM node answered with text, not a model turn')
    # Log the shape of the turn, never its content: a turn can carry the model's
    # reasoning, which may quote the task and earlier tool results. A tool name is
    # the model's text too, so the calls are counted, not named.
    content = answer.message.content
    asked = sum(isinstance(block, ToolCallBlock) for block in content) if isinstance(content, list) else 0
    debug(f'plan: {label} {asked} calls, stop={answer.stopReason}')
    return normalize_turn(answer)


def _plan_with(
    wave_prompt: Question,
    ask: Callable[[Question, str], Tuple[Dict[str, Any], List[str]]],
    fix: str,
) -> Dict[str, Any]:
    """Ask for one plan, and once more if the reply could not be used. Both paths share this.

    Args:
        wave_prompt: The planning Question.
        ask: Sends a Question and checks the reply: ``(plan, problems)``.
        fix: What the second request asks for, after the problems.
    """
    result, problems = ask(wave_prompt, 'result')

    # Nothing to run and not finished (normalize_plan clears done when the reply's
    # answer or calls were unusable): ask once more, saying exactly what was wrong,
    # instead of ending the run on a typo.
    if not result['tool_calls'] and not result['done']:
        # A dropped call's problem names the tool the model asked for: the model is told
        # the name, the log is not.
        logged = [re.sub(r'^the call to .* was dropped', 'a call was dropped', p, flags=re.DOTALL) for p in problems]
        debug(f'plan: unusable reply ({"; ".join(logged)}), asking once more')
        # The retry is asked only to fix its shape, so notes this reply wrote are
        # kept unless the retry writes new ones.
        first_scratch = result.get('scratch')
        wave_prompt.addInstruction('CRITICAL', 'Your previous reply was not usable: ' + '; '.join(problems) + fix)
        try:
            result, problems = ask(wave_prompt, 'retry result')
        except _NoNativeTools as exc:
            # The first reply's notes are all this round produced. They go with the
            # refusal, so the JSON fallback plans with them.
            if safe_str(first_scratch or '').strip():
                exc.wave_scratch = first_scratch
            raise
        if first_scratch and not safe_str(result.get('scratch', '')).strip():
            result['scratch'] = first_scratch

    # Still neither done=true nor a usable call: return no plan (only the problems)
    # so the outer loop falls through to the synthesis fallback instead of stalling.
    if not result['done'] and not result['tool_calls']:
        debug('plan: empty wave response, falling through to synthesis')
        # Nothing to run, but why still matters: the driver records these problems
        # before it falls back, so the trace and the fallback answer show them.
        # The notes go too, so the fallback answer can use what the model worked out.
        empty: Dict[str, Any] = {'problems': problems}
        if safe_str(result.get('scratch', '')).strip():
            empty['scratch'] = result['scratch']
        return empty

    # Calls dropped from an otherwise usable reply are shown to the model next
    # round, so nothing it asked for disappears silently.
    result['problems'] = problems
    return result


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def plan(
    *,
    agent_base: AgentBase,
    context: AgentContext,
    question: Question,
    waves: List[Dict[str, Any]],
    current_scratch: str = '',
    verify_tool: str = '',
    verify_args: Optional[Dict[str, Any]] = None,
    native: bool = False,
) -> Dict[str, Any]:
    """
    Run the single-phase planning cycle and return the plan dict.

    Presents full tool descriptions for all available tools in one LLM call.
    The LLM either plans a wave of tool calls or returns a final answer directly.

    By default the model writes its tool calls as JSON in its reply. With ``native``
    the tools go to the LLM node in a turn-mode Question and the calls are read from
    the model's turn (see ``normalize_turn``). When the LLM node cannot do that, or the
    question carries items, this round is planned the JSON way, a warning is logged, and
    the result carries ``native_fallback`` (why) so the driver plans the rest of the run
    the JSON way too.

    Args:
        agent_base: The driver instance — used to call ``call_llm`` for
            LLM invocation through the AgentBase host adapter.
        context: The current agent run context (carries the host channels).
        question: The original user request (question, documents, context).
        waves: History of prior waves (calls + results) for context.
        current_scratch: The LLM's working notes from the previous iteration.
        verify_tool: The tool that checks the work (node config), or '' for none.
        verify_args: The exact arguments of the check call (node config), or None for any.
        native: Use native tool calling (node config ``native_tools``).

    Returns:
        The reply checked by ``normalize_plan``, plus ``problems`` (calls that were
        dropped, for the model to see), or only ``problems`` and any new ``scratch``
        when even a second try produced neither an answer nor a call.
    """
    build = {
        'context': context,
        'question': question,
        'waves': waves,
        'scratch': current_scratch,
        'verify_tool': verify_tool,
        'verify_args': verify_args,
    }

    def log_request(wave_prompt: Question) -> None:
        # Sizes only: the prompt holds the caller's question, documents, earlier tool
        # results and the scratch notes, none of which belongs in the engine log.
        shown = wave_prompt.getPrompt()
        if wave_prompt.isTurn():
            shown = wave_prompt.getSystemPrompt() + wave_prompt.getTurnMessages()[-1].model_dump_json()
        debug(
            f'plan: request {len(shown):,} chars, {len(context.tools.list)} tools, '
            f'{len(question.documents or [])} documents, {len(waves)} prior waves'
        )

    fallback = ''
    native_scratch = ''
    if native and _has_items(question):
        # A turn-mode Question takes no items (images, audio, video), and the history it is
        # given as context is text. Plan the JSON way, which sends them to the model.
        fallback = 'the question carries items, which a turn-mode Question cannot'
        native = False
        warning(f'rocketride wave: native tool calling is not available ({fallback}); using JSON tool calls')
    if native:
        wave_prompt = _build_wave_question(**build, native=True)
        log_request(wave_prompt)
        try:
            return _plan_with(
                wave_prompt,
                lambda q, label: _ask_turn(agent_base, context, q, label),
                '. Call at least one tool, or reply with the final answer as text.',
            )
        except _NoNativeTools as exc:
            fallback = str(exc)
            # Set when the refusal came on the retry: the first reply's notes, which are
            # newer than current_scratch.
            native_scratch = safe_str(getattr(exc, 'wave_scratch', ''))
            if native_scratch:
                build['scratch'] = native_scratch
            warning(f'rocketride wave: native tool calling is not available ({fallback}); using JSON tool calls')

    wave_prompt = _build_wave_question(**build)
    log_request(wave_prompt)

    # Single LLM call routed through AgentBase.call_llm_json — like
    # call_llm but returns the parsed JSON dict instead of extracted
    # text.  The wave_prompt is built with expectJson=True so the
    # schema layer parses the response as JSON.
    try:
        result = _plan_with(
            wave_prompt,
            lambda q, label: _ask_json(agent_base, context, q, label),
            '. Reply with exactly one of the two shapes in Response Format.',
        )
    except Exception as exc:
        if fallback:
            # The run ends on this error, so the driver copies why it was on the JSON path into the trace.
            exc.native_fallback = fallback
        raise
    if native_scratch and not safe_str(result.get('scratch', '')).strip():
        result['scratch'] = native_scratch
    if fallback:
        result['native_fallback'] = fallback
    return result
