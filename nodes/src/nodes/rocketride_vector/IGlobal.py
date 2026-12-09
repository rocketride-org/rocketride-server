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
# It holds configuration only (R7 C7). The store is the instance's: each
# IInstance builds one Store on its own vector door (self.vector, scoped by the
# config's scope word), because one IGlobal serves every caller of a pipeline
# configuration and a door names the binding it serves. Nothing here opens,
# caches or connects: the server holds the database and its credential.
#
# The table is a managed database, so the whole tool surface is opt-in through
# the expose_tools setting (off by default), and the write tools (upsert,
# delete, soft_delete, restore) also need the allow_write setting (off by
# default). The data lanes are always available.
# ------------------------------------------------------------------------------
from rocketlib import IGlobalBase

from ai.common.door_scope_words import scope_problem


class IGlobal(IGlobalBase):
    """The node's configuration defaults, read by the tool mixin; no store, no connection."""

    # The label tool messages carry, when a call sets no serverName.
    serverName: str = 'rrvector'

    # Read by VectorStoreToolMixin when the engine lists or dispatches tools.
    # A call's expose_tools setting decides; this class default
    # keeps the tool surface off when nothing is configured, because objdir
    # and get together return the whole table of the managed database
    # to any caller of the pipeline's tool path.
    expose_tools: bool = False

    # Read by VectorStoreToolMixin before a write tool runs. A call's
    # allow_write setting decides; this class default keeps writes off
    # when nothing is configured.
    allow_write: bool = False

    def beginGlobal(self) -> None:
        """
        Refuse a scope that is not one of the resolver's words, before any call reaches the door.

        The scope is configuration, never a parameter (C3), so it is checked
        once here. A value from before the doors (``org``, ``team``, ``user``)
        is refused like any other: nothing rewrites a stored value, and the
        sentence names every form the setting takes instead.

        Raises:
            ValueError: The configured scope is not a scope word.
        """
        problem = scope_problem(self.config['scope'])
        if problem is not None:
            raise ValueError(problem)
