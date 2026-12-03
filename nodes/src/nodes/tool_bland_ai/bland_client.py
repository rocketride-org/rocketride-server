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
from typing import Any, Dict, Optional
from urllib.parse import quote

#: The seconds each request may take, as before the proxy: placing or analysing a call, and reading one.
_POST_TIMEOUT_SEC = 30
_GET_TIMEOUT_SEC = 15


def _call_path(call_id: str) -> str:
    """The path of one call under the connection's URL, its id escaped as a single segment."""
    return f'/calls/{quote(call_id, safe="")}'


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

    resp = client.post('/calls', json=payload, timeout=_POST_TIMEOUT_SEC)
    resp.raise_for_status()
    return resp.json()


def get_call(client: Any, call_id: str) -> Dict[str, Any]:
    """Get full details for a call including transcript, recording, and analysis."""
    resp = client.get(_call_path(call_id), timeout=_GET_TIMEOUT_SEC)
    resp.raise_for_status()
    return resp.json()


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

    resp = client.post(
        f'{_call_path(call_id)}/analyze',
        json={'goal': goal, 'questions': questions},
        timeout=_POST_TIMEOUT_SEC,
    )
    resp.raise_for_status()
    return resp.json()
