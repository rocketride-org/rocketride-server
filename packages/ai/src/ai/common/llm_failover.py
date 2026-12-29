# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Which failed model calls another model could get around (agent failover, issue #4434).

The model node decides, because only it holds the provider's own exception. Across the engine's
invoke a raise is a plain ``Exception`` with the message alone, and a failure answered as the
Answer's ``error`` has the code ``provider_error`` for a rate limit and a refused key alike.

An agent with backup models sets ``FAILOVER`` to False on its ``IInvokeLLM.Ask``. ``LLMBase.ask``
sets it to True when the call failed in a way another model could get around.
"""

import re
from typing import Iterator, Optional

#: The field of an ``IInvokeLLM.Ask`` that carries the question and its answer between host and node
FAILOVER = 'failover'

# Text a provider error carries when the provider itself is the problem (it is down, busy or
# unreachable) and a different provider could still answer. An HTTP status counts only next to
# a word that says it is a status, so "500 tokens" in a message is not read as a 500.
_STATUS_TEXT = re.compile(r'(?:status(?:[_ ]code)?|http|error code|code)\W{0,3}(429|5\d\d)(?!\d)')
_PHRASES = (
    'rate limit',
    'rate_limit',
    'too many requests',
    'overloaded',
    'service unavailable',
    'bad gateway',
    'gateway timeout',
    'temporarily unavailable',
    'timed out',
    'timeout',
    'connection error',
    'connection reset',
    'connection refused',
    'connection aborted',
    'remote end closed',
)
_TYPE_NAMES = ('timeout', 'connecterror', 'connectionerror', 'apiconnectionerror', 'remotedisconnected')


def _chain(error: BaseException) -> Iterator[BaseException]:
    """The error and the errors it was raised from, outermost first.

    A node's own sentence for a failure is raised while the provider's exception is being
    handled, so the provider's exception is its ``__context__``.
    """
    seen = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen and len(seen) < 6:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def _http_status(error: BaseException) -> Optional[int]:
    """The HTTP error status an exception carries, as the client libraries name it; None for none."""
    response = getattr(error, 'response', None)
    if isinstance(response, dict):
        # botocore's ClientError (Bedrock)
        found = [(response.get('ResponseMetadata') or {}).get('HTTPStatusCode')]
    else:
        # OpenAI, Anthropic, Mistral and Ollama name it status_code, requests puts it on the
        # response, and Google's Gemini client names it code
        found = [
            getattr(error, 'status_code', None),
            getattr(response, 'status_code', None),
            getattr(error, 'code', None),
        ]
    for status in found:
        if isinstance(status, int) and not isinstance(status, bool) and 400 <= status <= 599:
            return status
    return None


def is_failover_error(error: BaseException) -> bool:
    """Say whether a model call failed in a way another model could get around.

    True for a rate limit (429), a server error (5xx), a timeout (408 included) or a connection
    failure. False for anything else, a bad key (401, 403) or a bad request (400, 404, 422) among
    them: a backup model would be refused the same way, so the error must reach the caller. An
    error that cannot be classified is not a failover error, which is stricter than the same-model
    retry (``ChatBase.is_retryable_error``).

    A status or an exception type anywhere in the chain decides before any wording does.

    Args:
        error: What the model call raised.

    Returns:
        True when a backup model is worth trying.
    """
    chain = list(_chain(error))

    for current in chain:
        status = _http_status(current)
        if status is not None:
            return status in (408, 429) or status >= 500
        if isinstance(current, (TimeoutError, ConnectionError)):
            return True
        type_name = type(current).__name__.lower()
        if any(name in type_name for name in _TYPE_NAMES):
            return True

    for current in chain:
        text = str(current).lower()
        if _STATUS_TEXT.search(text) or any(phrase in text for phrase in _PHRASES):
            return True
    return False
