# Copyright 2026 Aparavi Software AG. MIT License.
"""``search``: find the RocketRide function or published pipe to call.

One list of functions and pipes, each hit tagged with its ``kind`` and carrying what the model
needs to call it: the execute tool that runs it, whether the server asks first, and the schema its
args must match. The engine's catalog command (``rrext_public_catalog``, kind ``search``) answers
as the caller, so it alone decides which pipes the caller may find:

- A hosted engine ranks functions and pipe READMEs in one index, by keyword and meaning together
  (``match: hybrid``), and the list keeps its order.
- A self-hosted engine has no index (``match: keyword``). Functions are matched by keyword here, in
  memory, and the caller's own pipes by the engine, with the same words; the hits holding the most
  of the query's words come first, functions before pipes on a tie.

For each pipe it returns, search reads the pipe's ``interfaces()`` as the caller: the execute tool
for its permission, and the parameters a model may set (``tool: true``), the only ones its args
schema offers. A list with a pipe in it holds other people's text, so it is marked as data.

With ``group``, search covers only that group's functions, by keyword; with no query it lists them.
With no arguments it returns the group map.
"""

import asyncio
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field

from .. import analytics
from ..errors import ToolError
from ..functions import GROUPS, Function
from ..tooling import Outcome, ToolCall, ToolHints, ToolRegistry
from .execute import TOOL_FOR_KIND, TOOL_FOR_PERMISSION, PipeArgs

DESCRIPTION = (
    'Find the RocketRide function or published pipe to call. Call it before an execute tool: never guess a '
    'name. With query (a few words about the task), returns one list of the best matches, functions and pipes '
    'together. Each result has its kind and name, what it does, the execute tool that runs it, whether the '
    'server asks the user first, and the schema its args must match: call that tool with {kind, name, args}. '
    "A pipe's args are text, files (paths in your store) and params, which offers only the parameters the pipe "
    "lets a model set; a pipe also shows its publisher, audience and pricing. With group, only that group's "
    'functions; with group alone, lists them. With no arguments, returns the groups.'
)

# A parameter's descriptor keys that are also JSON Schema keywords.
_PARAM_KEYS = ('type', 'title', 'description', 'default', 'enum', 'minimum', 'maximum')


class SearchArgs(BaseModel):
    """The arguments ``search`` takes."""

    model_config = ConfigDict(extra='forbid')

    query: Optional[str] = Field(
        None,
        description='A few words about what you want to do, such as "read a file" or "summarize a PDF".',
    )
    group: Optional[Literal[tuple(GROUPS)]] = Field(  # type: ignore[valid-type]
        None, description="Only this group's functions. Without a query, lists the whole group."
    )
    count: int = Field(5, ge=1, le=20, description='Most matches to return (default 5, at most 20).')


def register(registry: ToolRegistry, table: Dict[str, Function], *, local_engine: bool) -> None:
    """Register ``search`` over the functions this engine offers and the pipes its catalog finds."""
    offered = {name: fn for name, fn in table.items() if local_engine or not fn.local_engine_only}

    @registry.register(
        'search',
        DESCRIPTION,
        SearchArgs,
        hints=ToolHints(
            read_only=True,
            destructive=False,
            open_world=False,
            reason="Searches the server's own functions and the published pipes the caller may see; changes nothing.",
        ),
        always_load=True,
    )
    async def search(call: ToolCall) -> Outcome:
        args: SearchArgs = call.args
        query = (args.query or '').strip()
        pool = [fn for fn in offered.values() if args.group in (None, fn.group)]
        if not query:
            if args.group is None:
                return Outcome({'ok': True, 'groups': _group_map(pool), 'hint': 'Search with a query or a group.'})
            return Outcome({'ok': True, 'group': args.group, 'functions': [_brief(fn) for fn in pool]})
        if args.group is None:
            hits = await _found(call.engine, query, args.count, offered)
        else:
            hits = [_function_hit(fn) for fn, _ in _rank(query, pool)[: args.count]]
        analytics.found(call, hits)
        payload: Dict[str, Any] = {'ok': True, 'results': hits}
        if not hits:
            payload['hint'] = 'Nothing matched. Try other words, or search with a group to list its functions.'
        return Outcome(
            payload,
            untrusted=any(hit['kind'] == 'pipe' for hit in hits),
            more='Ask for fewer matches with count, or narrow the query or group.',
        )


async def _found(engine: Any, query: str, count: int, offered: Dict[str, Function]) -> List[Dict[str, Any]]:
    """The functions and pipes matching ``query``, best first, at most ``count``, each ready to call."""
    from rocketride.core.exceptions import CommandException

    try:
        found = await engine.with_sdk(
            lambda sdk: sdk.call('rrext_public_catalog', kind='search', query=query, count=count)
        )
    except CommandException as exc:
        raise ToolError(
            'SearchUnavailable',
            str(exc),
            'Try again in a moment. To run a function whose name you already know, call its execute tool.',
        ) from None
    if found.get('match') == 'keyword':
        ranked = [(held, _function_hit(fn)) for fn, held in _rank(query, list(offered.values()))]
        ranked += [(entry.get('score') or 0, entry) for entry in found.get('results') or []]
        chosen = [hit for _, hit in sorted(ranked, key=lambda pair: -pair[0])][:count]
    else:
        chosen = [
            hit if hit['kind'] == 'pipe' else _function_hit(offered[hit['name']])
            for hit in found.get('results') or []
            if hit['kind'] == 'pipe' or hit['name'] in offered
        ]
    described = await asyncio.gather(*(_described(engine, hit) for hit in chosen))
    return [hit for hit in described if hit is not None]


async def _described(engine: Any, hit: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A function hit as it is; a pipe's Catalog entry with its tool and parameters, read as the caller."""
    from rocketride.core.exceptions import CommandException

    if hit['kind'] != 'pipe':
        return hit
    try:
        found = await engine.with_sdk(lambda sdk: sdk.interfaces(hit['pipe']))
    except CommandException:
        # It stopped serving the caller after the catalog checked it.
        return None
    return _pipe_hit(hit, found)


def asks_first(fn: Function) -> str:
    """When the server asks the user before running ``fn``."""
    if fn.kind == 'delete':
        return 'always'
    if fn.starts_pipe == 'now':
        return 'when the pipe is destructive, or it reaches @org or @public'
    if fn.starts_pipe:
        return 'when a schedule it arms runs a destructive pipe, or it reaches @org or @public'
    return 'when it reaches @org or @public' if fn.targets else 'never'


def _group_map(functions: List[Function]) -> Dict[str, Any]:
    return {
        group: {'about': about, 'functions': sum(fn.group == group for fn in functions)}
        for group, about in GROUPS.items()
    }


def _brief(fn: Function) -> Dict[str, Any]:
    return {'name': fn.name, 'description': fn.description, 'tool': TOOL_FOR_KIND[fn.kind]}


def _function_hit(fn: Function) -> Dict[str, Any]:
    return {
        'kind': 'function',
        'name': fn.name,
        'group': fn.group,
        'description': fn.description,
        'tool': TOOL_FOR_KIND[fn.kind],
        'asks_first': asks_first(fn),
        'schema': fn.schema,
    }


def _pipe_hit(entry: Dict[str, Any], interfaces: Dict[str, Any]) -> Dict[str, Any]:
    """A pipe as search shows it: its Catalog facts, the tool for its permission and its args schema."""
    tool = TOOL_FOR_PERMISSION.get(interfaces.get('permission'), 'execute_destructive')
    hit = {
        'kind': 'pipe',
        'name': entry['pipe'],
        'title': entry.get('name') or entry['pipe'],
        'description': entry.get('tagline') or entry.get('description') or '',
        'publisher': entry.get('publisher'),
        'audience': entry.get('rung'),
        'pricing': entry.get('mode') or 'free',
        'tool': tool,
        'asks_first': 'always' if tool == 'execute_destructive' else 'never',
        'schema': _pipe_schema(interfaces.get('parameters') or []),
    }
    if entry.get('readme'):
        hit['readme'] = entry['readme']
    return hit


def _pipe_schema(parameters: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The args a pipe run takes, with ``params`` narrowed to the parameters a model may set."""
    schema = PipeArgs.model_json_schema()
    settable = {
        p['name']: {key: p[key] for key in _PARAM_KEYS if p.get(key) is not None}
        for p in parameters
        if p.get('tool') is True
    }
    schema['properties']['params'] = {
        **schema['properties']['params'],
        'properties': settable,
        'additionalProperties': False,
    }
    return schema


def _matches(word: str, words: List[str]) -> bool:
    return any(word == other or (len(word) >= 4 and other.startswith(word)) for other in words)


# Short words in function names, spelled out so a plain query finds them.
_NAME_WORDS = {'fs': ['file', 'store'], 'db': ['database'], 'env': ['environment']}


def _rank(query: str, pool: List[Function]) -> List[Tuple[Function, int]]:
    """Functions matching ``query``, best first, each with how many of the query's words it holds.

    A word in the name counts most, then the description. The words are the ones the engine matches
    the caller's own pipes on, so a self-hosted search can rank both by how many they hold.
    """
    from ai.modules.task.catalog_search import keyword_words

    words = list(dict.fromkeys(keyword_words(query)))
    scored = []
    for position, fn in enumerate(pool):
        name = [spelled for word in keyword_words(fn.name) for spelled in [word, *_NAME_WORDS.get(word, [])]]
        about = keyword_words(f'{fn.description} {fn.group}')
        held = [(_matches(word, name), _matches(word, about)) for word in words]
        score = sum(3 * in_name + in_about for in_name, in_about in held)
        if score:
            scored.append((-score, position, fn, sum(in_name or in_about for in_name, in_about in held)))
    return [(fn, held) for _, _, fn, held in sorted(scored, key=lambda item: item[:2])]
