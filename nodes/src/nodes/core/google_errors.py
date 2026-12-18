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
One fixed sentence for a failed Google call (the first use names the problem).

Saving the node no longer contacts Google, so the first real use (the start, or
a tool call) is where a refused key, missing credentials, an unreachable
service or a missing database or endpoint shows. Each is said in one sentence
that names the cause, whose it is and the node's field to fix, never a host,
key, value or the SDK's own text: that goes to the debug log and stays on the
raised error's cause. The one exception is a 4xx answer that is none of the
named ones (a 400 that says which field path or value was wrong): its message
follows the status, sanitized as every converted node's is (one line, at most
300 characters, no URL, host or key).

The SDK's classes are matched by name along the error's chain (``__cause__``,
else ``__context__``), so this module imports no Google library and a release
that lacks a class classifies nothing under it. The names, as installed
(google-api-core 2.45.0, google-auth 2.63.3):

- google/api_core/exceptions.py: GoogleAPICallError :116 (``code``, the HTTP
  status), RetryError :75, Unauthorized :309, Unauthenticated :315, Forbidden
  :321, PermissionDenied :327, NotFound :333, TooManyRequests :383,
  ResourceExhausted :389, ServiceUnavailable :442, GatewayTimeout :450,
  DeadlineExceeded :456.
- google/auth/exceptions.py: GoogleAuthError :18 (``retryable``),
  TransportError :31, RefreshError :35, DefaultCredentialsError :44,
  MalformedError :79 (a DefaultCredentialsError: a bad service-account body,
  raised by google/auth/_service_account_info.py:49), TimeoutError :103.

Where a non-retryable RefreshError comes from (google-auth 2.63.3), which says
whose credentials failed:

- google/oauth2/_client.py:51 ``_handle_error_response``: the token endpoint
  refused the sign-in (``invalid_grant``, ``invalid_client``, ...); the text is
  ``"<error>: <error_description>"``. This is a service-account key's path
  (and that of ADC's gcloud user credentials).
  ``invalid_grant`` there also means a JWT whose ``iat``/``exp`` Google finds
  out of range, that is, this server's clock is wrong.
- google/auth/compute_engine/credentials.py:153 and :548: the metadata
  server's TransportError (google/auth/compute_engine/_metadata.py:366, :377,
  :406, "...from the Google Compute Engine metadata service..."; a 404 when
  the instance has no service account) wrapped as ``RefreshError(caught_exc)``
  from it; and :120, "Unexpected response from metadata server". Both are the
  server's default credentials not being there, never a refused key.

Through the egress proxy, the proxy trades the key: a refusal at Google's token
endpoint comes back as gRPC UNAUTHENTICATED (``Unauthenticated``) whose text
keeps Google's code (ai/credentials/flows/_cached.py ``CachedTokenFlow._mint``
"Google refused the <type> connection's service account key (<code>)", sent by
ai/credentials/grpc_relay.py ``_refusal_of``), so ``invalid_grant`` there is read as
the sign-in refused, as above.

Shared by db_firestore and tool_vertex_search.
"""

from __future__ import annotations

from typing import Any, List, Optional

#: Where a sentence points for the SDK's own words.
_SEE_THE_LOG = 'the run log holds its message'

#: The schema titles of the shared GCP fields (core/services.common.gcp.json).
_KEY_FIELD = 'Service Account Key JSON'
_AUTH_FIELD = 'Authentication Type'
_PROJECT_FIELD = 'Project ID'

#: Google's answers that a retry cannot change: beneath a RetryError, one of these is the reason, not the timeout.
_REFUSALS = ('key refused', 'sign-in refused', 'no credentials', 'permission denied', 'not found')


def _chain(error: BaseException) -> List[BaseException]:
    """
    The error and what caused it, outermost first.

    Follows ``__cause__``, else ``__context__``, else a ``RetryError``'s
    ``cause``; stops at an error already seen, so a chain that loops ends.

    Args:
        error: The raised error.

    Returns:
        The errors along the chain.
    """
    chain: List[BaseException] = []
    current: Optional[BaseException] = error
    while current is not None and len(chain) < 8 and all(current is not seen for seen in chain):
        chain.append(current)
        cause = getattr(current, 'cause', None)
        current = current.__cause__ or current.__context__ or (cause if isinstance(cause, BaseException) else None)
    return chain


def _from_metadata_server(error: BaseException) -> bool:
    """
    Whether a refresh failure came from the Compute Engine metadata server (the server's default credentials).

    compute_engine/credentials.py:153 and :548 raise ``RefreshError(caught_exc)`` from the metadata server's
    TransportError, so that error is the cause and its text the RefreshError's; :120 says "metadata server"
    itself. gRPC carries only the text, inside its own.

    Args:
        error: A RefreshError, or the ServiceUnavailable gRPC raised for one.

    Returns:
        True for a metadata-server failure.
    """
    under = error.__cause__ or error.__context__
    if under is not None and 'TransportError' in {cls.__name__ for cls in type(under).__mro__}:
        return True
    text = str(error).lower()
    return 'metadata server' in text or 'metadata service' in text


def _kind_of(error: BaseException) -> Optional[str]:
    """
    The fixed classification of one error by its class names, or None.

    Args:
        error: One error of a chain.

    Returns:
        ``'key refused'`` (``invalid_client`` among them), ``'sign-in
        refused'`` (``invalid_grant``: the key, or this server's clock),
        ``'no credentials'``, ``'TLS refused'``,
        ``'timed out'``, ``'unreachable'``, ``'permission denied'``,
        ``'not found'``, ``'rate limit'``, ``'HTTP <n>'``, ``'google error'``,
        or None for an error that is none of Google's.
    """
    names = {cls.__name__ for cls in type(error).__mro__}
    # A bad service-account body is a DefaultCredentialsError too, so it is told apart first
    if 'MalformedError' in names:
        return 'key refused'
    if 'RefreshError' in names:
        # A retryable refresh failure is Google's token service failing, not the key
        if getattr(error, 'retryable', False):
            return 'google error'
        # compute_engine wraps the metadata server's failure as a non-retryable RefreshError: no default
        # credentials on this server, not a key Google refused (see the module docstring)
        if _from_metadata_server(error):
            return 'no credentials'
        return 'sign-in refused' if 'invalid_grant' in str(error) else 'key refused'
    if names & {'Unauthenticated', 'Unauthorized'}:
        # The egress proxy answers a token trade Google refused as UNAUTHENTICATED, Google's code kept in its
        # text ("Google refused the <type> connection's service account key (invalid_grant)"): read it the same way
        return 'sign-in refused' if 'invalid_grant' in str(error) else 'key refused'
    if 'DefaultCredentialsError' in names:
        return 'no credentials'
    if 'SSLError' in names:
        return 'TLS refused'
    if names & {'DeadlineExceeded', 'GatewayTimeout', 'RetryError', 'TimeoutError', 'ReadTimeout', 'ConnectTimeout'}:
        return 'timed out'
    if 'ServiceUnavailable' in names:
        # gRPC reports a credential its auth plugin could not refresh as UNAVAILABLE, the RefreshError's text
        # inside its own ("Getting metadata from plugin failed with error: ..."): read it the same way
        if 'invalid_grant' in str(error):
            return 'sign-in refused'
        # invalid_client is the token endpoint refusing the key itself (deleted, disabled, not Google's), as
        # the RefreshError branch above reads it: no clock is involved, so it is not named invalid_grant
        if 'invalid_client' in str(error):
            return 'key refused'
        return 'no credentials' if _from_metadata_server(error) else 'unreachable'
    if names & {'TransportError', 'ConnectionError', 'gaierror'}:
        return 'unreachable'
    if names & {'PermissionDenied', 'Forbidden'}:
        return 'permission denied'
    if 'NotFound' in names:
        return 'not found'
    if names & {'TooManyRequests', 'ResourceExhausted'}:
        return 'rate limit'
    if 'GoogleAPICallError' in names:
        code = getattr(error, 'code', None)
        return f'HTTP {code}' if isinstance(code, int) else 'google error'
    if 'GoogleAuthError' in names:
        return 'google error'
    return None


def classify(error: BaseException) -> Optional[str]:
    """
    The fixed classification of a failed Google call, read along its chain.

    The outermost error that is Google's decides, with two exceptions:

    - A ``RetryError`` says only that the retries ran out; the last attempt's
      error lies beneath it (google/api_core/retry/retry_base.py:160 sets it
      as the ``cause``, :216 raises ``from`` it). When that error is a refusal
      no retry changes (:data:`_REFUSALS`), the refusal decides, so a refused
      key or sign-in is never masked as 'timed out'. Anything else beneath it
      (an unreachable service, a 5xx, nothing) leaves it 'timed out'.
    - A transport failure is named by what lies under it when that is a TLS
      refusal or a timeout (google-auth wraps both in a TransportError).

    Args:
        error: What the call raised.

    Returns:
        The classification (see :func:`_kind_of`), or None.
    """
    links = [(link, kind) for link, kind in ((link, _kind_of(link)) for link in _chain(error)) if kind]
    if not links:
        return None
    kinds = [kind for _link, kind in links]
    if 'RetryError' in {cls.__name__ for cls in type(links[0][0]).__mro__}:
        for deeper in kinds[1:]:
            if deeper in _REFUSALS:
                return deeper
    if kinds[0] == 'unreachable':
        for deeper in ('TLS refused', 'timed out'):
            if deeper in kinds:
                return deeper
    return kinds[0]


def _said(error: BaseException) -> str:
    """
    Google's own message on a 4xx answer, made safe to show: one line, at most 300 characters, no URL, host or key.

    A 400 says what the call got wrong (a field path, a value the service cannot
    store), which the caller needs to fix it. The text is the
    ``GoogleAPICallError``'s ``message`` (google/api_core/exceptions.py:116),
    through the egress sanitizer every converted node's sentence uses.

    Args:
        error: What the call raised.

    Returns:
        The sanitized message; empty when there is none, or when the sanitizer cannot be loaded.
    """
    try:
        # Imported here: the egress module pulls in the egress client, which only a failed call needs
        from ai.common.egress_chat import sanitize_provider_message
    except ImportError:
        return ''
    for link in _chain(error):
        if 'GoogleAPICallError' in {cls.__name__ for cls in type(link).__mro__}:
            # The sanitizer bounds its own input (a key split by its cut is dropped whole)
            return sanitize_provider_message(str(getattr(link, 'message', '') or ''))
    return ''


def sentence(title: str, error: BaseException, not_found: str, auth_type: Any = 'service_account') -> str:
    """
    The one sentence a person is shown for a failed Google call.

    Args:
        title: The node's title, which starts the sentence.
        error: What the call raised.
        not_found: What a NotFound means for this node, and the fields to fix.
        auth_type: The node's authentication type, which says whose credentials Google refused.

    Returns:
        The sentence; never a host, key or value, nor the SDK's text but a 4xx's sanitized message.
    """
    kind = classify(error)
    if kind == 'key refused':
        if auth_type == 'adc':
            return f'{title}: Google refused the default credentials: choose a service account key on the node'
        return f"{title}: Google refused the service account key: check the node's {_KEY_FIELD}"
    if kind == 'sign-in refused':
        # invalid_grant is a bad key, or a token dated wrong by this server's clock: name both
        if auth_type == 'adc':
            return (
                f"{title}: Google refused the default credentials' sign-in (invalid_grant): choose a service "
                "account key on the node, and check that this server's clock is right"
            )
        return (
            f"{title}: Google refused the service account's sign-in (invalid_grant): check the node's "
            f"{_KEY_FIELD}, and that this server's clock is right"
        )
    if kind == 'no credentials':
        return f'{title}: no Google credentials: choose a service account key on the node'
    if kind in ('TLS refused', 'timed out', 'unreachable'):
        return f"{title}: could not reach Google ({kind}): check this server's network access to Google Cloud"
    if kind == 'permission denied':
        # Google says why (an API not enabled, a missing role), which the caller needs: its words, sanitized
        said = _said(error)
        return (
            f"{title}: Google refused access (permission denied): check the node's {_PROJECT_FIELD} "
            "and the service account's roles in Google Cloud" + (f' ({said})' if said else '')
        )
    if kind == 'not found':
        return f'{title}: {not_found}'
    if kind == 'rate limit':
        return (
            f"{title}: Google is limiting requests (rate limit or quota): try again later, or raise the project's "
            'quota in Google Cloud'
        )
    if kind is not None and kind.startswith('HTTP '):
        # A 5xx body is Google's internals, not a reason the caller can act on
        said = _said(error) if int(kind[5:]) < 500 else ''
        return f'{title}: Google answered with an error ({kind}): {said or _SEE_THE_LOG}'
    if kind == 'google error':
        return f'{title}: Google answered with an error: {_SEE_THE_LOG}'
    # Not Google's answer: a local error (data the client cannot send, a bad argument). Its own words say what
    # to fix, as they did before, sanitized like a provider's so no URL or key-shaped text gets through
    return f'{title}: the call to Google failed ({type(error).__name__}): {_local_words(error) or _SEE_THE_LOG}'


def _local_words(error: BaseException) -> str:
    """
    A local error's own message, made safe to show: one line, at most 300 characters, no URL, host or key.

    Args:
        error: What the call raised (not one of Google's error classes).

    Returns:
        The sanitized message; empty when there is none, or when the sanitizer cannot be loaded.
    """
    try:
        from ai.common.egress_chat import sanitize_provider_message
    except ImportError:
        return ''
    return sanitize_provider_message(str(error))


def credentials_sentence(title: str, config: Any, error: BaseException, not_found: str) -> str:
    """
    The one sentence for credentials that could not be built at start (``get_gcp_credentials``).

    ``GCPAuthError`` carries the SDK's error as its ``__context__``; what the
    config itself says is read first (an unknown authType, a service account
    with no key), then the chain, and a service-account key that failed
    otherwise (not JSON, not an object, not a Google key body) is the key's
    fault.

    Args:
        title: The node's title, which starts the sentence.
        config: The node's resolved config (``authType``, ``serviceAccountKey``).
        error: What ``get_gcp_credentials`` raised.
        not_found: What a NotFound means for this node, and the fields to fix.

    Returns:
        The sentence; never a host, key or value, nor the SDK's text but a 4xx's sanitized message.
    """
    auth_type = config.get('authType', 'adc')
    if auth_type not in ('adc', 'service_account'):
        return f"{title}: unknown authentication type: check the node's {_AUTH_FIELD}"
    if auth_type == 'service_account' and not config.get('serviceAccountKey'):
        return f"{title}: no service account key: upload the key file in the node's {_KEY_FIELD}"
    if any(isinstance(link, ImportError) for link in _chain(error)):
        return (
            f'{title}: the Google client library is not installed on this server: '
            "the service operator must install the node's requirements"
        )
    if classify(error) is None:
        # The key did not parse or is not a key body; with ADC the lookup failed
        if auth_type == 'service_account':
            return f"{title}: Google refused the service account key: check the node's {_KEY_FIELD}"
        return f'{title}: no Google credentials: choose a service account key on the node'
    return sentence(title, error, not_found, auth_type)
