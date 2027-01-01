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
The google-genai client options of every node that calls the Gemini Developer API.

The Gemini LLM, Vision, accessibility and media nodes build their ``genai.Client`` with
``http_options=http_options()``: the Gemini API by name, and both of the SDK's HTTP clients on the
operator's outbound setting. One definition, so a node that calls Gemini cannot drift from the others.
"""

from typing import Any, Dict

#: The Gemini API, named so the engine's environment (GOOGLE_GEMINI_BASE_URL) cannot send the key elsewhere.
#: The client arguments here are added to the ones :func:`http_options` builds from the outbound setting
#: (a test adds its transport here); a node never reads a proxy, CA bundle or .netrc from the environment
HTTP_OPTIONS: Dict[str, Any] = {
    'base_url': 'https://generativelanguage.googleapis.com/',
    'client_args': {},
    'async_client_args': {},
}


def http_options() -> Dict[str, Any]:
    """
    The SDK's options for one client: the API by name, and both its clients' trust and proxy from the outbound setting.

    The sync client is an httpx one: ``trust_env`` off and ``verify`` True, with the operator's CA as a
    context beside certifi's roots and the proxy when the install names them. The async path is the SDK's
    aiohttp session when aiohttp is installed, else an httpx one: ``ssl`` is the CA context aiohttp verifies
    with (certifi's roots, with the operator's CA beside them; without one the SDK builds it from
    SSL_CERT_FILE / SSL_CERT_DIR), and ``proxy`` the operator's proxy URL, a string both take.

    Returns:
        The ``http_options`` of a ``genai.Client``; a node adds its own keys (a timeout) to a copy.
    """
    # deferred: an engine-path import (a test may stand in for ai while the node loads)
    from ai.common.utils.outbound import aiohttp_kwargs, httpx_kwargs

    sync = {**httpx_kwargs(verify=True), **HTTP_OPTIONS['client_args']}
    asynchronous = {**httpx_kwargs(verify=True), **aiohttp_kwargs(), **HTTP_OPTIONS['async_client_args']}
    return {**HTTP_OPTIONS, 'client_args': sync, 'async_client_args': asynchronous}
