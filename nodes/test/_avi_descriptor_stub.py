# =============================================================================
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
One stand-in for ``ai.common.avi.descriptor``, built from the real module's own names.

WHY THIS EXISTS. A node loaded against stubbed platform modules cannot import that module
for real: ``ai.common.avi``'s package ``__init__`` pulls its frame extractor, which pulls
rocketlib's own names. So several test files install a stand-in for it — and a hand-written
stand-in drifts the moment the real module grows. When it does, every case in the file dies
at IMPORT time on ``cannot import name X``, which says nothing about the node under test.

That happened twice in one change: ``tool_masky``'s stub, then
``test_vision_frame_failures.py``, 36 cases, both on a function the nodes had started
importing. The second one reached a merged tip. Adding the name to each stand-in by hand
fixes today and leaves tomorrow exactly as fragile, so the stand-in is built HERE instead,
from the real module's public functions read out of its source — not imported, parsed. A
name added to the real module appears in every stand-in with no edit anywhere.

WHAT A STUBBED FUNCTION DOES. Nothing a test should rely on. Each default returns the
emptiest thing of the right shape, so a node that calls it gets something usable rather
than a ``MagicMock`` that silently passes an assertion later:

- anything that builds a payload -> ``b''`` (an empty BEGIN, which a receiver reads as a
  stream that came with no description);
- ``forward_enriched_*`` -> a no-op;
- ``next_stream_index`` / ``index_after_forwarded`` -> ``0``;
- everything else -> ``None``.

A test that cares about any of these passes its own: ``avi_descriptor_stub(
forward_enriched_image=recorder)``. That is the only thing a test file should have to say.
"""

from __future__ import annotations

import ast
import types
from pathlib import Path
from typing import Any, Callable, Dict, List

#: nodes/test -> the repository root -> the real module's source
_DESCRIPTOR = (
    Path(__file__).resolve().parents[2] / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'avi' / 'descriptor.py'
)

#: What a stubbed function answers, by the shape its name declares. Read the module
#: docstring before changing one of these: a default that is not of the right shape turns
#: an import-time failure into a wrong answer three asserts later.
_EMPTY_BY_SHAPE: Dict[str, Any] = {
    'payload': b'',
    'index': 0,
}


def public_names() -> List[str]:
    """
    Every public function the real descriptor module defines, read from its source.

    Parsed rather than imported, because the environments that need a stand-in are exactly
    the ones where importing it fails.

    Returns:
        List[str]: The function names, in the order the module defines them.

    Raises:
        AssertionError: If the real module is not where this file expects it, which would
            otherwise produce an empty stand-in that fails far from its cause.
    """
    assert _DESCRIPTOR.is_file(), f'the real descriptor module is not at {_DESCRIPTOR}'
    tree = ast.parse(_DESCRIPTOR.read_text(encoding='utf-8'), filename=str(_DESCRIPTOR))
    return [
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith('_')
    ]


def _default_for(name: str) -> Callable:
    """
    The stub a name gets when the test does not provide one.

    Args:
        name (str): The function's name in the real module.

    Returns:
        Callable: A callable answering the emptiest value of that name's shape.
    """
    if name.endswith('_payload') and not name.startswith('description_from'):
        answer = _EMPTY_BY_SHAPE['payload']
    elif name in ('next_stream_index', 'index_after_forwarded'):
        answer = _EMPTY_BY_SHAPE['index']
    else:
        answer = None

    def stub(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 - it stands in for anything
        return answer

    stub.__name__ = f'stub_{name}'
    return stub


def avi_descriptor_stub(**given: Any) -> types.SimpleNamespace:
    """
    A stand-in for ``ai.common.avi.descriptor`` carrying every public name it defines.

    Args:
        **given: The names this test wants to control, each replacing the default stub.

    Returns:
        types.SimpleNamespace: The stand-in, to put in ``sys.modules`` under
        ``'ai.common.avi.descriptor'``.

    Raises:
        AssertionError: If a name is given that the real module does not define — a
            stand-in promising something the product does not have is worse than a missing
            one, because nothing will ever fail on it.
    """
    names = public_names()
    unknown = sorted(set(given) - set(names))
    assert not unknown, f'the real module defines no {unknown}: a stand-in cannot promise what it does not have'
    return types.SimpleNamespace(**{name: given.get(name, _default_for(name)) for name in names})
