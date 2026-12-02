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
own services: each component whose service declares a ``credentials`` block
must resolve against its node's current schema (no removed profile shape) and
give its scopes from literals, the way a start, a restart and a validation
read them. A scope field set from the environment would be refused at every
one of them ("a scope field must be a literal").
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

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


def _components(relpath: str) -> List[Dict[str, Any]]:
    """A file's components, read as ``client.use(filepath=...)`` reads it (JSON5 when available, ``pipeline`` unwrapped)."""
    with open(REPO_ROOT / relpath, encoding='utf-8') as handle:
        parsed = json5.load(handle) if json5 else json.load(handle)
    pipeline = parsed.get('pipeline', parsed) if isinstance(parsed, dict) else {}
    components = pipeline.get('components') if isinstance(pipeline, dict) else None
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


def test_every_credentialed_node_of_a_shipped_pipeline_reads_its_scopes_from_literals():
    """Its config fits its node's schema and each field a scope reads holds a literal, as a run requires."""
    problems = []
    for relpath, component in _credentialed():
        provider, node_id = component['provider'], str(component.get('id') or '')
        config = component.get('config') or {}
        try:
            read_scopes(service_credential(provider), provider, config, node_id)
        except Exception as error:
            problems.append(f'{relpath} {node_id}: {error}')
    assert problems == []


@pytest.mark.parametrize('relpath', [path for path in _bundled() if path.endswith('.pipe')])
def test_no_shipped_pipe_has_a_placeholder_anywhere_in_a_qdrant_config(relpath):
    """The text itself: a Qdrant node's config holds no ``${...}`` at all; its collection is written in, its server is a connection."""
    for component in _components(relpath):
        if component.get('provider') == 'qdrant':
            assert '${' not in json.dumps(component.get('config') or {})
