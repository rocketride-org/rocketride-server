"""The function table's search phrasings reach the search index only, never model-facing text.

``operations.yaml`` gives each function a few ``phrasings`` for the search index
(``search_index.function_text``). The wording a model reads (server instructions,
``tools/list`` and every ``search`` result: the group map, each group's list and
the function hits) must be the same with them as without them: the approved
wording (``claude/tasks/mcp-redesign/wording-v2.md``) does not move.
"""

import json
from typing import Any, Dict, List

import pytest
import yaml
from mcp.client import Client

from ai.modules.mcp import functions
from ai.modules.mcp.functions import GROUPS
from ai.modules.mcp.handlers import build_mcp_server


class _Engine:
    """An engine whose catalog finds the functions ``hits`` names, as a hosted index would."""

    def __init__(self) -> None:
        self.hits: List[str] = []

    async def with_sdk(self, call: Any) -> Dict[str, Any]:
        return {'match': 'hybrid', 'results': [{'kind': 'function', 'name': name, 'score': 0.03} for name in self.hits]}

    async def close(self) -> None:
        pass


async def _rendered(local_engine: bool) -> str:
    """Everything model-facing the server says about functions, as one text."""
    names = list(functions.load_functions())
    engine = _Engine()
    out: Dict[str, Any] = {}
    async with Client(build_mcp_server(lambda: engine, local_engine=local_engine), mode='legacy') as client:
        out['instructions'] = client.instructions
        out['tools'] = [tool.model_dump() for tool in (await client.list_tools()).tools]
        out['groups'] = (await client.call_tool('search', {})).model_dump()
        for group in GROUPS:
            out[group] = (await client.call_tool('search', {'group': group})).model_dump()
            out[f'{group} by keyword'] = (
                await client.call_tool('search', {'group': group, 'query': 'file'})
            ).model_dump()
        # Every function's hit, five at a time (under the result size cap)
        for start in range(0, len(names), 5):
            engine.hits = names[start : start + 5]
            out[f'hits {start}'] = (await client.call_tool('search', {'query': 'anything', 'count': 5})).model_dump()
    return json.dumps(out, sort_keys=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('local_engine', [True, False])
async def test_the_wording_a_model_reads_is_the_same_without_the_phrasings(monkeypatch, tmp_path, local_engine):
    table = yaml.safe_load(functions.table_path().read_text(encoding='utf-8'))
    assert all(entry.get('phrasings') for entry in table.values())
    with_phrasings = await _rendered(local_engine)

    bare = tmp_path / 'operations.yaml'
    bare.write_text(
        yaml.safe_dump(
            {name: {k: v for k, v in entry.items() if k != 'phrasings'} for name, entry in table.items()},
            sort_keys=False,
        )
    )
    monkeypatch.setattr(functions, 'table_path', lambda: bare)
    without = await _rendered(local_engine)

    assert with_phrasings == without
    # The field's name never shows either, and every function's hit was rendered
    assert 'phrasings' not in with_phrasings
    assert all(f'\\"name\\": \\"{name}\\"' in with_phrasings for name in table), 'a function hit was not rendered'


def test_a_function_carries_no_phrasings():
    """The loaded table holds no field the phrasings could reach a result through."""
    fn = next(iter(functions.load_functions().values()))
    assert not any('phras' in field for field in type(fn).__dataclass_fields__)
