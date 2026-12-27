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
The login a node takes from a database connection with two logins, and the refusal of a write it may not make.

The PostgreSQL, MySQL and MariaDB connections hold a main user and, optionally, a read-only user, and say whether
nodes may write (``mayWrite``). Reads use the read-only login when one is given and the main login otherwise; writes
use the main login and need ``mayWrite``. The server hands a node the main login (``user``, ``password``) when the
connection may write or holds no read-only user, and the read-only login (``readUser``, ``readPassword``) and
``mayWrite`` always. A node refuses every write of its own on a connection that may not write, before anything is
sent: the database's own refusal would name no connection, and with no read-only user the main login could write.
"""

from typing import Any, NamedTuple, Optional

from rocketlib.credentials import NOT_ALLOWED, CredentialRefused

__all__ = ['Login', 'login_of', 'read_login_of', 'write_refused']


class Login(NamedTuple):
    """The user and password a node logs in with, and whether they may write."""

    user: str
    password: str
    may_write: bool


def login_of(connection: Any) -> Login:
    """
    The login a node uses on its connection: the main login when the connection may write, else the read-only one, else the main one to read with.

    Args:
        connection: The node's connection (the ``Credential`` its IGlobal fetched).

    Returns:
        The login; ``may_write`` is true only for the main login of a connection whose ``mayWrite`` is true.

    Raises:
        CredentialRefused: The connection hands no login (code ``not_allowed``).
    """
    fields = connection.fields
    if fields.get('user') and fields.get('mayWrite') is True:
        return Login(str(fields['user']), str(fields.get('password') or ''), True)
    if fields.get('readUser'):
        return Login(str(fields['readUser']), str(fields.get('readPassword') or ''), False)
    if fields.get('user'):
        return Login(str(fields['user']), str(fields.get('password') or ''), False)
    raise CredentialRefused(
        f'{connection.name} has no login this node may use: it holds no user',
        NOT_ALLOWED,
    )


def read_login_of(connection: Any) -> Optional[Login]:
    """
    The read-only login a node reads with beside its write login: None when the connection gives no read-only user.

    Args:
        connection: The node's connection.

    Returns:
        The read-only login, ``may_write`` false; None when there is none.
    """
    fields = connection.fields
    if not fields.get('readUser'):
        return None
    return Login(str(fields['readUser']), str(fields.get('readPassword') or ''), False)


def write_refused(connection: Any) -> CredentialRefused:
    """
    The refusal of a write on a connection that handed the node no write login.

    Args:
        connection: The node's connection.

    Returns:
        The refusal, code ``not_allowed``, to raise before anything is sent.
    """
    return CredentialRefused(
        f'{connection.name} does not allow writing: turn on May write on the connection', NOT_ALLOWED
    )
