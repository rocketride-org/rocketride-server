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
The refusal of a login written into an address: a host, URL, URI or endpoint a node reaches a server at.

Client libraries turn ``https://user:password@host`` into a login of their own and sign in with it, and they quote
the address in their errors, which reach the logs. A login belongs in a connection's own user and password fields,
which are kept as secrets; an address is a plain value, shown and logged as it is. So a node refuses, when it starts,
an address that carries one.
"""

from __future__ import annotations

from urllib.parse import urlsplit

__all__ = ['refuse_login', 'refuse_url_login']

#: Where a login belongs, for a node whose connection holds a user and password
IN_THE_CONNECTION = "a login belongs in the connection's own user and password fields, never in an address"


def refuse_login(address: object, setting: str, remedy: str = IN_THE_CONNECTION) -> None:
    """
    Refuse an address that carries a login, naming the setting it came from and never the address.

    Any ``@`` in the address counts, wherever it stands. A parser reads the login as the part before the ``@`` of
    the host part, but a password holding ``/``, ``?`` or ``#`` moves that ``@`` out of the host part, and the
    address then reaches a client's error text whole. No host, URL, URI or endpoint a node reaches a database or a
    search server at holds an ``@`` for another reason.

    Args:
        address: The address as the setting holds it, with or without a scheme; an empty one passes.
        setting: What a person fixes, as a sentence's subject: ``"OpenSearch: the Host"`` or
            ``"ArangoDB: the ArangoDB connection's endpoint"``.
        remedy: What the person does instead, ending the sentence; by default, where a connection keeps a login.

    Raises:
        ValueError: The address carries a login. The message names the setting and says what to do.
    """
    if '@' in str(address or ''):
        raise ValueError(f'{setting} holds a login (a user name or password before the host): {remedy}')


def refuse_url_login(url: object, setting: str, remedy: str = IN_THE_CONNECTION) -> None:
    """
    Refuse a web URL whose host part carries a login; an ``@`` in its path, query or fragment passes.

    A web URL may hold an ``@`` after its host (``https://medium.com/@name``, a hosted MCP server's
    ``/@org/server/mcp``), so only the host part counts, as an HTTP client reads it. A URL whose host part does not
    parse whole (a password holding ``/``, ``?`` or ``#`` leaves a port that is not a number) and text with no host
    part are judged whole, as ``refuse_login`` judges an address.

    Args:
        url: The URL as the setting holds it; an empty one passes.
        setting: What a person fixes, as a sentence's subject.
        remedy: What the person does instead, ending the sentence.

    Raises:
        ValueError: The URL carries a login. The message names the setting and says what to do.
    """
    text = str(url or '').strip()
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 - raises for a port that is not a number
        host_part = parts.netloc or text
    except ValueError:
        host_part = text
    refuse_login(host_part, setting, remedy)
