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

"""
PostgreSQL vector store save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), then the table's name. The node holds no address,
user or password: its service declares a ``postgres`` credential. A save has
no connection to open (a connection is tested from the Agent Connections
screens), so nothing is probed then; when the validator does run with the
node's connection bound to ``self.server``, it probes through the egress
proxy's login lane: connect with a short timeout, ``SELECT 1`` and a pgvector
type check. psycopg2 is imported inside the probe so this module stays
import-light.
"""

import os
import re
from typing import Any, Mapping

from rocketlib import IValidatorBase, warning

# Valid unquoted PostgreSQL identifier: letter/underscore start, alphanumeric/underscore body, max 63 chars
VALID_TABLE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,62}$')


def check_table(config: Mapping) -> bool:
    """
    Check the table's (collection's) name as the node uses it: a safe unquoted identifier.

    Reports a problem with ``warning()`` and never raises: the user is still
    editing the node.

    Args:
        config: The resolved node config (``collection``).

    Returns:
        Whether the name is usable.
    """
    table = (config['collection'] or '').strip()
    if VALID_TABLE.fullmatch(table):
        return True
    warning(
        'Table name must be <=63 chars; start with letter/underscore; only letters, digits, underscore; '
        'no spaces or special characters (- . / \\ \' " ` ( ) [ ] { } , ; : * + = | & # @ % ^ ! ? ~ $)'
    )
    return False


def probe_connection(config: Mapping, server: Any) -> None:
    """
    Probe the node's connection with fast, read-only checks, through the egress proxy's login lane.

    - Connect with a short timeout; run SELECT 1
    - Verify pgvector availability via a ``NULL::vector`` cast
    - Surface raw provider errors without truncation

    Reports problems with ``warning()`` and never raises: the user is still
    editing the node.

    Args:
        config: The resolved node config (``database``).
        server: The node's ``self.server``, bound to its connection.
    """
    try:
        from depends import depends  # type: ignore

        depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

        import psycopg2  # type: ignore

        conn = None
        try:
            # Connect quickly on the login lane; surface login/database errors
            conn = server.db_connect(psycopg2.connect, (config['database'] or '').strip(), connect_timeout=3)
            with conn.cursor() as cur:
                cur.execute('SELECT 1')
                # Explicit type check - surfaces the provider error if pgvector is not installed
                cur.execute('SELECT NULL::vector')
                cur.fetchone()
        finally:
            try:
                if conn is not None:
                    conn.close()
            except Exception:
                pass
    except Exception as e:
        warning(_format_error(e))


def _format_error(e: Exception) -> str:
    """Concise error string for psycopg2 exceptions.

    psycopg2 errors carry SQL fragment + caret context on subsequent lines
    that are noisy in an LLM transcript, so we keep only the first line of
    the message. Anything else (including the case where ``psycopg2`` is
    not installed) falls back to ``str(e).strip()``.
    """
    try:
        from psycopg2 import OperationalError, ProgrammingError  # type: ignore
        import socket

        if isinstance(e, (OperationalError, ProgrammingError, socket.timeout)):
            msg = str(e).strip()
            return msg.splitlines()[0] if msg else msg
    except Exception:
        pass
    return str(e).strip()


class IValidator(IValidatorBase):
    """Schema check through the resolver, the table's name, then the connection's probe when one is bound."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config and, unless ``syntaxOnly``, probe the node's connection when it has one.

        Args:
            syntaxOnly (bool): True checks the shape only; no network.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        # Step 1: the stored values, parameters included: a save-time check
        # reads what the form holds (the collection a call may override is one of them)
        config = self._resolved()
        if syntaxOnly or not check_table(config):
            return

        # Step 2: a save names no connection, so there is nothing to probe; a
        # validator run with the node's connection probes through the login lane
        if self.server.account is not None:
            probe_connection(config, self.server)
