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
Microsoft's app-only token trade: ``microsoft-client-credentials`` (plan §6.1).

An app registered in a Microsoft Entra tenant reaches Microsoft Graph as
itself, with no person signed in: the OAuth 2.0 client credentials grant.
The keyring keeps the connection's ``tenantId``, ``clientId`` and
``clientSecret``; before a request the relay asks this flow for an
``accessToken``, and the type's placement writes it
(``Authorization: Bearer $accessToken``). The engine holds neither the
secret nor the token.

How a token is minted:

- ``POST https://login.microsoftonline.com/<tenantId>/oauth2/v2.0/token``,
  a form of ``grant_type=client_credentials``, ``client_id``,
  ``client_secret`` and ``scope=https://graph.microsoft.com/.default`` (the
  application permissions an administrator granted the app). The tenant is
  checked first, a GUID or a domain name, so it cannot steer the URL.
- It goes over the relay's own upstream client, so the destination checks
  apply to it as to any request, bounded by :data:`MINT_TIMEOUT` in all.
- A token is kept until five minutes before it expires (at least a minute,
  never past its life), keyed by the tenant, the client and a hash of the
  secret: a rotated secret mints anew. :data:`CAPACITY` keys at most, the
  oldest dropped first.
- One mint at a time per key: requests that arrive while one is minting wait
  for it and share its token, or its failure. A request cancelled while it
  mints leaves the next waiter to mint.
- A provider that answers 401 makes the relay call :meth:`forget`, which
  drops the token it refused, so the next request mints a new one.

A refusal of the app's credentials (``invalid_client``,
``unauthorized_client``, ``invalid_grant``) is ``401 auth_required``: the
connection needs a person's attention. Anything else that keeps a token
from being minted is ``502 token_unavailable``. A message names the
connection's type and at most the provider's error code: never the secret,
the token or the endpoint's answer. Nothing here logs either.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable, Dict, Mapping, Optional, Tuple

import httpx

from ..identity import Grant
from . import FlowError, TokenFlow

__all__ = ['CAPACITY', 'FLOW', 'GRAPH_SCOPE', 'MINT_TIMEOUT', 'REFUSED_FOR', 'MicrosoftClientCredentials']

_log = logging.getLogger(__name__)

#: The Microsoft identity platform's host, which every token comes from.
AUTHORITY = 'https://login.microsoftonline.com'

#: What a token is asked for: Microsoft Graph, with the application
#: permissions an administrator granted the app.
GRAPH_SCOPE = 'https://graph.microsoft.com/.default'

#: Seconds a whole mint may take: connecting, sending and reading the answer.
MINT_TIMEOUT = 10.0

#: How many keys keep a token at once; the oldest is dropped first.
CAPACITY = 1024

#: How long a refusal of the app's credentials is answered again without asking:
#: the endpoint throttles a tenant that asks over and over with a bad secret. A
#: changed secret is another key, so it is tried at once.
REFUSED_FOR = 30.0

#: A token is kept until this many seconds before it expires ...
_EARLY = 300.0

#: ... but at least this long, when its life allows it.
_LEAST = 60.0

#: The most of the token endpoint's answer read: a token is a few KiB.
_MAX_ANSWER = 64 * 1024

#: A tenant given by its ID.
_TENANT_GUID = re.compile(r'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}')

#: A tenant given by one of its domains (``contoso.onmicrosoft.com``): ASCII
#: labels of letters, digits and inner hyphens, joined by single dots. So no
#: ``/``, ``?``, ``#``, ``%``, ``..`` or a lone ``.`` can reach the URL's path.
_TENANT_DOMAIN = re.compile(
    r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*'
)

#: The longest tenant domain taken.
_TENANT_MAX = 256

#: The endpoint's error codes that refuse the app's credentials: a wrong or
#: expired secret, an app deleted or not in the tenant. A person must fix them.
_REFUSALS = frozenset({'invalid_client', 'unauthorized_client', 'invalid_grant'})

#: An error code as a message may name it: anything else is left out.
_ERROR_CODE = re.compile(r'[a-z_]{1,64}')

#: A token as a header can carry it.
_TOKEN_TEXT = re.compile(r'[\x21-\x7e]+')

#: What a kept token is keyed by: ``(tenantId, clientId, sha256(clientSecret))``.
_Key = Tuple[str, str, str]


@dataclass(frozen=True)
class _Kept:
    """
    A token kept for a key.

    Attributes:
        token: The access token.
        until: When it stops being used, on the flow's clock.
    """

    token: str
    until: float


class _Slot:
    """
    The mint of one key: the lock its requests take turns on, and what the last mint came to.

    Attributes:
        lock: Held by the request that mints.
        users: Requests holding or waiting for the lock; at none the slot goes.
        attempts: Mints finished, either way.
        failure: The last mint's failure as ``(status, code, message)``, or
            None when it minted. Kept as values, not as the error: an
            error's traceback holds the frames the secret was a local of.
    """

    def __init__(self) -> None:
        """Create the slot: on the proxy's loop, where its lock is used."""
        self.lock = asyncio.Lock()
        self.users = 0
        self.attempts = 0
        self.failure: Optional[Tuple[int, str, str]] = None


class MicrosoftClientCredentials(TokenFlow):
    """
    The OAuth 2.0 client credentials grant against the Microsoft identity platform, for Microsoft Graph.

    Attributes:
        name: ``microsoft-client-credentials``.
        required: ``tenantId``, ``clientId`` and ``clientSecret``.
        provides: ``accessToken``.
    """

    name = 'microsoft-client-credentials'
    required = frozenset({'tenantId', 'clientId', 'clientSecret'})
    provides = frozenset({'accessToken'})

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        capacity: int = CAPACITY,
        timeout: float = MINT_TIMEOUT,
    ) -> None:
        """
        Create the flow, keeping no token yet.

        Args:
            clock: Seconds on a clock that never goes back (a test's stand-in).
            capacity: How many keys keep a token at once.
            timeout: Seconds a whole mint may take.
        """
        self._clock = clock
        self._capacity = max(1, capacity)
        self._timeout = timeout
        self._tokens: 'OrderedDict[_Key, _Kept]' = OrderedDict()
        self._slots: Dict[_Key, _Slot] = {}
        # Each key Microsoft refused: the refusal, and until when it is answered again
        self._refused: 'OrderedDict[_Key, Tuple[Tuple[int, str, str], float]]' = OrderedDict()

    async def fields(self, grant: Grant, client: httpx.AsyncClient) -> Mapping[str, str]:
        """
        The access token for one request on a connection: one kept from before, or a new one.

        Args:
            grant: The connection's grant: its tenant, client and secret.
            client: The relay's upstream client, which the mint goes through.

        Returns:
            ``{"accessToken": <token>}``.

        Raises:
            FlowError: 403 ``credential_incomplete`` for a field the
                connection does not hold, 403 ``unsupported_credential`` for
                a tenant that is no tenant ID or domain, 401
                ``auth_required`` when Microsoft refuses the app's
                credentials, 502 ``token_unavailable`` for any other failure.
        """
        # Step 1: the connection's three fields, the tenant checked, and the
        # key its token is kept under
        tenant, client_id, secret = self._credentials(grant)
        key = (tenant, client_id, _digest(secret))

        # Step 2: a token kept from before; a refusal of these very credentials
        # answered again for a while, without asking the endpoint
        refused = self._refused.get(key)
        if refused is not None:
            if self._clock() < refused[1]:
                raise FlowError(*refused[0])
            del self._refused[key]
        kept = self._kept(key)
        if kept is not None:
            return {'accessToken': kept}

        # Step 3: one mint at a time per key. The slot is looked up and made
        # with no await between, on the proxy's one loop, so two requests
        # never make two
        slot = self._slots.get(key)
        if slot is None:
            slot = self._slots[key] = _Slot()
        slot.users += 1
        seen = slot.attempts
        try:
            async with slot.lock:
                # Step 4: what a mint finished while this request waited came
                # to: its token, or its failure
                kept = self._kept(key)
                if kept is not None:
                    return {'accessToken': kept}
                if slot.attempts != seen and slot.failure is not None:
                    raise FlowError(*slot.failure)

                # Step 5: this request mints; a cancelled one counts as no attempt.
                # The token's life is counted from when it was asked for: the
                # endpoint counts it from its answer, which the network delays
                asked = self._clock()
                try:
                    token, lifetime = await self._mint(grant.provider, tenant, client_id, secret, client)
                    if self._clock() >= asked + lifetime:
                        raise FlowError(
                            502,
                            'token_unavailable',
                            f"Microsoft's token endpoint gave the {grant.provider} connection a token already expired",
                        )
                except FlowError as error:
                    slot.failure = (error.status, error.code, str(error))
                    if error.code == 'auth_required':
                        self._refused.pop(key, None)
                        self._refused[key] = (slot.failure, self._clock() + REFUSED_FOR)
                        while len(self._refused) > self._capacity:
                            self._refused.popitem(last=False)
                    slot.attempts += 1
                    raise
                slot.failure = None
                slot.attempts += 1
                self._keep(key, token, lifetime, asked)
                return {'accessToken': token}
        finally:
            # Step 6: the slot goes with its last request, so slots never pile up
            slot.users -= 1
            if slot.users == 0 and self._slots.get(key) is slot:
                del self._slots[key]

    def forget(self, grant: Grant) -> None:
        """
        Drop the token Microsoft Graph just refused for a connection: the next request mints a new one.

        A token minted since by another request is kept: only the one the
        refused request carried goes (the grant the relay passes holds it as
        ``accessToken``). A grant with no token drops whatever is kept.

        Args:
            grant: The connection's grant, as the refused request had it.
        """
        try:
            tenant, client_id, secret = self._credentials(grant)
        except FlowError:
            return
        key = (tenant, client_id, _digest(secret))
        kept = self._tokens.get(key)
        refused = grant.secrets.get('accessToken')
        if kept is not None and (refused is None or refused == kept.token):
            del self._tokens[key]

    # ---------------------------------------------------------------------------------------
    # The connection's fields and the kept tokens
    # ---------------------------------------------------------------------------------------

    def _credentials(self, grant: Grant) -> Tuple[str, str, str]:
        """
        The connection's tenant, client and secret, the tenant checked.

        Args:
            grant: The connection's grant.

        Returns:
            ``(tenantId, clientId, clientSecret)``.

        Raises:
            FlowError: 403 ``credential_incomplete`` naming a field the
                connection does not hold (or holds empty), 403
                ``unsupported_credential`` for a tenant that is neither a
                GUID nor a domain name. Never a value.
        """
        # Step 1: every field, in a fixed order, so the one named is always the same
        values = []
        for name in ('tenantId', 'clientId', 'clientSecret'):
            value = grant.value(name)
            if not isinstance(value, str) or not value:
                raise FlowError(403, 'credential_incomplete', f'The {grant.provider} connection has no {name} field')
            values.append(value)
        tenant, client_id, secret = values

        # Step 2: a tenant that is a path segment and nothing more
        if not (_TENANT_GUID.fullmatch(tenant) or (len(tenant) <= _TENANT_MAX and _TENANT_DOMAIN.fullmatch(tenant))):
            raise FlowError(
                403,
                'unsupported_credential',
                f"The {grant.provider} connection's tenantId is neither a tenant ID nor a domain name",
            )
        return tenant, client_id, secret

    def _kept(self, key: _Key) -> Optional[str]:
        """
        The token kept for a key, while it may still be used.

        Args:
            key: The key.

        Returns:
            The token, or None when none is kept or it is due to be replaced
            (and then it is dropped).
        """
        kept = self._tokens.get(key)
        if kept is None:
            return None
        if self._clock() >= kept.until:
            del self._tokens[key]
            return None
        return kept.token

    def _keep(self, key: _Key, token: str, lifetime: float, asked: float) -> None:
        """
        Keep a new token for a key: until :data:`_EARLY` seconds before it expires, at least :data:`_LEAST`, never past its life.

        Its life runs from when it was asked for, never from when the answer
        came: a slow answer shortens how long it is kept, and one whose keep
        has already run out is used once and not kept.

        Args:
            key: The key.
            token: The token.
            lifetime: Its ``expires_in``, in seconds.
            asked: When it was asked for, on the flow's clock.
        """
        until = asked + min(lifetime, max(lifetime - _EARLY, _LEAST))
        self._tokens.pop(key, None)
        if self._clock() >= until:
            return
        self._tokens[key] = _Kept(token, until)
        while len(self._tokens) > self._capacity:
            self._tokens.popitem(last=False)

    # ---------------------------------------------------------------------------------------
    # The mint
    # ---------------------------------------------------------------------------------------

    async def _mint(
        self, provider: str, tenant: str, client_id: str, secret: str, client: httpx.AsyncClient
    ) -> Tuple[str, float]:
        """
        Ask the token endpoint for a new token.

        Args:
            provider: The connection's type, which a message names.
            tenant: The checked tenant.
            client_id: The app's client ID.
            secret: The app's client secret.
            client: The relay's upstream client.

        Returns:
            ``(access token, seconds it lives)``.

        Raises:
            FlowError: 401 ``auth_required`` when Microsoft refuses the
                app's credentials; 502 ``token_unavailable`` when the
                endpoint fails, is not reached in time or answers anything
                but a token.
        """
        unavailable = f"Microsoft's token endpoint gave the {provider} connection no access token"

        # Step 1: the request and its answer, within the timeout as a whole.
        # An error's text is never kept: none is expected to hold the secret,
        # but the exchange carries it, so only the error's kind is logged
        try:
            status, answer = await asyncio.wait_for(
                self._exchange(tenant, client_id, secret, client), timeout=self._timeout
            )
        except (asyncio.TimeoutError, httpx.TimeoutException):
            raise FlowError(
                502, 'token_unavailable', f"Microsoft's token endpoint did not answer the {provider} connection in time"
            ) from None
        except Exception as error:
            _log.debug('No %s token: the token endpoint failed (%s)', provider, type(error).__name__)
            raise FlowError(
                502,
                'token_unavailable',
                f"Microsoft's token endpoint could not be reached for the {provider} connection",
            ) from None

        # Step 2: the answer as a JSON object; anything else is no token
        try:
            document = json.loads(answer.decode('utf-8'))
        except (ValueError, RecursionError):
            document = None
        if not isinstance(document, dict):
            _log.debug('No %s token: the token endpoint answered %d without a JSON object', provider, status)
            raise FlowError(502, 'token_unavailable', unavailable)

        # Step 3: a refusal of the app's credentials needs a person; any other
        # error names the provider's code when it is one
        if status != 200:
            code = document.get('error')
            code = code if isinstance(code, str) and _ERROR_CODE.fullmatch(code) else ''
            _log.debug('No %s token: the token endpoint answered %d %s', provider, status, code or '(no code)')
            if status in (400, 401) and code in _REFUSALS:
                raise FlowError(
                    401, 'auth_required', f"Microsoft refused the {provider} connection's app credentials ({code})"
                )
            raise FlowError(502, 'token_unavailable', f'{unavailable} ({code})' if code else unavailable)

        # Step 4: a bearer token a header can carry, and its life in seconds
        token = document.get('access_token')
        token_type = document.get('token_type', 'Bearer')
        lifetime = _seconds(document.get('expires_in'))
        if (
            not isinstance(token, str)
            or not _TOKEN_TEXT.fullmatch(token)
            or not isinstance(token_type, str)
            or token_type.lower() != 'bearer'
            or lifetime is None
        ):
            _log.debug('No %s token: the token endpoint answered 200 without a usable token', provider)
            raise FlowError(502, 'token_unavailable', unavailable)
        return token, lifetime

    async def _exchange(self, tenant: str, client_id: str, secret: str, client: httpx.AsyncClient) -> Tuple[int, bytes]:
        """
        Send the token request and read its answer, :data:`_MAX_ANSWER` bytes at most.

        Args:
            tenant: The checked tenant.
            client_id: The app's client ID.
            secret: The app's client secret.
            client: The relay's upstream client.

        Returns:
            ``(status, the answer's body)``.

        Raises:
            ValueError: An answer longer than :data:`_MAX_ANSWER`.
            Exception: Whatever sending or reading raised.
        """
        request = client.build_request(
            'POST',
            f'{AUTHORITY}/{tenant}/oauth2/v2.0/token',
            data={
                'grant_type': 'client_credentials',
                'client_id': client_id,
                'client_secret': secret,
                'scope': GRAPH_SCOPE,
            },
            headers={'accept': 'application/json'},
            timeout=httpx.Timeout(self._timeout),
        )
        response = await client.send(request, stream=True)
        try:
            chunks = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > _MAX_ANSWER:
                    raise ValueError('the answer is too long')
                chunks.append(chunk)
            return response.status_code, b''.join(chunks)
        finally:
            await response.aclose()


def _digest(secret: str) -> str:
    """
    What a kept token is keyed by in place of the secret.

    Args:
        secret: The client secret.

    Returns:
        Its SHA-256, in hex.
    """
    return hashlib.sha256(secret.encode('utf-8', 'surrogatepass')).hexdigest()


def _seconds(value: object) -> Optional[float]:
    """
    A token's ``expires_in``: a number of seconds, or the same in text.

    Args:
        value: The member's value.

    Returns:
        The seconds, or None when it is not a positive, finite number.
    """
    # Text of ASCII digits only, short enough for any real lifetime
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 12:
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        seconds = float(value)
    except OverflowError:
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


#: The flow the proxy runs, registered by the egress package.
FLOW = MicrosoftClientCredentials()
