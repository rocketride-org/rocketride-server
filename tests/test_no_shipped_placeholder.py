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
No shipped pipeline, and no recorded value of one, holds a ``${...}`` placeholder.

Nothing fills a placeholder: a ``${...}`` reaches the node as the text itself. A shipped pipeline that held one
would hand that text to its node for everyone who opens it, so each value is written in the node's setting, or
comes from the node's connection. The contract fixture that records what each shipped pipeline runs with follows the files.
"""

import json
import subprocess
from pathlib import Path
from typing import Any, Iterator, List

ROOT = Path(__file__).resolve().parents[1]

#: The fixture recording what each rewritten component of a shipped pipeline runs with
RAN = ROOT / 'testdata' / 'contracts' / 'shipped_pipelines_ran.json'


def _tracked(pattern: str) -> List[Path]:
    """The tracked files matching ``pattern``, as paths under the repository root."""
    listed = subprocess.run(
        ['git', '-C', str(ROOT), 'ls-files', '--', pattern], capture_output=True, text=True, check=True
    ).stdout
    return [ROOT / line for line in listed.splitlines() if line]


def _values(node: Any) -> Iterator[str]:
    """Every string value in a parsed JSON document (keys aside)."""
    if isinstance(node, dict):
        for value in node.values():
            yield from _values(value)
    elif isinstance(node, list):
        for value in node:
            yield from _values(value)
    elif isinstance(node, str):
        yield node


def test_no_shipped_pipeline_holds_a_placeholder():
    pipes = _tracked('*.pipe')
    assert pipes, 'no shipped pipeline was found'
    found = [
        f'{path.relative_to(ROOT).as_posix()}:{number}'
        for path in pipes
        for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1)
        if '${' in line
    ]
    assert found == [], 'a shipped pipeline holds a placeholder: ' + ', '.join(found)


def test_the_recorded_values_of_the_shipped_pipelines_hold_no_placeholder():
    data = json.loads(RAN.read_text(encoding='utf-8'))
    found = [
        f'{case["file"]} {case["id"]}: {value}'
        for case in data['cases']
        for value in _values({key: item for key, item in case.items() if key != 'comment'})
        if '${' in value
    ]
    assert found == [], 'a recorded value holds a placeholder: ' + '; '.join(found)
