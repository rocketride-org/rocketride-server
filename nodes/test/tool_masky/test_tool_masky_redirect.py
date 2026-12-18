# =============================================================================
# RocketRide Engine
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

"""What tool_masky's session carries through a redirect, read with the real library on 127.0.0.1.

The folder's other tests run on a stand-in ``requests``, which is right for what they read -- what
the client sends and how it retries -- but a stand-in cannot answer this one: what a redirect
carries is decided inside the real library, which prepares every request with a cookie store of
its own under the DEFAULT policy. So this file is the live one's shape without its key: the real
library against a loopback server, and nothing further.
"""

from __future__ import annotations

import requests  # noqa: F401  (real; imported before the stubs so it is never replaced)

from .._redirect import redirect_server
from ._stubs import scoped_stubs

# 'requests' and 'depends' are deliberately NOT stubbed: the client uses the real library.
with scoped_stubs(stub_network=False):
    from tool_masky.masky_client import MaskyClient  # noqa: E402


def test_a_cookie_set_on_a_redirect_does_not_reach_the_host_it_redirects_to():
    """A 302's cookie reaches neither the host the redirect names nor a later call.

    The session's own policy never covered the hop: a 302's ``Set-Cookie`` was extracted into the
    store the library prepares for that request, under its default policy, and sent on to the
    redirect's target, while the session's own store stayed empty. The client's session holds
    every store it makes to the refusing policy now.
    """
    client = MaskyClient('masky-key-for-this-test')
    session = client._session
    try:
        with redirect_server() as (base, seen):
            assert session.get(base + '/login', timeout=5).status_code == 200
        assert seen == [('/login', None), ('/home', None)]
        assert len(session.cookies) == 0
    finally:
        client.close()
