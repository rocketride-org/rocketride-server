# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""The pipelines this repository ships read their credential scopes as a run reads them (spec §2 rule 6, §6).

Every bundled pipeline (the examples, the nodes' ``example.pipe`` files, the
apps' pipes, the MCP package's pipeline, and the whole-pipeline examples in
the docs) is read with the engine's own services,
as a start reads it. Each carries its format marker, each component's config
resolves against its node's current schema with no member it does not know,
and each component whose service declares a
``credentials`` block must resolve against its node's current schema and give
its scopes from literals, the way a start, a restart and a validation read
them. A scope field holding a ``${...}`` placeholder is refused at every one of
them, as any placeholder is (no pipeline takes one).
"""

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest
from rocketlib import ConfigError, IJson, resolveConfig

from ai.common.node_config import node_schema
from ai.modules.task.pipeline import ENV_PLACEHOLDER_REFUSED, format_marker_problem, validate_placeholders
from ai.modules.task.task_credentials import read_scopes, service_credential

try:
    import json5
except ImportError:  # the client falls back to plain JSON the same way
    json5 = None

#: The repository root: packages/ai/tests/ai/modules/task/ is six levels below it.
REPO_ROOT = Path(__file__).resolve().parents[6]

#: Every ``.pipe`` file in the repository is a pipeline, found wherever it sits, so one added anywhere is scanned
#: with no list to extend. These directories hold nothing of the repository's own and are not walked, each for the
#: reason given.
SKIPPED_DIRS = {
    '.git': "the repository's own store",
    'node_modules': 'installed packages',
    'dist': 'build output, copied from the sources the scan reads',
    'build': 'build output',
    '.rocketride': 'vendored copies a workspace installs',
}

#: Pipelines kept as JSON files rather than ``.pipe``, as globs from the root.
JSON_PIPE_GLOBS = ('packages/client-mcp/src/rocketride_mcp/pipelines/*.json',)

#: Where the docs show whole pipelines, in their ```json blocks.
DOC_GLOBS = (
    'docs/**/*.md',
    'nodes/src/nodes/**/README.md',
    'packages/client-mcp/README.md',
)

#: A fenced JSON block of a markdown file.
_JSON_BLOCK = re.compile(r'```json[c5]?\r?\n(.*?)```', re.DOTALL)


def _bundled() -> List[str]:
    """Every pipeline file in the repository (each ``.pipe``, and the JSON pipelines), as sorted repo-relative paths."""
    found = set()
    for folder, dirs, files in os.walk(REPO_ROOT):
        # Pruned in place, so a skipped directory is never entered
        dirs[:] = [name for name in dirs if name not in SKIPPED_DIRS]
        for name in files:
            if name.endswith('.pipe'):
                found.add((Path(folder) / name).relative_to(REPO_ROOT).as_posix())
    found |= {path.relative_to(REPO_ROOT).as_posix() for pattern in JSON_PIPE_GLOBS for path in REPO_ROOT.glob(pattern)}
    return sorted(found)


def _doc_blocks() -> List[Tuple[str, str]]:
    """Every docs JSON block that shows pipeline components or carries the format marker, named ``file#n``."""
    found = []
    for path in sorted({path for pattern in DOC_GLOBS for path in REPO_ROOT.glob(pattern)}):
        text = path.read_text(encoding='utf-8')
        for index, block in enumerate(_JSON_BLOCK.findall(text), 1):
            if '"components"' in block or '"schema"' in block:
                found.append((f'{path.relative_to(REPO_ROOT).as_posix()}#{index}', block))
    return found


def _doc_pipelines() -> List[Tuple[str, Dict[str, Any]]]:
    """
    Every whole pipeline a doc shows in a JSON block, named ``file#n``.

    A block that carries the format marker is a whole pipeline and must parse
    (:func:`test_every_doc_example_that_carries_the_marker_parses`); one
    without it is a fragment (``...`` for the rest) and is not read.
    """
    found = []
    for name, block in _doc_blocks():
        try:
            parsed = json5.loads(block) if json5 else json.loads(block)
        except ValueError:
            continue
        pipeline = parsed.get('pipeline', parsed) if isinstance(parsed, dict) else None
        if isinstance(pipeline, dict) and isinstance(pipeline.get('components'), list):
            found.append((name, pipeline))
    return found


def _pipeline(relpath: str) -> Dict[str, Any]:
    """A file's pipeline, read as ``client.use(filepath=...)`` reads it (JSON5 when available, ``pipeline`` unwrapped)."""
    with open(REPO_ROOT / relpath, encoding='utf-8') as handle:
        parsed = json5.load(handle) if json5 else json.load(handle)
    pipeline = parsed.get('pipeline', parsed) if isinstance(parsed, dict) else {}
    return pipeline if isinstance(pipeline, dict) else {}


def _shipped() -> List[Tuple[str, Dict[str, Any]]]:
    """Every shipped pipeline, from a file or a doc, with its name."""
    return [(relpath, _pipeline(relpath)) for relpath in _bundled()] + _doc_pipelines()


def _components(relpath: str) -> List[Dict[str, Any]]:
    """A file's components, as the file holds them."""
    components = _pipeline(relpath).get('components')
    return [component for component in components or [] if isinstance(component, dict)]


def _credentialed() -> List[Tuple[str, Dict[str, Any]]]:
    """Every component of a shipped pipeline whose service declares a credential, with its file."""
    found = []
    for relpath in _bundled():
        for component in _components(relpath):
            provider = component.get('provider')
            if isinstance(provider, str) and service_credential(provider) is not None:
                found.append((relpath, component))
    return found


def test_shipped_pipelines_are_found_and_some_use_a_credential():
    # Guard against a vacuous pass: a moved directory or a node whose block
    # was dropped would leave nothing to check
    assert _bundled()
    assert any(component.get('provider') == 'qdrant' for _, component in _credentialed())


def _scope_problems(name: str, pipeline: Dict[str, Any]) -> List[str]:
    """
    What a start of ``pipeline`` would refuse in its credentialed nodes, each named with ``name``.

    Each credentialed node's config is read for its scopes as the file holds
    it, as the start reads it.

    Args:
        name: What the problems are named by (the file).
        pipeline: The pipeline as the file holds it.

    Returns:
        One line per problem: a credentialed node whose config does not fit
        its schema, or whose scopes cannot be read from it.
    """
    # Step 1: the credentialed nodes, by id
    components = [c for c in pipeline.get('components') or [] if isinstance(c, dict)]
    credentialed = {
        str(c.get('id')): c
        for c in components
        if isinstance(c.get('provider'), str) and service_credential(c['provider']) is not None
    }

    # Step 2: each credentialed node's scopes, read from its config
    problems = []
    for node_id, component in credentialed.items():
        provider = component['provider']
        try:
            read_scopes(service_credential(provider), provider, component.get('config') or {}, node_id)
        except Exception as error:
            problems.append(f'{name} {node_id}: {error}')
    return problems


def test_every_credentialed_node_of_a_shipped_pipeline_reads_its_scopes_from_literals():
    """Read as a start reads it, its config fits its node's schema and its scopes read from the file as written."""
    problems = []
    for name, pipeline in _shipped():
        problems.extend(_scope_problems(name, pipeline))
    assert problems == []


def _config_problems(name: str, pipeline: Dict[str, Any]) -> List[str]:
    """
    What the current format refuses in a pipeline: no format marker, or a component config its node's schema refuses.

    A setting holding a ``${ROCKETRIDE_*}`` placeholder is judged for its shape only: the placeholder is refused on
    its own (``validate_placeholders``), so the resolver's complaint about that setting's value is set aside.

    Args:
        name: What the problems are named by (the file, or the doc and its block).
        pipeline: The pipeline as it is written.

    Returns:
        One line per problem.
    """
    problems = []
    marker_problem = format_marker_problem(pipeline)
    if marker_problem is not None:
        problems.append(f'{name}: {marker_problem}')
    for component in pipeline.get('components') or []:
        problems.extend(_component_problems(name, component))
    return problems


def _component_problems(name: str, component: Any) -> List[str]:
    """
    What the current format refuses in one component: a provider no node serves, or a config its schema refuses.

    Args:
        name: What the problems are named by (the file, or the doc and its block).
        component: The component as it is written.

    Returns:
        One line per problem.
    """
    if not isinstance(component, dict) or not isinstance(component.get('provider'), str):
        return []
    if component['provider'] == '...':
        return []  # a skeleton's elided provider (the docs' field-layout examples), no node to check
    schema = node_schema(component['provider'])
    if schema is None:
        return [f'{name} {component.get("id")}: no node serves the provider {component["provider"]!r}']
    config = component.get('config') or {}
    problems = []
    try:
        resolveConfig(schema, IJson.toDict(config))
    except (ConfigError, ValueError) as error:
        # A ${ROCKETRIDE_*} value is refused by the placeholder rule, not here, so the complaint about that one
        # setting is set aside; every other complaint (another setting's value, an unknown or misplaced key) is a
        # problem
        filled = _filled_later(config)
        for part in str(error).split('; '):
            named = re.match(r'"([^"]+)"', part)
            if named and named.group(1).split('[')[0] in filled and 'unknown config key' not in part:
                continue
            problems.append(f'{name} {component.get("id")}: {part}')
    return problems


def _doc_fragments() -> List[Tuple[str, Dict[str, Any]]]:
    """
    Every component a doc shows on its own, outside a whole pipeline, with a config: named ``file#n``.

    A block with neither the format marker nor a components list is a fragment, and the whole-pipeline
    checks above do not read it; a reader still copies the component's config into a pipeline, so the
    config is held to its node's schema the same way. A block that does not parse (``...`` for the rest)
    is not read, and neither is a component with no config, which shows where a node goes, not a setting.
    """
    found = []
    for path in sorted({path for pattern in DOC_GLOBS for path in REPO_ROOT.glob(pattern)}):
        text = path.read_text(encoding='utf-8')
        for index, block in enumerate(_JSON_BLOCK.findall(text), 1):
            if '"components"' in block or '"schema"' in block or '"provider"' not in block:
                continue
            try:
                parsed = json5.loads(block) if json5 else json.loads(block)
            except ValueError:
                continue
            for item in parsed if isinstance(parsed, list) else [parsed]:
                if isinstance(item, dict) and isinstance(item.get('config'), dict):
                    found.append((f'{path.relative_to(REPO_ROOT).as_posix()}#{index}', item))
    return found


def _filled_later(config: Any, prefix: str = '') -> set:
    """The settings of a config whose value holds a ``${ROCKETRIDE_*}`` placeholder, by dotted path and short name."""
    found = set()
    if isinstance(config, dict):
        for key, value in config.items():
            path = f'{prefix}{key}'
            if isinstance(value, dict):
                found |= _filled_later(value, f'{path}.')
            elif '${ROCKETRIDE_' in json.dumps(value):
                found |= {path, key}
    return found


def test_every_shipped_pipeline_is_in_the_current_format():
    """Each carries its format marker and each node's config resolves against its node's schema, as written."""
    problems = []
    for name, pipeline in _shipped():
        problems.extend(_config_problems(name, pipeline))
    assert problems == []


def test_every_doc_component_shown_on_its_own_is_in_the_current_format():
    """A component a doc shows outside a whole pipeline: its config resolves against its node's schema, as written."""
    fragments = _doc_fragments()
    assert fragments, 'no doc shows a component on its own: the fragment scan reads nothing'
    problems = []
    for name, component in fragments:
        problems.extend(_component_problems(name, component))
    assert problems == []


def test_every_doc_example_that_carries_the_marker_parses():
    """A docs block with the format marker is a whole pipeline: a typo that breaks it fails here, never drops it."""
    broken = []
    for name, block in _doc_blocks():
        if '"schema"' not in block:
            continue
        try:
            parsed = json5.loads(block) if json5 else json.loads(block)
        except ValueError as error:
            broken.append(f'{name}: {error}')
            continue
        pipeline = parsed.get('pipeline', parsed) if isinstance(parsed, dict) else None
        if not isinstance(pipeline, dict) or not isinstance(pipeline.get('components'), list):
            broken.append(f'{name}: carries the format marker but no components list')
    assert broken == []


#: What each rewritten component ran with before the rewrite into the current format.
RAN = REPO_ROOT / 'testdata' / 'contracts' / 'shipped_pipelines_ran.json'


def test_the_scan_sees_a_value_split_at_a_dot_inside_a_branch_name():
    """
    The shape a path split at every dot writes is a problem, never passed as the setting it spells.

    The Cohere reranker's branch "rerank-english-v3.0" is one key; split at its dot ("rerank-english-v3" > "0") the
    tree is an unknown key, which this scan must report, and the one-key form passes.
    """
    split = {
        'schema': 2,
        'components': [
            {
                # old shape on purpose: the split form the scan must refuse
                'id': 'rerank_1',
                'provider': 'rerank_cohere',
                'config': {
                    'profile': 'rerank-english-v3.0',
                    'top_n': 5,
                    'rerank-english-v3': {'0': {'model': 'rerank-english-v3.0'}},
                },
            }
        ],
    }
    problems = _config_problems('split', split)
    assert any('unknown config key "rerank-english-v3"' in problem for problem in problems), problems
    whole = {
        **split,
        'components': [{**split['components'][0], 'config': {'profile': 'rerank-english-v3.0', 'top_n': 5}}],
    }
    assert _config_problems('whole', whole) == []


def test_every_rewritten_component_resolves_to_what_it_ran_with():
    """The rewrite kept each node's meaning: its config resolves to every value the old file ran with."""
    problems = []
    for case in json.loads(RAN.read_text(encoding='utf-8'))['cases']:
        components = {c.get('id'): c for c in _components(case['file'])}
        component = components.get(case['id'])
        if component is None:
            problems.append(f'{case["file"]} {case["id"]}: the component is gone')
            continue
        if component.get('provider') != case['provider']:
            problems.append(
                f'{case["file"]} {case["id"]}: provider {component.get("provider")!r}, not {case["provider"]!r}'
            )
            continue
        view = resolveConfig(node_schema(case['provider']), IJson.toDict(component.get('config') or {}))
        now = dict(view.to_dict())
        for key, value in case['ran'].items():
            if now.get(key) != value:
                problems.append(f'{case["file"]} {case["id"]} {key}: ran with {value!r}, resolves to {now.get(key)!r}')
        for key, change in (case.get('equivalent') or {}).items():
            if now.get(key) != change['now']:
                problems.append(
                    f'{case["file"]} {case["id"]} {key}: resolves to {now.get(key)!r}, not {change["now"]!r}'
                )
    assert problems == []


def test_the_shipped_set_is_the_one_the_stamp_covers():
    """Every place a pipeline ships is scanned: the files, and the docs' whole-pipeline examples."""
    files = _bundled()
    assert any(path.startswith('apps/') for path in files)
    assert any(path.startswith('packages/client-mcp/') for path in files)
    assert len(_doc_pipelines()) >= 10


def _qdrant_pipeline(config: Dict[str, Any]) -> Dict[str, Any]:
    """A webhook -> Qdrant pipeline, the store configured with ``config``."""
    return {
        'schema': 2,
        'project_id': 'scopeGuard',
        'source': 'hook',
        'components': [
            {'id': 'hook', 'provider': 'webhook', 'config': {}},
            {'id': 'store_1', 'provider': 'qdrant', 'config': config, 'input': [{'lane': 'documents', 'from': 'hook'}]},
        ],
    }


def _postgres_pipeline(config: Dict[str, Any]) -> Dict[str, Any]:
    """A webhook -> PostgreSQL pipeline, the database node configured with ``config``."""
    return {
        'schema': 2,
        'project_id': 'scopeGuard',
        'source': 'hook',
        'components': [
            {'id': 'hook', 'provider': 'webhook', 'config': {}},
            {
                'id': 'db_1',
                'provider': 'db_postgres',
                'config': config,
                'input': [{'lane': 'questions', 'from': 'hook'}],
            },
        ],
    }


def test_a_scope_field_holding_a_placeholder_is_refused():
    """A scope field holding a placeholder never passes: the placeholder rule names the node and the field."""
    errors = validate_placeholders(_postgres_pipeline({'database': '${ROCKETRIDE_DATABASE}'}))

    assert errors == [
        {
            'id': 'db_1',
            'message': ENV_PLACEHOLDER_REFUSED.format(where='db_1: config.database', name='ROCKETRIDE_DATABASE'),
        }
    ]


def test_a_per_call_collection_holding_a_placeholder_is_refused_too():
    """Qdrant's collection is a per-call scope, which takes no part in the grant; a placeholder in it is refused all the same."""
    errors = validate_placeholders(_qdrant_pipeline({'collection': '${ROCKETRIDE_COLLECTION}'}))

    assert errors == [
        {
            'id': 'store_1',
            'message': ENV_PLACEHOLDER_REFUSED.format(where='store_1: config.collection', name='ROCKETRIDE_COLLECTION'),
        }
    ]


@pytest.mark.parametrize('relpath', [path for path in _bundled() if path.startswith('apps/')])
def test_no_app_pipe_holds_a_placeholder(relpath):
    """An app starts its own pipe as written, so it holds no ``${...}``: its servers and keys are connections."""
    assert validate_placeholders(_pipeline(relpath)) == []


@pytest.mark.parametrize('relpath', [path for path in _bundled() if path.endswith('.pipe')])
def test_no_shipped_pipe_has_a_placeholder_anywhere_in_a_qdrant_config(relpath):
    """The text itself: a Qdrant node's config holds no ``${...}`` at all; its collection is written in, its server is a connection."""
    for component in _components(relpath):
        if component.get('provider') == 'qdrant':
            assert '${' not in json.dumps(component.get('config') or {})
