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
The ``aws-sigv4`` signer: AWS Signature Version 4, for S3 and the stores that speak its API (plan §6.1).

The engine's AWS SDK signs every request with what it holds: the label as
its access key id and its per-launch token as its session token, so its
``Authorization`` reads ``AWS4-HMAC-SHA256 Credential=<label>/<date>/<region>/
<service>/aws4_request, ...`` and its ``x-amz-security-token`` holds the
token. The relay reads both there (:meth:`AwsSigV4.label_in`,
:meth:`AwsSigV4.engine_token_in`), drops them with the engine's
``x-amz-date`` (:attr:`AwsSigV4.drops`), and this signer signs the request
again with the connection's key, last of all, as httpx will send it:

- the ``host`` is the URL's (``url.netloc``: httpx writes the Host header
  from it, the default port left out);
- the canonical URI is the raw path as sent: S3 does not normalise a path
  or encode it twice, so an object key travels exactly as the engine's SDK
  escaped it;
- the canonical query is every parameter decoded and encoded again as AWS
  encodes one (only ``A-Z a-z 0-9 - _ . ~`` left bare, a ``+`` read as a
  space as S3 reads it), sorted by name and then value;
- the signed headers are ``host``, ``x-amz-content-sha256``, ``x-amz-date``,
  every other ``x-amz-*`` the request carries (``x-amz-security-token`` with
  the connection's real session token, when it has one), and
  ``content-md5`` and ``content-type`` when present;
- the payload hash is the engine's own ``x-amz-content-sha256``:
  ``UNSIGNED-PAYLOAD``, ``STREAMING-UNSIGNED-PAYLOAD-TRAILER`` or a SHA-256
  in hex, taken as given (none sent is ``UNSIGNED-PAYLOAD``). The body is
  never read, so it still streams through. A body signed in chunks
  (``STREAMING-AWS4-HMAC-SHA256-PAYLOAD`` and its ``-TRAILER`` form) is
  refused: each chunk's signature chains from the engine's own signature,
  which the provider never sees, so every chunk would have to be signed
  again inside the body stream.

Only S3 is signed now (``service`` ``s3``). Another AWS service normalises
its path and encodes it a second time; that is left for when a type needs
one, and a type naming another service is refused when it signs.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import datetime, timezone
from typing import Callable, Dict, List, Mapping, Optional, Tuple
from urllib.parse import quote, unquote_to_bytes, urlsplit

import httpx

from . import Signer, SigningError

__all__ = ['AwsSigV4', 'SIGNER', 'UNSIGNED_PAYLOAD']

#: The signature's algorithm, as ``Authorization`` names it.
ALGORITHM = 'AWS4-HMAC-SHA256'

#: The payload hash of a body that is not hashed: S3 takes it on every request.
UNSIGNED_PAYLOAD = 'UNSIGNED-PAYLOAD'

#: An aws-chunked body whose chunks are unsigned, with a trailing checksum.
STREAMING_UNSIGNED_TRAILER = 'STREAMING-UNSIGNED-PAYLOAD-TRAILER'

#: Payload hashes that sign the body chunk by chunk, each chunk's signature
#: chained from the request's: refused, since the engine's signature is not
#: the one the provider sees.
SIGNED_CHUNKS = frozenset(
    {
        'STREAMING-AWS4-HMAC-SHA256-PAYLOAD',
        'STREAMING-AWS4-HMAC-SHA256-PAYLOAD-TRAILER',
        'STREAMING-AWS4-ECDSA-P256-SHA256-PAYLOAD',
        'STREAMING-AWS4-ECDSA-P256-SHA256-PAYLOAD-TRAILER',
    }
)

#: The headers the signer writes itself; any the engine sent are dropped.
_WRITTEN = frozenset({'authorization', 'host', 'x-amz-date', 'x-amz-content-sha256', 'x-amz-security-token'})

#: Headers signed when present besides ``host`` and every ``x-amz-*``.
_SIGNED_PLAIN = frozenset({'content-md5', 'content-type'})

#: A payload hash given as SHA-256 hex.
_SHA256_HEX = re.compile(r'[0-9A-Fa-f]{64}')

#: The engine's ``Authorization``: the algorithm, then ``Credential=`` with
#: the label (the access key id) before the scope's first ``/``, then the
#: rest of the scope (``<date>/<region>/<service>/aws4_request``) up to the
#: next parameter or the end.
_ENGINE_AUTHORIZATION = re.compile(
    r'\s*AWS4-HMAC-SHA256\s+Credential=([^/,\s]+)/[0-9]{8}/[^/,\s]+/[^/,\s]+/aws4_request\s*(?:,|$)'
)

#: Text a credential scope part (the access key id, the region) may hold:
#: printable ASCII with no space, ``/`` (which splits the scope) or ``,``
#: (which ends the parameter).
_SCOPE_PART = re.compile(r'[\x21-\x2b\x2d\x2e\x30-\x7e]+')

#: Text a header can carry: tab and printable ASCII.
_HEADER_SAFE = re.compile(r'[\t\x20-\x7e]*')

#: AWS's own domains, where a bucket's virtual host and the service's endpoint differ by the first label.
_AWS_DOMAINS = ('.amazonaws.com', '.amazonaws.com.cn')

#: A host label naming the S3 service (s3, s3-<region>, s3-fips, s3-external-1): the first
#: label of a service endpoint, and a later one only in a bucket's virtual host.
_S3_LABEL = re.compile(r's3(-[a-z0-9-]+)?')

#: An S3 interface endpoint (AWS PrivateLink): ``bucket.vpce-<id>.s3.<region>.vpce.amazonaws.com``, where
#: ``bucket`` is a literal label of the path-style endpoint, not a bucket; its region is captured. The
#: ``accesspoint.`` and ``control.`` forms (access points, S3 Control) are not taken: no node uses them.
_INTERFACE_ENDPOINT = re.compile(r'bucket\.vpce-[a-z0-9-]+\.s3\.([a-z0-9-]+)\.vpce\.amazonaws\.com(\.cn)?')


def interface_region(origin: str) -> Optional[str]:
    """
    The region an S3 interface endpoint's host names, or None when the origin is not one.

    Args:
        origin: The connection's endpoint.

    Returns:
        ``us-east-1`` for ``https://bucket.vpce-0123-abcd.s3.us-east-1.vpce.amazonaws.com``; else None.
    """
    host = (urlsplit(origin).hostname or '').lower().rstrip('.')
    found = _INTERFACE_ENDPOINT.fullmatch(host)
    return found.group(1) if found else None


#: A segment of an S3 endpoint's path prefix (a store behind a reverse proxy).
_PREFIX_SEGMENT = re.compile(r'[A-Za-z0-9._~-]+')

#: Runs of the spaces a canonical header value collapses to one.
_SPACES = re.compile(r'[ \t]+')


def _utc_now() -> datetime:
    """
    The signer's default clock.

    Returns:
        Now, in UTC.
    """
    return datetime.now(timezone.utc)


def _sha256_hex(data: bytes) -> str:
    """
    A SHA-256 digest in lowercase hex.

    Args:
        data: The bytes.

    Returns:
        The digest.
    """
    return hashlib.sha256(data).hexdigest()


def _hmac(key: bytes, text: str) -> bytes:
    """
    One HMAC-SHA256 step of the signature.

    Args:
        key: The key.
        text: The text, encoded as UTF-8.

    Returns:
        The digest.
    """
    return hmac.new(key, text.encode('utf-8'), hashlib.sha256).digest()


def _signing_key(secret: str, day: str, region: str, service: str) -> bytes:
    """
    The key a day's requests to one region's service are signed with.

    Args:
        secret: The secret access key.
        day: The date, ``YYYYMMDD``.
        region: The region.
        service: The service.

    Returns:
        ``HMAC(HMAC(HMAC(HMAC("AWS4" + secret, day), region), service), "aws4_request")``.
    """
    key = _hmac(('AWS4' + secret).encode('utf-8'), day)
    key = _hmac(key, region)
    key = _hmac(key, service)
    return _hmac(key, 'aws4_request')


def _aws_encode(raw: str) -> str:
    """
    One query parameter's name or value, decoded as S3 reads it and encoded as AWS signs it.

    S3 decodes a query as a form does, so a ``+`` is a space; what it signs
    leaves only the unreserved characters bare and escapes every other byte
    in upper-case hex.

    Args:
        raw: The text as it travels in the query.

    Returns:
        The canonical text.
    """
    return quote(unquote_to_bytes(raw.replace('+', ' ')), safe='')


def _canonical_query(query: str) -> str:
    """
    The canonical query string: every parameter's name and value encoded as AWS encodes them, sorted by name and then value.

    A parameter with no ``=`` (``?uploads``) has an empty value, and an empty
    segment (``a=1&&b=2``) is no parameter.

    Args:
        query: The raw query, without its ``?``.

    Returns:
        ``name=value`` pairs joined with ``&``; ``''`` for no query.
    """
    pairs: List[Tuple[str, str]] = []
    for segment in query.split('&'):
        if not segment:
            continue
        name, _, value = segment.partition('=')
        pairs.append((_aws_encode(name), _aws_encode(value)))
    return '&'.join(f'{name}={value}' for name, value in sorted(pairs))


def _canonical_uri(service: str, path: str) -> str:
    """
    The canonical URI for a service.

    Args:
        service: The service the request is signed for.
        path: The raw path as sent, without the query.

    Returns:
        For S3, the path exactly as sent (``/`` when empty): S3 neither
        normalises it nor encodes it a second time.

    Raises:
        SigningError: Another service, whose path is normalised and encoded
            twice: not signed yet.
    """
    if service == 's3':
        return path or '/'
    raise SigningError('the aws-sigv4 signer signs requests to s3 only')


def _canonical_value(value: str) -> str:
    """
    A header's value as the canonical request holds it: trimmed, each run of spaces one space.

    Args:
        value: The value as sent.

    Returns:
        The canonical value.
    """
    return _SPACES.sub(' ', value).strip(' ')


def _payload_hash(headers: List[Tuple[str, str]]) -> str:
    """
    The payload hash the request is signed with: the engine's own ``x-amz-content-sha256``.

    Args:
        headers: The headers going upstream.

    Returns:
        The engine's value when the signer takes it; ``UNSIGNED-PAYLOAD`` when it sent none.

    Raises:
        SigningError: A body signed in chunks, a value the signer does not
            take, or the header sent twice.
    """
    # Step 1: one value at most; none is a body that is not hashed
    sent = [value.strip() for name, value in headers if name.lower() == 'x-amz-content-sha256']
    if not sent:
        return UNSIGNED_PAYLOAD
    if len(sent) > 1:
        raise SigningError('the request carries x-amz-content-sha256 more than once')
    value = sent[0]

    # Step 2: a body signed in chunks cannot be signed again here
    if value in SIGNED_CHUNKS:
        raise SigningError(
            f'its body is signed in chunks ({value}), which the proxy cannot sign again: '
            f'send it with x-amz-content-sha256 {UNSIGNED_PAYLOAD}'
        )

    # Step 3: a body not hashed, or hashed whole
    if value in (UNSIGNED_PAYLOAD, STREAMING_UNSIGNED_TRAILER) or _SHA256_HEX.fullmatch(value):
        return value
    raise SigningError(
        f'its x-amz-content-sha256 is none the signer takes: {UNSIGNED_PAYLOAD}, '
        f'{STREAMING_UNSIGNED_TRAILER} or a SHA-256 in hex'
    )


class _Key:
    """
    What a request is signed with, checked: the connection's rendered values.

    Attributes:
        access_key: The access key id, which the scope names.
        secret: The secret access key; it signs and is never written anywhere.
        region: The region, which the scope names.
        service: The service, which the scope names.
        token: The session token, or None when the connection holds none.
    """

    __slots__ = ('access_key', 'secret', 'region', 'service', 'token')

    def __init__(self, values: Mapping[str, str]) -> None:
        """
        Args:
            values: The ``sign`` placement's values, rendered.

        Raises:
            SigningError: A value missing, or one the scope or a header cannot
                carry; the message names the value, never what it holds.
        """
        # Step 1: every required value, holding something
        for name in AwsSigV4.required:
            if not values.get(name):
                raise SigningError(f'the connection gives the aws-sigv4 signer no {name}')
        self.access_key = values['accessKeyId']
        self.secret = values['secretAccessKey']
        self.region = values['region']
        self.service = values['service']
        self.token: Optional[str] = values.get('sessionToken') or None

        # Step 2: what the scope and the headers carry, which a "/", a ","
        # or a line break would end early
        for name, text in (('accessKeyId', self.access_key), ('region', self.region), ('service', self.service)):
            if not _SCOPE_PART.fullmatch(text):
                raise SigningError(f"the connection's {name} holds a character a credential scope cannot carry")
        if self.token is not None and not _HEADER_SAFE.fullmatch(self.token):
            raise SigningError("the connection's sessionToken holds a character no header can carry")

    def __repr__(self) -> str:
        """Name the scope's parts only: the secret and the token never print."""
        return f'_Key(region={self.region!r}, service={self.service!r})'


class AwsSigV4(Signer):
    """
    AWS Signature Version 4, in the ``Authorization`` header, for S3 and the stores that speak its API.

    Attributes:
        name: ``aws-sigv4``.
        required: The access key id, the secret access key, the region and the service (``s3``).
        optional: An STS session token.
        drops: The engine's signature, its date and its session token (the
            engine's per-launch token): the signer writes each anew. Its
            ``x-amz-content-sha256`` stays: it is the payload hash.
    """

    name = 'aws-sigv4'
    required = frozenset({'accessKeyId', 'secretAccessKey', 'region', 'service'})
    optional = frozenset({'sessionToken'})
    drops = frozenset({'authorization', 'x-amz-date', 'x-amz-security-token'})

    def __init__(self, clock: Callable[[], datetime] = _utc_now) -> None:
        """
        Args:
            clock: Now, as an aware datetime (a naive one is read as UTC);
                a test pins it.
        """
        self._clock = clock

    def label_in(self, header: Callable[[str], Optional[str]]) -> Optional[str]:
        """
        The label, where the engine's AWS SDK puts its access key id: the ``Credential`` of its ``Authorization``.

        Args:
            header: A request header's value by name.

        Returns:
            The text between ``Credential=`` and the scope's first ``/``, or
            None when there is no ``Authorization`` or it is not a SigV4 one
            (``AWS4-HMAC-SHA256 Credential=<label>/<date>/<region>/<service>/aws4_request, ...``).
        """
        found = _ENGINE_AUTHORIZATION.match(header('authorization') or '')
        return found.group(1) if found else None

    def check_origin(self, origin: str, values: Mapping[str, str]) -> None:
        """
        Refuse an AWS endpoint with a path or that is a bucket's own host, and a path that is not plain segments.

        Path-style requests name their bucket first in the path the rules
        judge. A virtual-hosted bucket host (``<bucket>.s3.<region>.
        amazonaws.com``) is read by AWS as that bucket, so a granted bucket's
        name in the path would become a key prefix in another one. On AWS's
        own domains the host must be a service endpoint: its first label
        names S3 and no later one does (a bucket host's bucket comes first,
        and S3's label after it, whatever the bucket is called), and it
        takes no path (one there could name a bucket the same way). Another
        store may sit behind a reverse proxy at a path (MinIO or Ceph at
        ``https://host/s3``): its endpoint may carry that path, plain
        segments of letters, digits, ``-``, ``.``, ``_`` and ``~`` (never
        ``.`` or ``..``, never an escape), which the relay sends in front of
        the engine's path and the signature covers. The path is the
        connection's, chosen by its owner, never the request's; the rules
        judge the bucket after it. Another store's virtual hosts cannot be
        told apart, which its connection's description warns of. An S3 interface endpoint
        (``bucket.vpce-<id>.s3.<region>.vpce.amazonaws.com``, AWS PrivateLink)
        is taken: its ``bucket.`` is a literal label of a path-style endpoint,
        not a bucket, and its requests are signed for the region its host
        names. Its ``accesspoint.`` and ``control.`` forms are not.

        Args:
            origin: The grant's origin, as the request is sent to it.
            values: The ``sign`` placement's values, rendered.

        Raises:
            SigningError: An AWS endpoint with a path or a bucket host's, or
                a path that is not plain segments.
        """
        # A fully qualified name's trailing dot names the same host: the checks read it without
        host = (urlsplit(origin).hostname or '').lower().rstrip('.')
        path = urlsplit(origin).path.rstrip('/')
        if path and host.endswith(_AWS_DOMAINS):
            raise SigningError("the connection's endpoint holds a path: name the S3 service's root, with no path")
        if path and not all(
            segment not in ('.', '..') and _PREFIX_SEGMENT.fullmatch(segment) for segment in path[1:].split('/')
        ):
            raise SigningError(
                'the connection\'s endpoint path is not plain segments of letters, digits, "-", ".", "_" or "~"'
            )
        # An interface endpoint's "bucket." is a literal label of a path-style endpoint, not a bucket
        if _INTERFACE_ENDPOINT.fullmatch(host):
            return
        labels = host.split('.')
        service = bool(_S3_LABEL.fullmatch(labels[0])) and not any(_S3_LABEL.fullmatch(label) for label in labels[1:])
        if host.endswith(_AWS_DOMAINS) and not service:
            raise SigningError(
                "the connection's endpoint is a bucket's own host: name the S3 service endpoint, such as "
                'https://s3.us-east-1.amazonaws.com'
            )

    def engine_token_in(self, header: Callable[[str], Optional[str]]) -> Optional[str]:
        """
        The engine's per-launch token, where the engine's AWS SDK puts its session token: ``x-amz-security-token``.

        Args:
            header: A request header's value by name.

        Returns:
            The token, or None when the header is absent or empty.
        """
        return header('x-amz-security-token') or None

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
        The headers to send: these, less what the engine signed with, signed with the connection's key.

        Args:
            method: The request's method.
            url: The upstream URL exactly as it is sent.
            headers: The headers going upstream, Content-Length final.
            values: The ``sign`` placement's values, rendered.
            target: The request line's target as it goes on the wire (the
                relay sends it verbatim: httpx would resolve a dot segment and
                escape characters again); None: the URL's own path and query.

        Returns:
            The engine's other headers, then ``x-amz-date``,
            ``x-amz-content-sha256``, ``x-amz-security-token`` (with a
            session token) and ``authorization``, each once.

        Raises:
            SigningError: A request to a service other than S3, a body signed
                in chunks, a payload hash the signer does not take, a value
                missing or one no header can carry.
        """
        # Step 1: the key, the payload hash and the time. An interface
        # endpoint is signed for the region its host names: AWS checks the
        # scope against the endpoint's own region
        key = _Key(values)
        region = interface_region(f'{url.scheme}://{url.host}')
        if region is not None:
            key.region = region
        payload = _payload_hash(headers)
        now = self._clock()
        now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
        stamp, day = now.strftime('%Y%m%dT%H%M%SZ'), now.strftime('%Y%m%d')

        # Step 2: the headers sent: the engine's, less every one the signer
        # writes (httpx writes the Host from the URL), then the signer's own
        sent = [(name, value) for name, value in headers if name.lower() not in _WRITTEN]
        sent.append(('x-amz-date', stamp))
        sent.append(('x-amz-content-sha256', payload))
        if key.token is not None:
            sent.append(('x-amz-security-token', key.token))

        # Step 3: the signed headers, each name's values in the order they go
        signed: Dict[str, List[str]] = {'host': [url.netloc.decode('ascii')]}
        for name, value in sent:
            lower = name.lower()
            if lower.startswith('x-amz-') or lower in _SIGNED_PLAIN:
                signed.setdefault(lower, []).append(_canonical_value(value))
        names = sorted(signed)
        signed_headers = ';'.join(names)

        # Step 4: the canonical request over the path and query as sent. A
        # header's value goes in as its bytes travel (the relay sends each as
        # latin-1), so the hash covers exactly what the provider receives
        path, _, query = (url.raw_path if target is None else target).decode('ascii').partition('?')
        canonical = '\n'.join(
            (
                method.upper(),
                _canonical_uri(key.service, path),
                _canonical_query(query),
                ''.join(f'{name}:{",".join(signed[name])}\n' for name in names),
                signed_headers,
                payload,
            )
        )
        try:
            canonical_bytes = canonical.encode('latin-1')
        except UnicodeEncodeError:
            raise SigningError('a header it carries holds a character no header can carry') from None

        # Step 5: the string to sign, and its signature with the day's key
        scope = f'{day}/{key.region}/{key.service}/aws4_request'
        to_sign = '\n'.join((ALGORITHM, stamp, scope, _sha256_hex(canonical_bytes)))
        signature = hmac.new(
            _signing_key(key.secret, day, key.region, key.service), to_sign.encode('utf-8'), hashlib.sha256
        ).hexdigest()

        # Step 6: the Authorization, written once beside the rest
        sent.append(
            (
                'authorization',
                f'{ALGORITHM} Credential={key.access_key}/{scope}, '
                f'SignedHeaders={signed_headers}, Signature={signature}',
            )
        )
        return sent


#: The signer the proxy runs; registered where the proxy's signers are wired (:func:`ai.egress.signers.register`).
SIGNER = AwsSigV4()
