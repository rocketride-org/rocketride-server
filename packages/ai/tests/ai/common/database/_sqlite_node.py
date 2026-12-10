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

"""A node instance over a real SQLite engine, with the fields ``beginGlobal`` sets filled in by hand."""

from __future__ import annotations

import threading

from ai.common.database.db_global_base import DatabaseGlobalBase
from ai.common.database.db_instance_base import DatabaseInstanceBase


class SqliteNodeGlobal(DatabaseGlobalBase):
    def _connection_params(self, config):
        return dict(config)

    def _build_connection_url(self, params):
        return 'sqlite:///:memory:'


class SqliteNodeInstance(DatabaseInstanceBase):
    def _db_display_name(self):
        return 'TestDB'

    def _db_dialect(self):
        return 'testdb'


def make_instance(engine):
    """Build an instance over the given engine, with the fields beginGlobal sets filled in by hand."""
    iglobal = SqliteNodeGlobal.__new__(SqliteNodeGlobal)
    iglobal.engine = engine
    iglobal.schema = {}
    iglobal.db_schema = {}
    iglobal.database = 'main'
    iglobal.allow_execute = True
    iglobal.max_execute_rows = 1000
    # beginGlobal gives every node its own reflection lock; the per-node lock test depends on it
    iglobal.reflect_lock = threading.Lock()

    inst = SqliteNodeInstance.__new__(SqliteNodeInstance)
    inst.IGlobal = iglobal
    return inst


def second_pipe(inst):
    """Return another pipe's instance on the same IGlobal: its own connection, the shared lock and map."""
    other = SqliteNodeInstance.__new__(SqliteNodeInstance)
    other.IGlobal = inst.IGlobal
    return other


def reflected_map(iglobal):
    """The configured table's column map as a reflection builds it, without publishing it."""
    with iglobal.engine.connect() as conn:
        return {name: (col_type, '') for name, col_type in iglobal._getTableSchema(conn, iglobal.table, publish=False)}
