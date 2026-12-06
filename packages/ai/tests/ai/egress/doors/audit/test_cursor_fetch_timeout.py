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
Doors audit, Status's (a) of 22:00 on DA-13: a fetch longer than the default timeout, with and without a longer one.

A DA-13 run cut by "The statement ran longer than its 30 s timeout" was CPU on a
contended host. Status asked to confirm the cursor could have been continued had
the node asked for a longer timeout (the door allows 300 s). Here one fetch takes
longer than 30 s by construction (its first row waits on a count of 500M rows):
at the default timeout it is cut, in words naming the 30 s and the 300 s; opened
with ``timeout: 300``, the same fetch is answered.

Live: ``RR_TEST_PG_DSN``. One PostgreSQL core for about a minute per case.
"""

from __future__ import annotations

import os
import time

import pytest

#: Its first row waits on a count well over 30 s of one core; the rows themselves are tiny.
_SLOW = (
    'SELECT g AS n, (SELECT pg_catalog.count(*) FROM pg_catalog.generate_series(1, 500000000)) AS c '
    'FROM pg_catalog.generate_series(1, 2) AS g'
)


def _door():
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    from ai.egress.doors.database import DatabaseBackend
    from ai.egress.doors.targets import Target

    return DatabaseBackend(
        Target(key='audit:slow', kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn)
    )


@pytest.mark.slow
@pytest.mark.parametrize('timeout', [None, 300])
def test_a_fetch_longer_than_the_default_is_cut_in_words_and_answered_with_a_longer_timeout(timeout):
    """Default: cut, naming 30 s and 300 s. ``timeout: 300``: the same fetch answered after more than 30 s."""
    door = _door()
    page = None
    # On PostgreSQL the open runs the statement to its first rows (to learn its columns): the slow work, and a
    # timeout's cut, can come at the open or at the fetch, so both are timed together
    t = time.perf_counter()
    try:
        args = {'sql': _SLOW, **({'timeout': timeout} if timeout else {})}
        cursor = door.call('cursor_open', args, None)[0]['cursorId']
        page = door.call('cursor_fetch', {'cursorId': cursor, 'maxRows': 1}, None)[0]
        outcome = f'answered {page.get("rows")}'
    except Exception as exc:  # the default's cut is the expected outcome there
        outcome = f'{type(exc).__name__}: {exc}'
    finally:
        took = time.perf_counter() - t
        door.close()
    print(f'\ntimeout {timeout or "default"}: {took:.1f}s -> {outcome}')
    if timeout is None:
        assert page is None and '30 s' in outcome and '300 s' in outcome, outcome
    else:
        assert page is not None and page.get('rows'), outcome
        assert took > 30, f'the fetch took only {took:.1f}s: it does not show a fetch past the default'
