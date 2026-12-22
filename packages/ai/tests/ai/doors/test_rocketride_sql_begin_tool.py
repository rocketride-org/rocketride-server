# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
rocketride_sql's begin tool names the transaction modes and says what they do.

It reads the node itself, so it travels with the node's move onto the doors; the modes' own cases are
test_transaction_modes.py's.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai.common.database.db_instance_base import DatabaseInstanceBase


def test_rocketride_sqls_begin_tool_names_the_modes_and_says_what_they_do():
    node = pytest.importorskip('nodes.rocketride_sql.IInstance', reason='the nodes tree is not on the path')
    meta = node.IInstance.begin.__tool_meta__
    assert set(meta['input_schema']['properties']) == {'isolation', 'readOnly', 'deferrable'}
    assert meta['output_schema'] == DatabaseInstanceBase.begin.__tool_meta__['output_schema']
    describing = SimpleNamespace(
        _hasTransactions=lambda: True, _beginTakesModes=lambda: True, _db_display_name=lambda: 'RocketRide SQL'
    )
    words = meta['description'](describing)
    assert 'Name isolation (read committed, repeatable read, serializable)' in words and '40001' in words
    describing._beginTakesModes = lambda: False
    assert 'isolation' not in meta['description'](describing)
