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
Tests for ai.egress.login.postgres: the Postgres terminator, over real sockets.

The unit tests run the terminator against a fake lane (a LoginLane whose
engine and authorize answers are the test's, its open, track and close_engine
the real ones) and an in-test fake Postgres server that speaks trust,
cleartext, MD5 and SCRAM-SHA-256 (its server side written here), TLS when
asked, and echoes raw bytes once a session is ready.

The real tests drive psycopg2 through the terminator to a real Postgres. They
run only when RR_TEST_PG_LOGIN_DSN names an admin connection to a disposable
server (the rr-age container: postgresql://postgres:<password>@127.0.0.1:5455/postgres);
they create and drop their own database and roles and touch nothing else.
"""

from __future__ import annotations


from ai.egress.login.postgres import (
    LOGIN_FAILED,
    LOGIN_FAILED_BY_SQLSTATE,
    login_failed_text,
)

UPSTREAM_USER = 'realuser_writer'


# =============================================================================
# THE DATABASE'S REFUSALS
# =============================================================================


def test_a_login_refusal_names_its_cause_by_sqlstate_and_nothing_the_database_said():
    # R121 A3: a fixed text per SQLSTATE that says why (D6: never the real user or the database's names)
    assert login_failed_text('28P01') == "the database refused the connection's password for its user"
    assert 'pg_hba.conf' in login_failed_text('28000')
    assert login_failed_text('3D000') == 'the database the node names does not exist on the server'
    assert 'too many connections' in login_failed_text('53300')
    # Any other code, and the stand-in for one that was not usable, is the general refusal
    for code in ('XX000', '08006', ''):
        assert login_failed_text(code) == LOGIN_FAILED
    # A fixed text quotes nothing
    for text in LOGIN_FAILED_BY_SQLSTATE.values():
        assert '"' not in text and UPSTREAM_USER not in text


# =============================================================================
# REAL: psycopg2 THROUGH THE TERMINATOR TO A REAL POSTGRES (opt-in)
# =============================================================================
