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

import re
from typing import Any, Tuple

import httpx

from ..identity import Grant
from . import FlowError
from ._cached import CAPACITY, MINT_TIMEOUT, REFUSED_FOR, CachedTokenFlow, Key, digest, read_answer

__all__ = ['CAPACITY', 'FLOW', 'GRAPH_SCOPE', 'MINT_TIMEOUT', 'REFUSED_FOR', 'MicrosoftClientCredentials']

#: The Microsoft identity platform's host, which every token comes from.
AUTHORITY = 'https://login.microsoftonline.com'

#: What a token is asked for: Microsoft Graph, with the application
#: permissions an administrator granted the app.
GRAPH_SCOPE = 'https://graph.microsoft.com/.default'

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

#: The connection's client secret: the one field the flow reads from its secret fields.
SECRET_FIELD = 'clientSecret'

#: The endpoint's error codes that refuse the app's credentials: a wrong or
#: expired secret, an app deleted or not in the tenant. A person must fix them.
_REFUSALS = frozenset({'invalid_client', 'unauthorized_client', 'invalid_grant'})


class MicrosoftClientCredentials(CachedTokenFlow):
    """
    The OAuth 2.0 client credentials grant against the Microsoft identity platform, for Microsoft Graph.

    The kept tokens, the one mint at a time per key, the refusal cache and the
    endpoint's answer are the shared ones (:class:`._cached.CachedTokenFlow`);
    this class reads the connection's three fields and sends the request.

    Attributes:
        name: ``microsoft-client-credentials``.
        required: ``tenantId``, ``clientId`` and ``clientSecret``.
        secret: ``clientSecret``.
        provides: ``accessToken``.
    """

    name = 'microsoft-client-credentials'
    required = frozenset({'tenantId', 'clientId', SECRET_FIELD})
    secret = frozenset({SECRET_FIELD})
    provides = frozenset({'accessToken'})
    issuer = 'Microsoft'
    secret_noun = 'app credentials'
    refusals = _REFUSALS

    def _credentials(self, grant: Grant) -> Tuple[Key, Tuple[str, str, str]]:
        """
        The connection's tenant, client and secret, the tenant checked, and the key a token is kept under.

        Args:
            grant: The connection's grant.

        Returns:
            ``((tenantId, clientId, sha256(clientSecret)), (tenantId, clientId, clientSecret))``.

        Raises:
            FlowError: 403 ``credential_incomplete`` naming a field the
                connection does not hold (or holds empty), the client
                secret named as a secret field to save again when the
                connection holds none (a row kept with it among its plain
                fields is never read); 403 ``unsupported_credential`` for a
                tenant that is neither a GUID nor a domain name. Never a value.
        """
        # Step 1: every field, in a fixed order, so the one named is always the same.
        # The client secret from the secret fields only: the type declares it
        # secret (the loader refuses one that does not), so a value among the
        # plain fields is one no save through the server kept, and is not used
        values = []
        for name in ('tenantId', 'clientId', SECRET_FIELD):
            value = grant.secrets.get(name) if name == SECRET_FIELD else grant.value(name)
            if name == SECRET_FIELD and (not isinstance(value, str) or not value):
                raise FlowError(
                    403,
                    'credential_incomplete',
                    f'The {grant.provider} connection has no secret {name} field: save the connection again '
                    f'with its client secret',
                )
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
        return (tenant, client_id, digest(secret)), (tenant, client_id, secret)

    async def _exchange(self, provider: str, material: Any, client: httpx.AsyncClient) -> Tuple[int, bytes]:
        """
        Send the token request and read its answer.

        Args:
            provider: The connection's type.
            material: ``(tenantId, clientId, clientSecret)``, the tenant checked.
            client: The relay's upstream client.

        Returns:
            ``(status, the answer's body)``.

        Raises:
            ValueError: An answer longer than ``_cached.MAX_ANSWER``.
            Exception: Whatever sending or reading raised.
        """
        tenant, client_id, secret = material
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
        # Never followed, whatever the shared client is set to: the request
        # carries the client secret and goes to the tenant's token endpoint
        # alone. A 3xx is an answer with no token, so token_unavailable
        return await read_answer(await client.send(request, stream=True, follow_redirects=False))


#: The flow the proxy runs, registered by the egress package.
FLOW = MicrosoftClientCredentials()
