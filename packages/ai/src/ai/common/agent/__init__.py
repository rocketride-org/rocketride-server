"""
Agent framework base abstractions.

Public surface:
- AgentBase: the base class for agent framework drivers.
- AgentContext: per-call run scaffolding threaded through `_run`,
  `call_llm`, `call_tool`, and `sendSSE`.
- QuestionMedia: the question's own media on the context, handed to the
  run's first prompt (AgentContext.question_media).
- binding_of: an invoker's binding captured inside the call, for events
  delivered after it returns (AgentContext.binding).

Schemas and contracts remain importable from `ai.common.agent.types`.
"""

from .agent import AgentBase, ToolCallRequiredError
from ._internal.host import AgentContext, QuestionMedia, binding_of
from ._internal.utils import extract_text

__all__ = ['AgentBase', 'AgentContext', 'QuestionMedia', 'binding_of', 'ToolCallRequiredError', 'extract_text']
