# Copyright 2026 Aparavi Software AG. MIT License.
"""The tool registry and what a tool handler takes and gives back.

``ToolRegistry.register(name, description, model, hints=...)`` is a decorator that records a
handler. ``model`` is the pydantic model of the tool's arguments: the listed input schema is built
from it, and the dispatcher (``handlers.py``) checks every call against it before the handler
runs. A handler takes a :class:`ToolCall` and returns an :class:`Outcome`, an
``InputRequiredResult`` when it must ask the user first, or a dict: a task (``runs.py``) for an
app that follows long runs as MCP tasks, or the files extension's upload request
(``tools/upload.py``).

Each tool passes ``hints=ToolHints(...)``, the three annotation booleans plus the reason for them,
and may pass ``always_load=True`` to ask Claude Code to load it upfront under tool search. Display
titles come from one table, ``tools.TOOL_TITLES``, which ``register_all`` passes to ``set_titles``;
each is sent as both ``title`` and ``annotations.title``, since hosts read either.
"""

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional

import mcp.types as types
from pydantic import BaseModel

# Claude Code reads this tool _meta key to load a tool upfront under tool search.
ALWAYS_LOAD_META_KEY = 'anthropic/alwaysLoad'


@dataclass(frozen=True)
class ToolHints:
    """The three annotation booleans every hosted tool must declare, plus the reason.

    OpenAI's plugin review requires explicit ``readOnlyHint``, ``destructiveHint``
    and ``openWorldHint`` on every tool and asks for a justification per value in
    its submission form. ``reason`` keeps that justification beside the values it
    explains; it is not sent on the wire (``ToolAnnotations`` has no such field).
    """

    read_only: bool
    destructive: bool
    open_world: bool
    reason: str

    def __post_init__(self) -> None:
        if self.read_only and self.destructive:
            raise ValueError('a read-only tool cannot also be destructive')
        if not self.reason.strip():
            raise ValueError('reason is required')

    def to_annotations(self, title: Optional[str] = None) -> types.ToolAnnotations:
        """Return the wire form: the three booleans, and the display title when there is one."""
        return types.ToolAnnotations(
            title=title,
            read_only_hint=self.read_only,
            destructive_hint=self.destructive,
            open_world_hint=self.open_world,
        )


@dataclass
class ToolCall:
    """One ``tools/call`` as a handler sees it.

    Attributes:
        args: The tool's arguments, already checked against its model.
        engine: The caller's ``EngineClient``.
        tasks: The run tracker, which holds upload links.
        request: The MCP request context: protocol version and the client's capabilities.
        params: The raw call, with any answers to a question the server asked.
        runs: The pipe runner (``runs.Runs``).
        function: The function or pipe an execute tool ran, set by the handler for the call log.
        facts: What usage analytics may name beyond the log (``analytics.py``): ``public`` when a
            pipe ran from ``@public``, search's result counts, the ``run`` a task reports, and
            ``upload`` on the call that confirms an upload.
    """

    args: Any
    engine: Any
    tasks: Any
    request: Any
    params: types.CallToolRequestParams
    runs: Any = None
    function: str = ''
    facts: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Outcome:
    """What a tool call answers.

    Attributes:
        payload: ``{ok: true, ...}``, or the error envelope.
        untrusted: The payload carries text someone else may have written.
        more: How to get the rest of a result too long to send whole.
    """

    payload: Dict[str, Any]
    untrusted: bool = False
    more: str = ''


class Tool(NamedTuple):
    name: str
    description: str
    model: type[BaseModel]
    handler: Callable
    hints: ToolHints
    ui_resource_uri: Optional[str] = None
    always_load: Optional[bool] = None
    meta: Optional[Dict[str, Any]] = None

    @property
    def schema(self) -> Dict[str, Any]:
        """The input schema listed for this tool."""
        return self.model.model_json_schema()


class ToolRegistry:
    """Registry of named tools: description, arguments model, hints and handler."""

    def __init__(self) -> None:
        self._tools: Dict[str, Tool] = {}
        self._titles: Dict[str, str] = {}

    def set_titles(self, titles: Mapping[str, str]) -> None:
        """Use ``titles`` as each tool's display title, by tool name. A tool with no row has none."""
        self._titles = dict(titles)

    def register(
        self,
        name: str,
        description: str,
        model: type[BaseModel],
        *,
        hints: ToolHints,
        ui_resource_uri: Optional[str] = None,
        always_load: Optional[bool] = None,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Callable[[Callable], Callable]:
        """Return a decorator that registers ``fn`` as the handler for ``name``.

        ``ui_resource_uri`` links the tool to an MCP Apps widget (emitted as
        ``_meta.ui.resourceUri``; see apps.py). ``hints`` become the tool's annotations and must
        hold for every input it accepts. ``always_load`` is emitted as
        ``_meta["anthropic/alwaysLoad"]``. ``meta`` adds other keys to the tool's ``_meta``.
        """

        def _decorator(fn: Callable) -> Callable:
            if name in self._tools:
                raise ValueError(f'Duplicate tool registration: {name}')
            self._tools[name] = Tool(name, description, model, fn, hints, ui_resource_uri, always_load, meta)
            return fn

        return _decorator

    def tools(self) -> List[types.Tool]:
        """Return the registered tools as MCP ``types.Tool`` descriptors."""
        return [self._descriptor(tool) for tool in self._tools.values()]

    def _descriptor(self, tool: Tool) -> types.Tool:
        meta: Dict[str, Any] = dict(tool.meta or {})
        if tool.ui_resource_uri:
            meta['ui'] = {'resourceUri': tool.ui_resource_uri}
        if tool.always_load is not None:
            meta[ALWAYS_LOAD_META_KEY] = tool.always_load
        title = self._titles.get(tool.name)
        return types.Tool(
            name=tool.name,
            title=title,
            description=tool.description,
            input_schema=tool.schema,
            annotations=tool.hints.to_annotations(title),
            meta=meta or None,
        )

    def get(self, name: str) -> Optional[Tool]:
        """Return the tool registered as ``name``, or ``None``."""
        return self._tools.get(name)

    def names(self) -> List[str]:
        """Return the names of the registered tools, in order."""
        return list(self._tools)
