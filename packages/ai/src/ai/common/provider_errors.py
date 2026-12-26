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
The one sentence a failed OpenAI-SDK call is shown as, and where to fix it.

A node that talks to an OpenAI-compatible provider with its connection's key
returns :func:`first_use_error` from its ``map_exception`` (or the base's
mapping when that is None). There is no save-time probe of the key or the
API, so the first call says what went wrong instead, by a fixed
classification: a refused key, a model that does not exist, a service that
could not be reached (timed out, TLS refused, unreachable), a rate limit, or
any other answer, named by its HTTP status when it has one. The sentence is
an ``ExplainedError``, so it reaches the caller as the answer's error message:
it carries none of the provider's words, which can hold request ids,
organization names or an echo of the key. They are in the run log
(``ChatBase._with_retries`` writes them, sanitized, before it asks
``map_exception``).
"""

from __future__ import annotations

from typing import Optional

# The TLS check stays where every node already finds it; this module adds the sentences
from ai.common.egress_chat import CONNECTION_FIX, caused_by_tls
from ai.common.util import ExplainedError

#: Where a sentence sends the person for the provider's own words.
_SEE_THE_LOG = 'the run log holds its message'


def first_use_error(
    error: Exception, node: str, service: str, model_fix: str = "check the node's Model"
) -> Optional[ExplainedError]:
    """
    Name what went wrong on an OpenAI-SDK call in one sentence, and where to fix it.

    The classification, in order: a refused key (401 or 403), a model that
    does not exist (404), a service that could not be reached (timed out,
    TLS refused, unreachable), a rate limit (429), any other answer with an
    HTTP status (a 400, a 422, a 5xx), which names its status, and any other
    error of the SDK's with no status (an error event inside a stream, an
    answer the SDK could not read).

    Each sentence is built from that classification alone: the node, the
    service, the HTTP status and where to fix it. None carries the provider's
    message (a 401's body echoes the key, any other can hold request ids or
    organization names): a 403, a rate limit and any other answer point to
    the run log for it. No sentence names a host, URL or key.

    The provider's raw error is not chained to the sentence (no
    ``__cause__``, and its context suppressed, as ``raise ... from None``
    leaves it): a traceback of the sentence would print the raw text, masked
    key included. ``ChatBase._with_retries`` writes the error, sanitized, to
    the debug log before it asks ``map_exception``.

    Retries are not affected: ``ChatBase._with_retries`` asks
    ``is_retryable_error`` of the raw error and calls ``map_exception`` only
    once it gives up, so a rate limit is still retried before this sentence
    is shown.

    Args:
        error: The exception the call raised.
        node: The node's title, which starts the sentence.
        service: The service the node reaches, as the sentence names it.
        model_fix: Where to fix a model the service does not have.

    Returns:
        An ``ExplainedError`` (``provider_error``) with the sentence; None for
        an error that is not the openai SDK's.
    """
    # Imported here, so this module stays importable without the openai SDK
    from openai import (
        APIConnectionError,
        APIError,
        APIStatusError,
        APITimeoutError,
        AuthenticationError,
        NotFoundError,
        PermissionDeniedError,
        RateLimitError,
    )

    if isinstance(error, AuthenticationError):
        message = f'{node}: {service} refused the key: {CONNECTION_FIX}'
    # A 403 keeps the refused-key lead: the connection is where the key, its plan and its region are chosen
    elif isinstance(error, PermissionDeniedError):
        message = f'{node}: {service} refused the key (HTTP 403): {CONNECTION_FIX}; {_SEE_THE_LOG}'
    elif isinstance(error, NotFoundError):
        message = f'{node}: the model does not exist at {service}: {model_fix}'
    # A timeout is a connection error too, so it is told apart first
    elif isinstance(error, APITimeoutError):
        message = f'{node}: could not reach {service} (timed out): {CONNECTION_FIX}'
    elif isinstance(error, APIConnectionError):
        reason = 'TLS refused' if caused_by_tls(error) else 'unreachable'
        message = f'{node}: could not reach {service} ({reason}): {CONNECTION_FIX}'
    # Some providers answer 429 for an exhausted balance or quota, which waiting does not cure: the advice
    # names both
    elif isinstance(error, RateLimitError):
        message = (
            f'{node}: {service} is limiting requests (rate limit): try again later, or check the '
            f"account's quota and balance; {_SEE_THE_LOG}"
        )
    # Any other answer, a 4xx or a 5xx: its status
    elif isinstance(error, APIStatusError):
        message = f'{node}: {service} answered with an error (HTTP {error.status_code}): {_SEE_THE_LOG}'
    # An error of the SDK's with no status (an error event inside a stream, a body it could not read)
    elif isinstance(error, APIError):
        message = f'{node}: {service} answered with an error: {_SEE_THE_LOG}'
    else:
        return None

    mapped = ExplainedError(message)
    # Raised by ChatBase as `raise self.map_exception(e)`, inside the handler of the raw error: as `from None`,
    # so no traceback of the sentence prints the raw text
    mapped.__cause__ = None
    mapped.__suppress_context__ = True
    return mapped
