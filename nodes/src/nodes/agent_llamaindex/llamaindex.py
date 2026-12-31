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

"""LlamaIndex driver implementing the shared `ai.common.agent.AgentBase` interface."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from ai.common.agent import AgentBase, AgentContext
from ai.common.agent.types import AgentRunResult
from ai.common.schema import Question
from ai.common.utils import safe_str

# The agent's LLM invocation channel returns plain text synchronously, so we drive
# LlamaIndex's ReAct loop by hand (call_llm/call_tool) rather than its async agents.
_MAX_ITERATIONS = 10

# Each later LLM call re-sends every observation, so each one is cut to this many characters:
# agent_rocketride's summary ceiling; the node's max_observation_chars setting overrides it.
_MAX_OBSERVATION_CHARS = 6000

# Rejected replies in a row after which one with no "Action:" line is the answer (DeepAgent's limit).
_MAX_REJECTED = 3

# Sent back as the observation when the parser rejects a reply, so the model can fix the format.
_FORMAT_ERROR = (
    'Error while parsing the output: {error}\n\n'
    'To call a tool reply with "Thought:", "Action:" and "Action Input:" lines; '
    'to answer reply with "Thought:" and "Answer:" lines.'
)


def _build_tools(descriptors: List[Any]) -> List[Any]:
    """Wrap host tool descriptors as LlamaIndex FunctionTools (metadata only; we execute via call_tool)."""
    from llama_index.core.tools import FunctionTool

    # No params: FunctionTool infers a pydantic schema from the signature, and
    # we execute the real tool via call_tool, so an empty schema is fine.
    def _noop() -> str:
        return ''

    tools: List[Any] = []
    for td in descriptors:
        name = (td or {}).get('name')
        if not name:
            continue
        description = (td or {}).get('description') or name
        schema = (td or {}).get('inputSchema')
        if schema:
            description = f'{description}\nInput JSON schema: {json.dumps(schema, default=str)}'
        tools.append(FunctionTool.from_defaults(fn=_noop, name=name, description=description))
    return tools


def _messages_to_text(messages: List[Any]) -> str:
    """Flatten ReAct ChatMessages into a single text prompt for the host LLM."""
    parts: List[str] = []
    for m in messages:
        role = getattr(m, 'role', '')
        role = getattr(role, 'value', role)
        parts.append(f'{safe_str(role)}: {safe_str(getattr(m, "content", "") or "")}')
    return '\n\n'.join(parts).strip()


def _clean_answer(text: str) -> str:
    """Strip a leading ReAct 'Thought:' so loop scaffolding doesn't leak to the user."""
    cleaned = safe_str(text).strip()
    if cleaned.startswith('Thought:'):
        cleaned = cleaned[len('Thought:') :].strip()
    return cleaned


def _observation_limit(context: Any) -> int:
    """The node's max_observation_chars setting, or the default when it is unset or not a positive number."""
    settings = getattr(getattr(context, 'invoker', None), 'settings', None) or {}
    try:
        limit = int(settings.get('max_observation_chars') or 0)
    except (TypeError, ValueError):
        limit = 0
    return limit if limit > 0 else _MAX_OBSERVATION_CHARS


def _cap_observation(
    text: str, limit: int, remedy: str = 'if you need them, call the tool again for a smaller result'
) -> str:
    """Cut *text* to *limit* characters, say that the rest cannot be read, and what to do about it."""
    if len(text) <= limit:
        return text
    return f'{text[:limit]}\n... (truncated, {len(text) - limit} more characters that you cannot read; {remedy})'


class LlamaIndexDriver(AgentBase):
    FRAMEWORK = 'llamaindex'

    def __init__(self, iGlobal: Any) -> None:
        """Initialize the LlamaIndex driver."""
        super().__init__(iGlobal)

    def _run(self, *, context: AgentContext, question: Question) -> AgentRunResult:
        from llama_index.core.agent.react.formatter import ReActChatFormatter
        from llama_index.core.agent.react.output_parser import ReActOutputParser
        from llama_index.core.agent.react.types import ObservationReasoningStep
        from llama_index.core.base.llms.types import ChatMessage, MessageRole

        self.sendSSE(context, 'thinking', message='Starting LlamaIndex agent...')

        tools = _build_tools(list(context.tools.list))
        formatter = ReActChatFormatter.from_defaults()
        parser = ReActOutputParser()

        # Instructions are already merged into the prompt by the base run_agent.
        query = safe_str(question.getPrompt() or '')

        chat_history = [ChatMessage(role=MessageRole.USER, content=query)]
        current_reasoning: List[Any] = []
        stack: List[Any] = []
        raw = ''
        limit = _observation_limit(context)
        rejected = 0

        # The trace the base reads: the steps, and why the loop stopped (done, or the
        # iteration limit, which the base maps to the Answer's max_tokens)
        def trace(stop_reason: str) -> Dict[str, Any]:
            return {'steps': stack, 'stop_reason': stop_reason}

        for _ in range(_MAX_ITERATIONS):
            messages = formatter.format(tools, chat_history, current_reasoning=current_reasoning)
            raw = safe_str(self.call_llm(context, _messages_to_text(messages), stop_words=['Observation:']))

            try:
                step = parser.parse(raw)
            except Exception as e:
                # A broken step: the error goes back, capped like a tool result since it quotes the reply.
                # The parser also rejects some answers ("Thought: ..." alone): after a few, one with no call is kept.
                rejected += 1
                if rejected >= _MAX_REJECTED and not re.search(r'(?m)^\s*Action\s*:', raw):
                    return _clean_answer(raw), trace('done')
                error = _FORMAT_ERROR.format(error=_cap_observation(str(e), limit, 'keep the reply short'))
                current_reasoning.append(ObservationReasoningStep(observation=error))
                continue
            rejected = 0

            if step.is_done:
                # The reply after "Answer:", unchanged: the base reads it (a list of items, or text)
                return safe_str(getattr(step, 'response', raw)), trace('done')

            self.sendSSE(context, 'thinking', message=f'Calling {step.action}...', tool=step.action)
            try:
                observation = self.call_tool(context, step.action, step.action_input or {})
            except Exception as e:
                observation = {'tool': step.action, 'error': str(e), 'type': type(e).__name__}

            obs_text = safe_str(
                json.dumps(observation, default=str) if isinstance(observation, (dict, list)) else observation
            )
            current_reasoning.append(step)
            current_reasoning.append(ObservationReasoningStep(observation=_cap_observation(obs_text, limit)))
            stack.append({'action': step.action, 'action_input': step.action_input, 'observation': obs_text})

        # Iteration budget exhausted without a final Answer.
        return 'Agent stopped after reaching the maximum number of reasoning steps.', trace('max_iterations')
