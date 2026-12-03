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
Bland AI HTTP calls, through the node's connection at the egress proxy.

Each call takes the control's httpx client (``ai.egress.client.http_client``
on ``self.server.credential()``): its base URL is the Bland AI API base at the
proxy (the ``bland`` type's clientBase is ``/v1``), and its hook adds the
label and the engine's token to each request. No key is sent from here: the
proxy writes the connection's key into the ``authorization`` header, raw, as
Bland AI takes it. Each request carries the timeout it had before the proxy.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, Optional
from urllib.parse import quote

import httpx

from ai.egress.client import proxy_refusal

#: The seconds each request may take, as before the proxy: placing or analysing a call, and reading one.
_POST_TIMEOUT_SEC = 30
_GET_TIMEOUT_SEC = 15


def _call_path(call_id: str) -> str:
    """The path of one call under the connection's URL, its id escaped as a single segment."""
    return f'/calls/{quote(call_id, safe="")}'


def _checked(resp: Any) -> Dict[str, Any]:
    """
    A 2xx answer's body; any other fails naming Bland AI and why, never the egress proxy's address (R344 L2).

    httpx's own error names the request's URL, the proxy's internal address,
    and leaves out the proxy's reason. The failure here is the proxy's own
    refusal in its words, else Bland AI's status and the message its body carries.

    Args:
        resp: The answer, its body read.

    Returns:
        The body, parsed.

    Raises:
        RuntimeError: Not a 2xx answer.
    """
    if resp.is_success:
        return resp.json()
    refused = proxy_refusal(resp)
    if refused:
        raise RuntimeError(f'Bland AI request refused by the egress proxy: {refused}')
    try:
        body = resp.json()
    except ValueError:
        body = None
    message = body.get('message') or body.get('error') if isinstance(body, dict) else None
    detail = f': {" ".join(message.split())[:300]}' if isinstance(message, str) and message.strip() else ''
    raise RuntimeError(f'Bland AI request failed (HTTP {resp.status_code}){detail}')


def _send(send: Callable[..., Any], path: str, **kwargs: Any) -> Dict[str, Any]:
    """
    Send one request and check its answer; a transport failure fails naming its kind only.

    httpx's own exception (a timeout, a refused connection) names the
    request's URL, the egress proxy's internal address, so it never leaves
    here: the failure names Bland AI and the exception's type, as the other
    converted tools do.

    Args:
        send: The client's ``get`` or ``post``.
        path: The request's path.
        **kwargs: The request's other arguments.

    Returns:
        The body, parsed (:func:`_checked`).

    Raises:
        RuntimeError: The request could not be sent or read, or the answer is no 2xx.
    """
    try:
        resp = send(path, **kwargs)
    except httpx.HTTPError as exc:
        raise RuntimeError(f'Bland AI request failed: {type(exc).__name__}') from None
    return _checked(resp)


def make_call(
    client: Any,
    *,
    phone_number: str,
    task: str,
    voice: str = 'June',
    first_sentence: str = '',
    max_duration: int = 5,
    record: bool = True,
    language: str = 'en',
    webhook: str = '',
    request_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Initiate an outbound phone call via Bland AI.

    Returns {"status": "success", "call_id": "...", "message": "..."} on success.
    """
    payload: Dict[str, Any] = {
        'phone_number': phone_number,
        'task': task,
        'voice': voice,
        'model': 'base',
        'language': language,
        'max_duration': max_duration,
        'record': record,
        'wait_for_greeting': True,
        'temperature': 0.7,
    }

    if first_sentence:
        payload['first_sentence'] = first_sentence
    if webhook:
        if not webhook.startswith('https://'):
            raise ValueError('webhook must be an HTTPS URL')
        payload['webhook'] = webhook
    if request_data:
        payload['request_data'] = request_data

    return _send(client.post, '/calls', json=payload, timeout=_POST_TIMEOUT_SEC)


def get_call(client: Any, call_id: str) -> Dict[str, Any]:
    """Get full details for a call including transcript, recording, and analysis."""
    return _send(client.get, _call_path(call_id), timeout=_GET_TIMEOUT_SEC)


def get_call_when_complete(
    client: Any,
    call_id: str,
    poll_interval: int = 10,
    timeout: int = 300,
) -> Dict[str, Any]:
    """Poll get_call until completed=True or timeout is reached."""
    deadline = time.monotonic() + timeout
    while True:
        result = get_call(client, call_id)
        if result.get('completed'):
            return result
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f'Call {call_id} did not complete within {timeout}s. Last status: {result.get("status")}'
            )
        time.sleep(poll_interval)


def analyze_call(
    client: Any,
    call_id: str,
    goal: str = 'Analyze the phone call',
    questions: Optional[list] = None,
) -> Dict[str, Any]:
    """Run post-call AI analysis on a completed call."""
    if questions is None:
        questions = [
            ["What was the caller's mood?", 'string'],
            ['What key information was discussed?', 'string'],
            ['Were there any action items?', 'string'],
        ]

    return _send(
        client.post,
        f'{_call_path(call_id)}/analyze',
        json={'goal': goal, 'questions': questions},
        timeout=_POST_TIMEOUT_SEC,
    )
