# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""LangChain driver implementing the shared `ai.common.agent.AgentBase` interface."""

from __future__ import annotations

import json
import re
import uuid
from bisect import bisect_left, bisect_right
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from rocketlib import ToolDescriptor

from ai.common.agent import AgentBase, AgentContext
from ai.common.agent.types import AgentRunResult
from ai.common.schema import Question

from ai.common.utils import langchain_messages_to_transcript, normalize_bound_tools
from ai.common.utils import safe_str
from ai.common.util import ExplainedError


# ────────────────────────────────────────────────────────────────────────────────
# FRAMEWORK WRAPPER BUILDERS — DRIVER-PRIVATE MODULE HELPERS
# ────────────────────────────────────────────────────────────────────────────────


def _build_langchain_llm(agent_base: AgentBase, context: AgentContext) -> Any:
    """Build a LangChain BaseChatModel that delegates to AgentBase.call_llm.

    LangChain agents expect a chat model that returns structured `tool_calls`,
    but RocketRide's LLM seam is text-only.  We prompt the model to emit a
    strict JSON envelope describing either a tool call or a final answer,
    then parse it into an `AIMessage` with `tool_calls`.
    """
    from langchain_core.language_models import BaseChatModel
    from langchain_core.outputs import ChatGeneration, ChatResult

    class RocketRideToolCallingChatModel(BaseChatModel):
        def __init__(self):
            super().__init__()
            self._bound_tools: List[Dict[str, Any]] = []

        @property
        def _llm_type(self) -> str:
            return 'rocketride-host-llm'

        @property
        def _identifying_params(self) -> Dict[str, Any]:
            return {'framework': 'rocketride', 'adapter': 'tool_calling_json'}

        def bind_tools(self, tools: object, **_kwargs: Any) -> 'RocketRideToolCallingChatModel':
            try:
                self._bound_tools = normalize_bound_tools(tools)
            except Exception:
                self._bound_tools = []
            return self

        def _generate(self, messages: Any, stop: Any = None, run_manager: Any = None, **kwargs: Any) -> Any:
            transcript = langchain_messages_to_transcript(messages)
            tool_hint = _tool_call_protocol_prompt(self._bound_tools)
            prompt = (tool_hint + '\n\n' + transcript).strip()

            def ask(feedback: str) -> Any:
                return agent_base.call_llm(
                    context,
                    prompt + feedback,
                    role='You are a helpful assistant.',
                    stop_words=stop,
                )

            # Raises when no attempt gives a tool call or an answer. That fails the
            # run, so it ends as an error and not as an answer about giving up.
            return ChatResult(generations=[ChatGeneration(message=_run_model_turn(ask))])

    return RocketRideToolCallingChatModel()


def _with_schema_text(desc: str, input_schema: Any) -> str:
    """Return the description with the input schema pasted after it, or unchanged when there is no schema to paste."""
    if not isinstance(input_schema, dict):
        return desc
    try:
        schema_text = json.dumps(input_schema, ensure_ascii=False)
    except Exception:
        return desc
    return f'{desc}\n\nTool input schema (JSON): {schema_text}'


def _build_langchain_tools(
    agent_base: AgentBase,
    context: AgentContext,
    tool_descriptors: List[ToolDescriptor],
) -> List[Any]:
    """Convert host tool descriptors into LangChain BaseTool instances.

    The inner ``HostTool`` subclass captures `agent_base` and `context` via
    closure on the enclosing function so its `_run` method can call
    `agent_base.call_tool(context, ...)`.
    """
    from langchain_core.tools import BaseTool
    from pydantic import BaseModel, ConfigDict, Field, create_model

    class _ToolInput(BaseModel):
        """
        Accept arbitrary tool args through a stable `input` field.

        LangChain tool execution paths vary across versions; this schema keeps
        invocation robust when arguments are passed either via `input=...` or
        as extra keyword args.
        """

        input: Any = Field(default=None, description='Tool input payload')
        model_config = ConfigDict(extra='allow')

    def _make_args_schema(input_schema: Optional[Dict[str, Any]]) -> type[BaseModel]:
        """
        Build a Pydantic model from a JSON Schema object.

        LangChain tool execution can filter kwargs based on `args_schema`. Using
        the real tool schema helps preserve tool parameters end-to-end.
        """
        if not isinstance(input_schema, dict):
            return _ToolInput
        props = input_schema.get('properties', {})
        if not isinstance(props, dict) or not props:
            return _ToolInput
        required_keys = set(input_schema.get('required', []) or [])

        field_defs: Dict[str, Any] = {}
        for key, prop in props.items():
            if not isinstance(key, str) or not key:
                continue
            if not isinstance(prop, dict):
                prop = {}
            desc = prop.get('description', '')
            if key in required_keys:
                field_defs[key] = (Any, Field(..., description=desc))
            else:
                default = prop.get('default', None)
                field_defs[key] = (Any, Field(default=default, description=desc))

        if not field_defs:
            return _ToolInput

        try:
            return create_model(
                '_DynToolInput',
                __config__=ConfigDict(extra='ignore'),
                **field_defs,
            )
        except Exception:
            return _ToolInput

    class HostTool(BaseTool):  # type: ignore[misc]
        name: str
        description: str
        args_schema: type[BaseModel] = _ToolInput

        def _run(self, **framework_args: Any) -> str:  # noqa: ANN401
            tool_name = safe_str(getattr(self, 'name', ''))

            try:
                out = agent_base.call_tool(context, tool_name, framework_args)
            except Exception as e:
                out = {'error': str(e), 'type': type(e).__name__}

            try:
                return json.dumps(out, default=str) if isinstance(out, (dict, list)) else safe_str(out)
            except Exception:
                return safe_str(out)

    tools: List[Any] = []
    for td in tool_descriptors:
        if not hasattr(td, 'get'):
            continue
        name = td.get('name')
        if not isinstance(name, str) or not name.strip():
            continue
        desc = td.get('description') if isinstance(td.get('description'), str) else f'Invoke host tool: {name}'
        input_schema = td.get('inputSchema')
        schema_cls = _make_args_schema(input_schema if isinstance(input_schema, dict) else None)
        tool = HostTool(name=name, description=desc, args_schema=schema_cls)
        try:
            setattr(tool, '_rr_input_schema', input_schema)
        except Exception:
            # The protocol prompt shows the original schema from _rr_input_schema (normalize_bound_tools). Without it
            # the model would see only the generated one, which types every field Any, so paste the original instead.
            tool = HostTool(name=name, description=_with_schema_text(desc, input_schema), args_schema=schema_cls)
        tools.append(tool)
    return tools


# ────────────────────────────────────────────────────────────────────────────────
# LANGCHAIN DRIVER
# ────────────────────────────────────────────────────────────────────────────────


class LangChainDriver(AgentBase):
    FRAMEWORK = 'langchain'

    def __init__(self, iGlobal: Any) -> None:
        """Initialize the LangChain driver."""
        super().__init__(iGlobal)

    def _run(self, *, context: AgentContext, question: Question) -> AgentRunResult:
        # Bound SSE forwarder -- captures context so the LangChain callback handler
        # always routes events to the correct invoker, even if the framework
        # invokes the callback from a worker thread.
        def _send_sse(type: str, /, **data: Any) -> None:
            self.sendSSE(context, type, **data)

        from langchain.agents import create_agent
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
        from langchain_core.callbacks import BaseCallbackHandler

        class _SSECallbackHandler(BaseCallbackHandler):
            def __init__(self, send_sse: Callable[..., Any]) -> None:
                super().__init__()
                self._send_sse = send_sse

            def on_tool_start(self, serialized: Any, input_str: Any, **kwargs: Any) -> None:
                tool_name = (serialized or {}).get('name', '') or 'tool'
                self._send_sse('thinking', message=f'Calling {tool_name}...', tool=tool_name, input=input_str)

            def on_tool_end(self, output: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message='Tool complete')

            def on_tool_error(self, error: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message=f'Tool error: {safe_str(error)}')

            def on_agent_action(self, action: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message='Agent thinking...')

            def on_agent_finish(self, finish: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message='Agent done')

            def on_llm_start(self, serialized: Any, prompts: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message='LLM call started')

            def on_chat_model_start(self, serialized: Any, messages: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message='LLM call started')

            def on_llm_end(self, response: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message='LLM call completed')

            def on_llm_error(self, error: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message=f'LLM error: {safe_str(error)}')

        tool_descriptors = context.tools.list
        llm = _build_langchain_llm(self, context)
        tools_for_agent = _build_langchain_tools(self, context, tool_descriptors)

        system_parts = [
            'You are an agent node in a tool-invocation hierarchy.',
            'Use the provided tools when needed.',
        ]
        system_message = SystemMessage(content='\n'.join(system_parts).strip())

        _send_sse('thinking', message='Starting LangChain agent...')
        stage = 'create_agent'
        try:
            agent = create_agent(model=llm, tools=tools_for_agent, system_prompt=system_message, debug=False)
            stage = 'invoke'
            state = agent.invoke(
                {'messages': [HumanMessage(content=safe_str(question.getPrompt() or ''))]},
                config={'callbacks': [_SSECallbackHandler(_send_sse)]},
            )
        except ExplainedError:
            # Our own sentence for the caller (a turn that never parsed): it reaches the answer as written
            raise
        except Exception as e:
            raise RuntimeError('LangChain agent {} failed: {}: {}'.format(stage, type(e).__name__, safe_str(e))) from e

        final_text = ''
        try:
            msgs = state.get('messages') if isinstance(state, dict) else None
            if isinstance(msgs, list) and msgs:
                last = msgs[-1]
                if isinstance(last, AIMessage):
                    final_text = safe_str(getattr(last, 'content', ''))
                else:
                    final_text = safe_str(getattr(last, 'content', last))
            else:
                final_text = safe_str(state)
        except Exception:
            final_text = safe_str(state)

        return safe_str(final_text), state


# ────────────────────────────────────────────────────────────────────────────────
# DRIVER-PRIVATE HELPERS
#
# Problem: LangChain agents expect a chat model that returns structured `tool_calls`,
# but RocketRide's LLM seam is text-only.  Solution: we prompt the model to emit a
# strict JSON envelope describing either a tool call or a final answer, then parse
# it into an `AIMessage` with `tool_calls`.
# ────────────────────────────────────────────────────────────────────────────────


def _prompt_tools(bound_tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One entry per tool with one schema: the original input schema when the tool carries it, else the generated one."""
    out = []
    for t in bound_tools:
        schema = t.get('input_schema') if isinstance(t.get('input_schema'), dict) else t.get('args_schema')
        out.append({'name': t.get('name', ''), 'description': t.get('description', ''), 'args_schema': schema})
    return out


def _tool_call_protocol_prompt(bound_tools: List[Dict[str, Any]]) -> str:
    tools_json = json.dumps(_prompt_tools(bound_tools), ensure_ascii=False)
    return '\n'.join(
        [
            'system: You MUST respond with exactly one JSON object and nothing else.',
            'system: Allowed schemas:',
            'system: Tool call:',
            'system: {"type":"tool_call","name":"server.tool","args":{...}}',
            'system: Final answer:',
            'system: {"type":"final","content":"..."}',
            'system: Never wrap JSON in markdown. Never include extra keys unless required.',
            f'system: Available tools (name + description + args schema): {tools_json}',
        ]
    ).strip()


# ────────────────────────────────────────────────────────────────────────────────
# READING THE MODEL'S REPLY
#
# Three shapes are understood: a tool call as one JSON object, the final answer as
# the JSON object the prompt asks for, and the final answer as `FINAL>>>` followed
# by plain text.  The prompt does not mention the last one.  A retry hint does, as
# the way out for an answer that did not parse.
#
# A reply is parsed, a `final` envelope whose escaping is broken is recovered, a
# reply that is neither a tool call nor an answer is retried with a hint that says
# what was wrong, and a turn that still has nothing to deliver fails the run.
#
# TODO(#935): this is a second copy of the reply handling in
# `agent_deepagent/deepagent.py`. Bring the two together when the tool-call
# envelope helpers are consolidated.
# ────────────────────────────────────────────────────────────────────────────────

#: Announces a final answer in place of a JSON envelope. Every character after it is the
#: answer, verbatim, so there is nothing to escape.
_FINAL_SENTINEL = 'FINAL>>>'

#: Model calls made for one turn before the turn is given up on.
_MAX_ATTEMPTS = 3

#: The sentinel at the start of a line. Text that mentions it mid-line does not announce an answer.
_SENTINEL_LINE = re.compile(rf'(?:\A|(?<=[\r\n]))[ \t]*{re.escape(_FINAL_SENTINEL)}')

#: Markdown fence lines; only a matching, closed block can quote a trailing example.
_FENCE_LINE = re.compile(r'(?:\A|(?<=[\r\n]))[ \t]*(`{3,}|~{3,})([^\r\n]*)')

#: A reply that opens with a JSON object, optionally inside a markdown fence: a brace, then a quoted key and
#: its colon, its closing, or the end of a reply that was cut off there. Either kind of quote, because a model
#: may write a Python dict. A brace followed by anything else opens prose.
_ENVELOPE_OPEN = re.compile(r"""^\s*(?:```[^\s`{\[]*\s*)?\{\s*(?:\}|\Z|(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\s*:)""")

#: An object's opening brace.
_OBJECT_OPENING = re.compile(r'\{')

#: Text that opens with an object, optionally inside a markdown fence, whatever follows the brace. The match ends after it.
_OBJECT_FIRST = re.compile(r'\s*(?:```[^\s`{\[]*\s*)?\{')

#: An opening key may have lost either quote, putting the member walk out of step.
_DAMAGED_OBJECT_OPEN = re.compile(r'\{\s*(?:"|[A-Za-z_]\w*"\s*:)')

#: A final envelope written as a JavaScript object is still protocol, not an answer to deliver.
_LOOSE_FINAL_OPEN = re.compile(r"""\{\s*(?:type|'type')\s*:\s*["']final["']""")

#: A word: a letter or a digit. Punctuation, a brace and an underscore are not words.
_WORD = re.compile(r'[^\W_]')

_SPACE = re.compile(r'\s*')

#: A first object in an explicit code expression is data, even with name/args keys.
_CODE_OBJECT_PREFIX = re.compile(r'(?:^[ \t]*(?:return|yield)\b|(?:[=(]|=>)\s*$)')

#: A key whose value is an object or a list. In an answer written as a JavaScript object its key may have no quotes.
_NESTED_VALUE = re.compile(r"""(?<!\\)["']\s*:\s*[\[{]""")
_LOOSE_NESTED_VALUE = re.compile(r"""(?<!\\)["'\w]\s*:\s*[\[{]""")

#: After an answer that never closes, how many more objects that never close are read to the end of the reply. The
#: time to read a reply must not take the square of its length. A `final` that holds no object is not read at all.
_UNCLOSED_READS = 8
#: How much of an object is looked at after that many, to tell one more `final` that never closes from the rest.
_SHORT_READ = 500
#: A brace whose first quote is an escaped one, as in JSON that is the text of a string. The next plain quote can
#: be far away.
_ESCAPED_OPEN = re.compile(r'\{(?:[^"\\{}\[\]]|\\[^"{}\[\]])*\\"')
#: A quote, or an escaped character. Group 1 is set only for a quote that is not escaped.
_QUOTE = re.compile(r'\\.|(")')

#: A word after an object on its line. Punctuation and closings are not words, and the line is read no
#: further than a markup tag, a comment or another object that opens there.
_WORD_AFTER = re.compile(r'[^\w\n\r{\[</#]*[^\W_]')

#: Strings an object may open with before its first key: a key that lost its colon and its value, or a
#: comment's quoted words.
_STRINGS_BEFORE_A_KEY = 3

#: What the walk over an object stops at: a string, the quote of a string that never ends, a brace or a bracket.
_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|["{}\[\]]', re.S)
#: The same for an object written as JavaScript or Python has it, where a string in single quotes is one too. An
#: escaped quote opens none: after one that never closes, each would be read to the end of the line again.
_LOOSE_TOKEN = re.compile(_TOKEN.pattern + r"""|(?<!\\)'[^'\\\r\n]*(?:\\.[^'\\\r\n]*)*'|(?<!\\)'""", re.S)

#: What follows a key: its colon, and its value when that is a string. Group 1 is the value, as written.
_MEMBER_VALUE = re.compile(r'\s*:(?:\s*"([^"\\]*(?:\\.[^"\\]*)*)")?', re.S)

#: What follows a string in JSON: a colon, a comma, a closing, or the end of a reply that was cut off there.
#: A comment may follow one too, as JSON with comments has them.
_AFTER_STRING = re.compile(r'\s*(?:[:,}\]]|//|/\*|\Z)')

#: Where a comment starts, as JSON with comments has them. It is not what stands before the string after it.
_COMMENT_START = re.compile(r'//|/\*')

#: An object that opens with its type, as the prompt writes both envelopes. Group 1, 2 or 3 is the type, as written.
#: The key is in either kind of quote, or in none, as a JavaScript object has it, when the type is a tool call's.
#: It is how a tool call that JSON cannot read at all is still told on a line of its own.
_TYPE_FIRST = re.compile(
    r"""\{\s*(?:(?:"type"|'type')\s*:\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')|type\s*:\s*["'](tool_calls?)["'])"""
)

#: A tool call's type right after the brace, with the key or its colon miswritten: no colon, ``=`` or a
#: full-width colon in its place, curly quotes, or a key that lost its closing quote. Group 1 is the type.
_MISWRITTEN_TYPE = re.compile(r'\{\s*["“”]type["“”]?\s*[:：=]?\s*["“”]?(tool_calls?)["“”]')

#: An envelope type, or a tool call's arguments, named in text. Group 1 is the type, group 2 the ``args`` key.
#: Looked for when an object's own members do not say what it is.
_NAMED_MEMBER = re.compile(r'"type"\s*:\s*"(tool_calls?|final)"|"(args)"\s*:')

#: The closing of one envelope followed by the opening of an object. The match ends at the object's brace.
_STACKED_OBJECT = re.compile(r'"\s*\}\s*(?:```\s*)?(?=\{)')

#: The opening of a `final` envelope, up to the first character of its content. A markdown fence may open first.
_FINAL_ENVELOPE_OPEN = re.compile(r'^\s*(?:```[^\s`{\[]*\s*)?\{\s*"type"\s*:\s*"final"\s*,\s*"content"\s*:\s*"', re.S)

#: The end of a `final` envelope: the quote that closes the content, then the closing brace, then the fence if there was one.
_FINAL_ENVELOPE_CLOSE = re.compile(r'"\s*\}\s*(?:```\s*)?$')

#: A quote in unescaped content with what may be another member after it: a comma, a key and its colon. Group 1 starts at the key.
_MEMBER_AFTER = re.compile(r'"\s*,\s*("(?:[^"\\]|\\.)*"\s*:)')

#: The start of a string value after a member's colon.
_STRING_VALUE = re.compile(r'\s*"')

#: More object members after an early closing brace in a malformed object.
_MEMBER_CONTINUATION = re.compile(r'\s*,\s*"')

#: A markdown fence that encloses all of a text. Group 1 is what is inside it.
_ENCLOSING_FENCE = re.compile(r'```[^\s`{\[]*\s*(.*)```', re.S)

#: The digits of a ``\uXXXX`` escape. ``int(x, 16)`` alone also takes a sign, a space and an underscore.
_HEX4 = re.compile(r'[0-9A-Fa-f]{4}')

_TOOL_CALL_KINDS = ('tool_call', 'tool_calls')

_ENVELOPE_KINDS = _TOOL_CALL_KINDS + ('final',)

_TOOL_CALL_SHAPE = '{"type":"tool_call","name":"server.tool","args":{...}}'


def _message(content: str = '', tool_calls: Optional[List[Dict[str, Any]]] = None) -> Any:
    """The ``AIMessage`` LangChain is given for a turn: the final answer, or the tool calls to run."""
    from langchain_core.messages import AIMessage

    return AIMessage(content=content, tool_calls=tool_calls or [])


def _without_fence(raw: str) -> str:
    """The reply with surrounding whitespace and one enclosing markdown fence removed."""
    s = raw.strip()
    if s.startswith('```'):
        s = s.split('\n', 1)[1] if '\n' in s else s[3:]
        if '```' in s:
            s = s.rsplit('```', 1)[0]
        s = s.strip()
    return s


def _extract_first_json_object(raw: Any) -> Any:
    """
    The first JSON object in a model reply, or None when there is none or it is not valid JSON.

    Read from the first ``{`` of the reply, which is how this node has always found its envelope.
    Prose before it, a markdown fence, an enclosing array and a second object after it do not get
    in the way.
    """
    if not isinstance(raw, str):
        return None
    start = raw.find('{')
    if start < 0:
        return None
    try:
        obj, _end = json.JSONDecoder().raw_decode(raw, start)
    except Exception:
        return None
    return obj


def _own_members(text: str, at: int) -> Tuple[Dict[str, Optional[str]], Optional[int], bool]:
    """
    The members the object that opens at `at` carries itself, where it ends, and whether a quote in it is out of place.

    Walks the object once and collects each key at its top level, not the ones nested in its
    values, with its value when that is a string and None when it is anything else. Keys and
    values are unescaped as JSON would unescape them, so ``"tool\\u005fcall"`` is ``tool_call``.
    This is how an object that does not parse is still read for what it set out to be.

    A brace that is not followed by a key opens no object: a block of code, a set, a brace in a
    sentence. Nothing more of it is read, and it has no members. A few strings may come before
    the first key, because a key that lost its colon is still the opening of an object. The quote
    there counts as out of place.

    The end is the position after the closing brace. It is None for an object that never closes
    and for a brace that opens no object and is not closed at once. A quote is out of place when
    a string stands where JSON has none: not after a brace, a bracket, a comma or a colon, or
    not before a colon, a comma or a closing, comments aside. The walk may then be out of step
    with the object, so it finds what comes before that quote and may miss what follows.
    """
    members: Dict[str, Optional[str]] = {}
    depth, stray, read, keyless = 0, False, at, 0
    for token in _TOKEN.finditer(text, at):
        written = token.group()
        if written == '"':
            # A string that never ends: nothing after it can be read.
            break
        if len(written) > 1:
            follows = _MEMBER_VALUE.match(text, token.end())
            if depth == 1 and follows:
                members.setdefault(
                    _unescape_json_string_body(written[1:-1]),
                    None if follows.group(1) is None else _unescape_json_string_body(follows.group(1)),
                )
            between = text[read : token.start()]
            comment = _COMMENT_START.search(between)
            before = (between[: comment.start()] if comment else between).rstrip()[-1:] or text[read - 1]
            stray = stray or before not in '{[,:' or not _AFTER_STRING.match(text, token.end())
        elif written in '{[':
            depth += 1
        else:
            depth -= 1
            if depth <= 0:
                return members, token.end(), stray
        if not members and token.start() > at:
            # No key yet. A string may be a key that lost its colon. Anything else opens no object.
            keyless += 1
            if len(written) == 1 or keyless > _STRINGS_BEFORE_A_KEY:
                return {}, None, False
            stray = True
        read = token.end()
    return members, None, stray


#: Where a reply names envelope members (``_mentions``): tool call types, their kinds, `final` types, ``args`` keys,
#: where its closed markdown blocks open, its double quotes, where the block holding each tool call type opens (-1
#: for none), and, for each count of double quotes before a block (even, odd), the next tool call type at or after
#: each one that is not in such a block
_Mentions = Tuple[
    List[int], List[str], List[int], List[int], List[int], List[int], List[int], Tuple[List[int], List[int]]
]


def _mentions(text: str) -> _Mentions:
    """
    Where the text names what an envelope has: the tool call types with their positions, the `final` types, the ``args`` keys.
    Also where its closed markdown blocks open, where its double quotes stand, and which tool call types are in a block.

    Collected in one pass, so that asking what is named after one object or another costs a lookup.
    """
    calls: List[int] = []
    kinds: List[str] = []
    finals: List[int] = []
    args: List[int] = []
    for named in _NAMED_MEMBER.finditer(text):
        if named.group(2):
            args.append(named.start())
        elif named.group(1) == 'final':
            finals.append(named.start())
        else:
            calls.append(named.start())
            kinds.append(named.group(1))
    blocks = list(_closed_fences(text))
    quotes = [quote.start() for quote in _QUOTE.finditer(text) if quote.group(1)]
    # The block each tool call type stands in, both in order: each is looked at once
    in_block, block = [-1] * len(calls), 0
    for index, at in enumerate(calls):
        while block < len(blocks) and blocks[block][1] <= at:
            block += 1
        if block < len(blocks) and blocks[block][0] <= at:
            in_block[index] = blocks[block][0]
    # From the last one back: the next tool call type not in a block that opens after an even or odd count of quotes
    outside: Tuple[List[int], List[int]] = ([len(calls)] * (len(calls) + 1), [len(calls)] * (len(calls) + 1))
    for index in range(len(calls) - 1, -1, -1):
        parity = bisect_left(quotes, in_block[index]) % 2 if in_block[index] >= 0 else -1
        for count in (0, 1):
            outside[count][index] = outside[count][index + 1] if parity == count else index
    return calls, kinds, finals, args, [start for start, _end in blocks], quotes, in_block, outside


def _named(mentions: _Mentions, at: int, stop: int, *, examples_after: bool = False) -> Tuple[Optional[str], bool]:
    """
    What the text names from `at` up to `stop`: an envelope type, and whether a tool call's arguments.

    With `examples_after`, a closed markdown block after `at` quotes examples: a tool call type in it does not count,
    and the search for `final` and arguments stops at the first one. A tool call type after the block still counts. A
    block is no example when it opens while a quote after `at` is still open, as it may be that quote's text. A tool
    call's type comes before `final`, because a broken call must stay a call.
    """
    calls, kinds, finals, args, fences, quotes, in_block, outside = mentions
    fence = bisect_right(fences, at) if examples_after else len(fences)
    parity = bisect_left(quotes, at) % 2
    if fence < len(fences) and bisect_left(quotes, fences[fence]) % 2 == parity:
        stop_others = min(stop, fences[fence])
    else:
        stop_others = stop
    call, final, arg = bisect_left(calls, at), bisect_left(finals, at), bisect_left(args, at)
    if examples_after and call < len(calls) and not 0 <= in_block[call] < at:
        # Past the ones in a block that opens after `at` with every quote since `at` closed
        call = outside[parity][call]
    if call < len(calls) and calls[call] < stop:
        named_type: Optional[str] = kinds[call]
    else:
        named_type = 'final' if final < len(finals) and finals[final] < stop_others else None
    return named_type, arg < len(args) and args[arg] < stop_others


def _unread_tool_call(text: str, at: int) -> bool:
    """Whether the object at `at`, whose members cannot be read, still opens with a tool call's type."""
    loose = _TYPE_FIRST.match(text, at)
    return bool(_MISWRITTEN_TYPE.match(text, at) or (loose and _type_first(loose) in _TOOL_CALL_KINDS))


def _passed_over(text: str, at: int, mentions: _Mentions) -> bool:
    """
    Whether the object at `at` is one more `final` that needs no reading after an answer that never closed.

    It names its type before the next brace, its own closing included: what follows that says nothing of it. When
    one of its keys holds an object or a list, that is read with it: a tool call in there is part of the answer.
    """
    following = text.find('{', at + 1)
    stop = following if following >= 0 else len(text)
    if _LOOSE_FINAL_OPEN.match(text, at):
        return not _LOOSE_NESTED_VALUE.search(text, at, stop + 1)
    closing = text.find('}', at, stop)
    if _named(mentions, at, closing if closing >= 0 else stop)[0] != 'final':
        return False
    return not _NESTED_VALUE.search(text, at, stop + 1)


def _loose_end(text: str, at: int) -> Tuple[Optional[int], bool]:
    """
    Where the object at `at` closes, whatever its keys are, and whether a double quote in it is out of place.

    The end is None when it does not close. A string in single quotes ends on its line, as JavaScript and Python have it.
    """
    depth, stray = 0, False
    for token in _LOOSE_TOKEN.finditer(text, at):
        written = token.group()
        if written == '"':
            break
        if written == "'":
            # A single quote that never closes on its line: what follows may be its text
            stray = True
        elif written[0] == '"':
            stray = stray or not _AFTER_STRING.match(text, token.end())
        elif len(written) == 1:
            depth += 1 if written in '{[' else -1
            if depth == 0:
                return token.end(), stray
    return None, stray


def _short_read(text: str, at: int) -> Tuple[bool, bool]:
    """Whether the first ``_SHORT_READ`` characters of the object at `at` show it to be a `final`, and to close."""
    if _ESCAPED_OPEN.match(text, at):
        return False, False
    opening = text[at : at + _SHORT_READ]
    members, end, stray = _own_members(opening, 0)
    loose_final = bool(_LOOSE_FINAL_OPEN.match(opening))
    if loose_final or (members and not stray):
        end, stray = _loose_end(opening, 0)
    return loose_final or members.get('type') == 'final', end is not None and not stray


def _type_first(loose: 're.Match[str]') -> Optional[str]:
    """The type an object opens with, as ``_TYPE_FIRST`` matched it."""
    return loose.group(1) or loose.group(2) or loose.group(3)


def _closing_is_a_later_one(text: str, at: int, end: int) -> bool:
    """
    Whether the closing found at `end` for the object at `at` belongs to an object that opens inside it.

    A string that was cut off puts the walk out of step: a brace in the text of a later object then looks
    like the closing of the one that was cut off. A tool call whose members cannot be read is taken for one that
    reaches past `end`, so a broken answer that closes and shows such a call counts as cut off. The closing of an
    object inside that is out of step itself is not believed either: what it holds is looked at too. After a few
    of those the answer counts as cut off, so that the time stays in step with the length. Nor is a closing that
    comes after a tool call with no word before it on its line, unless a quote stands right before it.
    """
    read_to, strays = at, 0
    # A closing right after a quote ends the text the answer had open; any other may be a brace of later text
    after_text = text[at : end - 1].rstrip()[-1:] in ('"', "'")
    # Where the line of the latest opening starts, the answer's own included; looked at once
    line = looked_to = at
    # The first word at or after `line`, found again only when the line moves past it: each character is read once
    first_word = -1
    for opening in _OBJECT_OPENING.finditer(text, at + 1, end):
        start = opening.start()
        line = max(line, text.rfind('\n', looked_to, start) + 1, text.rfind('\r', looked_to, start) + 1)
        looked_to = start
        if start < read_to or _ESCAPED_OPEN.match(text, start):
            continue
        members, stop, stray = _own_members(text, start)
        if members and not stray:
            stop, stray = _loose_end(text, start)
        if (stop is None or stop >= end) if members else _unread_tool_call(text, start):
            return True
        if first_word < line:
            word = _WORD.search(text, line)
            first_word = word.start() if word else len(text)
        if not after_text and members.get('type') in _TOOL_CALL_KINDS and first_word >= start:
            # A call with no word before it on its line: the answer may have ended before it
            return True
        strays += stray
        if strays > _UNCLOSED_READS:
            return True
        read_to = start if stray or stop is None else stop
    return False


def _closed_fences(text: str) -> Iterator[Tuple[int, int]]:
    """Closed markdown blocks, in one pass; an unterminated block hides nothing."""
    opening = None
    for fence in _FENCE_LINE.finditer(text):
        marker, rest = fence.groups()
        if opening is None:
            if marker[0] != '`' or '`' not in rest:
                opening = fence
        elif marker[0] == opening.group(1)[0] and len(marker) >= len(opening.group(1)) and not rest.strip():
            yield opening.start(), fence.end()
            opening = None


def _code_object_prefix(prefix: str) -> bool:
    """An explicit code expression before the first object on its line."""
    if _CODE_OBJECT_PREFIX.search(prefix):
        return True
    if not prefix.rstrip().endswith(','):
        return False
    # A later argument needs an open parenthesis, ignoring parentheses inside strings.
    depth, quote, escaped = 0, '', False
    for char in prefix:
        if quote:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == quote:
                quote = ''
        elif char in '"\'`':
            quote = char
        elif char == '(':
            depth += 1
        elif char == ')':
            depth = max(0, depth - 1)
    return depth > 0 and not quote


def _envelopes(text: str, *, allow_code: bool = True) -> Iterator[Tuple[str, Any, int]]:
    """
    Yield (type, parsed object, start) for envelopes; an unfinished envelope has no parsed object.

    An object is quoted when it has a word before it and a word after it on its line. Any other
    object stands as written, whatever punctuation, brace, closing, markup tag or comment is around
    it. Parsed envelopes count by their own ``"type"``, in whatever order their members come.
    A tool call is pending work; a parsed `final` is complete. An unparsed envelope may be cut
    off or have broken escaping. Of quoted objects only a tool call that does not parse counts:
    work that never ran is not prose.

    An object with a tool call's ``name`` and ``args`` and no type will not run. It counts as a
    tool call as the first object (unless allow_code exempts a code expression), or with no word
    before it on its line. Anywhere else it is data or code, as in an answer that shows a
    function being called with such an object. A leading return/yield, assignment, arrow function
    or same-line function argument marks code; prose such as ``Calling: {...}`` still counts as a call.
    The exemption permits prose fallback only: checks for pending work before accepting a final
    and hints for replies containing a final claim use the strict reading, with allow_code=False.

    After a parsed final, a new closed markdown block quotes an example. Its objects are not
    pending work. A call outside that block, or inside an unclosed block, still counts. A broken
    `final`, its keys unquoted included, after a parsed final is yielded and read past to its
    closing, so it cannot hide a call that follows it. After one that never closes only a tool
    call counts, and only when it starts a line or no double quote is open before it on its line.
    Such a call is pending even when it stands in the broken answer's own text, which cannot be
    told apart. Nor can the closing of a broken answer always be told from a brace in a later
    object: when they may be mixed up, the answer counts as one that never closes. So does data after it.

    An object that does not parse is read by its own members (``_own_members``): its type, or a
    tool call's name and arguments with no type. When it has neither, what its own text names
    decides (``_named``). When a quote out of place or a missing closing kept its members from
    being read, that is the text up to the end of the reply, and arguments named there make a
    tool call of an object that has a name. An object of another type owns what is inside it
    when it was read to its closing. When it was not, a tool call named after its first line
    still counts.

    A brace that opens no object is prose and hides nothing that follows it. With no word before
    it on its line it is still a tool call when a tool call's type comes right after it with no
    quotes or in single quotes, as JavaScript and Python write one. And a tool call's type right
    after a brace is a tool call anywhere when only the key or its colon is miswritten
    (``_MISWRITTEN_TYPE``).

    A brace that opens no object costs a look at what follows it. An object is read a fixed
    number of times, with what is inside it, and the reply is searched once for what it names.
    Only a few objects that never close are read as the rest of the reply (``_UNCLOSED_READS``).
    After those, one more `final` is known by its first characters (``_SHORT_READ``). So the time
    this takes grows with the length of the reply and no faster.
    """
    first, read_to, looked_to, word_before = text.find('{'), 0, 0, False
    final_end, cut, open_quote, doubted, followed, unclosed = 0, 0, False, 0, 0, 0
    fences, fenced = _closed_fences(text), (0, 0)
    mentions: Optional[_Mentions] = None
    for opening in _OBJECT_OPENING.finditer(text):
        at = opening.start()
        # Whether a word stands before the brace on its line. The text between one brace and the next is
        # looked at once, and a brace earlier on the line is no word.
        line = max(text.rfind('\n', looked_to, at), text.rfind('\r', looked_to, at)) + 1
        if line:
            word_before, looked_to, open_quote = False, line, False
        word_before = word_before or bool(_WORD.search(text, looked_to, at))
        if final_end:
            for quote in _QUOTE.finditer(text, looked_to, at):
                open_quote ^= bool(quote.group(1))
        looked_to, no_word_before = at, not word_before
        if at < read_to:
            continue
        # Whether it comes right after the closing of the object before it
        follows, followed = read_to > followed and _SPACE.match(text, read_to).end() == at, read_to
        if final_end:
            while fenced[1] <= at:
                fenced = next(fences, (len(text), len(text)))
            if final_end <= fenced[0] <= at < fenced[1]:
                read_to = fenced[1]
                continue
        if cut:
            # The rest of the reply after an answer that never closed: only a tool call counts. After a closing
            # that was doubted, up to the next answer, a quote may be the first one's own text and hides nothing
            mentions = mentions or _mentions(text)
            if _passed_over(text, at, mentions):
                if 0 < doubted <= at:
                    doubted, open_quote = 0, False
                continue
            if open_quote and not 0 < doubted <= at:
                continue
            if cut > _UNCLOSED_READS:
                # Too many to read each one to the end of the reply, so one more is not read
                is_final, closes = _short_read(text, at)
                if is_final and not closes:
                    continue
                if unclosed >= _UNCLOSED_READS and not closes:
                    # Nor is anything else after a few more that never close: what the rest names decides, up to
                    # a closed markdown block, which quotes examples as it does for an object that is read
                    named_type, names_args = _named(mentions, at, len(text), examples_after=True)
                    if named_type in _TOOL_CALL_KINDS or names_args or _unread_tool_call(text, at):
                        yield named_type if named_type in _TOOL_CALL_KINDS else 'tool_call', None, at
                        return
                    continue
        if cut and _ESCAPED_OPEN.match(text, at):
            members, end, stray = {}, None, False
        else:
            members, end, stray = _own_members(text, at)
        loose_final = bool((no_word_before or (final_end and follows)) and _LOOSE_FINAL_OPEN.match(text, at))
        answer = loose_final or members.get('type') == 'final'
        if final_end and (answer or (cut and members)):
            if loose_final or not stray:
                # The member walk stops at a key with no quotes, and takes a brace in single quotes for one of its own
                end, stray = _loose_end(text, at)
            if stray and end is not None and _closing_is_a_later_one(text, at, end):
                # Out of step, so the closing may be a later object's. Then this one never closed.
                doubted, end = end if answer else doubted, None
        unclosed += end is None and cut > _UNCLOSED_READS
        miswritten = None if 'type' in members else _MISWRITTEN_TYPE.match(text, at)
        if miswritten:
            yield miswritten.group(1), None, at
            return
        if loose_final and (no_word_before or end is None):
            if no_word_before:
                yield 'final', None, at
            else:
                # Known only by the object it comes after, so its open quote hides no call
                doubted = at
            # After a parsed final it is read past, as a broken final is below.
            if not final_end:
                return
            cut, read_to = cut + (end is None), end or 0
            continue
        if not members:
            loose = _TYPE_FIRST.match(text, at) if no_word_before else None
            if loose and _type_first(loose) in _TOOL_CALL_KINDS:
                yield _type_first(loose), None, at
                return
            # A damaged first key can put every later string out of step. A literal envelope type
            # still counts; braces in code and sets do not acquire a type from unrelated later text.
            if _DAMAGED_OBJECT_OPEN.match(text, at):
                mentions = mentions or _mentions(text)
                closed = end is not None and not stray and not _MEMBER_CONTINUATION.match(text, end)
                kind, _args = _named(mentions, at, end if closed else len(text))
                if kind in _TOOL_CALL_KINDS or (kind == 'final' and no_word_before):
                    yield kind, None, at
                    return
            continue
        stands = no_word_before or end is None or not _WORD_AFTER.match(text, end)
        # Read to its closing, with every quote in its place.
        try:
            parsed = json.loads(text[at:end]) if end else None
        except Exception:
            parsed = None
        read = end is not None and not stray and not (parsed is None and _MEMBER_CONTINUATION.match(text, end))
        own = members.get('type')
        # Where a name and arguments with no type make a tool call. Elsewhere they are data or code.
        may_lack_type = no_word_before or (at == first and not (allow_code and _code_object_prefix(text[line:at])))
        if isinstance(parsed, dict):
            names_a_tool = may_lack_type and isinstance(parsed.get('name'), str) and 'args' in parsed
            kind = parsed.get('type', 'tool_call' if names_a_tool else None) if stands else None
        elif own in _ENVELOPE_KINDS or (own is not None and read):
            # Its own type says what it is. An object of another type that was read owns what is inside it.
            kind = own
        elif may_lack_type and 'type' not in members and isinstance(members.get('name'), str) and 'args' in members:
            kind = 'tool_call'
        else:
            mentions = mentions or _mentions(text)
            if own is not None:
                # Another type, and not read to its closing: a tool call named after its first line still counts,
                # unless a closed markdown block after a parsed final quotes it.
                line_end = text.find('\n', at)
                named_type, _names_args = _named(
                    mentions, len(text) if line_end < 0 else line_end, len(text), examples_after=bool(final_end)
                )
                kind = named_type if named_type in _TOOL_CALL_KINDS else None
            else:
                named_type, names_args = _named(
                    mentions, at, end if read else len(text), examples_after=bool(final_end)
                )
                has_a_name = may_lack_type and not read and isinstance(members.get('name'), str)
                names_a_call = named_type in _TOOL_CALL_KINDS
                kind = 'tool_call' if names_args and has_a_name and not names_a_call else named_type
        if isinstance(kind, str) and kind in (_ENVELOPE_KINDS if stands else _TOOL_CALL_KINDS):
            if kind == 'final' and parsed is not None and not final_end:
                final_end = end or 0
            yield kind, parsed, at
            # After a parsed final the turn is already that answer, so a broken final that closes
            # after it is set aside like the answer's own trailing text: a tool call after it is
            # still pending work, and so is one after a broken final that never closes. Anywhere else
            # an unparsed envelope ends the walk.
            if parsed is None and not (kind == 'final' and final_end):
                return
            if parsed is None and end is None:
                cut += 1
                continue
        if end is None:
            # It never closes, so the rest of the text is inside it. After an answer that never closed it may be
            # a part of that answer, and a tool call can still follow.
            if not cut:
                break
            cut += 1
            continue
        read_to = end
    return None


def _unfinished_envelope(text: str) -> Optional[str]:
    """The first pending call or broken final; a parsed final is already complete."""
    for kind, parsed, _at in _envelopes(text, allow_code=False):
        if kind in _TOOL_CALL_KINDS or parsed is None:
            return kind
    return None


def _pending_tool_call(text: str) -> Optional[str]:
    """
    The type of the first tool call that is pending work in the text, or None when there is none.

    Unlike ``_unfinished_envelope``, a broken `final` after a parsed one does not stop the look, closed or not:
    with or without it in the middle, a final followed by a tool call is the same reply.
    """
    return next((kind for kind, _parsed, _at in _envelopes(text, allow_code=False) if kind in _TOOL_CALL_KINDS), None)


def _tool_call_without_type(text: str) -> bool:
    """
    Whether the first JSON object in the text has a tool call's name and arguments and no ``"type"``.

    Also when the object does not parse: bad escaping in the arguments does not make it less of a
    call. Only the first object is looked at, as the parser reads a reply.
    """
    obj = _extract_first_json_object(text)
    start = text.find('{')
    members = obj if isinstance(obj, dict) else _own_members(text, start)[0] if start >= 0 else {}
    return 'type' not in members and isinstance(members.get('name'), str) and 'args' in members


def _attempted_kind(text: str) -> Optional[str]:
    """
    The envelope type a reply is, or was reaching for: ``tool_call``, ``tool_calls``, ``final`` or None.

    The first JSON object's own ``"type"`` when that object parses and is an envelope, wherever
    it sits, as the parser reads it. Otherwise the first standing envelope
    (``_envelopes``), complete or unfinished. A broken `final` quoted inside a sentence is prose, and so is
    text that mentions a type with no object opening on it.
    """
    obj = _extract_first_json_object(text)
    kind = obj.get('type') if isinstance(obj, dict) else None
    if isinstance(kind, str) and kind in _ENVELOPE_KINDS:
        return kind
    return next(_envelopes(text), (None, None, 0))[0]


def _escape_code(body: str, at: int) -> Optional[int]:
    """The code unit of a ``\\uXXXX`` escape whose digits start at `at`, or None when they are not four hex digits."""
    digits = body[at : at + 4]
    return int(digits, 16) if _HEX4.fullmatch(digits) else None


def _unescape_json_string_body(body: str) -> str:
    """
    Undo JSON string escaping, tolerating the escapes that broke the envelope.

    ``json.loads`` is all or nothing: one unescaped quote and the whole answer is lost. This walks
    the body instead, translating the escapes it recognises and passing everything else through
    as itself.
    """
    simple = {'n': '\n', 't': '\t', 'r': '\r', 'b': '\b', 'f': '\f', '"': '"', '\\': '\\', '/': '/'}
    out: List[str] = []
    i, n = 0, len(body)
    while i < n:
        ch = body[i]
        if ch != '\\' or i + 1 >= n:
            out.append(ch)
            i += 1
            continue
        nxt = body[i + 1]
        if nxt in simple:
            out.append(simple[nxt])
            i += 2
        elif nxt == 'u' and (code := _escape_code(body, i + 2)) is not None:
            # A surrogate pair is one character spelled as two escapes. Decoded apart they are two
            # lone surrogates, which `str.encode` refuses, so the answer would raise on its way out.
            low_start = i + 6
            low = _escape_code(body, low_start + 2) if body[low_start : low_start + 2] == '\\u' else None
            if 0xD800 <= code <= 0xDBFF and low is not None and 0xDC00 <= low <= 0xDFFF:
                out.append(chr(0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)))
                i = low_start + 6
                continue
            # Preserve an unpaired surrogate as escape text, so recovered answers encode as UTF-8.
            out.append(body[i : i + 6] if 0xD800 <= code <= 0xDFFF else chr(code))
            i += 6
        else:
            # Preserve unknown escapes literally. Recognized JSON escapes above are
            # still decoded; use FINAL>>> when literal backslashes are ambiguous.
            out.append(ch)
            i += 1
    return ''.join(out)


def _is_escaped(text: str, at: int) -> bool:
    """Whether the character at `at` has an odd number of backslashes before it, which makes a quote an escaped one."""
    first = at
    while first > 0 and text[first - 1] == '\\':
        first -= 1
    return (at - first) % 2 == 1


def _inside_fence(text: str) -> Optional[str]:
    """
    The text inside a markdown fence that encloses all of `text`, or None when no fence does.

    The closing is looked at first. On a fence that never closes, the pattern would try every
    split of the whitespace after its opening.
    """
    fenced = _ENCLOSING_FENCE.fullmatch(text) if text.endswith('```') else None
    return fenced.group(1) if fenced else None


def _is_stacked(raw: str, start: int, stop: int) -> bool:
    """
    Whether the content of a broken `final` envelope, from `start` to `stop`, holds its closing and then another envelope.

    The object right after a closing decides, by its own type, wherever that comes among its
    members. An ordinary object there is part of the answer, with whatever it holds, and so is an
    envelope quoted further on.
    """
    read_to = start
    for closing in _STACKED_OBJECT.finditer(raw, start, stop):
        if closing.end() < read_to:
            continue
        members, end, _stray = _own_members(raw, closing.end())
        if members.get('type') in _ENVELOPE_KINDS:
            return True
        read_to = len(raw) if end is None else end
    return False


def _salvage_final_content(raw: Any) -> Optional[str]:
    """
    The answer out of a `final` envelope that does not parse as JSON, or None when it cannot be trusted.

    A reply that opens with ``{"type":"final","content":"`` and ends with ``"}``, in a markdown
    fence or not, holds the answer between the two, and all that is wrong is an escape the model
    missed. A malformed tool call is never recovered into an answer: that would turn work the
    agent meant to do into a sentence claiming it was done.

    Because the content is unescaped, only the end of the reply says which ``"}`` is the
    envelope's own. So these are not recovered, and the reply is retried:

    - an envelope that does not end the reply: it was cut off, or more text follows it;
    - content followed by the envelope's other members (``","note":"z"}``) or by a second
      envelope: after one of its quotes, the rest of the reply reads as members up to the
      closing brace, so the content ended before it. JSON inside the answer does not read that way;
    - content with a ``FINAL>>>`` line in it, which may be the answer's own text or the sentinel;
    - content with the closing of one envelope and the opening of another in it: two envelopes.

    One cut-off still reads as closed: a reply that stops right after an unescaped ``"}`` inside the answer.
    """
    if not isinstance(raw, str):
        return None
    opening = _FINAL_ENVELOPE_OPEN.match(raw)
    closing = _FINAL_ENVELOPE_CLOSE.search(raw, opening.end()) if opening else None
    # An escaped quote is the answer's own and closes nothing: the reply was cut off right there.
    if not closing or _is_escaped(raw, closing.start()):
        return None
    content = raw[opening.end() : closing.start()]
    # A JSON document pasted in as it is, in a markdown fence or not: its backslashes are its own,
    # and undoing them would break it.
    inside = _inside_fence(content.strip())
    try:
        if isinstance(json.loads(content if inside is None else inside), (dict, list)):
            return content
    except Exception:
        pass
    if _SENTINEL_LINE.search(content) or _is_stacked(raw, opening.end(), closing.start()):
        return None
    # The envelope's other members after the content: the reply, from the last such key on, reads as its end.
    members = list(_MEMBER_AFTER.finditer(content))
    if members:
        # A trailing string member may have the same bad escaping as content. It need not be valid
        # JSON to be metadata. Keep members inside JSON examples in the answer, and ordinary prose
        # such as `Either "yes", "no": pick one.` which does not start a string value.
        tokens = iter(_TOKEN.finditer(content))
        token = next(tokens, None)
        depth = 0
        for member in members:
            while token is not None and token.start() < member.start():
                written = token.group()
                if written in ('{', '['):
                    depth += 1
                elif written in ('}', ']'):
                    depth = max(0, depth - 1)
                token = next(tokens, None)
            if depth == 0 and _STRING_VALUE.match(content, member.end()):
                return None
        try:
            json.loads('{' + content[members[-1].start(1) :] + '"}')
            return None
        except Exception:
            pass
    return _unescape_json_string_body(content)


def _looks_like_envelope(raw: Any) -> bool:
    """
    Whether a reply opens with a JSON object, in a markdown fence or not.

    One that never parsed into a tool call or an answer is not prose to deliver. Prose that
    merely starts with a brace is not one.
    """
    return isinstance(raw, str) and bool(_ENVELOPE_OPEN.match(raw) or _LOOSE_FINAL_OPEN.match(_without_fence(raw)))


def _sentinel(raw: str) -> Optional['re.Match[str]']:
    """
    The ``FINAL>>>`` line that announces the answer, or None when the reply has no line that does.

    A marker line is not the sentinel when an envelope that is not finished stands before it
    (``_unfinished_envelope``): a tool call that is not quoted, the first line included, a tool
    call anywhere that does not parse, or a broken `final` that is not quoted. After a tool call
    the line is a claim about work that has not run. After the opening of a broken `final` it
    may be the answer's own text or the sentinel, and nothing says which. The reply is then read
    as its first JSON object; an ambiguous mixed reply is retried. A tool call that parses with
    a word before it and a word after it on its line is quoted, and a `final` that parses is
    finished: neither takes anything away from the marker.
    """
    marker = _SENTINEL_LINE.search(raw)
    return None if not marker or _unfinished_envelope(raw[: marker.start()]) else marker


def _after_sentinel(rest: str) -> str:
    """
    The text after the ``FINAL>>>`` marker, with only the marker's separator removed.

    One separator comes off: a newline, or a space or tab on the same line. Any further
    whitespace is the answer's own: leading spaces open a code block, and a blank first line is a
    deliberate gap.
    """
    if rest.startswith('\r\n'):
        return rest[2:]
    if rest[:1] in ('\n', '\r', ' ', '\t'):
        return rest[1:]
    return rest


def _sentinel_answer(text: str) -> Optional[str]:
    """
    What is delivered for the text after the sentinel, or None when that text is not an answer.

    Nearly always the text itself, as written. The exception is a model that follows a retry hint
    to ``FINAL>>>`` and still writes the `final` envelope there. Delivered as written, the person
    would be shown the protocol, so text that is a `final` envelope, whole, is read as one: its
    content when it parses or closes, and None when it was cut off. An envelope that parses with
    more text after it is an answer that quotes one, delivered as written. Nothing after the
    marker is None too. A tool envelope, whole, cut off or broken, is retried, never delivered as answer text.
    """
    whole = text.strip()
    if not whole:
        return None
    inside = _inside_fence(whole)
    try:
        obj = json.loads(whole if inside is None else inside)
    except Exception:
        obj = None
    if isinstance(obj, dict):
        if obj.get('type') in _TOOL_CALL_KINDS:
            return None
        if obj.get('type') == 'final':
            return _final_text(obj.get('content', ''))
    unparsed = not isinstance(_extract_first_json_object(text), dict)
    broken = _looks_like_envelope(text) and unparsed
    # A tool call that was cut off or does not parse is retried like a whole one. Only text that
    # opens with an object whose own "type" is a tool call's counts, also when that key's colon or
    # quotes are miswritten (``_MISWRITTEN_TYPE``): JSON that parses, a broken object of another
    # type, and prose that names a tool call are still the answer as written.
    opening = _OBJECT_FIRST.match(text) if unparsed else None
    at = opening.end() - 1 if opening else -1
    if opening and (_own_members(text, at)[0].get('type') in _TOOL_CALL_KINDS or _MISWRITTEN_TYPE.match(text, at)):
        return None
    return _salvage_final_content(whole) if broken and _attempted_kind(text) == 'final' else text


def _final_text(content: Any) -> Optional[str]:
    """
    The text of a `final` envelope's content. Anything but a string is written back as JSON, not as a Python repr.

    None when that content holds a number that is not finite. ``json.loads`` reads ``1e400`` as
    infinity and takes ``NaN`` and ``Infinity`` too, and written back they are not JSON. Such an
    envelope is not read, as one that does not parse is not: the turn is retried.
    """
    if content is None:
        return ''
    try:
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, allow_nan=False)
    except ValueError:
        return None
    # json.loads accepts lone surrogates; keep them as escape text, including in nested JSON content.
    return text.encode('utf-8', errors='backslashreplace').decode('utf-8')


def _tool_call(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The tool call a `tool_call` envelope asks for, or None when it names no tool."""
    name = safe_str(entry.get('name', '')).strip()
    if not name:
        return None
    args = entry.get('args')
    if args is None:
        args = {}
    elif not isinstance(args, dict):
        # Whatever the model sent still reaches the tool, a false, 0 or empty value included.
        args = {'input': args}
    # The id is an opaque token LangGraph uses to pair the call with its result.
    return {'id': f'call_{uuid.uuid4().hex[:12]}', 'type': 'tool_call', 'name': name, 'args': args}


def _parse_tool_call_envelope(raw: Any) -> Any:
    """
    Parse one model reply into the ``AIMessage`` for the turn.

    A ``FINAL>>>`` line that is the sentinel (``_sentinel``) comes first: what follows it is the
    answer, and there is nothing in it to escape. With nothing after it, a `final` envelope that
    parses before it is the answer. Otherwise the first JSON object is the envelope,
    or a standing envelope on a later line after a non-envelope preamble: a `tool_call` runs and a `final` gives its
    content. A `final` envelope that does not parse but closes is recovered
    (``_salvage_final_content``).

    Everything else is refused: a bare JSON object (it may be a tool call that lost its
    ``"type"``), a tool call that names no tool, and the ``tool_calls`` form with several calls
    in one reply, which the prompt does not offer.

    Returns:
        An ``AIMessage`` carrying the answer or the tool call, or None when the reply is
        neither. None sends the model through the retry loop.
    """
    if not isinstance(raw, str):
        return None

    marker = _sentinel(raw)
    if marker:
        # Delivered as written: only the separator comes off, never the answer's own whitespace.
        answer = _sentinel_answer(_after_sentinel(raw[marker.end() :]))
        if answer is not None:
            return _message(content=answer)
        # Nothing after the marker: a `final` envelope that parses before it is still the answer.
        obj = _extract_first_json_object(raw) if not raw[marker.end() :].strip() else None
        text = _final_text(obj.get('content', '')) if isinstance(obj, dict) and obj.get('type') == 'final' else None
        return _message(content=text) if text is not None else None

    obj = _extract_first_json_object(raw)
    if (not isinstance(obj, dict) or obj.get('type') not in _ENVELOPE_KINDS) and not _SENTINEL_LINE.search(raw):
        # A brace in a preamble must not hide the envelope. Read only standing,
        # outer objects; never skip an unfinished envelope to execute a later one.
        candidate = next(_envelopes(raw), None)
        if candidate is not None:
            _kind, parsed, at = candidate
            line = max(raw.rfind('\n', 0, at), raw.rfind('\r', 0, at)) + 1
            # Only a new line can introduce a later envelope. A template's extra
            # brace does not authorize a nested call, nor does a mixed sentinel reply.
            if not raw[line:at].strip() and not raw[:at].rstrip().endswith('{'):
                obj = parsed
    if not isinstance(obj, dict):
        salvaged = _salvage_final_content(raw)
        return _message(content=salvaged) if salvaged else None

    if obj.get('type') == 'final':
        # A claimed result followed by pending work is not a completed turn.
        if _pending_tool_call(raw):
            return None
        text = _final_text(obj.get('content', ''))
        return _message(content=text) if text is not None else None
    if obj.get('type') == 'tool_call':
        call = _tool_call(obj)
        return _message(tool_calls=[call]) if call else None
    return None


def _diagnose(raw: Any) -> Tuple[str, str, str]:
    """
    What was wrong with a reply, and what the model should send instead.

    Returns:
        ``(problem, excerpt, remedy)``. The problem completes "Your last output ..." and "The
        last reply ...", so it also goes into the error a failed turn raises. The excerpt quotes
        the reply around the break and the remedy is an instruction to this model: both go to the
        model only, because the error is logged and returned to the caller. Either may be empty.
    """
    text = safe_str(raw).strip()
    if not text:
        return 'was empty.', '', ''
    marker = _sentinel(text)
    if marker:
        # What was wrong is in the text after the marker: nothing at all, or an envelope that was cut off.
        text = text[marker.end() :].strip()
        if not text:
            return (
                f'ended at {_FINAL_SENTINEL} with no answer after it.',
                '',
                f'Write the answer after {_FINAL_SENTINEL}.',
            )

    # A broken answer should come back after the sentinel, where nothing can break again. A broken
    # tool call must come back as a tool call: the sentinel would trade the work for a sentence about it.
    attempted = _attempted_kind(text)
    began_with_final = attempted == 'final'
    if began_with_final or _SENTINEL_LINE.search(text):
        # A tool call after a final comes first, also past a broken final between them.
        attempted = _pending_tool_call(text) or _unfinished_envelope(text) or attempted
    wanted_a_tool_call = attempted in _TOOL_CALL_KINDS
    if marker and wanted_a_tool_call:
        return (
            f'put a tool-call envelope after {_FINAL_SENTINEL}.',
            '',
            f'Generate the required tool call from the task and tool schema as {_TOOL_CALL_SHAPE}, '
            f'without {_FINAL_SENTINEL}.',
        )
    # Diagnose the JSON itself: without its fence, and from its opening brace when prose came first.
    candidate = _without_fence(text)
    if attempted:
        envelope = next((entry for entry in _envelopes(candidate) if entry[0] == attempted), None)
        start = envelope[2] if envelope is not None else candidate.find('{')
        if start >= 0:
            candidate = candidate[start:]
    try:
        json.loads(candidate)
    except json.JSONDecodeError as err:
        pos = max(0, err.pos)
        excerpt = candidate[max(0, pos - 60) : pos + 20].replace('\n', ' ')
        problem = f'was not valid JSON: {err.msg}, at character {pos}.'
        shown = f' It broke here: ...{excerpt}...'
        if wanted_a_tool_call:
            return (
                problem,
                shown,
                'Generate the required tool call from the task and tool schema as one valid JSON object; do not answer in prose.',
            )
        return problem, shown, f'Do not retype it as JSON: send the answer as {_FINAL_SENTINEL} followed by plain text.'
    except Exception:  # noqa: BLE001 - any other parse failure gets the same advice
        return 'could not be parsed.', '', ''

    if began_with_final and wanted_a_tool_call:
        return (
            'combined a final answer with a pending tool call.',
            '',
            'Generate the required tool call from the task and tool schema as one valid JSON object; do not answer in prose.',
        )

    # Valid JSON that is neither shape: a bare JSON answer, an unknown "type", a
    # tool call with no name, or several calls in one reply.
    problem = 'parsed as JSON, but was not one of the allowed shapes.'
    if attempted == 'tool_calls':
        return problem, '', f'Send one tool call per reply, as {_TOOL_CALL_SHAPE}.'
    if wanted_a_tool_call:
        return problem, '', f'Generate the required tool call from the task and tool schema as {_TOOL_CALL_SHAPE}.'
    return (
        problem,
        '',
        f'To call a tool, send {_TOOL_CALL_SHAPE}. '
        f'To give this JSON as your answer, write {_FINAL_SENTINEL} followed by the JSON.',
    )


def _parse_failure_hint(raw: Any) -> str:
    """
    What to tell the model about the reply that just failed to parse, as one line for the next prompt.

    "Your last output was invalid" is true and useless: the model cannot see which character
    broke it, so it writes the same reply again. Naming the position and quoting the text around
    it gives the retry a chance.
    """
    problem, excerpt, remedy = _diagnose(raw)
    return f'Your last output {problem}{excerpt} {remedy}'.strip()


def _run_model_turn(ask: Callable[[str], Any]) -> Any:
    """
    Ask the model for one turn, retrying a reply that is neither a tool call nor an answer.

    A turn ends in one of three ways, and a failed turn is never reported as an answer:

    - a reply parsed as a tool call or an answer: it is returned;
    - no reply parsed and the last one is prose: that prose is the answer, because the model
      said something readable. Prose that starts with a brace which opens no object, or that
      mentions a type, is still prose;
    - no reply parsed and the last one is empty, opens with a JSON object, holds an envelope that
      was refused or never parsed (also after prose), has a tool call that lost its ``"type"`` and
      is not quoted, or has a ``FINAL>>>`` line with no answer: the turn raises, so the run ends
      as an error. The error says what was wrong with the last reply and quotes nothing of it.

    Args:
        ask: Sends the turn's prompt with the given text appended, and returns the model's reply.
            The text is empty on the first attempt and grows by one ``_parse_failure_hint`` line
            for each reply that did not parse.

    Raises:
        ExplainedError: No attempt produced a tool call or a deliverable answer; its sentence quotes none of the reply.
    """
    feedback = ''
    raw = ''
    for _ in range(_MAX_ATTEMPTS):
        raw = safe_str(ask(feedback)).strip()
        message = _parse_tool_call_envelope(raw)
        if message is not None:
            return message
        feedback += '\n\nsystem: ' + _parse_failure_hint(raw)

    # An envelope that never parsed is a tool call that never ran or an answer that was cut off,
    # and a marker line still unparsed here has no answer after it. Neither is prose to deliver.
    undeliverable = (
        not raw or _looks_like_envelope(raw) or _attempted_kind(raw) is not None or _SENTINEL_LINE.search(raw)
    )
    if undeliverable:
        # A line of prose before a tool call that lost its type would otherwise be reported as invalid JSON.
        lost_its_type = _tool_call_without_type(raw)
        problem = 'named a tool and its arguments with no "type".' if lost_its_type else _diagnose(raw)[0]
        raise ExplainedError(
            f'No valid tool call or final answer after {_MAX_ATTEMPTS} attempts. The last reply {problem}'
        )
    return _message(content=raw)
