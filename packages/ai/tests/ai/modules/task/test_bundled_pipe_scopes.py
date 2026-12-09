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
server's test pipelines and the skills' examples) is read with the engine's
own services, as a start reads it: first converted by the converter the start
door runs (``convert_pipeline``, which ``_require_converted`` wraps: an old
profile shape is rewritten, one it cannot map is an error naming the
component), then each component whose service declares a ``credentials``
block must convert, resolve against its node's current schema and give its
scopes from literals, the way a start, a restart and a validation read them. A scope field set from the environment would be refused at every one of
them ("a scope field must be a literal"), and still is after a conversion.
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from ai.modules.task.task_convert import convert_pipeline
from ai.modules.task.task_credentials import read_scopes, service_credential

try:
    import json5
except ImportError:  # the client falls back to plain JSON the same way
    json5 = None

#: The repository root: packages/ai/tests/ai/modules/task/ is six levels below it.
REPO_ROOT = Path(__file__).resolve().parents[6]

#: Where the shipped pipelines live, as globs from the root.
PIPE_GLOBS = (
    'examples/**/*.pipe',
    'nodes/src/nodes/**/*.pipe',
    'packages/server/test/pipelines/*.json',
    'docs/**/*.pipe',
)


def _bundled() -> List[str]:
    """Every shipped pipeline file, as sorted repo-relative paths."""
    found = {path.relative_to(REPO_ROOT).as_posix() for pattern in PIPE_GLOBS for path in REPO_ROOT.glob(pattern)}
    return sorted(found)


def _pipeline(relpath: str) -> Dict[str, Any]:
    """A file's pipeline, read as ``client.use(filepath=...)`` reads it (JSON5 when available, ``pipeline`` unwrapped)."""
    with open(REPO_ROOT / relpath, encoding='utf-8') as handle:
        parsed = json5.load(handle) if json5 else json.load(handle)
    pipeline = parsed.get('pipeline', parsed) if isinstance(parsed, dict) else {}
    return pipeline if isinstance(pipeline, dict) else {}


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

    The pipeline goes through the converter the start door runs first, as a
    start sends it; then each credentialed node's converted config is read
    for its scopes, as the start reads it. A conversion error of another node
    (a removed provider, an old key of a source's) is that node's, outside
    this guard: the start refuses it for that node.

    Args:
        name: What the problems are named by (the file).
        pipeline: The pipeline as the file holds it.

    Returns:
        One line per problem: a credentialed node the conversion cannot map,
        an error naming no node, or a credentialed node whose converted config
        does not fit its schema or whose scope field is not a literal.
    """
    # Step 1: the start door's converter; an unmappable old shape is an error naming its component
    result = convert_pipeline(pipeline)
    components = [c for c in result.pipeline.get('components') or [] if isinstance(c, dict)]
    credentialed = {
        str(c.get('id')): c
        for c in components
        if isinstance(c.get('provider'), str) and service_credential(c['provider']) is not None
    }
    problems = [
        f'{name} {error.get("id", "")}: conversion: {error["message"]}'
        for error in result.errors
        if 'id' not in error or error['id'] in credentialed
    ]
    refused = {error.get('id') for error in result.errors}

    # Step 2: each credentialed node's scopes, read from its converted config
    for node_id, component in credentialed.items():
        if node_id in refused:
            continue
        provider = component['provider']
        try:
            read_scopes(service_credential(provider), provider, component.get('config') or {}, node_id)
        except Exception as error:
            problems.append(f'{name} {node_id}: {error}')
    return problems


def test_every_credentialed_node_of_a_shipped_pipeline_reads_its_scopes_from_literals():
    """Converted as a start converts it, its config fits its node's schema and each field a scope reads holds a literal."""
    problems = []
    for relpath in sorted({relpath for relpath, _ in _credentialed()}):
        problems.extend(_scope_problems(relpath, _pipeline(relpath)))
    assert problems == []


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


@pytest.mark.parametrize(
    'config',
    [
        # The current shape
        {'database': '${ROCKETRIDE_DATABASE}'},
        # An old profile shape, which the conversion rewrites and keeps the database of
        {
            'profile': 'default',
            'default': {'database': '${ROCKETRIDE_DATABASE}', 'host': 'db.example.com', 'password': 'old-password'},
        },
    ],
    ids=['current', 'old-profile'],
)
def test_a_scope_field_set_from_the_environment_is_still_refused_after_the_conversion(config):
    """The conversion never makes a scope field from the environment pass: the guard still names it."""
    problems = _scope_problems('guard', _postgres_pipeline(config))

    # The scope read refuses it, not the conversion: the converted config kept the placeholder
    assert len(problems) == 1 and problems[0].startswith('guard db_1: ')
    assert 'conversion:' not in problems[0] and 'database' in problems[0]


@pytest.mark.parametrize(
    'config',
    [
        {'collection': '${ROCKETRIDE_COLLECTION}'},
        {'profile': 'cloud', 'cloud': {'collection': '${ROCKETRIDE_COLLECTION}', 'apikey': 'old-key'}},
    ],
    ids=['current', 'old-profile'],
)
def test_a_per_call_collection_set_from_the_environment_passes_the_guard(config):
    """Qdrant's collection is a per-call scope (R121 A1): its value takes no part in the grant, so it may come from anywhere (R344)."""
    assert _scope_problems('guard', _qdrant_pipeline(config)) == []


@pytest.mark.parametrize('relpath', [path for path in _bundled() if path.endswith('.pipe')])
def test_no_shipped_pipe_has_a_placeholder_anywhere_in_a_qdrant_config(relpath):
    """The text itself: a Qdrant node's config holds no ``${...}`` at all; its collection is written in, its server is a connection."""
    for component in _components(relpath):
        if component.get('provider') == 'qdrant':
            assert '${' not in json.dumps(component.get('config') or {})
