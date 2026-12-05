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
The apify-client transport that sends through the node's connection at the egress proxy.

apify-client sends every request through an ``HttpClient`` (by default its
Impit client, which cannot carry the proxy's hooks). A custom one is the
SDK's documented extension point (``ApifyClient.with_custom_http_client``):
the SDK keeps its request preparation, retries, timeouts and error handling,
and hands each attempt to ``send_request``. This one sends it through the
httpx client ``ai.egress.sdk.sdk_http_client`` builds, which carries the
proxy's hooks (the connection's label and the engine's token, on requests for
the proxy only).

The client sets no timeout of its own: the SDK computes each attempt's
timeout (its short/medium/long tiers, capped at ``timeout_max``, or none for
``no_timeout``) and ``send_request`` passes it with that request, as the
SDK's own transports do. httpx applies it to each connect, read and write,
where the SDK's default Impit client held the whole request to it.

No redirect is followed, whatever the SDK asks: a redirect off the proxy's
origin would connect straight out from the engine. The SDK handles the 3xx
as an error status (http_clients/_base.py), and none of the node's calls (an
Actor's run, its wait and log, a dataset's items) is answered with one.
"""

from __future__ import annotations

import contextvars
import sys
import threading
from types import SimpleNamespace
from typing import Any

import httpx
from apify_client.http_clients import HttpClient

from ai.egress.client import Credential
from ai.egress.sdk import sdk_http_client

#: httpx errors a retry cannot fix (apify-client's own httpx transport treats the same as permanent).
_PERMANENT_ERRORS = (httpx.LocalProtocolError, httpx.UnsupportedProtocol, httpx.TooManyRedirects, httpx.HTTPStatusError)


# ==== The SDK's own threads carry the request (R396) =============================
#
# ``ActorClient.call()`` with its default logger starts two raw threads of its
# own (the run's streamed log and its status-message watcher), which poll and
# stream the run through this client. A raw ``threading.Thread`` starts in an
# empty context, so the request the call was made in is not current there and
# the proxy hook names no binding for those requests (the explicit none). The
# SDK's modules are given a Thread that runs in a copy of its starter's
# context, so each of those requests names the binding of the call that
# started the run, as the call's own requests do.


class ContextThread(threading.Thread):  # noqa: TID251 - stands in for the SDK's own Thread, not a thread of the node's
    """A thread that runs in a copy of the context it was made in: the request current where the SDK starts it."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Take the maker's context with the thread's arguments, as ``threading.Thread`` takes them."""
        super().__init__(*args, **kwargs)
        self._starter_context = contextvars.copy_context()

    def run(self) -> None:
        """Run the target (or a subclass's run) inside the maker's context."""
        self._starter_context.run(super().run)


#: ``threading`` as the SDK's modules see it: everything as it is, but ``Thread`` carries its starter's context.
_THREADING = SimpleNamespace(**{**vars(threading), 'Thread': ContextThread})


def carry_context_into_sdk_threads(prefix: str = 'apify_client') -> int:
    """
    Make every loaded module of the SDK start its threads in the starter's context.

    A module that imported ``threading`` gets :data:`_THREADING` in its
    place; one that imported ``Thread`` itself gets :class:`ContextThread`.
    Idempotent, and cheap enough to call before each run: a module the SDK
    imports late is covered by the next call.

    Args:
        prefix: The SDK's package name.

    Returns:
        How many module attributes were replaced by this call.
    """
    replaced = 0
    for name, module in list(sys.modules.items()):
        if module is None or not (name == prefix or name.startswith(f'{prefix}.')):
            continue
        if getattr(module, 'threading', None) is threading:
            module.threading = _THREADING
            replaced += 1
        if getattr(module, 'Thread', None) is threading.Thread:  # noqa: TID251 - finds the SDK's own Thread to replace
            module.Thread = ContextThread
            replaced += 1
    return replaced


class EgressHttpClient(HttpClient):
    """An apify-client transport over the egress proxy's httpx client: the SDK's pipeline, the proxy's hooks."""

    def __init__(self, credential: Credential) -> None:
        """
        Args:
            credential: The node's connection at the proxy (``self.server.credential()``).
        """
        # The SDK's own defaults: its timeout tiers, retries and headers
        super().__init__()
        self._client = sdk_http_client(credential)

    def is_timeout_error(self, exc: Exception) -> bool:
        """An httpx timeout is a timeout, besides Python's own."""
        return super().is_timeout_error(exc) or isinstance(exc, httpx.TimeoutException)

    def is_retryable_transport_error(self, exc: Exception) -> bool:
        """Every httpx transport error is transient except the ones a retry cannot fix."""
        return isinstance(exc, httpx.HTTPError) and not isinstance(exc, _PERMANENT_ERRORS)

    def close(self) -> None:
        """Close the httpx client."""
        self._client.close()

    def send_request(
        self,
        *,
        method: str,
        url: str,
        headers: dict[str, str],
        content: Any,
        timeout: float | None,
        stream: bool,
        follow_redirects: bool = True,
    ) -> httpx.Response:
        """
        Send one attempt through the proxy's httpx client, with the timeout the SDK computed for it.

        Args:
            method: The HTTP method.
            url: The full URL, its query encoded.
            headers: The final headers (the SDK's defaults merged in).
            content: The body: bytes, an iterator of chunks, or None.
            timeout: This attempt's timeout in seconds; None for none at all.
            stream: Return the response with its body unread (a log stream).
            follow_redirects: What the SDK asks; never honoured: no redirect is followed (see the module).

        Returns:
            The httpx response.
        """
        request = self._client.build_request(method=method, url=url, headers=headers, content=content, timeout=timeout)
        try:
            return self._client.send(request, stream=stream, follow_redirects=False)
        finally:
            # No cookie a response set reaches a later request, as in the SDK's own transports
            self._client.cookies.clear()
