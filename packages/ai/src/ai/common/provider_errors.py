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
any other answer, named by its HTTP status when it has one. Every answer but
a 401 carries the provider's own words, sanitized (``sanitize_provider_message``:
no URL, host or key, one bounded line), so the caller learns why.
"""

from __future__ import annotations

from typing import Optional

# The provider-message reader and the TLS check stay where every node already finds them; this module adds the
# sentences
from ai.common.egress_chat import CONNECTION_FIX, _caused_by_tls, _provider_message, sanitize_provider_message

#: What an answer's sentence ends with when the provider gave no words of its own.
_SEE_THE_LOG = 'the run log holds its message'

#: The statuses whose sentence never carries the provider's words: a 401 only says the key is wrong, and its body
#: (OpenAI's names a masked key) is the likeliest to echo it.
_NO_PROVIDER_TEXT = frozenset({401})


def first_use_error(
    error: Exception, node: str, service: str, model_fix: str = "check the node's Model"
) -> Optional[Exception]:
    """
    Name what went wrong on an OpenAI-SDK call in one sentence, and where to fix it.

    The classification, in order: a refused key (401 or 403), a model that
    does not exist (404), a service that could not be reached (timed out,
    TLS refused, unreachable), a rate limit (429), any other answer with an
    HTTP status (a 400, a 422, a 5xx), which names its status, and any other
    error of the SDK's with no status (an error event inside a stream, an
    answer the SDK could not read).

    Every answer but a 401 carries the provider's own message, sanitized: a
    403's or a missing model's sentence adds it in parentheses, a rate
    limit's replaces "try again later" with it, and any other answer's
    follows its status, or points to the run log when the provider gave
    none. A 401's sentence never does: it only says the key is wrong, and its
    body is the likeliest to echo the key. No sentence names a host, URL or
    key.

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
        A ``ValueError`` with the sentence; None for an error that is not the
        openai SDK's.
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

    answered = isinstance(error, APIStatusError)
    said = _provider_message(error) if answered and error.status_code not in _NO_PROVIDER_TEXT else None
    # A 403 keeps the refused-key lead (the connection is where the key, its plan and its region are chosen),
    # with the provider's words saying which of them it was
    if isinstance(error, (AuthenticationError, PermissionDeniedError)):
        message = f'{node}: {service} refused the key: {CONNECTION_FIX}' + (f' ({said})' if said else '')
    elif isinstance(error, NotFoundError):
        message = f'{node}: the model does not exist at {service}: {model_fix}' + (f' ({said})' if said else '')
    # A timeout is a connection error too, so it is told apart first
    elif isinstance(error, APITimeoutError):
        message = f'{node}: could not reach {service} (timed out): {CONNECTION_FIX}'
    elif isinstance(error, APIConnectionError):
        reason = 'TLS refused' if _caused_by_tls(error) else 'unreachable'
        message = f'{node}: could not reach {service} ({reason}): {CONNECTION_FIX}'
    # Some providers answer 429 for an exhausted balance or quota, which waiting does not cure: their words
    # replace the advice when they give any
    elif isinstance(error, RateLimitError):
        message = f'{node}: {service} is limiting requests (rate limit): {said or "try again later"}'
    # Any other answer, a 4xx or a 5xx: its status, then the provider's words, or where they are
    elif isinstance(error, APIStatusError):
        message = f'{node}: {service} answered with an error (HTTP {error.status_code}): {said or _SEE_THE_LOG}'
    # An error of the SDK's with no status: its own text is the provider's (or names the request), so it is
    # sanitized like every other answer's words
    elif isinstance(error, APIError):
        message = f'{node}: {service} answered with an error: {sanitize_provider_message(str(error)) or _SEE_THE_LOG}'
    else:
        return None

    mapped = ValueError(message)
    # Raised by ChatBase as `raise self.map_exception(e)`, inside the handler of the raw error: as `from None`,
    # so no traceback of the sentence prints the raw text
    mapped.__cause__ = None
    mapped.__suppress_context__ = True
    return mapped
