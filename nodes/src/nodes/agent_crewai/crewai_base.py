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

"""
Shared base class for all CrewAI driver classes.

Provides framework binding helpers (`_build_crew_llm`, `_build_crew_tools`)
that wrap the host LLM/tool channels as CrewAI BaseLLM / BaseTool instances.
Subclassed by CrewAgent (standalone), CrewSubagent (managed), and CrewManager
(hierarchical delegator).
"""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any, Dict, List, Optional, Union

from rocketlib import ToolDescriptor

from ai.common.agent import AgentBase, AgentContext

from ai.common.utils import safe_str


# Context window, in tokens, told to CrewAI when the model node cannot say. CrewAI's
# own fallback is 4,096, which is smaller than one agent's system text with its tools,
# so it would compact (summarise and drop) the conversation before every model call.
_FALLBACK_CONTEXT_TOKENS = 128_000
# Share of the window CrewAI may fill before it compacts, the ratio its own models use:
# its token count is an estimate, and the reply needs room too.
_USABLE_CONTEXT_RATIO = 0.85


# ────────────────────────────────────────────────────────────────────────────────
# TOOL SCHEMAS SHOWN TO THE MODEL
# ────────────────────────────────────────────────────────────────────────────────

# Keywords that make a property more than one plain type: only these are worth showing in full.
_DETAILED_KEYWORDS = frozenset(
    ('$ref', 'additionalProperties', 'allOf', 'anyOf', 'const', 'enum', 'items', 'oneOf', 'prefixItems', 'properties')
)
# Schemas one property may expand to, so a chain of references that doubles at each step cannot fill the prompt.
_MAX_SHOWN_SCHEMAS = 500
# Bound extra detail across a tool. Even a small reference graph can repeat a long enum many times.
_MAX_TOOL_DETAIL_CHARS = 32_768


def _conflicts_with_renderer(value: Any) -> bool:
    """Detect JSON data that CrewAI would rewrite as schema keywords."""
    if isinstance(value, dict):
        kind = value.get('type')
        if kind == 'object' or (isinstance(kind, list) and 'null' in kind):
            return True
        if isinstance(value.get('format'), str):
            return True
        return any(k in ('anyOf', 'oneOf', '$ref') or _conflicts_with_renderer(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_conflicts_with_renderer(item) for item in value)
    return False


def _filter_shown_default(schema: Dict[str, Any]) -> None:
    """Pydantic adds optional defaults outside the annotated schema. Keep the runtime value intact."""
    if _conflicts_with_renderer(schema.get('default')):
        schema.pop('default')


def _detail_size(schema: Dict[str, Any], remaining: int) -> Optional[int]:
    """Estimate extra prompt characters, stopping as soon as this argument exceeds the budget."""
    size = 0
    try:
        for chunk in json.JSONEncoder(indent=2).iterencode(schema):
            size += len(chunk)
            if size > remaining:
                return None
    except (TypeError, ValueError, RecursionError):
        return None
    return size


def _lookup_ref(ref: str, root: Dict[str, Any]) -> Any:
    """Return what a local reference (``#/$defs/Guest``) points to in ``root``; raises when it points nowhere."""
    if not ref.startswith('#/'):
        raise ValueError(f'not a local reference: {ref}')
    node: Any = root
    for part in ref[2:].split('/'):
        node = node[part.replace('~1', '/').replace('~0', '~')]
    return node


class _ExpansionBudget:
    """Bound work before copying descriptions, following references or formatting literals."""

    def __init__(self) -> None:
        # Allow a few failed expansions without losing all detail on later arguments.
        self.remaining = 4 * _MAX_TOOL_DETAIL_CHARS
        self.start_argument()

    def start_argument(self) -> None:
        """Limit each argument to one prompt budget, including its repeated references."""
        self.allowance = min(self.remaining, _MAX_TOOL_DETAIL_CHARS)
        self.shown = 0

    def count_schema(self) -> None:
        """Count each occurrence, including repeated references to the same schema."""
        self.shown += 1
        if self.shown > _MAX_SHOWN_SCHEMAS:
            raise ValueError('schema too large to show')

    def charge(self, value: Any) -> None:
        """Count input characters and entries without allocating a serialized copy."""
        cost = 1
        if isinstance(value, str):
            cost += len(value)
        elif isinstance(value, int):
            # Three bits per decimal digit is conservative and needs no string conversion.
            cost += value.bit_length() // 3
        if cost > self.allowance:
            raise ValueError('schema expansion budget exceeded')
        self.allowance -= cost
        self.remaining -= cost
        if isinstance(value, dict):
            for key, child in value.items():
                self.charge(key)
                self.charge(child)
        elif isinstance(value, list):
            for child in value:
                self.charge(child)


def _optional_description(description: str) -> str:
    """Keep a single optional label when the tool already supplies one."""
    text = description.strip() if isinstance(description, str) else ''
    return text if text.startswith('Optional.') else f'Optional. {text}'.rstrip()


class _SchemaExpander:
    """Expand one argument for the prompt without changing the tool's input schema."""

    def __init__(self, root: Dict[str, Any], budget: _ExpansionBudget) -> None:
        self.root = root
        self.budget = budget

    def _reference(self, node: dict, open_refs: frozenset, hints: List[str]) -> dict:
        """Follow local references and stop at the type of a recursive field."""
        ref = node.get('$ref')
        if not isinstance(ref, str):
            return {}
        if 'properties' in node or 'required' in node:
            raise ValueError('a reference that also declares fields is not merged')
        target = _lookup_ref(ref, self.root)
        self.budget.charge(target)
        if ref in open_refs:
            return {k: target[k] for k in ('type', 'description') if k in target}
        return self.expand(target, open_refs | {ref}, hints)

    def _properties(self, fields: dict, required: Any, open_refs: frozenset) -> dict:
        """Keep nested optional labels even when CrewAI rewrites the required list."""
        # CrewAI treats property maps as schemas and iterates these names as union branches.
        if 'anyOf' in fields or 'oneOf' in fields:
            raise ValueError('field name conflicts with the CrewAI schema renderer')
        required_names = set(required) if isinstance(required, list) else set()
        properties = {}
        for name, child in fields.items():
            field = self.expand(child, open_refs)
            if name not in required_names and field.get('not') != {}:
                field['description'] = _optional_description(field.get('description', ''))
            properties[name] = field
        return properties

    def _branches(self, key: str, value: list, open_refs: frozenset) -> list:
        """Keep an unrestricted union branch from being narrowed to non-array types."""
        branches = [self.expand(child, open_refs) for child in value]
        if key in ('anyOf', 'oneOf'):
            for branch in branches:
                if not branch:
                    branch['description'] = 'Any JSON value, including arrays.'
        return branches

    @staticmethod
    def _literal(key: str, value: Any, out: dict, hints: List[str]) -> None:
        """Keep exact choices in text if CrewAI would rewrite their JSON values."""
        if not _conflicts_with_renderer(value):
            out[key] = value
        elif key in ('enum', 'const'):
            label = 'Allowed values are' if key == 'enum' else 'The value must equal'
            hints.append(f'{label} {json.dumps(value)}.')

    @staticmethod
    def _combine(target: dict, local: dict) -> dict:
        """A local description can override a referenced one, but both sets of constraints apply."""
        if not target:
            return local
        annotations = {'description', 'title', 'default', 'examples', 'deprecated', 'readOnly', 'writeOnly', '$comment'}
        if 'type' in target and 'type' in local:
            # A scalar type and its singleton array are equivalent. Keep the referenced
            # form so CrewAI cannot turn a redundant object branch into a closed empty object.
            inherited, sibling = target['type'], local['type']
            if inherited == sibling or inherited == [sibling] or [inherited] == sibling:
                del local['type']
        if not (target.keys() & local.keys()) - annotations:
            return {**target, **local}
        if local.get('type') == 'object':
            # A narrowing type constraint must also stay open inside allOf.
            local['type'] = ['object']
        # In particular, replacing an enum with a sibling enum advertises invalid choices.
        # Keep the conjunction explicit instead of trying to intersect arbitrary JSON literals.
        metadata = {k: v for part in (target, local) for k, v in part.items() if k in annotations}
        constraints = [{k: v for k, v in part.items() if k not in annotations} for part in (target, local)]
        return {**metadata, 'allOf': constraints}

    def expand(self, node: Any, open_refs: frozenset, ref_hints: Optional[List[str]] = None) -> dict:
        """Render a schema and append choice hints once, after resolving descriptions."""
        self.budget.count_schema()
        if node is False:
            return {'not': {}, 'description': 'No value is allowed.'}
        if not isinstance(node, dict):
            return {}  # `true`, or a malformed entry: any value

        hints = ref_hints if ref_hints is not None else []
        target = self._reference(node, open_refs, hints)
        local = {}
        for key, value in node.items():
            if key == '$ref':
                continue
            if key == 'properties' and isinstance(value, dict):
                local[key] = self._properties(value, node.get('required'), open_refs)
            elif key in ('items', 'additionalProperties') and isinstance(value, dict):
                local[key] = self.expand(value, open_refs)
            elif key in ('allOf', 'anyOf', 'oneOf', 'prefixItems') and isinstance(value, list):
                local[key] = self._branches(key, value, open_refs)
            elif key in ('const', 'default', 'enum', 'examples'):
                self._literal(key, value, local, hints)
            elif key in ('required', 'type') or not isinstance(value, (dict, list)):
                local[key] = value

        out = self._combine(target, local)
        if ref_hints is None and hints:
            out['description'] = ' '.join([out.get('description') or '', *hints]).strip()
        # The equivalent type array avoids CrewAI closing open objects and requiring optional fields.
        if out.get('type') == 'object' and (
            out.get('additionalProperties') is not False
            or any(name not in out.get('required', ()) for name in out.get('properties', {}))
        ):
            out['type'] = ['object']
        return out


def _shown_schema(prop: Dict[str, Any], root: Dict[str, Any], budget: _ExpansionBudget) -> Optional[Dict[str, Any]]:
    """
    Return the JSON Schema of one tool argument as the model should read it.

    Nested fields, allowed values and item types are kept. Local references are
    replaced by what they point to, because the property is shown without the
    ``$defs`` of the tool's schema. Preserve the required fields when CrewAI
    renders an object and label its optional fields for the model.

    Args:
        prop: The argument's schema, from the tool's ``inputSchema``.
        root: The whole ``inputSchema``, where references are looked up.
        budget: Work shared across the tool, including arguments that fall back.

    Returns:
        A new schema, or ``None`` when the argument has nothing to add to its
        plain type or its schema cannot be shown (a reference that points
        nowhere or also declares fields, or a schema that is too large).
    """
    if not any(key in prop for key in _DETAILED_KEYWORDS):
        return None
    try:
        budget.start_argument()
        budget.charge(prop)
        return _SchemaExpander(root, budget).expand(prop, frozenset())
    except (KeyError, IndexError, TypeError, ValueError, RecursionError):
        return None


# ────────────────────────────────────────────────────────────────────────────────
# CREWAI ASYNC COMPATIBILITY PATCHES (applied once: delegation at import time,
# planning when crewai_runner.get_shared_runner() first makes the shared runner)
#
# Two related issues in CrewAI 1.14.x when running inside a shared asyncio loop:
#
# 1. PLANNING — Crew._handle_crew_planning() calls planner_task.execute_sync()
#    → agent.execute_task() (sync) which raises RuntimeError when it detects a
#    running event loop. Fix: offload planning to a worker thread of a pool from
#    process.new_executor(), which has no running loop (_patch_crewai_planning).
#
# 2. DELEGATION — DelegateWorkTool / BaseAgentTool have no _arun / _aexecute,
#    so hierarchical crews fall back to the sync execute_task() path from inside
#    the async loop → RuntimeError. Fix: patch both classes with async variants
#    that use aexecute_task() instead (_patch_crewai_delegation).
# ────────────────────────────────────────────────────────────────────────────────


def _patch_crewai_planning(process: Any) -> None:
    """
    Patch Crew._handle_crew_planning() to be safe when called from inside a
    running event loop (e.g. via akickoff() on the CrewRunner daemon thread).

    CrewAI's planning step calls planner_task.execute_sync() -> agent.execute_task(),
    which raises RuntimeError when it detects a running event loop. We fix this by
    offloading the entire planning call to a worker thread of a pool from
    ``process.new_executor``, which has no running loop. Planning mutates self.tasks
    in-place, so the crew sees the updated task descriptions when the worker returns.

    Args:
        process: The node global's ``self.process``, which makes the worker's pool.
    """
    try:
        from crewai.crew import Crew

        if getattr(Crew, '_rr_planning_patched', False):
            return

        _orig_planning = Crew._handle_crew_planning

        def _safe_handle_crew_planning(self) -> None:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                _orig_planning(self)
                return
            with process.new_executor(max_workers=1) as ex:
                ex.submit(_orig_planning, self).result()

        Crew._handle_crew_planning = _safe_handle_crew_planning  # type: ignore[method-assign]
        Crew._rr_planning_patched = True  # type: ignore[attr-defined]
    except Exception:
        pass


def _patch_crewai_delegation() -> None:
    try:
        from crewai.task import Task
        from crewai.tools.agent_tools.ask_question_tool import AskQuestionTool
        from crewai.tools.agent_tools.base_agent_tools import BaseAgentTool
        from crewai.tools.agent_tools.delegate_work_tool import DelegateWorkTool
        from crewai.utilities.i18n import I18N_DEFAULT

        if hasattr(BaseAgentTool, '_aexecute'):
            return  # already patched

        async def _aexecute(self, agent_name, task, context=None):  # type: ignore[override]
            try:
                if agent_name is None:
                    agent_name = ''
                sanitized = self.sanitize_agent_name(agent_name)
                agent = [a for a in self.agents if self.sanitize_agent_name(a.role) == sanitized]
            except (AttributeError, ValueError) as e:
                return I18N_DEFAULT.errors('agent_tool_unexisting_coworker').format(
                    coworkers='\n'.join([f'- {self.sanitize_agent_name(a.role)}' for a in self.agents]),
                    error=str(e),
                )
            if not agent:
                return I18N_DEFAULT.errors('agent_tool_unexisting_coworker').format(
                    coworkers='\n'.join([f'- {self.sanitize_agent_name(a.role)}' for a in self.agents]),
                    error=f"No agent found with role '{sanitized}'",
                )
            selected = agent[0]
            try:
                t = Task(description=task, agent=selected, expected_output=I18N_DEFAULT.slice('manager_request'))
                return await selected.aexecute_task(t, context)
            except Exception as e:
                return I18N_DEFAULT.errors('agent_tool_execution_error').format(
                    agent_role=self.sanitize_agent_name(selected.role), error=str(e)
                )

        async def _delegate_arun(self, task, context, coworker=None, **kwargs):  # type: ignore[override]
            coworker = self._get_coworker(coworker, **kwargs)
            return await self._aexecute(coworker, task, context)

        async def _ask_arun(self, question, context, coworker=None, **kwargs):  # type: ignore[override]
            coworker = self._get_coworker(coworker, **kwargs)
            return await self._aexecute(coworker, question, context)

        BaseAgentTool._aexecute = _aexecute  # type: ignore[attr-defined]
        DelegateWorkTool._arun = _delegate_arun  # type: ignore[attr-defined]
        AskQuestionTool._arun = _ask_arun  # type: ignore[attr-defined]
    except Exception:
        pass  # if crewai isn't installed yet, skip silently


_patch_crewai_delegation()


# ────────────────────────────────────────────────────────────────────────────────
# CREWBASE
# ────────────────────────────────────────────────────────────────────────────────


class CrewBase(AgentBase):
    """
    Shared base class for all CrewAI driver classes.

    Inherits from AgentBase. Provides:

      - Framework binding methods that wrap the host LLM and tool channels as
        CrewAI BaseLLM / BaseTool instances:
          * `_build_crew_llm(context, role)`
          * `_build_crew_tools(context, tool_descriptors)`

      - Shared CrewAI utility helpers (`_escape_braces`, `_merge_instructions`)
        as `@staticmethod` so subclasses can call them via `self._escape_braces(...)`
        without import noise. Note: `safe_str` is imported from
        `ai.common.utils` (the shared helper used by every agent
        driver including agent_rocketride).

      - Default field values (`_DEFAULT_GOAL`, `_DEFAULT_BACKSTORY`,
        `_DEFAULT_EXPECTED_OUTPUT`) as class attributes used as fallbacks
        when a node's config leaves the field blank.

    The framework binding methods capture `self` and `context` via closure
    on the inner wrapper classes.  The wrappers delegate back to
    `self.call_llm(context, ...)` and `self.call_tool(context, ...)`, which
    route through `AgentBase`'s host adapters using the channels carried by
    `context`.

    The `context` parameter (not `self`) is what determines which engine
    channels are used.  This is what lets `CrewManager._run` build sub-agent
    LLM/tool wrappers using `self._build_crew_llm(sub_context, ...)` and have
    those calls correctly route through each sub-agent's own channels.
    """

    # Default field values used as fallbacks when a node's config leaves
    # the field blank.  Subclasses can override these as class attributes
    # if they want different defaults (e.g. CrewManager uses its own
    # _MGR_GOAL / _MGR_BACKSTORY constants instead of these).
    _DEFAULT_GOAL = 'Complete the assigned task to the best of your ability.'
    _DEFAULT_BACKSTORY = 'You are a specialized agent in a multi-agent pipeline with access to tools. Use your tools and reasoning to complete tasks effectively.'
    _DEFAULT_EXPECTED_OUTPUT = 'A clear, direct answer to the assigned task.'

    # ─────────────────────────────────────────────────────────────────────
    # SHARED UTILITIES
    # ─────────────────────────────────────────────────────────────────────

    @staticmethod
    def _escape_braces(text: str) -> str:
        """Escape curly braces so CrewAI doesn't treat them as template variables."""
        return text.replace('{', '{{').replace('}', '}}')

    @staticmethod
    def _merge_instructions(backstory: str, instructions: Optional[List[str]]) -> str:
        """Append instructions as a bullet list to a CrewAI backstory string.

        Used by all three CrewAI drivers to weave their `instructions` config
        field into the CrewAI Agent's backstory.  Without this, instructions
        loaded by `AgentBase.__init__` (and copied onto the Question by
        `AgentBase.run_agent` via `addInstruction`) never reach CrewAI — Crew
        only ever sees what's in `Agent(backstory=...)` and `Task(description=...)`.

        Empty/whitespace-only entries are dropped.  If no instructions remain
        after cleaning, the backstory is returned unchanged.
        """
        cleaned = [i.strip() for i in (instructions or []) if i and i.strip()]
        if not cleaned:
            return backstory
        bullets = '\n'.join(f'- {i}' for i in cleaned)
        return f'{backstory}\n\nInstructions:\n{bullets}'

    # ─────────────────────────────────────────────────────────────────────
    # FRAMEWORK BINDING
    # ─────────────────────────────────────────────────────────────────────

    def _build_crew_llm(self, context: AgentContext, role: str) -> Any:
        """
        Wrap the host LLM channel as a CrewAI-compatible BaseLLM.

        The inner `HostInvokeLLM` subclass captures `self`, `context`, and
        `role` via closure on this method.  Its `call` and `acall` methods
        delegate to `self.call_llm(context, messages, role=role, stop_words=...)`,
        routing the request through AgentBase's host adapter and the engine
        channels carried by `context`.
        """
        from crewai import BaseLLM

        outer_self = self
        outer_context = context
        outer_role = role

        # CrewAI counts the conversation before every model call and, when it is
        # larger than the model's window, asks the model for a summary and throws the
        # conversation away (Agent.respect_context_window, on by default). A custom
        # BaseLLM that states no window gets CrewAI's fixed 4,096 tokens, so every
        # step after a tool call was a summary call that lost the question, the
        # exact values and the tool results. State the real window, read once here
        # from the model node this context talks to (a sub-agent's own node for a
        # sub-agent).
        window = self.model_context_length(context) or _FALLBACK_CONTEXT_TOKENS
        usable_tokens = int(window * _USABLE_CONTEXT_RATIO)

        class HostInvokeLLM(BaseLLM):
            def __init__(self):
                super().__init__(model='RocketRide-host-llm', temperature=None)

            def get_context_window_size(self) -> int:
                # Overridden, not passed as BaseLLM's `context_window_size`: CrewAI 1.14
                # has no such field, and every check it makes goes through this method.
                return usable_tokens

            def call(
                self,
                messages: Union[str, List[Dict[str, str]]],
                tools: Optional[List[dict]] = None,
                callbacks: Optional[List[Any]] = None,
                available_functions: Optional[Dict[str, Any]] = None,
                **kwargs: Any,
            ) -> Union[str, Any]:
                # CrewAI injects the ReAct stop list ("\nObservation:") per-call via a
                # contextvar override that is ONLY visible through the `stop_sequences`
                # property (crewai/llms/base_llm.py) — NOT the raw `self.stop` field.
                # Reading `self.stop` returned an empty list, so call_llm's post-hoc truncation no-oped
                # and the model's fabricated Observation/Final Answer survived, skipping the
                # real tool call. Read the property so truncation trims at "\nObservation:".
                stop_words = self.stop_sequences
                return outer_self.call_llm(
                    outer_context,
                    messages,
                    role=outer_role,
                    stop_words=stop_words,
                )

            async def acall(
                self,
                messages: Union[str, List[Dict[str, str]]],
                tools: Optional[List[dict]] = None,
                callbacks: Optional[List[Any]] = None,
                available_functions: Optional[Dict[str, Any]] = None,
                **kwargs: Any,
            ) -> Union[str, Any]:
                # Bridge to the synchronous host LLM channel via to_thread so the
                # shared kickoff loop is not blocked while the engine's invoke
                # seam runs.  Verified in CrewAI 1.14.1 source: aget_llm_response
                # in crewai/utilities/agent_utils.py awaits llm.acall(...) on the
                # akickoff path, so this override is reached for every async LLM
                # call from a crew running on our shared loop.
                return await asyncio.to_thread(
                    self.call,
                    messages,
                    tools=tools,
                    callbacks=callbacks,
                    available_functions=available_functions,
                    **kwargs,
                )

            def supports_function_calling(self) -> bool:
                # The host channel is text-in / text-out: `call` ignores `tools`,
                # `available_functions` and `response_model` and always returns a
                # string, so claiming native tool support would send CrewAI down a
                # path this wrapper cannot honour. Returning False keeps every
                # tool call on the ReAct path that `_build_crew_tools` targets.
                #
                # This override is REQUIRED, not just a preference. CrewAI defines
                # supports_function_calling() on crewai.llm.LLM and on each provider
                # completion class, but NOT on BaseLLM. Most callers probe it with
                # hasattr(), yet several do not -- crewai/utilities/converter.py
                # to_pydantic/ato_pydantic/to_json, crewai/tools/tool_usage.py
                # _function_calling, reasoning_handler, task_evaluator. Without this
                # method those raise AttributeError, which converter.py swallows in a
                # broad `except Exception` and re-reports as the misleading
                # "Failed to convert text into a Pydantic model due to error: ...".
                # The hierarchical manager hits that path on every kickoff, because
                # Crew(planning=True) runs a planner task with output_pydantic set.
                return False

        return HostInvokeLLM()

    def _build_crew_tools(
        self,
        context: AgentContext,
        tool_descriptors: List[ToolDescriptor],
    ) -> List[Any]:
        """
        Convert host tool descriptors into CrewAI BaseTool instances.

        A dynamic Pydantic args_schema is built per tool to preserve real
        parameter names through CrewAI's argument filter. The JSON Schema is not
        copied into the description: CrewAI renders args_schema into the prompt
        itself, so a second copy would give the model two contracts to reconcile.

        The inner `HostTool` subclass captures `self` and `context` via closure
        on this method so its `_run` / `_arun` methods can call
        `self.call_tool(context, name, args)`.
        """
        from crewai.tools import BaseTool
        from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema, create_model

        outer_self = self
        outer_context = context

        # JSON Schema type -> Python annotation. CrewAI renders the generated model's
        # JSON schema straight into the ReAct prompt as the "Tool Arguments:" block
        # (crewai/tools/structured_tool.py format_description_for_llm), so an
        # untyped model shows the LLM argument names with no types at all. Typing the
        # fields also lets pydantic coerce "123" -> 123 instead of rejecting it.
        # Validation stays shallow on purpose: CrewAI only filters the top level, and
        # a deep model would reject payloads the host tool accepts through its own
        # `extra` passthrough. What the model reads is not shallow: _shown_schema adds
        # the nested fields and allowed values to the rendered schema only.
        _JSON_TYPE_MAP: Dict[str, Any] = {
            'string': str,
            'integer': int,
            'number': float,
            'boolean': bool,
            'array': List[Any],
            'object': Dict[str, Any],
        }

        class _NoArgsInput(BaseModel):
            """Schema for tools that declare no parameters."""

            model_config = ConfigDict(extra='ignore')

        def _annotation_for(prop: Dict[str, Any]) -> Any:
            """Map a JSON Schema property to a Python annotation, defaulting to Any.

            `Any` is the deliberate fallback for unions, `null`, and anything the map
            does not cover — a wrong guess here would reject valid tool calls, which
            is worse than leaving the field untyped.

            The non-`str` check is what makes that fallback reachable for unions:
            JSON Schema spells a nullable field as `"type": ["string", "null"]`, and
            handing that list to `dict.get` raises TypeError on the unhashable key
            rather than returning the default — one nullable property would abort the
            whole `_build_crew_tools` loop.
            """
            prop_type = prop.get('type')
            return _JSON_TYPE_MAP.get(prop_type, Any) if isinstance(prop_type, str) else Any

        def _make_args_schema(input_schema: Optional[Dict[str, Any]]) -> type[BaseModel]:
            """
            Build a dynamic Pydantic model from a JSON Schema so that
            CrewAI's argument filter preserves real tool parameters.

            The filter matters: crewai/tools/tool_usage.py intersects the model's
            emitted argument keys with this schema's property names and silently drops
            everything else. A name the schema does not declare is lost before
            validation, which then reports every required field as missing.
            """
            if not isinstance(input_schema, dict):
                return _NoArgsInput
            props = input_schema.get('properties')
            if not isinstance(props, dict) or not props:
                return _NoArgsInput
            required = input_schema.get('required') or []
            required_keys = set(required) if isinstance(required, (list, tuple, set)) else set()

            remaining = _MAX_TOOL_DETAIL_CHARS
            budget = _ExpansionBudget()
            field_defs: Dict[str, Any] = {}
            for key, prop in props.items():
                if not isinstance(key, str) or not key:
                    continue
                if not isinstance(prop, dict):
                    prop = {}
                desc = prop.get('description', '')
                annotation = _annotation_for(prop)
                shown = _shown_schema(prop, input_schema, budget) if remaining else None
                if key not in required_keys:
                    desc = _optional_description(desc)
                    # CrewAI folds the optional wrapper into its non-null branch. Its description wins.
                    if shown is not None:
                        shown['description'] = _optional_description(shown.get('description') or desc)
                if shown is not None and (size := _detail_size(shown, remaining)) is not None:
                    remaining -= size
                    desc = shown.get('description') or desc
                    annotation = Annotated[annotation, WithJsonSchema(shown)]
                if key in required_keys:
                    field_defs[key] = (annotation, Field(..., description=desc))
                else:
                    # Optional args accept an explicit null as well as omission —
                    # models routinely send "field": null for "not applicable".
                    field_defs[key] = (
                        Optional[annotation],
                        Field(default=prop.get('default'), description=desc, json_schema_extra=_filter_shown_default),
                    )
            if not field_defs:
                return _NoArgsInput
            # As for nested objects, preserve the actual required list in CrewAI's prompt.
            config = ConfigDict(extra='ignore')
            if not required_keys.issuperset(field_defs):
                config['json_schema_extra'] = {'type': ['object']}
            try:
                return create_model('_DynToolInput', __config__=config, **field_defs)
            except Exception:
                return _NoArgsInput

        class HostTool(BaseTool):
            name: str
            description: str
            args_schema: type[BaseModel] = _NoArgsInput

            def __repr__(self) -> str:
                # Keep planning prompts to a clean one-liner, same as native CrewAI
                # tool reprs. CrewAI composes its own "Tool Name / Tool Arguments /
                # Tool Description" block on demand via `formatted_description` and no
                # longer rewrites `description`, so only the first line is needed.
                desc = self.description.split('\n')[0]
                return f'Tool(name={self.name!r}, description={desc!r})'

            __str__ = __repr__

            def _run(self, **framework_args: Any) -> str:
                try:
                    out = outer_self.call_tool(outer_context, self.name, framework_args)
                except Exception as e:
                    out = {'error': str(e), 'type': type(e).__name__}

                try:
                    return json.dumps(out, default=str) if isinstance(out, (dict, list)) else safe_str(out)
                except Exception:
                    return safe_str(out)

            async def _arun(self, **framework_args: Any) -> str:
                # Kept for callers that reach BaseTool.arun directly. CrewAI's own
                # ReAct path does NOT come through here: to_structured_tool() binds
                # func=self._run (the sync method), and CrewStructuredTool.ainvoke
                # sees a non-coroutine and dispatches it via run_in_executor. The
                # off-loop behaviour this wrapper was written for is therefore already
                # provided by CrewAI; this override only matters if that changes back.
                return await asyncio.to_thread(self._run, **framework_args)

        tools = []
        for td in tool_descriptors:
            name = td.get('name', '') if isinstance(td, dict) else getattr(td, 'name', '')
            desc = td.get('description', '') if isinstance(td, dict) else getattr(td, 'description', '')
            if not name:
                continue
            if not desc:
                desc = f'Invoke host tool: {name}'
            # The schema is NOT appended to the description. CrewAI renders the
            # args_schema into the prompt itself as a "Tool Arguments:" JSON Schema
            # block, so a second copy here gives the model two contracts to reconcile
            # for the same tool — and the two disagree, because CrewAI's copy is run
            # through its strict-mode normaliser first.
            input_schema = td.get('inputSchema') if isinstance(td, dict) else None
            schema_cls = _make_args_schema(input_schema)
            tools.append(HostTool(name=name, description=desc, args_schema=schema_cls))
        return tools
