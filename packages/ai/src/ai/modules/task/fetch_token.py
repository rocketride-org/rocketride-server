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

"""
A binding's fetch token: what proves a credential fetch comes from the binding it names (credential call, §4.0).

A node's credential fetch names its binding by the binding's ``correlationId``, and node code can read a
``correlationId`` (``self.caller.correlationId``) and send a fetch through the data channel itself. On a
shared engine (the published rungs share one engine per shape) another caller's live binding runs the same
pipeline shape, so naming its ``correlationId`` would pass every other check. The fetch token separates them:
the server stamps it into the ``_caller`` of the frame that starts a binding, the engine takes it out of
that envelope before anything reaches Python and attaches it to its own fetches, and the server answers a
fetch only when the token is the one it stamped for that binding.

The token is derived, not stored: an HMAC-SHA256 of the ``correlationId`` under a key this server process
draws at import and never writes anywhere. The process that admits a binding is the one that answers its
engine's fetches, so no other process needs the key, and nothing is added to the binding's record. A token
is as long-lived as its binding's ``correlationId``: a binding that ended is refused by its record before
its token is looked at.
"""

import base64
import hashlib
import hmac
import secrets

#: The key this process signs binding tokens with: random per process, held in memory only
_KEY = secrets.token_bytes(32)

#: The ``_caller`` member the token rides in, on the frame that starts a binding
FETCH_TOKEN_KEY = 'fetchToken'


def binding_token(correlation_id: str) -> str:
    """
    The fetch token of one binding.

    Args:
        correlation_id: The binding's server-minted request id.

    Returns:
        The token: the HMAC-SHA256 of the id under this process's key, URL-safe base64 without padding.
    """
    digest = hmac.new(_KEY, correlation_id.encode('utf-8'), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b'=').decode('ascii')


def token_matches(correlation_id: object, token: object) -> bool:
    """
    Whether ``token`` is the one this process stamped for the binding ``correlation_id`` names.

    Compared in constant time. Anything but two non-empty strings is no match, so a missing or malformed
    token is refused exactly as a wrong one is.

    Args:
        correlation_id: The binding the fetch names.
        token: The token the fetch carries.

    Returns:
        True only for the binding's own token.
    """
    if not isinstance(correlation_id, str) or not correlation_id or not isinstance(token, str) or not token:
        return False
    return hmac.compare_digest(binding_token(correlation_id), token)
