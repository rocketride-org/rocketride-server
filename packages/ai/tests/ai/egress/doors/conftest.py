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
The doors' tests that open the shared PostgreSQL tenant run one at a time under xdist, in the ``doors-live-shared`` group.

The doors' live tests share one PostgreSQL tenant (``RR_TEST_PG_DSN``, and the pooled ``RR_AUDIT_PG_*`` DSNs in
front of it), and several audit tests count what is open across all of it (backends idle in a transaction, the
open-transaction cap). One running beside another sees the other's handles and fails. Under ``--dist loadgroup`` a
group runs on one worker, in turn, so every test that opens the tenant goes in this one group, and the unit tests
(no server) stay free to spread across the workers.

A test of this folder is put in the group when any of these holds:

- it is under ``audit/`` (every audit test, live or not, as before);
- it carries the ``live_pg`` marker: the mark of a test that opens the tenant through a module helper (``_dsn()``) or
  under a module-level skip on the DSN, with no fixture to tell it by;
- it requests, itself or through another fixture, one of ``LIVE_PG_FIXTURES``: the fixtures that open the tenant
  (each skips without ``RR_TEST_PG_DSN``). A new fixture that opens the tenant is added there.

A test that already names this group keeps it. One that names another group is a collection error: xdist joins every
group name a test carries into one name, so two names would put it in a group of its own, beside the shared one.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

#: The one group every test that opens the shared tenant runs in.
LIVE_GROUP = 'doors-live-shared'

#: The fixtures, by name, that open the shared tenant: a test requesting one is live.
LIVE_PG_FIXTURES = frozenset(
    {
        'live',  # test_pg_gate_live.py
        'live_age',  # test_graph.py
        'live_cursor',  # test_shaping_corpus.py
        'live_dsn',  # test_pg_gate_service.py
        'live_graph',  # test_graph_decode_bounds.py
        'live_pg_admin',  # test_database.py
        'live_pg_backend',  # test_database.py
        'live_pg_store',  # test_vector.py
        'live_pgvector',  # test_vector.py
    }
)

#: This folder and its audit folder, as normcase'd prefixes: the hook sees every test of the run, not only these.
_DOORS = os.path.normcase(os.path.abspath(Path(__file__).parent)) + os.sep
_AUDIT = _DOORS + 'audit' + os.sep


def pytest_configure(config):
    """Register the ``live_pg`` marker (the suite runs with ``--strict-markers``)."""
    config.addinivalue_line(
        'markers', 'live_pg: the test opens the shared PostgreSQL tenant; it runs in the doors-live-shared xdist group'
    )


def _opens_the_tenant(item, path):
    """Whether the test opens the shared tenant (or is an audit test): see the module's docstring."""
    return (
        path.startswith(_AUDIT)
        or item.get_closest_marker('live_pg') is not None
        or not LIVE_PG_FIXTURES.isdisjoint(getattr(item, 'fixturenames', ()))
    )


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    """Put every doors test that opens the shared tenant into the one group, before xdist reads the groups."""
    for item in items:
        path = os.path.normcase(os.path.abspath(item.path))
        if not path.startswith(_DOORS) or not _opens_the_tenant(item, path):
            continue
        names = {
            str(mark.args[0] if mark.args else mark.kwargs.get('name', 'default'))
            for mark in item.iter_markers('xdist_group')
        }
        if not names:
            item.add_marker(pytest.mark.xdist_group(LIVE_GROUP))
        elif names != {LIVE_GROUP}:
            raise pytest.UsageError(
                f'{item.nodeid} opens the shared PostgreSQL tenant but names the xdist group(s) {sorted(names)}: '
                f'name {LIVE_GROUP!r} or none'
            )
