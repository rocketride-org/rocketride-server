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

"""``@tool_function(console_only=True)`` marks the descriptor; the node still lists and runs the tool.

The flag only adds ``console_only: True`` to the ``tool.query`` descriptor. The
agent host reads it and hides the tool from agents; the node's own
``tool.query``/``tool.invoke`` is unchanged (DAP clients reach ``tool.invoke``).
"""

from types import SimpleNamespace

import pytest
from rocketlib import APERR, IInstanceBase, tool_function


class _Node(IInstanceBase):
    def __init__(self):
        self.IGlobal = SimpleNamespace()

    @tool_function(input_schema={'type': 'object'}, description='Agent tool.')
    def ask(self, args):
        return {'tool': 'ask'}

    @tool_function(input_schema={'type': 'object'}, description='Explorer tool.', console_only=True)
    def browse(self, args):
        return {'tool': 'browse'}


def _query() -> dict:
    param = {'tools': []}
    with pytest.raises(APERR):
        _Node()._dispatch_tool(param, 'tool.query')
    return {d['name']: d for d in param['tools']}


def test_tool_query_lists_the_console_only_tool_with_the_flag():
    assert _query()['browse']['console_only'] is True


def test_a_tool_without_the_flag_has_an_unchanged_descriptor():
    assert _query()['ask'] == {'name': 'ask', 'description': 'Agent tool.', 'inputSchema': {'type': 'object'}}


def test_tool_invoke_still_runs_the_console_only_tool():
    param = {'tool_name': 'browse', 'input': {}}

    _Node()._dispatch_tool(param, 'tool.invoke')

    assert param['output'] == {'tool': 'browse'}
