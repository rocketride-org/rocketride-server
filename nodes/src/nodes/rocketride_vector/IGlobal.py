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

# ------------------------------------------------------------------------------
# This class controls the data shared between all threads for the task.
#
# It holds configuration only. The store is the instance's: each
# IInstance builds one Store on its own vector door (self.vector, scoped by the
# config's scope word), because one IGlobal serves every caller of a pipeline
# configuration and a door names the binding it serves. Nothing here opens,
# caches or connects: the server holds the database and its credential.
#
# The table is a managed database, so the whole tool surface is opt-in through
# the expose_tools setting (off by default), and the write tools (upsert,
# delete, soft_delete, restore, purge) also need the allow_write setting (off by
# default). Both are the node's configuration, read here once, so no call can
# turn them on. The data lanes are always available.
# ------------------------------------------------------------------------------
from rocketlib import IGlobalBase

from ai.common.door_scope_words import scope_problem

from .IValidator import table_problem


class IGlobal(IGlobalBase):
    """The node's configuration: the tool switches, read once; no store, no connection."""

    # The label tool messages carry, when a call sets no serverName.
    serverName: str = 'rrvector'

    #: The table every call reads and writes, trimmed (the node's Table setting, never a call's)
    collection: str = ''

    #: Whether the node offers its tool functions at all (the node's setting). Read by
    #: IInstance when the engine lists or dispatches tools; off unless the config turns
    #: it on, because objdir and get together return the whole table of the managed
    #: database to any caller of the pipeline's tool path.
    expose_tools: bool = False

    #: Whether the write tools (upsert, delete, soft_delete, restore, purge) may change the
    #: table (the node's setting). Read by IInstance before a write tool runs; off
    #: unless the config turns it on.
    allow_write: bool = False

    #: Whether the documents lane may write (read by StoreInstanceBase): always, since the node writes through
    #: its door and takes no connection
    may_write: bool = True

    def beginGlobal(self) -> None:
        """
        Refuse a scope that is not one of the resolver's words, read and check the table, and read the two tool switches.

        The scope is configuration, never a parameter (C3), so it is checked
        once here. A value from before the doors (``org``, ``team``, ``user``)
        is refused like any other: nothing rewrites a stored value, and the
        sentence names every form the setting takes instead.

        Raises:
            ValueError: The configured scope is not a scope word, or the
                configured table is absent, blank or not a valid table name.
        """
        config = self.config
        problem = scope_problem(config['scope'])
        if problem is not None:
            raise ValueError(problem)

        # The table is the node's setting, not a param: a call cannot reach another table in the
        # scope's database. It is interpolated into the server's DDL, so an absent, None, blank or
        # invalid name fails the start; the message names the setting and the rule, never the value
        collection = config.get('collection')
        problem = table_problem(collection)
        if problem is not None:
            raise ValueError(f'rocketride_vector: the Table setting is not a valid table name. {problem}')
        self.collection = collection.strip()

        # The tool switches are the node's settings, not params: a call cannot open the
        # table to tools or turn writes on. Each is on only when it reads exactly true; a
        # switch the stored config leaves absent or None reads as its schema default, off
        self.expose_tools = config.get('expose_tools') is True
        self.allow_write = config.get('allow_write') is True
