# Copyright 2026 Aparavi Software AG. MIT License.
"""``search``: find the RocketRide function to call.

This first version is keyword search over the function table in memory, which is also what a
self-hosted engine keeps. Each hit carries what the model needs to call it: the execute tool that
runs it, whether the server asks first, and its argument schema. With only a group it lists that
group, and with nothing it returns the group map.
"""

import re
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from ..functions import GROUPS, Function
from ..tooling import Outcome, ToolCall, ToolHints, ToolRegistry
from .execute import TOOL_FOR_KIND

DESCRIPTION = (
    'Find the RocketRide function to call. Call it before an execute tool: never guess a name. With '
    'query (a few words about the task), returns the best matches, each with its name, what it does, the '
    'execute tool that runs it, whether the server asks the user first, and the schema its args must '
    "match. With group alone, lists that group's functions. With no arguments, returns the groups."
)

_STOP_WORDS = frozenset(
    'a an and are as at be by can do for from how i in is it me my of on or so the this to what with you your'.split()
)


class SearchArgs(BaseModel):
    """The arguments ``search`` takes."""

    model_config = ConfigDict(extra='forbid')

    query: Optional[str] = Field(
        None, description='A few words about what you want to do, such as "read a file" or "deploy a pipeline".'
    )
    group: Optional[Literal[tuple(GROUPS)]] = Field(  # type: ignore[valid-type]
        None, description="Only this group's functions. Without a query, lists the whole group."
    )
    count: int = Field(5, ge=1, le=20, description='Most matches to return (default 5, at most 20).')


def register(registry: ToolRegistry, table: Dict[str, Function], *, local_engine: bool) -> None:
    """Register ``search`` over the functions this engine offers."""
    offered = [fn for fn in table.values() if local_engine or not fn.local_engine_only]

    @registry.register(
        'search',
        DESCRIPTION,
        SearchArgs,
        hints=ToolHints(
            read_only=True,
            destructive=False,
            open_world=False,
            reason="Searches the server's own list of functions in memory; calls nothing and changes nothing.",
        ),
        always_load=True,
    )
    async def search(call: ToolCall) -> Outcome:
        args: SearchArgs = call.args
        pool = [fn for fn in offered if args.group in (None, fn.group)]
        if not (args.query or '').strip():
            if args.group is None:
                return Outcome({'ok': True, 'groups': _group_map(offered), 'hint': 'Search with a query or a group.'})
            return Outcome({'ok': True, 'group': args.group, 'functions': [_brief(fn) for fn in pool]})
        hits = _rank(args.query, pool)[: args.count]
        payload: Dict[str, Any] = {'ok': True, 'results': [_hit(fn) for fn in hits]}
        if not hits:
            payload['hint'] = 'Nothing matched. Try other words, or search with a group to list its functions.'
        return Outcome(payload, more='Ask for fewer matches with count, or narrow the query or group.')


def asks_first(fn: Function) -> str:
    """When the server asks the user before running ``fn``."""
    if fn.kind == 'delete':
        return 'always'
    return 'when it reaches @org or @public' if fn.targets else 'never'


def _group_map(functions: List[Function]) -> Dict[str, Any]:
    return {
        group: {'about': about, 'functions': sum(fn.group == group for fn in functions)}
        for group, about in GROUPS.items()
    }


def _brief(fn: Function) -> Dict[str, Any]:
    return {'name': fn.name, 'description': fn.description, 'tool': TOOL_FOR_KIND[fn.kind]}


def _hit(fn: Function) -> Dict[str, Any]:
    return {
        'kind': 'function',
        'name': fn.name,
        'group': fn.group,
        'description': fn.description,
        'tool': TOOL_FOR_KIND[fn.kind],
        'asks_first': asks_first(fn),
        'schema': fn.schema,
    }


def _stem(word: str) -> str:
    for suffix in ('ing', 'ed', 's'):
        if len(word) > len(suffix) + 2 and word.endswith(suffix) and not word.endswith('ss'):
            return word[: -len(suffix)]
    return word


def _words(text: str) -> List[str]:
    return [_stem(word) for word in re.findall(r'[a-z0-9]+', text.lower()) if word not in _STOP_WORDS]


def _matches(word: str, words: List[str]) -> bool:
    return any(word == other or (len(word) >= 4 and other.startswith(word)) for other in words)


# Short words in function names, spelled out so a plain query finds them.
_NAME_WORDS = {'fs': ['file', 'store'], 'db': ['database'], 'env': ['environment']}


def _rank(query: str, pool: List[Function]) -> List[Function]:
    """Functions matching ``query``, best first: a word in the name counts most, then the description."""
    words = _words(query)
    scored = []
    for position, fn in enumerate(pool):
        name = [spelled for word in _words(fn.name) for spelled in [word, *_NAME_WORDS.get(word, [])]]
        about = _words(f'{fn.description} {fn.group}')
        score = sum(3 * _matches(word, name) + _matches(word, about) for word in words)
        if score:
            scored.append((-score, position, fn))
    return [fn for _, _, fn in sorted(scored, key=lambda item: item[:2])]
