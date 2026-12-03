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
The proxy's signers: a credential type whose provider signs each request with the key, rather than carrying it (plan §6.1).

A type names one in a ``sign`` placement, the type's only one:
``{"type": "sign", "sign": "aws-sigv4", "values": {"accessKeyId":
"$accessKeyId", ...}}``. Each value is a template over the connection's
fields, rendered as any placement's is; the signer says which values it
needs and which it may take. The relay (``http_relay``) then:

- finds the label and the engine's token where the engine's SDK put them
  (:meth:`Signer.label_in`, :meth:`Signer.engine_token_in`), when the
  engine's request carries no ``x-rr-credential``/``x-rr-engine`` hook: an
  SDK that signs puts its access key id and its session token in fixed
  places, and the engine passes the label and its token there;
- drops the engine's own signature and the headers it signed with
  (:attr:`Signer.drops`), so nothing the engine computed reaches the
  provider;
- signs the request it sends last of all, once its headers, URL and
  Content-Length are final (:meth:`Signer.sign`), with the connection's key.

The engine never holds the key, so its signature is a placeholder the
provider never sees. A signer never reads the body: the payload hash, where
the provider wants one, is the engine's own (``UNSIGNED-PAYLOAD`` or the
SHA-256 it sent), so a body still streams through unbuffered.

:data:`SIGNERS` holds every signer the proxy runs, by name; a type naming
any other is refused when it loads (``credential_types``).
"""

from __future__ import annotations

from typing import Callable, Dict, FrozenSet, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

import httpx

__all__ = ['SIGNERS', 'Signer', 'SigningError', 'register']


class SigningError(ValueError):
    """A request a signer cannot sign as the engine sent it (a payload hash it does not take, a header it needs missing)."""


class Signer:
    """
    One way a provider takes a request signed with the key: a subclass per signer, registered by name.

    Attributes:
        name: The name a ``sign`` placement gives (``aws-sigv4``).
        required: The values it needs: a ``sign`` placement gives every one.
        optional: The values it may take besides (an STS session token).
        drops: Engine headers removed before signing (lower case): its
            signature and what it signed with, which the signer writes anew.
    """

    name: str = ''
    required: FrozenSet[str] = frozenset()
    optional: FrozenSet[str] = frozenset()
    drops: FrozenSet[str] = frozenset()

    def label_in(self, header: Callable[[str], Optional[str]]) -> Optional[str]:
        """
        The label, where the engine's SDK puts the access key id; None when it is not there.

        Args:
            header: A request header's value by name.

        Returns:
            The label's text, or None.
        """
        return None

    def check_origin(self, origin: str, values: Mapping[str, str]) -> None:
        """
        Refuse a connection's origin its requests could not be judged under: one with a path.

        A signing type's scopes are the first segment of the path the rules
        judge (a bucket, a container). An origin with a path of its own puts
        that path in front of it upstream, so the request reaches a target
        the rules never saw. Only a service's root is taken.

        Args:
            origin: The grant's origin, as the request is sent to it.
            values: The ``sign`` placement's values, rendered (a signer whose
                service names the account in the path reads it there).

        Raises:
            SigningError: An origin with a path.
        """
        path = urlsplit(origin).path
        if path not in ('', '/'):
            raise SigningError("the connection's endpoint holds a path: name the service's root, with no path")

    def engine_token_in(self, header: Callable[[str], Optional[str]]) -> Optional[str]:
        """
        The engine's per-launch token, where the engine's SDK puts a session token; None when it is not there.

        Args:
            header: A request header's value by name.

        Returns:
            The token, or None.
        """
        return None

    def sign(
        self,
        method: str,
        url: httpx.URL,
        headers: List[Tuple[str, str]],
        values: Mapping[str, str],
        *,
        target: Optional[bytes] = None,
    ) -> List[Tuple[str, str]]:
        """
        The headers to send: these, signed with the connection's key for this request.

        Args:
            method: The request's method.
            url: The upstream URL exactly as it is sent (httpx writes the
                request line and the Host header from it).
            headers: The headers going upstream (the engine's, less what the
                relay and :attr:`drops` removed), Content-Length final.
            values: The ``sign`` placement's values, rendered: every
                :attr:`required` one, and those :attr:`optional` ones the
                connection holds.
            target: The request line's target as it goes on the wire (the
                relay sends it verbatim: httpx would resolve a dot segment and
                escape characters again); None: the URL's own path and query.

        Returns:
            The header list to send, with the signature and what it signs with.

        Raises:
            SigningError: A request this signer cannot sign as sent.
        """
        raise NotImplementedError


#: Every signer the proxy runs, by name.
SIGNERS: Dict[str, Signer] = {}


def register(signer: Signer) -> Signer:
    """
    Add a signer to :data:`SIGNERS`, under its name.

    Args:
        signer: The signer.

    Returns:
        The signer.
    """
    SIGNERS[signer.name] = signer
    return signer


# The signers the proxy runs, registered as the package loads: a credential
# type is read against this table, so it is full before any type is
from . import aws_sigv4, azure_shared_key  # noqa: E402

register(aws_sigv4.SIGNER)
register(azure_shared_key.SIGNER)
