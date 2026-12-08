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
The doors' audit tests run one at a time under xdist: every test here is in the ``doors-live-shared`` group.

The live audit tests share one PostgreSQL tenant, and several count what is open across all of it (backends idle in
a transaction, the open-transaction cap). One running beside another sees the other's handles and fails. A test with
no xdist group is put in this group; under ``--dist loadgroup`` the whole group runs on one worker, in turn. The
modules that name a group name this one too (xdist joins every group a test carries into one name).
"""

from __future__ import annotations

import pytest

#: The one group every audit test runs in.
AUDIT_GROUP = 'doors-live-shared'


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    """Put every audit test that names no xdist group into the audit group, before xdist reads the groups."""
    for item in items:
        if item.get_closest_marker('xdist_group') is None and '/audit/' in item.nodeid.replace('\\', '/'):
            item.add_marker(pytest.mark.xdist_group(AUDIT_GROUP))
