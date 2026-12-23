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
# This class controls the data for each thread of the task.
#
# The lane handlers (questions, documents, render) and the agent tools (search,
# objdir, list_documents, get, stats, and the write tools behind allow_write)
# come from the shared store base. What is this node's own is where the store
# comes from: one Store per instance, on the instance's vector door scoped by
# the config's scope word, built on first use from this call's settings (the
# score, similarity and HNSW values are per-call parameters). The table and
# the two tool switches are the control's configuration (self.IGlobal), never
# a call's.
# ------------------------------------------------------------------------------
from typing import Optional

from ai.common.store import StoreInstanceBase
from ai.common.door_scope_words import door_scope_word
from ai.common.open_tool import announce_open_tool

from .IGlobal import IGlobal


class IInstance(StoreInstanceBase):
    """The store base's lanes and tools, over a Store on this instance's own vector door."""

    IGlobal: IGlobal

    # The instance's Store, built by _store() on first use. An instance serves
    # one binding and its settings are fixed for that binding, so one Store
    # serves every lane call and tool call of it.
    _rrvector_store: Optional[object] = None

    def beginInstance(self) -> None:
        """
        Announce Vector Explorer as this node's front end, once per control, while its tools are on.

        The app reaches the table through the tools alone, so with them off the button would only open an error.
        """
        if self._vectordb_expose_tools():
            announce_open_tool(self.IGlobal, 'rocketride.vector')

    def _vectordb_expose_tools(self) -> bool:
        """
        Whether this node offers its tool functions: the control's Expose as tools setting.

        The store base reads the switch from the call's settings; this node's is
        configuration, read once by the control, so a call cannot open the
        managed table to tools.

        Returns:
            True only when the node's config turned the switch on.
        """
        return self.IGlobal.expose_tools is True

    def _vectordb_allow_write(self) -> bool:
        """
        Whether the write tools may change the table: the control's Allow writes through tools setting.

        Configuration, read once by the control, like ``_vectordb_expose_tools``:
        a call cannot turn writes on.

        Returns:
            True only when the node's config turned the switch on.
        """
        return self.IGlobal.allow_write is True

    def _require_store_open(self) -> None:
        """
        Nothing to check: the store is this instance's, not a cache on the IGlobal.

        The base asks before rendering every object; a door that cannot be
        reached says so on its first call instead.
        """

    def _store(self):
        """
        Return this instance's Store, building it on first use on ``self.vector.scope(<config scope>)``.

        The scope is the config's word (C3: config, never a parameter); the
        door resolves it on the server for this binding. Built lazily, so a
        binding that never touches the store never opens a door.

        Returns:
            Store: The node's DocumentStoreBase over the vector door.

        Raises:
            ValueError: The control holds no valid table (it never started), or
                the call's similarity metric is invalid.
            DoorError: The scope word is refused before anything is sent.
        """
        store = self._rrvector_store
        if store is None:
            # Imported here, as the IGlobal hook used to: the validator path never loads the driver
            from .rocketride_vector import Store

            settings = self.settings
            # The table is the control's, never the call's settings
            # An empty scope is read as @org (door_scope_word), as the setting says: never the caller's own database
            store = Store(
                self.vector.scope(door_scope_word(settings['scope'])),
                {**settings, 'collection': self.IGlobal.collection},
            )
            self._rrvector_store = store
        return store
