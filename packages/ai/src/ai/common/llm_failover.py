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

# An HTTP error status written in a message. It counts only next to words that say it is a
# status ("error code: 401", "HTTP 503", "401 Client Error", "400 Bad Request"), so "500 tokens"
# is not read as a 500.
_STATUS_TEXT = re.compile(
    r'(?:status(?:[_ ]code)?|http|error code|code)\W{0,3}([45]\d\d)(?!\d)'
    r'|(?<![\d.])([45]\d\d) (?:client error|server error|bad request|unauthorized|forbidden|not found|unprocessable)'
)
# Text a provider error carries when the provider itself is the problem (it is down, busy or
# unreachable) and a different provider could still answer.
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
# httpx and httpcore errors for a connection that broke mid-call. Matched as whole names: as parts,
# they would also take in errors that are not about a connection (IncompleteReadError)
_EXACT_TYPE_NAMES = frozenset({'RemoteProtocolError', 'ReadError', 'WriteError'})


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


def _status_fails_over(status: int) -> bool:
    """Say whether an HTTP error status is one another model could get around."""
    return status in (408, 429) or status >= 500


def is_failover_error(error: BaseException) -> bool:
    """Say whether a model call failed in a way another model could get around.

    True for a rate limit (429), a server error (5xx), a timeout (408 included) or a connection
    failure. False for anything else, a bad key (401, 403) or a bad request (400, 404, 422) among
    them: a backup model would be refused the same way, so the error must reach the caller. An
    error that cannot be classified is not a failover error, which is stricter than the same-model
    retry (``ChatBase.is_retryable_error``).

    A status or an exception type anywhere in the chain decides before any wording does, and a
    status written in a message (a 401, say) decides before the other words in it.

    Args:
        error: What the model call raised.

    Returns:
        True when a backup model is worth trying.
    """
    chain = list(_chain(error))

    for current in chain:
        status = _http_status(current)
        if status is not None:
            return _status_fails_over(status)
        if isinstance(current, (TimeoutError, ConnectionError)):
            return True
        type_name = type(current).__name__.lower()
        if type(current).__name__ in _EXACT_TYPE_NAMES or any(name in type_name for name in _TYPE_NAMES):
            return True

    texts = [str(current).lower() for current in chain]
    for text in texts:
        written = _STATUS_TEXT.search(text)
        if written:
            return _status_fails_over(int(written.group(1) or written.group(2)))
    return any(phrase in text for text in texts for phrase in _PHRASES)
