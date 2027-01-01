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

"""Shared isolation for the shell module tests."""

import asyncio

import pytest

#: How long a crawler request of a test waits for its snapshot and its data: a catcher for a read that never
#: ends, never a measure of speed. Half of pytest's own limit on a test (pyproject.toml), so it ends first
_HANG_GUARD_SECONDS = 300.0


@pytest.fixture(autouse=True)
def _public_pages_state(monkeypatch):
    """Every test starts on a fresh page map and an empty store.

    The fresh ``PageMap`` holds the legacy aggregate, runs no rebuild and has
    its own rebuild lock (a lock binds to the event loop that first waits on
    it). ``_built_at = inf`` keeps the refresh backstop from scheduling a
    rebuild against the real account singleton. No web server is wired, so no
    live route check is installed. The render caches start empty and are
    dropped on every swap and data-source invalidation, as after startup;
    swap and data-source listeners a test adds are dropped with the page map.
    The artifact store is the hostile fixture's in-memory ``FILES`` (empty
    unless a test seeds it), so unit tests never touch a real store. The
    render, snapshot and feed caches, the unusable-snapshot memory, the
    storage-warning and storage-failure memories and the snapshot reads in
    flight start empty, with their production budgets, and the store read
    slots start free.

    The two real-time waits of a crawler request, for the snapshot and for the
    bound data, are ``_HANG_GUARD_SECONDS`` instead of the product's 5 seconds:
    a test's reads are in memory, so 5 seconds measured only the machine, and
    a stalled runner turned a rendered snapshot into the shell document. A
    test of a wait that runs out sets its own.
    """
    import ai.modules.shell.data_sources as ds
    import ai.modules.shell.pages as pages
    import ai.modules.shell.public_pages as pp

    from .hostile_fixtures import FILES, file_info, read_file

    fresh = pp.PageMap()
    fresh._built_at = float('inf')
    monkeypatch.setattr(pp, 'page_map', fresh)
    monkeypatch.setattr(pages, '_web_server', None)
    monkeypatch.setattr(
        pages, '_render_cache', pages._FifoCache(pages._RENDER_CACHE_MAX_BYTES, pages._RENDER_CACHE_MAX)
    )
    monkeypatch.setattr(pages, '_snapshot_cache', pages._FifoCache(pages._SNAPSHOT_CACHE_MAX_BYTES))
    monkeypatch.setattr(pages, '_atom_cache', {})
    monkeypatch.setattr(
        pages, '_unusable_snapshots', pages._FifoCache(pages._UNUSABLE_SNAPSHOTS_MAX, pages._UNUSABLE_SNAPSHOTS_MAX)
    )
    monkeypatch.setattr(
        pages, '_storage_warned', pages._FifoCache(pages._STORAGE_WARNED_MAX, pages._STORAGE_WARNED_MAX)
    )
    monkeypatch.setattr(
        pages, '_storage_failures', pages._FifoCache(pages._STORAGE_FAILURES_MAX, pages._STORAGE_FAILURES_MAX)
    )
    monkeypatch.setattr(pages, '_snapshot_reads', {})
    monkeypatch.setattr(pages, '_SNAPSHOT_READ_SECONDS', _HANG_GUARD_SECONDS)
    monkeypatch.setattr(pages, '_DATA_SECONDS', _HANG_GUARD_SECONDS)
    # A semaphore binds to the event loop it first waits on; TestClient runs each request on a fresh one.
    monkeypatch.setattr(pages, '_snapshot_read_slots', asyncio.Semaphore(pages._SNAPSHOT_READ_SLOTS))
    monkeypatch.setattr(pages, '_documents', {})
    monkeypatch.setattr(ds, '_listeners', [])
    # As register_public_pages installs them.
    pp.on_swap(pages._clear_rendered)
    ds.on_invalidate(pages._drop_rendered_for)
    FILES.clear()
    monkeypatch.setattr(pp, 'read_artifact_file', read_file)
    monkeypatch.setattr(pp, 'artifact_file_info', file_info)
