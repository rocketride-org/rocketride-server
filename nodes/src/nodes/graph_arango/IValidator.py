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
ArangoDB save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), and nothing else. A save runs on the server's
event loop, so nothing here calls ArangoDB: a wrong password,
unreachable host or bad database name is reported when the node starts
(``IGlobal.beginGlobal``, which opens the database with ``verify=True``).

``open_database`` stays here, import-light, because ``IGlobal`` opens the
database through it.
"""

from typing import Any, Mapping

from rocketlib import IValidatorBase


def open_database(client: Any, login: Mapping, *, verify: bool = False) -> Any:
    """Open a database handle with the login the node's ArangoDB connection holds.

    An ``auth_method`` of ``'token'`` signs in with the JWT user token, ``'userpass'`` with the user and password.
    ``verify=True`` pings the server and authenticates, raising ``ServerConnectionError`` on failure.

    Args:
        client: An ``arango.ArangoClient``.
        login: The node's database and the connection's login, as ``IGlobal._fetch_connection`` returns it.
        verify: Ping and authenticate now.

    Returns:
        The python-arango database handle.
    """
    database = login['database'].strip()
    if login['auth_method'] == 'token':
        return client.db(database, user_token=login['token'], verify=verify)
    return client.db(database, username=login['user'], password=login['password'], verify=verify)


class IValidator(IValidatorBase):
    """Schema check through the resolver; the node has no local check beyond it."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config's shape.

        Nothing here leaves the process: a save runs on the server's
        event loop. ``syntaxOnly`` asks for the shape check alone, which is
        all there is.

        Args:
            syntaxOnly (bool): True checks the shape only (the same check).

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        # The schema check: a config that does not fit raises ConfigError here
        self.config
