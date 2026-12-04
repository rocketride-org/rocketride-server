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
The HTTP relay: a request from an engine, sent on with the real key (egress proxy plan §6.1).

``/h/<type>/<path>`` is relayed to the type's upstream with the label
swapped for the connection's real credential. What it guarantees:

- **The node never holds a key.** The label arrives in ``x-rr-credential``
  (from the base classes' client hooks) or, for a client with no hook, in the
  type's own slot (a header, a query parameter, a path prefix). The relay
  deletes every credential-shaped header the engine sent and writes the
  connection's fields into every placement the type names. A label anywhere
  else (a body, another header) is sent on as it is, so a node cannot get a
  key written into a message it sends.
- **Only what the type allows goes on.** A type's allow and deny rules are
  matched against the raw path the relay forwards and the headers it sends,
  the connection's credential among them (:mod:`ai.egress.rules`),
  ``$scopes`` standing for the node's granted targets; a path a server could
  read another way, or a query parameter whose decoded name or value holds a
  control character (400 ``bad_query``), is refused before any rule is
  tried. A type with no rules forwards its query as sent. Where the type says
  a request's JSON body names targets (``bodyTargets``), every target it
  names must be one of the grant's (:func:`check_body`).
- **Nothing is buffered but what must be read.** The request body streams
  upstream as it arrives and the response streams back as it arrives, each
  SSE event on its own; bodies are relayed as raw bytes, never decoded or
  re-encoded. A body whose targets are checked is read whole first (up to
  :data:`~ai.egress.usage.MAX_JSON`) and sent exactly as read.
- **A refusal never reaches the upstream.** An unknown type, a missing or
  malformed label, an engine the proxy does not recognise, a label its engine
  may not use, or a request the type's rules refuse is answered here with a
  JSON error, before anything is sent on.
- **A connection cannot aim the proxy inward.** The server's upstream client
  is built ``public_only``: an origin is reached over TLS, at a public address
  checked as the CONNECT listener checks one, and connected to at the address
  that passed. Where private addresses are allowed, loopback and the private
  ranges pass as well (plain http to those only); link-local and metadata
  addresses never do.
- **A connection that lists origins fails over only when nothing went out.**
  A type with an ``originList`` (ArangoDB's coordinators) lets its
  connection name several; a request goes to the connection's current one
  (:class:`CurrentOrigins`) and moves to the next only when that one could
  not be reached or connected to in time, never once any of the request was
  sent. A request that finds no connection free in this proxy's own pool is
  answered as before (504 ``upstream_timeout``: nothing was sent, so a node
  may send it again) and moves nothing: that is the proxy's state, not the
  origin's.
- **A request may name its host only where its type says so.** A type with a
  ``hostPattern`` (Pinecone's per-index data plane) lets a request name its
  host in ``x-rr-host``: one of the type's patterns, IDNA-encoded once, sent
  to ``https://<host>`` on 443 under the usual roots, the destination check
  and the type's own rules and placements (:func:`requested_host`). A type
  with none refuses a request that names one, and the header never goes
  upstream.

OAuth refresh and re-signing are added with E3 (plan §15).
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import json
import logging
import hashlib
import ipaddress
import re
import socket
import ssl
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import (
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
)
from urllib.parse import quote, quote_plus, unquote_plus, urlsplit

import anyio
import httpcore
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from .credential_types import (
    ConnectionFieldError,
    CredentialType,
    CredentialTypes,
    FieldMissing,
    pattern_host,
    pem_problem,
)
from .destination import (
    DestinationRefused,
    NameUnresolved,
    Resolver,
    check_proxy_name,
    is_private,
    resolve_destination,
)
from .flows import FlowError
from .identity import EngineRef, Grant, Identity, IdentityError

# CREDENTIAL_HEADER and ENGINE_HEADER live beside the label (so the engine's
# client names them without importing this module); this module still offers
# them under its own name, as its readers import them from here
from .label import CREDENTIAL_HEADER, ENGINE_HEADER, HOST_HEADER, LabelError, parse_label
from .listing import LISTINGS, MAX_LISTING, Listing, ListingError, filter_listing
from .rules import (
    PATH_SAFE,
    BodyShapeError,
    BodyTarget,
    RuleError,
    holds_control,
    is_scope_pattern,
    normalized_path,
    object_path_verdict,
    path_ambiguity,
    query_pairs,
    scope_pattern_problem,
    scopes_admit,
    usable_target,
)
from .signers import SigningError
from .trust import OperatorRoots, http_context
from .upstream_proxy import (
    ProxyTunnelError,
    UpstreamProxy,
    UpstreamProxyError,
    bypasses,
    through_proxy,
    tunnel_httpcore,
    tunnels_by_name,
)
from .usage import MAX_JSON, Usage, add_stream_usage, make_tap

_log = logging.getLogger(__name__)

#: The port a URL with none uses, by scheme: a redirect to ``https://h:443`` is on ``https://h``.
_DEFAULT_PORTS = {'http': 80, 'https': 443}

#: Hop-by-hop headers (RFC 9110 §7.6.1), never relayed in either direction.
HOP_BY_HOP = frozenset(
    {
        'connection',
        'keep-alive',
        'proxy-authenticate',
        'proxy-authorization',
        'proxy-connection',
        'te',
        'trailer',
        'transfer-encoding',
        'upgrade',
    }
)

#: Request headers that carry a credential, the proxy's own proof, or the host a request names for
#: the proxy (``x-rr-host``, read by :func:`requested_host`); never sent upstream, on any relay.
CREDENTIAL_SHAPED = frozenset({'authorization', 'x-api-key', 'api-key', CREDENTIAL_HEADER, ENGINE_HEADER, HOST_HEADER})

#: Methods that carry no body unless the engine said it sends one.
_BODYLESS = frozenset({'GET', 'HEAD', 'DELETE', 'OPTIONS'})

#: The encodings a usage tap can read from its copy (usage.py's decoder).
_TAP_ENCODINGS = frozenset({'gzip', 'x-gzip', 'deflate', 'identity'})

#: The last path segment of the endpoints that take ``stream_options.include_usage``
#: (``/v1/chat/completions``, ``/v1/completions``). The Responses API refuses
#: the field (its ``stream_options`` has ``include_obfuscation`` only) and
#: reports usage in ``response.completed`` unasked.
_INCLUDE_USAGE_ENDPOINT = 'completions'

#: A label as it may sit in a path the engine sent, plain or with its ``~``
#: escaped; masked in the audit line (label.py's three parts).
_LABEL_SHAPED = re.compile(r'[0-9a-f]{32}(?:~|%7e)[A-Za-z0-9_-]{1,64}(?:~|%7e)[a-z0-9_.]*', re.IGNORECASE)

#: The longest text one audit field keeps.
_AUDIT_FIELD_MAX = 1024

#: What a header value may not hold: anything but tab and printable ASCII. A
#: line break or NUL would end the header early, and httpx writes a header in
#: ASCII, so any other character would fail the request after the checks; a
#: substituted field that holds one is refused.
_HEADER_UNSAFE = re.compile(r'[^\t\x20-\x7e]')

#: The shortest secret a response header is searched for anywhere in: a
#: shorter one would turn up by chance inside ordinary values, so it is
#: matched only as a header's whole value or one of its tokens.
_LEAK_MIN = 8

#: What separates a response header's tokens, where a short secret is looked
#: for: list and parameter separators, and the ``=``, ``&`` and ``?`` of a
#: cookie's assignment or an echoed query, so a value assigned there is a token.
_HEADER_TOKENS = re.compile(r'[\s,;=&?]+')

#: Response headers a body cannot be read without: one that holds a secret
#: withholds the response, rather than relaying the body without it.
#: (``transfer-encoding`` is hop-by-hop and never relayed in any case.)
_REPRESENTATION = frozenset({b'content-encoding', b'content-type', b'content-length', b'transfer-encoding'})

#: The scheme of the request a connection is opened for, set by the public
#: transport around each request and read where the connection is opened.
_SCHEME: contextvars.ContextVar[str] = contextvars.ContextVar('egress_upstream_scheme', default='https')


def _printable(text: str) -> str:
    """
    Text an audit field can carry: one token, on one line, of bounded length.

    Args:
        text: The text, which may come from the engine or the provider.

    Returns:
        The text cut to :data:`_AUDIT_FIELD_MAX`, every space or control character made ``_``.
    """
    return ''.join(c if c.isprintable() and not c.isspace() else '_' for c in text[:_AUDIT_FIELD_MAX])


def _audit_target(url: str) -> Tuple[str, str]:
    """
    The origin and path an audit line names for the URL a request went to.

    Args:
        url: The upstream URL, which carries the key when the provider takes
            it in the query.

    Returns:
        ``(scheme://host[:port], path)``: the origin without any user info, the
        path without its query, a label-shaped part of it masked; both empty
        when the URL does not parse.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return '', ''
    host = parts.netloc.rpartition('@')[2]
    origin = f'{parts.scheme}://{host}' if host else ''
    return _printable(origin), _printable(_LABEL_SHAPED.sub('<label>', parts.path))


@dataclass
class Traffic:
    """
    What one relayed request moved, handed to the meter when its response ends.

    It carries what the server needs to book the request on its control and
    to write its audit line, and nothing that could open the account: no key,
    no label, no header and no body.

    Attributes:
        provider: The credential type's name.
        status: The status the engine got: the upstream's, or the proxy's own
            when the upstream was not reached or its response was withheld.
        bytes_out: Request body bytes sent upstream.
        bytes_in: Response body bytes relayed back, as they travelled (encoded).
        usage: The provider's own token counts, when a tap could read them.
        engine_id: The calling engine launch, as the identity recognised it.
        control_id: The control the label names (``=control/<hex>``), from the grant.
        node_id: The node whose credential was used: the label's account part.
        method: The request's method.
        origin: The upstream's ``scheme://host[:port]``, without any user info.
        path: The upstream path, without its query; a label-shaped part masked.
        started: When the relay took the request, in seconds since the epoch.
        duration: Seconds from then until the response ended.
        grpc_status: For a gRPC stream (:mod:`ai.egress.grpc_relay`), the
            ``grpc-status`` it ended with, the proxy's own when it ended it;
            None for an HTTP request, or a stream that ended with none.
    """

    provider: str
    status: int
    bytes_out: int = 0
    bytes_in: int = 0
    usage: Optional[Usage] = None
    engine_id: str = ''
    control_id: str = ''
    node_id: str = ''
    method: str = ''
    origin: str = ''
    path: str = ''
    started: float = 0.0
    duration: float = 0.0
    grpc_status: Optional[int] = None

    def audit(self) -> str:
        """
        The request's audit line (plan §11, "Audit").

        Returns:
            ``name=value`` fields on one line: time, control, node, engine,
            provider, method, origin, path, status, bytes, duration and usage.
            Never a body, a header, a key or a label.
        """
        when = datetime.fromtimestamp(self.started, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'
        usage = 'none'
        if self.usage is not None:
            u = self.usage
            usage = (
                f'{_printable(u.model) or "unknown"}'
                f'/in:{u.input}/out:{u.output}/cache_read:{u.cache_read}/cache_write:{u.cache_write}'
            )
        fields = (
            ('time', when),
            ('control', self.control_id),
            ('node', self.node_id),
            ('engine', self.engine_id),
            ('provider', self.provider),
            ('method', self.method),
            ('origin', self.origin),
            ('path', self.path),
            ('status', self.status),
            *((('grpc_status', self.grpc_status),) if self.grpc_status is not None else ()),
            ('bytes_out', self.bytes_out),
            ('bytes_in', self.bytes_in),
            ('duration_ms', round(self.duration * 1000)),
            ('usage', usage),
        )
        return ' '.join(f'{name}={value}' for name, value in fields)

    def counters(self) -> Dict[str, int]:
        """
        The traffic as metering counters, named as plan §11 names them.

        Returns:
            Token counters from the usage, plus ``egress.bytes_out:<provider>``
            and ``egress.bytes_in:<provider>``; zero counts left out.
        """
        counts = dict(self.usage.counters()) if self.usage else {}
        if self.bytes_out:
            counts[f'egress.bytes_out:{self.provider}'] = self.bytes_out
        if self.bytes_in:
            counts[f'egress.bytes_in:{self.provider}'] = self.bytes_in
        return counts


#: Called once per request sent on, when its response ends or the upstream could
#: not be reached: (the grant, the traffic).
Meter = Callable[[Grant, Traffic], None]

#: Connect, read (no byte for this long), write and pool-wait limits, in seconds (plan §6.1).
DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=300.0, pool=30.0)


def upstream_timeout(ctype: CredentialType) -> httpx.Timeout:
    """
    The timeouts a type's requests go upstream with: its own (``timeouts``), else the relay's :data:`DEFAULT_TIMEOUT`.

    A type's read timeout covers a body going out too (a large upload), so
    the write timeout is the longer of the two.

    Args:
        ctype: The credential type.

    Returns:
        The timeouts.
    """
    own = ctype.timeouts
    if own.connect is None and own.read is None:
        return DEFAULT_TIMEOUT
    read = own.read or DEFAULT_TIMEOUT.read
    return httpx.Timeout(
        connect=own.connect or DEFAULT_TIMEOUT.connect,
        read=read,
        write=max(read, DEFAULT_TIMEOUT.write),
        pool=DEFAULT_TIMEOUT.pool,
    )


#: The header a refusal names its code and sentence in as well, for a client
#: that reads no body (a HEAD's answer has none): ``<code>: <sentence>``.
REFUSAL_HEADER = 'x-rr-proxy-error'


def _error(status: int, code: str, message: str) -> JSONResponse:
    """
    The proxy's own refusal, never the upstream's.

    Its code and sentence go in the JSON body and, for a client that reads
    no body (a HEAD's answer has none: an SDK's stat), in
    :data:`REFUSAL_HEADER` too, printable ASCII and 300 characters at most.
    Neither ever names a value.

    Args:
        status: The HTTP status.
        code: A stable error code.
        message: A sentence for the user.

    Returns:
        The JSON response.
    """
    reason = ''.join(c for c in f'{code}: {message}' if ' ' <= c <= '~')[:300]
    return JSONResponse(
        {'error': code, 'message': message},
        status_code=status,
        headers={'x-rr-proxy': 'refused', REFUSAL_HEADER: reason},
    )


def login_type_refusal(ctype: CredentialType) -> str:
    """
    Why a database login type is refused on an HTTP path (E6): the body of the 400 ``login_type``.

    The WebSocket lane refuses one before it accepts, so the engine sees an
    HTTP 403 with no body and never this sentence.

    Args:
        ctype: A login type (one with a ``protocol``).

    Returns:
        The sentence.
    """
    return f'The {ctype.name} connection is a database login: it is reached through the {ctype.protocol} listener'


class Refused(Exception):
    """
    A request the relay refuses before anything is sent: an HTTP status, a stable code and a sentence naming nothing secret.

    Attributes:
        status: The HTTP status.
        code: A stable error code.
    """

    def __init__(self, status: int, code: str, message: str) -> None:
        """
        Args:
            status: The HTTP status.
            code: The error code.
            message: A sentence for the user; never a key, a label or a target.
        """
        super().__init__(message)
        self.status = status
        self.code = code


def requested_host(ctype: CredentialType, named: Sequence[str]) -> Optional[str]:
    """
    The host a request names in ``x-rr-host`` (HTTP header or gRPC metadata), judged by its type's ``hostPattern``.

    The one judgement both relays make. A type with no ``hostPattern``
    refuses a request that names a host, never ignores it; one that does
    sends the request to ``https://<host>`` (443) when one of its patterns
    matches the encoded host (``credential_types.pattern_host``), and the
    refusal of one that does not names the type's patterns, never the
    request's value.

    Args:
        ctype: The request's type.
        named: Every value the request carries for the header, in order.

    Returns:
        The host as it is sent to (IDNA-encoded, lower case); None when the
        request names none, and it goes to the type's own origin.

    Raises:
        Refused: 403 ``host_not_allowed``: the type takes no named host, the
            header is given twice, or the host matches none of its patterns.
    """
    if not named:
        return None
    if not ctype.host_patterns:
        raise Refused(
            403,
            'host_not_allowed',
            f'The {ctype.name} credential is sent to its own origin only: its type declares no hostPattern '
            f'for {HOST_HEADER} to name a host of',
        )
    if len(named) > 1:
        raise Refused(403, 'host_not_allowed', f'The request names its host in {HOST_HEADER} more than once')
    host = pattern_host(ctype, named[0])
    if host is None:
        patterns = ', '.join(pattern.text for pattern in ctype.host_patterns)
        raise Refused(
            403,
            'host_not_allowed',
            f'The {ctype.name} credential is sent only to a host its hostPattern names: {patterns}',
        )
    return host


@dataclass(frozen=True)
class Rendered:
    """
    A type's handshake placements with a connection's fields written in: what a request carries upstream.

    Attributes:
        headers: ``(name, value)`` per header placement.
        query: ``(name, value)`` per query placement.
        path_prefix: The url placement's path prefix (``/bot<key>``), or ``''``.
        signed: For a type that signs, ``(name, value)`` per value its signer
            signs with that the connection holds (:mod:`ai.egress.signers`).
    """

    headers: Tuple[Tuple[str, str], ...] = ()
    query: Tuple[Tuple[str, str], ...] = ()
    path_prefix: str = ''
    signed: Tuple[Tuple[str, str], ...] = ()


def label_and_path(
    ctype: CredentialType, header: Callable[[str], Optional[str]], query: Callable[[str], Optional[str]], path: str
) -> Tuple[Optional[str], str]:
    """
    The label a request carries, and its path with a url placement's slot taken out.

    The hooks' ``x-rr-credential`` comes first; a client with no hook carries
    the label in the type's own slot: a header or query parameter, read
    without the value's literal text (``Bearer``), the user of a Basic
    credential (``Basic base64(<label>:)``), or the path where a url
    placement puts the key (``/bot<label>/...``). On a header two placements
    share, each reads the slot only when its own literal text is there. That
    path slot is taken out whichever way the label came, so the key is never
    written beside it.

    Args:
        ctype: The credential type.
        header: A request header's value by name.
        query: A query parameter's value by name.
        path: The path after ``/h/<type>``, from its first ``/``, raw.

    Returns:
        ``(label text or None, the path the type's rules and the upstream see)``.
    """
    # Step 1: a url slot leaves the path, whatever carries the label
    slot = None
    for placement in ctype.placements('url'):
        split = placement.split_path(path)
        if split is not None:
            slot, path = split

    # Step 2: the hook's header, else the first slot that holds one
    hooked = header(CREDENTIAL_HEADER)
    if hooked:
        return hooked, path
    for placement in ctype.auth:
        if placement.kind == 'header':
            found = placement.slot_text(header(placement.name))
        elif placement.kind == 'query':
            found = placement.value.label_in(query(placement.name))
        elif placement.kind == 'url':
            found = slot
        elif placement.kind == 'sign' and placement.signer is not None:
            # An SDK that signs carries the label where it puts its access key id
            found = placement.signer.label_in(header)
        else:
            continue
        if found:
            return found, path
    return None, path


def check_request(
    ctype: CredentialType,
    targets: Sequence[str],
    method: str,
    path: str,
    header_values: Callable[[str], Sequence[str]],
    query: str = '',
    whole_list: bool = False,
) -> Optional[Listing]:
    """
    Refuse a request the type's rules do not let through; say when it is the account's listing.

    Args:
        ctype: The credential type.
        targets: The grant's targets, which a rule's ``$scopes`` stands for.
        method: The request's method (``GET`` for a WebSocket's connect).
        path: The raw path the relay forwards, from its first ``/``, without the query.
        header_values: Every value sent upstream for a header name
            (:func:`header_values_in` over the list that is sent): a rule
            judges the credential written into a placement header, never the
            value the engine put there.
        query: The query sent upstream, without its ``?``: a rule's ``query`` and
            ``queryNames`` judge its parameters (``rules.query_pairs``).
        whole_list: ``targets`` are every one the connection lists (a
            per-call node's grant, ``Grant.whole_list``): a refused target is
            then the connection's to add; else it is not one of the node's own.

    Returns:
        The type's account listing (``scopeListing``) when the request is
        it and the grant holds a pattern: let through, judged by no rule,
        its answer to be filtered (``listing.filter_listing``); else None.

    Raises:
        Refused: 400 ``bad_query`` for a query parameter whose decoded name
            or value holds a control character, on a type whose rules are
            enforced (an unruled type's query goes on as sent); 403
            ``object_name_refused`` for an object path whose bucket segment
            or name cannot be sent safely (``rules.object_path_verdict``,
            each reason named); 403 ``request_not_allowed`` for an ambiguous
            path, or one the rules refuse. The message names the type, never
            the path, a target, a parameter or a header's value.
    """
    # Step 1: a type with no rule and no scopes lets every request through,
    # its query as sent: no rule runs, so nothing can be slipped past
    rules = ctype.rules
    if not rules.enforced:
        return None

    # Step 2: the query decoded once, as every rule reads it; a control
    # character in a name or a value is refused before any rule is tried, so
    # no rule's "$" or "." ever meets a "\n" or a "\r" (rules.holds_control)
    pairs = query_pairs(query)
    if any(holds_control(name) or holds_control(value) for name, value in pairs):
        raise Refused(
            400,
            'bad_query',
            f'A query parameter holds a control character once decoded: the {ctype.name} credential is not used for it',
        )

    # Step 3: a path a server could read as something no rule saw. On one of
    # the type's object paths (R261) the bucket is judged strictly and the
    # object's name goes as data, refused only for a reason named; any other
    # path is judged whole. Each way a server may read the path is one a deny
    # rule reads too: its unreserved escapes decoded (R337), and on an object
    # path the most lenient reading of all
    readings = [normalized_path(path)]
    structure: Tuple[str, ...] = ()
    verdict = object_path_verdict(path, ctype.object_paths) if ctype.object_paths else None
    if verdict is not None and verdict.fits:
        if verdict.refusal is not None:
            raise Refused(
                403, 'object_name_refused', f'{verdict.refusal}: the {ctype.name} credential is not used for it'
            )
        readings.extend(verdict.readings)
        structure = verdict.structure
    else:
        reason = path_ambiguity(path)
        if reason is not None:
            raise Refused(
                403,
                'request_not_allowed',
                f'The path holds {reason}, which a server may read another way: the {ctype.name} credential is not used for it',
            )

    # Step 3b: the account's listing (scopeListing), its own request only:
    # through for a grant holding a pattern ("*" lists every bucket), its
    # answer filtered to what the patterns name; judged here, by no rule
    listing = LISTINGS.get(ctype.scope_listing) if ctype.scope_listing else None
    if listing is not None and listing.matches(method, path, pairs):
        if targets is not None and any(
            is_scope_pattern(target) and scope_pattern_problem(target) is None for target in targets
        ):
            return listing
        # Worded by the list that holds no pattern: the connection's, or the node's own
        if whole_list:
            sentence = (
                f"The {ctype.name} connection names each {listing.noun} it reaches, so the account's are not "
                f'listed: ask its owner to add a pattern ("*" for every {listing.noun})'
            )
        else:
            sentence = (
                f"This node names each {ctype.name} {listing.noun} it reaches, so the account's are not listed: "
                f'its configuration may name a pattern its connection holds ("*" for every {listing.noun})'
            )
        raise Refused(403, 'request_not_allowed', sentence)

    # Step 4: deny wins; an allow list must match; scopes with no allow list allow nothing
    try:
        permitted = rules.matcher(targets).permits(method, path, header_values, pairs, readings, structure)
    except RuleError:
        permitted = False
    # On an object path, a bucket the grant does not hold (by name, or by a
    # pattern on a type that takes them) is named, so a tool's caller (often
    # a model) can act on it: the name it sent, never the list
    if (
        not permitted
        and verdict is not None
        and verdict.fits
        and targets is not None
        and not scopes_admit(targets, verdict.scope, patterns=ctype.scope_patterns)
    ):
        # Worded by the list it is missing from: the connection's (a per-call node is
        # granted every target it lists) or the node's own (its configuration names them)
        if whole_list:
            sentence = f'The {ctype.name} connection does not list "{verdict.scope}": name one it lists, or ask its owner to add it'
        else:
            sentence = (
                f'This node is not set to reach "{verdict.scope}": its configuration names the {ctype.name} '
                'targets it may reach, each one its connection lists'
            )
        raise Refused(403, 'request_not_allowed', sentence)
    if not permitted:
        raise Refused(403, 'request_not_allowed', f'The {ctype.name} credential does not allow this request')
    return None


def _unique_members(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    """
    One object of a JSON body, refused when it names a member twice.

    Python's parser keeps the last of two same-named members and a server
    may keep the first, so the target judged here and the one the server
    reads could differ.

    Raises:
        ValueError: A member named twice.
    """
    members = dict(pairs)
    if len(members) != len(pairs):
        raise ValueError('a member named twice')
    return members


def _no_constant(name: str) -> Any:
    """
    Refuse ``NaN``, ``Infinity`` and ``-Infinity``, which Python's parser takes and JSON does not.

    Raises:
        ValueError: Always.
    """
    raise ValueError(f'{name} is not JSON')


async def read_whole_body(request: Request, ctype: CredentialType) -> bytes:
    """
    A request's whole body, read for a check of the targets it names: :data:`MAX_JSON` bytes at most.

    Args:
        request: The engine's request.
        ctype: The credential type, which a refusal names.

    Returns:
        The body's bytes, exactly as the engine sent them.

    Raises:
        Refused: 413 ``request_too_large`` for a body declared or found to be
            over the limit; it is never sent on in part.
    """
    too_large = Refused(
        413,
        'request_too_large',
        f'The {ctype.name} request body is over the {MAX_JSON // (1024 * 1024)} MiB the proxy reads to check it',
    )
    length = request.headers.get('content-length', '')
    if length.isdigit() and int(length) > MAX_JSON:
        raise too_large
    chunks: List[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_JSON:
            raise too_large
        chunks.append(chunk)
    return b''.join(chunks)


def check_body(ctype: CredentialType, entries: Sequence[BodyTarget], targets: Sequence[str], body: bytes) -> None:
    """
    Refuse a JSON body that names a target the grant does not hold.

    An empty body names nothing. Any other must be JSON as a server reads it:
    UTF-8, no member named twice in one object, no ``NaN`` or ``Infinity``.
    Every value found at an entry's paths must then be text that is one of
    the grant's usable targets; a path that finds nothing is fine, and a
    body holding anything but an object (or ``null``) where a path reads
    one is refused (``rules.BodyPath.values``).

    Args:
        ctype: The credential type.
        entries: Its ``bodyTargets`` entries that match the request.
        targets: The grant's targets.
        body: The whole body, as read.

    Raises:
        Refused: 403 ``request_not_allowed`` for a body that is not JSON, one
            in another shape where a path reads, or one naming anything else.
            The message names the type, never a value or a target.
    """
    # Step 1: the body as JSON, read as strictly as a server reads it
    if not body:
        return
    try:
        document = json.loads(body.decode('utf-8'), object_pairs_hook=_unique_members, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        # ValueError covers a body that is not UTF-8; RecursionError, nesting past the parser's limit
        raise Refused(
            403, 'request_not_allowed', f'The {ctype.name} credential sends this request with a JSON body only'
        ) from None

    # Step 2: every value at every path, one of the grant's targets; a body
    # holding anything else on the way there (an object written as an array
    # of its fields, which a server reads too) is refused, never read past
    granted = frozenset(target for target in targets if usable_target(target))
    try:
        for entry in entries:
            for value in entry.values(document):
                if not isinstance(value, str) or value not in granted:
                    raise Refused(
                        403,
                        'request_not_allowed',
                        f'The {ctype.name} credential does not allow a body naming that target',
                    )
    except BodyShapeError:
        raise Refused(
            403,
            'request_not_allowed',
            f'The {ctype.name} credential does not allow a body holding anything but an object where a target may be named',
        ) from None


def _path_value(value: Optional[str]) -> Optional[str]:
    """A field's value as a path carries it: escaped, so it stays inside one segment."""
    return None if value is None else quote(value, safe=PATH_SAFE)


def render_auth(ctype: CredentialType, grant: Grant) -> Rendered:
    """
    The type's header, query and url placements, with the connection's fields written in.

    An optional placement (``"optional": true``) naming a field the
    connection leaves out or empty is left out whole: a keyless connection
    sends no ``Authorization`` at all, never a bare ``Bearer``. The engine's
    own header in that slot is dropped all the same (:func:`_upstream_headers`).
    A Basic placement writes ``Basic base64(user:password)`` as requests does,
    left out (when optional) for an empty user; an empty password is written.

    Args:
        ctype: The credential type.
        grant: The connection's fields, secret and plain.

    Returns:
        The rendered placements.

    Raises:
        Refused: 403 ``credential_incomplete`` for a field the connection
            does not hold that a placement other than an optional one
            names (named, never a value), 403 ``unsupported_credential``
            for a value no header can carry (a Basic user holding ``:``, a
            Basic user or password outside Latin-1 among them).
    """
    headers: List[Tuple[str, str]] = []
    query: List[Tuple[str, str]] = []
    prefix = ''
    signed: List[Tuple[str, str]] = []
    try:
        for placement in ctype.auth:
            if placement.left_out(grant.value):
                continue
            if placement.kind == 'sign' and placement.signer is not None:
                # What the signer signs with: every value it needs, and each
                # one it may take that the connection holds
                for name, template in placement.values:
                    try:
                        signed.append((name, template.render(grant.value)))
                    except FieldMissing:
                        if name in placement.signer.required:
                            raise
            elif placement.kind == 'header':
                # base64 is ASCII (an encoded value, a Basic credential), so it always passes the check below
                value = placement.write(grant.value)
                if _HEADER_UNSAFE.search(value):
                    raise Refused(
                        403, 'unsupported_credential', f'The {ctype.name} connection holds a value no header can carry'
                    )
                headers.append((placement.name, value))
            elif placement.kind == 'query':
                query.append((placement.name, placement.value.render(grant.value)))
            elif placement.kind == 'url':
                prefix = placement.value.render(lambda name: _path_value(grant.value(name)))
    except FieldMissing as missing:
        raise Refused(
            403, 'credential_incomplete', f'The {ctype.name} connection has no {missing.name} field'
        ) from None
    except ConnectionFieldError as unwritable:
        # A Basic user holding ":", or a user or password outside Latin-1: named, never quoted
        raise Refused(403, 'unsupported_credential', f"The {ctype.name} connection's {unwritable}") from None
    return Rendered(tuple(headers), tuple(query), prefix, tuple(signed))


@dataclass(frozen=True)
class SecretTexts:
    """
    The forms a connection's secrets travel in, to keep any of them out of the response headers that go back to the engine.

    Attributes:
        anywhere: The forms of a secret at least :data:`_LEAK_MIN` long,
            searched for anywhere in a value.
        whole: The forms of a shorter one, which would turn up by chance
            inside ordinary values: matched only as a whole value or one of
            its tokens.
    """

    anywhere: FrozenSet[str] = frozenset()
    whole: FrozenSet[str] = frozenset()

    def found_in(self, value: str) -> bool:
        """
        Whether a response header's value holds a secret.

        Args:
            value: The header's value, its bytes read as latin-1.

        Returns:
            True when a long secret's form is anywhere in it, or a short
            one's is the whole value or one of its tokens (split on
            whitespace, ``,``, ``;``, ``=``, ``&`` and ``?``: the value of
            ``api_key=<key>`` or of an echoed query parameter is a token).
        """
        if any(text in value for text in self.anywhere):
            return True
        if not self.whole:
            return False
        return value.strip() in self.whole or any(token in self.whole for token in _HEADER_TOKENS.split(value))


def secret_texts(grant: Grant, ctype: Optional[CredentialType] = None) -> SecretTexts:
    """
    The forms a connection's secrets travel in: as written, path-escaped, query-encoded and in base64.

    With the type, a header placement that base64-encodes a value with text
    around the secret (``"Bearer $apikey"``) adds the encoded rendered value
    too: its base64 is not the base64 of the secret alone. So does a Basic
    placement reading a secret field (``Basic base64(user:password)``).

    Args:
        grant: The grant.
        ctype: The connection's type, or None.

    Returns:
        Each secret field's value as written (and as a header's UTF-8 bytes
        read as latin-1 show it), path-escaped (``%20`` for a space, as a url
        placement writes it) and query-encoded (``+``, as :func:`urlencode`
        writes a query placement): searched for anywhere when the value is at
        least :data:`_LEAK_MIN` long, else matched whole. An empty value is
        left out.
    """
    anywhere, whole = set(), set()
    for value in grant.secrets.values():
        if not value:
            continue
        # surrogatepass: a value no strict encoder writes still has its forms,
        # and this filter never fails a response over one
        forms = {
            value,
            value.encode('utf-8', 'surrogatepass').decode('latin-1'),
            quote(value, safe=PATH_SAFE, errors='surrogatepass'),
            quote_plus(value, errors='surrogatepass'),
            # as a base64 placement writes a value that is the secret alone
            base64.b64encode(value.encode('utf-8', 'surrogatepass')).decode('ascii'),
        }
        (anywhere if len(value) >= _LEAK_MIN else whole).update(forms)
    # Each base64 header placement (an encoded value, a Basic credential) that reads a secret field, as it is written
    for placement in ctype.auth if ctype is not None else ():
        if placement.kind != 'header' or (placement.encoding != 'base64' and placement.basic is None):
            continue
        if not set(placement.reads) & set(grant.secrets):
            continue
        try:
            encoded = placement.write(grant.value)
        except (FieldMissing, ConnectionFieldError):
            continue
        # A Basic credential's base64 alone: found inside an echoed "Basic ..." as well
        if placement.basic is not None:
            encoded = encoded.partition(' ')[2]
        if encoded:
            (anywhere if len(encoded) >= _LEAK_MIN else whole).add(encoded)
    return SecretTexts(frozenset(anywhere), frozenset(whole))


def _upstream_headers(request: Request, ctype: CredentialType, rendered: Rendered) -> List[Tuple[str, str]]:
    """
    The headers sent upstream: the engine's, less hop-by-hop and credential-shaped ones, plus the type's.

    The type's header rules judge this list (:func:`header_values_in`), with
    the upstream's ``host`` before it (httpx writes that one from the URL),
    so every header the relay sets is set here. The one exception is the
    ``content-length`` of a body the relay holds whole (one read for the
    targets it names, or one rewritten to ask for usage), set once that body
    is read, which happens only for a request the rules let through.

    Args:
        request: The engine's request.
        ctype: The credential type.
        rendered: Its placements, written.

    Returns:
        The header list.
    """
    # Step 1: everything the engine sent that is neither hop-by-hop, nor a
    # credential, nor one of the type's own slots, nor ``host`` (httpx sets it)
    drop = HOP_BY_HOP | CREDENTIAL_SHAPED | {'host'} | {p.name for p in ctype.placements('header')}
    signing = ctype.signing
    if signing is not None and signing.signer is not None:
        # The engine's signature, and what it signed with: the signer writes them anew
        drop = drop | signing.signer.drops
    headers = [(k, v) for k, v in request.headers.items() if k.lower() not in drop]

    # Step 2: the connection's credential in the type's header slots
    headers.extend(rendered.headers)

    # Step 3: a usage tap can read only what it can decode: ask for nothing else
    if ctype.usage:
        headers = [(k, v) for k, v in headers if k.lower() != 'accept-encoding']
        headers.append(('accept-encoding', _tap_accept_encoding(request.headers.get('accept-encoding'))))
    return headers


def header_values_in(headers: Sequence[Tuple[str, str]]) -> Callable[[str], List[str]]:
    """
    Every value a header list holds for a name: what :func:`check_request` matches a header rule on.

    Args:
        headers: ``(name, value)`` pairs, as they go upstream.

    Returns:
        A lookup from a header name, in any case, to its values in the list's order.
    """

    def values(name: str) -> List[str]:
        """The values the list holds for one header name."""
        wanted = name.lower()
        return [value for key, value in headers if key.lower() == wanted]

    return values


def _upstream_query(request: Request, ctype: CredentialType, rendered: Rendered) -> str:
    """
    The query string sent upstream, with the connection's credential in the type's query slots.

    Args:
        request: The engine's request.
        ctype: The credential type.
        rendered: Its placements, written.

    Returns:
        The query string, without its ``?``: the engine's own parameters
        byte for byte as it sent them (a ``%20`` stays ``%20``, a ``+`` a
        ``+``: a provider that reads ``+`` literally is asked for exactly
        what the engine asked for), then the type's slots. The rules judge
        this string and the request line carries it (R261).
    """
    # Step 1: the query as the engine sent it, from the scope: ``request.url``
    # is rebuilt from the decoded path, so a %3F in the path would move into
    # its query. A type with no query placement leaves it exactly as it came
    query = (request.scope.get('query_string') or b'').decode('latin-1')
    slots = {p.name for p in ctype.placements('query')}
    if not slots:
        return query

    # Step 2: a query placement replaces whatever the engine put in its slot
    # (by its name, decoded as a server reads it); an optional one left out
    # (render_auth) drops it all the same. Every other segment is kept as it
    # was sent, and the slots are added after, each name and value escaped
    kept = [part for part in query.split('&') if unquote_plus(part.partition('=')[0]) not in slots] if query else []
    added = [f'{quote(name, safe="")}={quote(value, safe="")}' for name, value in rendered.query]
    return '&'.join([*kept, *added])


#: The prefix of the headers the proxy marks its own answers with (``x-rr-proxy``,
#: ``x-rr-proxy-error``): never an upstream's, so a node that believes them
#: (``ai.egress.client.proxy_refusal``, objstore, azure) believes only the proxy.
PROXY_HEADER_PREFIX = b'x-rr-proxy'


def _response_headers(headers: Iterable[Tuple[bytes, bytes]]) -> List[Tuple[bytes, bytes]]:
    """
    The upstream's response headers as raw bytes, less hop-by-hop ones and the proxy's own, names lowercased.

    An upstream that sends ``x-rr-proxy: refused`` or ``x-rr-proxy-error``
    would have its own text reported as the proxy's refusal (and a real
    provider 401 read as anything but): every ``x-rr-proxy*`` header is the
    proxy's alone, so an upstream's is dropped.

    Args:
        headers: The upstream's raw headers.

    Returns:
        The header list, ready for an ASGI response.
    """
    return [
        (k.lower(), v)
        for k, v in headers
        if k.lower().decode('latin-1') not in HOP_BY_HOP and not k.lower().startswith(PROXY_HEADER_PREFIX)
    ]


def _tap_accept_encoding(value: Optional[str]) -> str:
    """
    The ``Accept-Encoding`` sent upstream when a usage tap reads the response: only encodings the tap can decode.

    Args:
        value: The engine's own header, or None.

    Returns:
        The engine's list less what the tap cannot read (``br``, ``zstd`` …),
        or ``identity`` when nothing is left.
    """
    if not value:
        return 'identity'
    kept = [part.strip() for part in value.split(',') if part.split(';', 1)[0].strip().lower() in _TAP_ENCODINGS]
    return ', '.join(kept) if kept else 'identity'


def _takes_include_usage(upstream_path: str) -> bool:
    """
    Whether an upstream endpoint accepts ``stream_options.include_usage``.

    Args:
        upstream_path: The path sent upstream, without the provider's prefix.

    Returns:
        True for chat completions and completions; False for everything else,
        the Responses API among them.
    """
    path = upstream_path.split('?', 1)[0].rstrip('/')
    return path.rsplit('/', 1)[-1] == _INCLUDE_USAGE_ENDPOINT


def _effective_port(port: Optional[int], scheme: str) -> Optional[int]:
    """
    A URL's port as it is reached: the one it names, or its scheme's default when it names none.

    Args:
        port: The port parsed from the URL, None when it names none (``0`` is a port it names).
        scheme: The URL's scheme, lower case.

    Returns:
        The port; None for a scheme with no default and no port named.
    """
    return _DEFAULT_PORTS.get(scheme) if port is None else port


def _rewrite_location(
    value: str, origin: str, provider: str, proxy_base: str, key_prefix: str = '', route_prefix: Optional[str] = None
) -> Optional[str]:
    """
    Point a redirect on the connection's own origin back through the proxy.

    A redirect to any other origin is left as it is, and no key goes with it:
    the engine's client follows it directly (its clients are built with
    ``trust_env=False``, so not through the CONNECT listener), and the client
    hooks strip both egress headers off any origin but the proxy's. Under the
    lockdown (E8) that direct hop fails; routing it through CONNECT is E8's.

    One origin is one scheme, host (in any case) and port, a port left out
    being its scheme's default: ``https://api.example:443/x`` is on
    ``https://api.example``.

    Args:
        value: The upstream's ``Location``.
        origin: The connection's upstream origin.
        provider: The credential type's name.
        proxy_base: The proxy's base URL as the engine reached it.
        key_prefix: The url placement's path prefix with the key in it
            (``/bot<key>``): taken out of a path that starts with it, so the
            engine is pointed at the proxy's path, never at the key.
        route_prefix: The proxy path the type is served under: ``/h/<type>``
            when None; ``''`` for a type served unprefixed (E4), whose
            redirects come back on the proxy's root.

    Returns:
        The ``Location`` to relay: as it came when it does not parse
        (``http://a]b/x``, which httpx accepts and ``urlsplit`` refuses).
        None, so the header is dropped as a header holding a secret is, for
        a path that runs on from the key's prefix inside the key's own
        segment (``/bot<key>abc``): the proxy has no path for it.
    """

    def keyless(path: str) -> Optional[str]:
        # A path under the key's prefix is the proxy's path below it: the
        # prefix alone, or followed by "/", a query or a fragment. One that
        # runs on in the key's segment is under no proxy path: None
        if key_prefix and path.startswith(key_prefix):
            path = path[len(key_prefix) :]
            if path[:1] not in ('', '/', '?', '#'):
                return None
        return path

    route = f'/h/{provider}' if route_prefix is None else route_prefix

    # Step 1: an absolute URL on the connection's own origin goes through the
    # proxy. A scheme-relative one (``//host/path``) is on the origin's scheme,
    # so it is the same origin when its host is
    try:
        parts = urlsplit(value)
        own = urlsplit(origin)
        if parts.netloc:
            scheme = (parts.scheme or own.scheme).lower()
            # A port that does not parse raises here, and the value is relayed
            # as it came. Only a port left out is the scheme's default: an
            # explicit :0 is port 0, never the origin's
            same = (scheme, parts.hostname or '', _effective_port(parts.port, scheme)) == (
                own.scheme.lower(),
                own.hostname or '',
                _effective_port(own.port, own.scheme.lower()),
            )
    except ValueError:
        return value
    if parts.netloc:
        # Userinfo is never part of the origin: a Location carrying it is another origin
        if not same or '@' in parts.netloc:
            return value
        lead = f'{parts.scheme}:' if parts.scheme else ''
        rest = keyless('/' + value[len(f'{lead}//{parts.netloc}') :].lstrip('/'))
        if rest is None:
            return None
        return f'{proxy_base.rstrip("/")}{route}/{rest.lstrip("/")}'

    # Step 2: a path on the upstream's root is a path under the type's prefix.
    # The key's prefix itself (alone, or before a query or fragment) is the
    # type's root, which the route takes with its slash: /h/<type>/
    if value.startswith('/') and not value.startswith('//'):
        rest = keyless(value)
        if rest is None:
            return None
        if rest[:1] in ('', '?', '#'):
            rest = '/' + rest
        return f'{route}{rest}'

    # Step 3: a relative path already resolves under the type's prefix
    return value


class _RelayedResponse(StreamingResponse):
    """
    The upstream's response on its way to the engine, released however the sending ends.

    Starlette sends ``http.response.start`` before it starts the body. An
    engine that hangs up at that send (the send raises, or the task is
    cancelled) leaves the body generator unstarted, so its ``finally`` never
    runs; this response runs the release itself once the sending is over.
    """

    def __init__(
        self, content: AsyncIterator[bytes], release: Callable[[], Awaitable[None]], *, status_code: int
    ) -> None:
        """
        Args:
            content: The body, relayed as it arrives.
            release: Releases the upstream response and tells the meter; safe to call more than once.
            status_code: The upstream's status.
        """
        super().__init__(content, status_code=status_code)
        self._release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """
        Send the response, then release the upstream on every path, a failure or cancellation included.

        Raises:
            BaseException: Whatever the sending raised, cancellation included, after the release.
        """
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._release()


#: The most TLS settings (a CA, or the check off) the relay keeps a client for at once.
MAX_TLS_CLIENTS = 64


class TlsLease:
    """
    One request's hold on its upstream client (:meth:`TlsClients.lease`): given back once its response is closed.

    Attributes:
        client: The client the request goes upstream with.
    """

    __slots__ = ('client', '_owner', '_done')

    def __init__(self, client: httpx.AsyncClient, owner: Optional['TlsClients']) -> None:
        """
        Args:
            client: The client.
            owner: The clients that keep it; None for the shared client, which they never close.
        """
        self.client = client
        self._owner = owner
        self._done = False

    def done(self) -> None:
        """Give the client back; once only, however many paths call it."""
        if self._done:
            return
        self._done = True
        if self._owner is not None:
            self._owner._release(self.client)


def _no_tls_factory(_verify: Any) -> httpx.AsyncClient:
    """
    The factory of a :class:`TlsClients` given none: it refuses, so no caller falls back to an unchecked client.

    A plain ``httpx.AsyncClient`` here once stood in (review item 10, latent:
    no production path reached it): it had no destination check and no
    operator's proxy. A client for a connection's own TLS is built only by
    the service's factory (``create_upstream_client``).

    Raises:
        RuntimeError: Always.
    """
    raise RuntimeError("No client factory for a connection with its own TLS: build TlsClients with the service's")


class TlsClients:
    """
    The upstream clients for a store's own TLS (O7): the shared one, and one per CA or with the check off.

    A connection whose type reads ``tls`` may name a CA its store's
    certificate is checked against (beside the usual roots), or, on a
    signing type, turn the check off. Each such setting gets its own client
    (its own pool, since a pool's connections carry one TLS context), built
    by the service's factory with the same destination checks as the shared
    one, kept for :data:`MAX_TLS_CLIENTS` settings at most. A request holds
    its client by a lease (:meth:`lease`) until its response is closed: the
    oldest client, put out by a new setting, is closed once no request holds
    it, so a long stream on it (a reducto parse, a large download) is never
    cut. A connection with neither uses the shared client, exactly as
    before. A connection with the check off is logged once per keyring row.
    The service's stop closes every one (:meth:`aclose`); the shared client
    is the service's own to close.
    """

    def __init__(
        self,
        shared: httpx.AsyncClient,
        factory: Optional[Callable[[Any], httpx.AsyncClient]] = None,
        roots: Optional[OperatorRoots] = None,
    ) -> None:
        """
        Args:
            shared: The relay's shared upstream client.
            factory: Builds a client like the shared one from a TLS context
                (``create_upstream_client(verify=...)`` with the service's
                settings). None: a connection with its own CA or its check
                off is refused (:func:`_no_tls_factory`), never sent on a
                plain client, which would skip the destination check and
                the operator's proxy.
            roots: The operator's CA bundles (``trust.operator_roots``),
                trusted beside a connection's CA; none when None.
        """
        self._shared = shared
        self._roots = roots or OperatorRoots()
        self._factory = factory or _no_tls_factory
        self._clients: 'OrderedDict[Tuple[str, bool], httpx.AsyncClient]' = OrderedDict()
        self._warned: set = set()
        # How many requests hold each kept or retired client; a retired one
        # (put out of _clients) is closed when the last lets it go
        self._held: Dict[httpx.AsyncClient, int] = {}
        self._retired: Set[httpx.AsyncClient] = set()
        self._closing: Set['asyncio.Task[None]'] = set()
        self._closed = False

    def lease(self, ctype: CredentialType, grant: Grant) -> TlsLease:
        """
        The client a connection's request goes upstream with, held until :meth:`TlsLease.done`.

        Args:
            ctype: The connection's type.
            grant: The connection's grant: its plain fields hold the TLS settings.

        Returns:
            A lease on the shared client, or on the one for the connection's CA or check off.

        Raises:
            Refused: 403 ``unsupported_credential`` for a CA that is not PEM
                (refused at save; kept here for a row saved before); 503
                ``proxy_stopping`` once the clients are closed (the service is stopping).
        """
        client = self._client_for(ctype, grant)
        if client is self._shared:
            return TlsLease(client, None)
        self._held[client] = self._held.get(client, 0) + 1
        return TlsLease(client, self)

    def shared(self) -> TlsLease:
        """
        A lease on the shared client: certificates checked against the usual roots, whatever a connection's TLS says.

        A host a request names (``hostPattern``) is a provider's public host:
        a connection's own CA or verify switch is for its store's own
        endpoint, never for it.

        Returns:
            The lease, which gives nothing back when done.
        """
        return TlsLease(self._shared, None)

    def _client_for(self, ctype: CredentialType, grant: Grant) -> httpx.AsyncClient:
        """The shared client, or the kept (or newly built) one for the connection's CA or check off."""
        if ctype.tls is None:
            return self._shared
        ca = grant.fields.get(ctype.tls.ca) if ctype.tls.ca else None
        ca = ca if isinstance(ca, str) and ca.strip() else ''
        # A grant's plain fields hold a flag as "true" or "false" (task_identity._plain_fields)
        held = grant.fields.get(ctype.tls.verify) if ctype.tls.verify else None
        verify = not (held is False or (isinstance(held, str) and held.strip().lower() == 'false'))
        if not ca and verify:
            return self._shared
        if not verify and grant.row_id not in self._warned:
            self._warned.add(grant.row_id)
            _log.warning(
                "The %s connection %s does not verify its store's certificate (%s): anyone between the "
                'server and the store can pose as it and read the data both ways',
                ctype.name,
                grant.row_id or grant.account,
                urlsplit(grant.origin).hostname or '',
            )
        if self._closed:
            raise Refused(503, 'proxy_stopping', 'The egress proxy is stopping; try again')
        key = (hashlib.sha256(ca.encode('utf-8')).hexdigest() if ca else '', verify)
        client = self._clients.get(key)
        if client is not None:
            self._clients.move_to_end(key)
            return client
        if ca:
            problem = pem_problem(ctype.tls.ca, ca)
            if problem:
                raise Refused(403, 'unsupported_credential', f'The {ctype.name} connection cannot be used: {problem}')
        context = http_context(self._roots, ca_pem=ca, verify=verify)
        client = self._clients[key] = self._factory(context)
        if len(self._clients) > MAX_TLS_CLIENTS:
            # The oldest out; closed now if no request holds it, else when the last lets it go
            _, oldest = self._clients.popitem(last=False)
            if self._held.get(oldest):
                self._retired.add(oldest)
            else:
                self._close_later(oldest)
        return client

    def _release(self, client: httpx.AsyncClient) -> None:
        """A request let its client go (:meth:`TlsLease.done`); a retired one no request holds is closed."""
        left = self._held.get(client, 0) - 1
        if left > 0:
            self._held[client] = left
            return
        self._held.pop(client, None)
        if client in self._retired:
            self._retired.discard(client)
            self._close_later(client)

    def _close_later(self, client: httpx.AsyncClient) -> None:
        """Close a client on the running loop, the task kept until it ends (a dropped task may never run)."""
        task = asyncio.get_running_loop().create_task(client.aclose())
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    async def aclose(self) -> None:
        """
        Close every client kept or retired, and refuse new ones: the service's stop.

        A request still streaming on one ends now, as on the shared client,
        which the service closes beside these. Safe to call twice.
        """
        self._closed = True
        clients = [*self._clients.values(), *self._retired]
        self._clients.clear()
        self._retired.clear()
        self._held.clear()
        for client in clients:
            try:
                await client.aclose()
            except Exception as error:
                _log.debug('A TLS client did not close cleanly: %s', type(error).__name__)
        # Closes started on eviction, waited for so none outlives the stop
        if self._closing:
            await asyncio.gather(*self._closing, return_exceptions=True)


#: What a certificate check's message says, and the cause a 502 names for it (no host, no value).
_CERTIFICATE_CAUSES = (
    ('self-signed', 'its certificate is self-signed and no CA given for it trusts it'),
    ('unable to get local issuer', "its certificate's authority is not one the proxy trusts (give its CA)"),
    ('unable to get issuer', "its certificate's authority is not one the proxy trusts (give its CA)"),
    ('hostname mismatch', "its certificate is not valid for the endpoint's host name"),
    ('ip address mismatch', "its certificate is not valid for the endpoint's address"),
    ('expired', 'its certificate has expired'),
    ('not yet valid', 'its certificate is not valid yet'),
)


def unreachable_cause(error: BaseException) -> str:
    """
    Why the upstream could not be reached, as a cause class a person can act on: never a host, an address or a value.

    O7/O16: a bare "could not be reached" hid a TLS failure (a private CA,
    a self-signed store) behind what looked like a network fault.

    Args:
        error: httpx's transport error.

    Returns:
        A phrase: the TLS check and why, the TLS handshake, the host name's
        lookup, a refused connection, a timeout, or a broken connection.
    """
    seen = []
    current: Optional[BaseException] = error
    while current is not None and len(seen) < 8:
        seen.append(current)
        current = current.__cause__ or current.__context__
    # The operator's proxy (R368): its own words, naming it as scheme://host:port only
    for item in seen:
        if isinstance(item, (UpstreamProxyError, ProxyTunnelError)):
            return str(item)
    for item in seen:
        if isinstance(item, ssl.SSLCertVerificationError):
            text = f'{item.verify_message or ""} {item}'.lower()
            for marker, cause in _CERTIFICATE_CAUSES:
                if marker in text:
                    return f'the TLS check of its certificate failed: {cause}'
            return 'the TLS check of its certificate failed'
    text = ' '.join(str(item) for item in seen).lower()
    if 'certificate verify failed' in text:
        for marker, cause in _CERTIFICATE_CAUSES:
            if marker in text:
                return f'the TLS check of its certificate failed: {cause}'
        return 'the TLS check of its certificate failed'
    for item in seen:
        if isinstance(item, ssl.SSLError):
            return 'the TLS handshake failed'
        if isinstance(item, socket.gaierror):
            return "the endpoint's host name did not resolve (DNS)"
        if isinstance(item, ConnectionRefusedError):
            return 'the connection was refused'
        if isinstance(item, (TimeoutError, httpx.ConnectTimeout)):
            return 'the connection timed out'
    if 'getaddrinfo' in text or 'name or service not known' in text or 'nodename nor servname' in text:
        return "the endpoint's host name did not resolve (DNS)"
    if 'refused' in text:
        return 'the connection was refused'
    if isinstance(error, httpx.ConnectError):
        return 'no connection could be made'
    if isinstance(error, httpx.RemoteProtocolError):
        return 'it broke the HTTP protocol'
    return 'the connection broke'


#: The most keyring rows whose current origin :class:`CurrentOrigins` keeps: past it the one
#: used longest ago is dropped, and its connection's next request starts at its first origin.
MAX_CURRENT_ORIGINS = 10_000


class CurrentOrigins:
    """
    The origin each connection that lists several (``originList``) sends to now, by keyring row.

    python-arango's fallback host resolver, which the old graph_arango node
    ran: its client sent every request to one coordinator and, when that
    one could not be reached, moved to the next and stayed there. So here a
    request goes to its row's current origin, then, only while nothing of
    it has gone out, to each other origin once, in list order after the
    current one, wrapping; the one that answers is the row's current origin
    from then on. Kept in memory for the process, as the old client kept
    its host: a restart starts every row at its first origin, and so does a
    row whose list no longer names its current one. Bounded at
    :data:`MAX_CURRENT_ORIGINS` rows, the least recently used dropped
    first; a row at its first origin holds no entry. A grant of one origin,
    or of no row, keeps nothing. Safe from any thread.
    """

    def __init__(self, bound: int = MAX_CURRENT_ORIGINS) -> None:
        """
        Args:
            bound: The most rows kept.
        """
        self._bound = bound
        self._rows: 'OrderedDict[str, str]' = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        """How many rows hold an origin other than their first."""
        with self._lock:
            return len(self._rows)

    def order(self, grant: Grant) -> Tuple[str, ...]:
        """
        The origins one request tries, in order: its row's current one, then each other once in list order after it, wrapping.

        Args:
            grant: The request's grant (its ``origins`` and ``row_id``).

        Returns:
            Each of the grant's origins once; ``(grant.origin,)`` for a grant of one.
        """
        origins = grant.origins
        if len(origins) < 2:
            return (grant.origin,)
        current = None
        if grant.row_id:
            with self._lock:
                current = self._rows.get(grant.row_id)
                if current is not None:
                    self._rows.move_to_end(grant.row_id)
        start = origins.index(current) if current in origins else 0
        return origins[start:] + origins[:start]

    def answered(self, grant: Grant, origin: str) -> None:
        """
        One of a grant's origins answered a request: its row's current origin from now on.

        Args:
            grant: The request's grant.
            origin: The origin that answered.
        """
        if len(grant.origins) < 2 or not grant.row_id:
            return
        with self._lock:
            if origin == grant.origins[0]:
                self._rows.pop(grant.row_id, None)
                return
            self._rows[grant.row_id] = origin
            self._rows.move_to_end(grant.row_id)
            while len(self._rows) > self._bound:
                self._rows.popitem(last=False)


#: The process's current origins, which every relay app shares unless given its own: the
#: listener's and a connection's Test (which tries a row's origins as a run does).
CURRENT_ORIGINS = CurrentOrigins()


def create_http_app(
    *,
    identity: Identity,
    types: CredentialTypes,
    client: httpx.AsyncClient,
    peer_of: Callable[[Request], Optional[str]] = lambda request: request.client.host if request.client else None,
    meter: Optional[Meter] = None,
    tls_factory: Optional[Callable[[Any], httpx.AsyncClient]] = None,
    tls_clients: Optional[TlsClients] = None,
    current_origins: Optional[CurrentOrigins] = None,
) -> FastAPI:
    """
    The relay's ASGI app.

    Args:
        identity: Recognises the calling engine and resolves its labels.
        types: The credential types: where each one's credential goes and what it allows.
        client: The upstream client, shared by every request: its pool holds
            the expensive connections to providers. Built with
            ``follow_redirects=False`` and no automatic decompression in play,
            since bodies are relayed raw.
        peer_of: The address a request's connection comes from.
        meter: Called once per request sent on, when its response ends or
            the upstream could not be reached (with the proxy's own status),
            with the grant and what moved. It runs on the proxy's loop and
            must not block; an error in it is logged and never reaches the
            engine.
        tls_factory: Builds a client like ``client`` from a TLS context, for
            a connection with its own CA or with the check off (O7,
            :class:`TlsClients`); None: such a connection is refused
            (:func:`_no_tls_factory`), never sent on an unchecked client.
        tls_clients: Those clients, kept by the caller to share with another
            app (a connection's Test, R344 group 4b, uses the listener's, so
            it builds and leaves behind no client of its own); None builds
            them here from ``client`` and ``tls_factory``.
        current_origins: The origin each connection that lists several sends
            to now (``originList``); None shares the process's
            (:data:`CURRENT_ORIGINS`).

    Returns:
        The app, to serve on the proxy's own listener.
    """
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    tls_clients = tls_clients if tls_clients is not None else TlsClients(client, tls_factory)
    rotation = current_origins if current_origins is not None else CURRENT_ORIGINS

    @app.api_route(
        '/h/{provider_name}/{path:path}', methods=['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS']
    )
    async def relay(provider_name: str, path: str, request: Request) -> Response:
        """Relay one request to its type's upstream with the connection's credential (the raw path, never the decoded ``path``)."""
        # Step 1: the type; the request's time and duration start here
        started, clock = time.time(), time.perf_counter()
        provider = types.get(provider_name)
        if provider is None:
            refusal = types.refusal(provider_name)
            if refusal is not None:
                return _error(403, 'unsupported_credential_type', refusal)
            return _error(404, 'unknown_provider', f'The proxy knows no credential type named {provider_name!r}')
        # A database login (E6) has no HTTP upstream: its driver logs in at its protocol's listener
        if getattr(provider, 'protocol', None):
            return _error(400, 'login_type', login_type_refusal(provider))
        # A gRPC type is served by the gRPC listener only: its rules judge
        # gRPC method paths, never an HTTP request's
        if provider.transport != 'http':
            return _error(403, 'unsupported_credential_type', f'The {provider.name} credential is used over gRPC only')

        # Step 2: the path, taken raw, so an escaped character (a %2F in an
        # object key) reaches the upstream as the engine sent it, and never
        # decoded: a type name with an escape in it (/h/%71drant/) is routed by
        # its decoded name, and the decoded path would make a %3F the query's
        # start after the rules judged it part of the path. A path the engine
        # did not send under the type's own prefix is refused
        raw_path = (request.scope.get('raw_path') or b'').decode('latin-1')
        prefix = f'/h/{provider.name}/'
        if not raw_path.startswith(prefix):
            return _error(400, 'bad_path', f'The request path is not under /h/{provider.name}/ as sent')

        # A "#" anywhere in the request target: one parser keeps it in the
        # path or the query (h11 puts "#..." in the query string) and httpx
        # sends nothing after it, so a rule would judge text the upstream
        # never gets. Refused, path and query alike
        raw_query = (request.scope.get('query_string') or b'').decode('latin-1')
        if '#' in raw_path or '#' in raw_query:
            return _error(400, 'bad_path', 'The request target holds a "#", which would end it upstream')

        # Then the label, from the hook's header or the type's slot. A path
        # the upstream is sent holds no "?" or "#": httpx would end the path
        # there (a server ends a raw path at "?", and h11 lets "#" through)
        text, node_path = label_and_path(
            provider, request.headers.get, request.query_params.get, '/' + raw_path[len(prefix) :]
        )
        if '?' in node_path or '#' in node_path:
            return _error(400, 'bad_path', 'The request path holds a "?" or "#", which would end it upstream')
        if not text:
            return _error(401, 'no_credential', 'The request carries no credential label')
        try:
            label = parse_label(text)
        except LabelError:
            return _error(401, 'bad_credential', 'The request carries a malformed credential label')

        # Step 3: the calling engine, then what its label may reach. An SDK
        # that signs carries the engine's token where it puts a session token
        signing = provider.signing
        token = request.headers.get(ENGINE_HEADER)
        if not token and signing is not None and signing.signer is not None:
            token = signing.signer.engine_token_in(request.headers.get)
        try:
            engine = await identity.engine_for(token, peer_of(request))
            grant = await identity.grant(engine, label, provider.name)
        except IdentityError as error:
            return _error(error.status, error.code, str(error))
        if grant.provider != provider.name:
            return _error(403, 'wrong_provider', f'Account {label.account!r} is not a {provider.name} account')

        return await send(provider, request, node_path, engine, grant, started, clock)

    async def send(
        provider: CredentialType,
        request: Request,
        node_path: str,
        engine: EngineRef,
        grant: Grant,
        started: float,
        clock: float,
        route_prefix: Optional[str] = None,
    ) -> Response:
        """
        Send one request on to its type's upstream with the connection's credential, once its grant is known.

        Args:
            provider: The credential type.
            request: The engine's request.
            node_path: The path the type's rules and the upstream see, from its first ``/``, raw.
            engine: The calling engine.
            grant: The label's grant for that type.
            started: When the relay took the request, in seconds since the epoch.
            clock: ``time.perf_counter()`` then, for its duration.
            route_prefix: The proxy path a redirect on the origin comes back under:
                ``/h/<type>`` (the default), or ``''`` for the unprefixed route.

        Returns:
            The response, streamed.
        """
        signing = provider.signing

        # The host the request names (hostPattern): judged against its type's
        # patterns, then its one origin, https on 443; never on a type without
        # them. The header itself never goes upstream (CREDENTIAL_SHAPED)
        try:
            named = requested_host(provider, request.headers.getlist(HOST_HEADER))
        except Refused as refused:
            return _error(refused.status, refused.code, str(refused))
        if named is not None:
            grant = replace(grant, origin=f'https://{named}', origins=(f'https://{named}',))

        # The origins this request may go to, in the order tried: its one,
        # or (originList) its row's current one, then each other once
        # (CurrentOrigins). It is built for the first; another is tried only
        # while nothing of it has gone out (Step 7)
        order = rotation.order(grant)
        if grant.origin != order[0]:
            grant = replace(grant, origin=order[0])

        # A type that signs: its connection's origins must be ones its rules can
        # judge requests under (a service's root, never a bucket's own host)
        if signing is not None and signing.signer is not None:
            try:
                signed = dict(render_auth(provider, grant).signed)
                for each in order:
                    signing.signer.check_origin(each, signed)
            except Refused as refused:
                return _error(refused.status, refused.code, str(refused))
            except SigningError as error:
                return _error(403, 'unsupported_credential', f'The {provider.name} connection cannot be used: {error}')

        def prepare(granted: Grant) -> Tuple[Rendered, List[Tuple[str, str]], httpx.URL, bytes, Optional[Listing]]:
            """
            The request as it goes upstream on a grant, refused when the type's rules do not let it through.

            The connection's fields in the type's placements and the headers
            that go upstream with them, then what the type's rules allow,
            matched on the path as it is forwarded, on the query httpx sends
            and on those headers: a header rule judges the credential written
            into a placement header, never the value the engine put there. So
            a refusal comes in this order: credential_incomplete or
            unsupported_credential (the placements), then request_not_allowed
            (the rules). The Host a rule sees is the upstream's: httpx writes
            it from this very URL as it builds the request (url.netloc),
            never the engine's Host.

            Args:
                granted: The grant whose fields the placements write.

            Returns:
                (the rendered placements, the headers sent, the URL sent, and
                the request line's target: the origin's base path, the url
                placement's prefix and the engine's path exactly as received,
                then the query as the rules judged it: the engine's own
                parameters as it sent them, then the type's slots). The target goes on
                the wire as it is (httpcore's ``target`` extension): httpx
                would resolve a dot segment and escape characters again,
                sending a path no rule saw (R261); and the account listing
                the request is, its answer to be filtered, or None
                (:func:`check_request`).

            Raises:
                Refused: As the placements or the rules refuse.
            """
            rendered = render_auth(provider, granted)
            headers = _upstream_headers(request, provider, rendered)
            query = _upstream_query(request, provider, rendered)
            url = httpx.URL(
                f'{granted.origin.rstrip("/")}{rendered.path_prefix}{node_path}' + (f'?{query}' if query else '')
            )
            base = httpx.URL(granted.origin).raw_path.split(b'?', 1)[0].rstrip(b'/')
            target = base + rendered.path_prefix.encode('ascii') + node_path.encode('latin-1')
            if query:
                target += b'?' + query.encode('latin-1')
            judged = [('host', url.netloc.decode('ascii')), *headers]
            listing = check_request(
                provider,
                granted.targets,
                request.method,
                node_path,
                header_values_in(judged),
                query,
                granted.whole_list,
            )
            return rendered, headers, url, target, listing

        # Step 4: the request as it goes upstream, and what the type's rules
        # allow. A type that trades its secret for a token is judged with a
        # stand-in where the minted fields go, so a request its rules refuse
        # mints nothing; the request itself is built once the token is minted
        flow = provider.token_flow
        judged_grant = grant
        if flow is not None:
            judged_grant = replace(grant, secrets={**grant.secrets, **{name: 'minted' for name in flow.provides}})
        try:
            prepared = prepare(judged_grant)
        except Refused as refused:
            return _error(refused.status, refused.code, str(refused))

        # Step 5: a body the type says may name targets (its bodyTargets
        # entries that match the request, as the rules match it) is read
        # whole and checked: every target it names is one the grant holds.
        # Refused here, as the rules refuse, before anything is sent and
        # before a token flow mints (or, for Google, signs) anything (R291):
        # the check needs the grant's targets only, never a minted field
        has_body = (
            request.method not in _BODYLESS
            or 'content-length' in request.headers
            or 'transfer-encoding' in request.headers
        )
        body: Optional[bytes] = None
        entries = [entry for entry in provider.body_targets if entry.matches(request.method, node_path)]
        if entries and has_body:
            try:
                # A body read in another encoding is not the one checked: identity only
                encodings = [
                    coding.strip().lower()
                    for header in request.headers.getlist('content-encoding')
                    for coding in header.split(',')
                ]
                if any(coding not in ('', 'identity') for coding in encodings):
                    raise Refused(
                        403,
                        'request_not_allowed',
                        f'The {provider.name} credential sends this request with an unencoded body only',
                    )
                body = await read_whole_body(request, provider)
                # Parsed and walked on the worker pool: up to MAX_JSON of JSON
                # would otherwise hold the loop every other request waits on
                await asyncio.get_running_loop().run_in_executor(
                    None, check_body, provider, entries, grant.targets, body
                )
            except Refused as refused:
                return _error(refused.status, refused.code, str(refused))

        # Step 5b: the token kept or minted for this request becomes one more
        # secret field, which its placements write and the response filter
        # keeps out of what the engine gets back; the request is built again
        # with it in place of the stand-in
        if flow is not None:
            try:
                minted = await flow.fields(grant, client)
            except FlowError as error:
                return _error(error.status, error.code, str(error))
            grant = replace(grant, secrets={**grant.secrets, **minted})
            try:
                prepared = prepare(grant)
            except Refused as refused:
                return _error(refused.status, refused.code, str(refused))

        # Step 6: the upstream request; a body streams only when the engine sends one.
        # What the meter books and the audit line names: the control and node
        # from the grant, the target without its query (a query slot holds the
        # key) and without a url placement's prefix (it holds the key too)
        origin, audit_path = _audit_target(f'{grant.origin.rstrip("/")}{node_path}')
        traffic = Traffic(
            provider.name,
            0,
            engine_id=engine.engine_id,
            control_id=grant.control_id,
            node_id=grant.account,
            method=request.method,
            origin=origin,
            path=audit_path,
            started=started,
        )

        def tell() -> None:
            # Once per request, from its end or from a failure to reach the
            # upstream; a meter that fails never reaches the engine
            traffic.duration = time.perf_counter() - clock
            if meter is not None:
                try:
                    meter(grant, traffic)
                except Exception:
                    _log.exception('The egress meter failed for %s', provider.name)

        def unreached(answer: JSONResponse) -> JSONResponse:
            # The proxy's own answer is the status the engine got
            traffic.status = answer.status_code
            tell()
            return answer

        # A body read whole for its targets goes exactly as read (never
        # rewritten, so the bytes checked are the bytes sent). A small
        # streaming JSON request to an OpenAI-compatible endpoint that takes
        # the option is asked to report its usage; any other body streams
        # through untouched
        content: Any = None
        whole: Optional[bytes] = None
        # Whether the transport has begun to take the body: an origin failed
        # after that is never left for another (Step 7), whatever httpx says
        began = False
        length = request.headers.get('content-length', '')
        if body is not None:
            content = body
        elif (
            provider.include_usage
            and request.method == 'POST'
            and _takes_include_usage(node_path)
            and request.headers.get('content-type', '').split(';', 1)[0].strip().lower() == 'application/json'
            and length.isdigit()
            and int(length) <= MAX_JSON
        ):
            original = await request.body()
            content = add_stream_usage(original) or original
        elif has_body:

            async def counted() -> AsyncIterator[bytes]:
                nonlocal began
                began = True
                async for chunk in request.stream():
                    traffic.bytes_out += len(chunk)
                    yield chunk

            content = counted()

        # A body held whole goes with its own length, which a chunked one never
        # had (httpx sends no Transfer-Encoding beside a Content-Length), and
        # is counted when the transport takes it: a request refused or
        # unreachable before sending sent none of it, and an upstream that
        # reads it and then fails has it all the same
        if isinstance(content, bytes):
            whole = content

            async def counted_whole() -> AsyncIterator[bytes]:
                nonlocal began
                began = True
                traffic.bytes_out += len(whole)
                yield whole

            content = counted_whole()

        def outgoing(
            built: Tuple[Rendered, List[Tuple[str, str]], httpx.URL, bytes, Optional[Listing]],
        ) -> Tuple[Rendered, httpx.URL, bytes, Optional[Listing], List[Tuple[bytes, bytes]]]:
            """
            One origin's request as it goes on the wire: its headers final, then signed.

            Args:
                built: What :func:`prepare` made for that origin.

            Returns:
                (the rendered placements, the URL, the request line's target,
                the account listing it is or None, the headers as bytes).

            Raises:
                SigningError: A type that signs could not sign it.
            """
            rendered, headers, url, target, listing = built
            # The account's listing is read whole to be filtered: asked for
            # unencoded (on the request as built last, the one that goes upstream)
            if listing is not None:
                headers = [(k, v) for k, v in headers if k.lower() != 'accept-encoding']
                headers.append(('accept-encoding', 'identity'))
            if whole is not None:
                headers = [(k, v) for k, v in headers if k.lower() != 'content-length']
                headers.append(('content-length', str(len(whole))))
            # A type that signs: signed last, with its headers, URL and length
            # final, so the signature covers exactly what is sent
            if signing is not None and signing.signer is not None:
                headers = signing.signer.sign(request.method, url, headers, dict(rendered.signed), target=target)
            # The headers go to httpx as bytes, each the bytes the engine sent:
            # the server read them as latin-1, and httpx writes a str value in
            # ASCII, failing on any byte above 0x7f. The connection's credential
            # is ASCII already (render_auth), so nothing here fails to encode
            wire = [(name.encode('latin-1'), value.encode('latin-1')) for name, value in headers]
            return rendered, url, target, listing, wire

        def failover(attempt: int, outcome: str) -> bool:
            """Whether a request whose origin failed with nothing sent goes on to the next: one is left, and no byte of its body went."""
            if attempt == len(order) - 1 or began:
                return False
            _log.info(
                'The %s connection %s: %s gave %s; its next origin is tried',
                provider.name,
                grant.row_id or grant.account,
                traffic.origin,
                outcome,
            )
            return True

        # Step 7: send, the request line as judged and signed, byte for byte
        # (R261); a failure to reach the upstream is the proxy's to report,
        # and still metered and audited: part of the body may have gone out.
        # A connection that lists origins (originList) goes on to the next
        # only when this one gave upstream_unreachable or upstream_timeout
        # (or its name did not resolve) before anything was sent: never on
        # upstream_broken or upstream_slow, which may have been acted on, and
        # never on a timeout waiting for this proxy's own pool, which says
        # nothing of the origin. The last one's answer is the engine's; the
        # one that answers is the row's current origin from then on
        for attempt, at in enumerate(order):
            if attempt:
                # The next origin's request: the same rules, placements and TLS, its own Host
                grant = replace(grant, origin=at)
                try:
                    prepared = prepare(grant)
                except Refused as refused:
                    return _error(refused.status, refused.code, str(refused))
            # What the meter books and the audit line names: the origin this attempt goes to
            traffic.origin, traffic.path = _audit_target(f'{grant.origin.rstrip("/")}{node_path}')
            try:
                rendered, url, target, listing, wire = outgoing(prepared)
            except SigningError as error:
                return _error(400, 'unsigned_request', f'The {provider.name} request cannot be signed: {error}')
            # The client for the connection's TLS: the shared one, or its CA's or with the check off (O7),
            # held by this request until its response is closed (release), so no eviction cuts it. A host
            # the request named (hostPattern) is checked against the usual roots only
            try:
                lease = tls_clients.lease(provider, grant) if named is None else tls_clients.shared()
            except Refused as refused:
                return _error(refused.status, refused.code, str(refused))
            upstream_client = lease.client
            try:
                # the type's own timeouts, where its provider is slower than the relay's defaults
                upstream = upstream_client.build_request(
                    request.method,
                    url,
                    headers=wire,
                    content=content,
                    extensions={'target': target},
                    timeout=upstream_timeout(provider),
                )
                response = await upstream_client.send(upstream, stream=True)
            except NameUnresolved as error:
                lease.done()
                # A name that does not resolve was never connected to: a list skips it, as the login lane's does
                if failover(attempt, 'destination_refused'):
                    continue
                return unreached(_error(403, 'destination_refused', str(error)))
            except DestinationRefused as error:
                lease.done()
                return unreached(_error(403, 'destination_refused', str(error)))
            # No connection of this proxy's own pool came free in time: a local condition, so the
            # request is answered here and the row's current origin is left as it is (another
            # origin would wait on the same pool, and one that answered would stay current). Nothing
            # went out, so the engine may send it again: answered as before, 504 upstream_timeout, the
            # code the nodes read as never sent (db_hotdata's _NEVER_SENT_CODES, objstore's base.hpp)
            except httpx.PoolTimeout:
                lease.done()
                return unreached(
                    _error(
                        504,
                        'upstream_timeout',
                        f'The egress proxy had no connection free for {provider.name} in time; nothing was sent',
                    )
                )
            # Whether the request reached the provider decides the code, so a node can tell a
            # request safe to send again (nothing went out) from one that may have been acted on:
            # its own client before the conversion retried a POST only when it never connected
            except httpx.ConnectTimeout:
                lease.done()
                if failover(attempt, 'upstream_timeout'):
                    continue
                return unreached(_error(504, 'upstream_timeout', f'{provider.name} did not answer in time'))
            except httpx.TimeoutException:
                lease.done()
                # Read or write: the request had begun to go out
                return unreached(
                    _error(504, 'upstream_slow', f'{provider.name} did not answer in time once the request was sent')
                )
            except httpx.ConnectError as error:
                lease.done()
                if failover(attempt, 'upstream_unreachable'):
                    continue
                # Its cause named (O7, O16): a TLS failure is not a network fault, and says what to fix
                return unreached(
                    _error(
                        502, 'upstream_unreachable', f'{provider.name} could not be reached: {unreachable_cause(error)}'
                    )
                )
            except httpx.TransportError as error:
                lease.done()
                # The connection was made and the request began to go out, then broke
                return unreached(
                    _error(502, 'upstream_broken', f'{provider.name} broke off the request: {unreachable_cause(error)}')
                )
            except BaseException:
                lease.done()
                raise
            rotation.answered(grant, at)
            break

        # Step 8: the response, relayed raw as it arrives. The tap reads each
        # chunk before it is sent on; the upstream connection is released
        # and the meter told however the engine's side ends. A token its
        # provider refuses is forgotten, so the next request mints a new one
        traffic.status = response.status_code
        if response.status_code == 401 and provider.token_flow is not None:
            provider.token_flow.forget(grant)
        tap = None
        released = False

        async def release() -> None:
            # Once only: the body's end, the response's own end and a failure
            # building it each call it, and the meter is told once per request
            nonlocal released
            if released:
                return
            released = True
            # Shielded: an engine that hangs up cancels this task, and the
            # upstream must still be released and the traffic still metered
            with anyio.CancelScope(shield=True):
                try:
                    await response.aclose()
                finally:
                    lease.done()
            # A tap that fails costs the usage, never the meter's bytes; the
            # body it read is never logged
            if tap is not None:
                try:
                    traffic.usage = tap.finish()
                except Exception as error:
                    _log.debug('The %s usage tap failed: %s', provider.name, type(error).__name__)
            tell()

        async def body() -> AsyncIterator[bytes]:
            try:
                async for chunk in response.aiter_raw():
                    traffic.bytes_in += len(chunk)
                    # Fed before the yield: an engine that hangs up while this
                    # waits there closes the generator at the yield, and the
                    # provider has billed the usage in this chunk all the same
                    if tap is not None:
                        tap.feed(chunk)
                    yield chunk
            finally:
                await release()

        async def filtered(listing: Listing, raw: List[Tuple[bytes, bytes]]) -> Response:
            # Read whole, up to its bound and unencoded, then each entry no
            # pattern names dropped (listing.filter_listing); its new length
            # written. A listing that cannot be filtered is never relayed
            try:
                encoding = response.headers.get('content-encoding', '').strip().lower()
                if encoding not in ('', 'identity'):
                    raise ListingError('the answer is encoded')
                chunks: List[bytes] = []
                size = 0
                async for chunk in response.aiter_raw():
                    traffic.bytes_in += len(chunk)
                    size += len(chunk)
                    if size > MAX_LISTING:
                        raise ListingError('the answer is larger than the proxy reads')
                    chunks.append(chunk)
                content = filter_listing(
                    listing, b''.join(chunks), lambda name: scopes_admit(grant.targets, name, patterns=True)
                )
            except ListingError as error:
                traffic.status = 502
                return _error(502, 'listing_unreadable', f'The {provider.name} listing could not be filtered: {error}')
            finally:
                await release()
            kept = [(k, v) for k, v in raw if k not in (b'content-length', b'transfer-encoding', b'content-encoding')]
            answer = Response(content=content, status_code=200)
            answer.raw_headers = [*kept, (b'content-length', str(len(content)).encode('ascii'))]
            return answer

        try:
            tap = make_tap(
                provider.usage,
                provider.name,
                response.headers.get('content-type', ''),
                response.headers.get('content-encoding', ''),
            )

            # Repeated headers (several Set-Cookie) are kept: the raw list, not a dict;
            # a redirect on the connection's own origin comes back through the
            # proxy (one into the key's own path segment is dropped), and a
            # header that still holds a secret (an upstream echoing its key)
            # never reaches the engine
            proxy_base = str(request.base_url)
            leaks = secret_texts(grant, provider)
            raw: List[Tuple[bytes, bytes]] = []
            withheld = False
            for k, v in _response_headers(response.headers.raw):
                if k == b'location':
                    location = _rewrite_location(
                        v.decode('latin-1'), grant.origin, provider.name, proxy_base, rendered.path_prefix, route_prefix
                    )
                    if location is None:
                        continue
                    v = location.encode('latin-1')
                if not leaks.found_in(v.decode('latin-1')):
                    raw.append((k, v))
                elif k in _REPRESENTATION:
                    withheld = True

            # A body cannot be read without its representation headers: when
            # one of them held a secret, the response is withheld whole,
            # never relayed without it. The message names no header or value
            if withheld:
                traffic.status = 502
                await release()
                return _error(
                    502,
                    'response_withheld',
                    f"The {provider.name} response was withheld: a header needed to read it held the connection's key",
                )
            # The account's listing, answered: read whole and filtered to what the grant's patterns name
            if listing is not None and response.status_code == 200:
                return await filtered(listing, raw)
            relayed = _RelayedResponse(body(), release, status_code=response.status_code)
            relayed.raw_headers = raw
        except BaseException:
            # The provider has answered but nothing reaches the engine: the
            # upstream is still released and the request still metered
            await release()
            raise
        return relayed

    @app.api_route('/{path:path}', methods=['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'])
    async def relay_unprefixed(path: str, request: Request) -> Response:
        """
        Relay a request with no ``/h/<type>/`` prefix, for a type that opts in (``unprefixed``, E4).

        The request names no type, so its label comes from the hooks'
        ``x-rr-credential`` only and the engine's token from ``x-rr-engine``,
        both required. The type is the one opted-in type the label's
        connection is of: each is asked in turn, and a connection has exactly
        one type, so at most one answers. Every other step is the prefixed
        route's (:func:`send`), on the raw path.
        """
        # Step 0: /h/<type> with no slash is the prefixed route's root, which
        # the router redirects to /h/<type>/ when nothing else matches; this
        # catch-all matches first, so it gives the same redirect
        if re.fullmatch(r'h/[^/]+', path):
            return RedirectResponse(url=str(request.url.replace(path=request.url.path + '/')), status_code=307)

        # Step 1: a type that opts in; with none, the route serves nothing
        started, clock = time.time(), time.perf_counter()
        # (an HTTP type only: a gRPC type's rules never judge an HTTP request's query)
        candidates = [ctype for ctype in types if ctype.unprefixed and ctype.transport == 'http']
        if not candidates:
            return _error(404, 'unknown_provider', 'The proxy serves a credential under /h/<type>/ only')

        # Step 2: the raw target, refused as the prefixed route refuses one
        raw_path = (request.scope.get('raw_path') or b'').decode('latin-1')
        raw_query = (request.scope.get('query_string') or b'').decode('latin-1')
        if '#' in raw_path or '#' in raw_query or '?' in raw_path or not raw_path.startswith('/'):
            return _error(400, 'bad_path', 'The request target holds a "?" or "#" in its path, or no path')

        # Step 3: the hooks' label and the engine's token, both required
        text, token = request.headers.get(CREDENTIAL_HEADER), request.headers.get(ENGINE_HEADER)
        if not text:
            return _error(401, 'no_credential', 'The request carries no credential label')
        if not token:
            return _error(401, 'unknown_engine', 'The request carries no engine token')
        try:
            label = parse_label(text)
        except LabelError:
            return _error(401, 'bad_credential', 'The request carries a malformed credential label')

        # Step 4: the engine, then the one opted-in type the label's connection is of
        try:
            engine = await identity.engine_for(token, peer_of(request))
        except IdentityError as error:
            return _error(error.status, error.code, str(error))
        for provider in candidates:
            try:
                grant = await identity.grant(engine, label, provider.name)
            except IdentityError as error:
                if error.code in ('no_account', 'wrong_provider'):
                    continue
                return _error(error.status, error.code, str(error))
            if grant.provider == provider.name:
                return await send(provider, request, raw_path, engine, grant, started, clock, route_prefix='')
        return _error(403, 'no_account', f'Node {label.account!r} has no credential served without a type prefix')

    return app


def _is_address(host: str) -> bool:
    """Whether a URL's host is an address literal (``10.0.0.5``, ``::1``), which is never tunnelled by name."""
    try:
        ipaddress.ip_address(host.strip('[]'))
    except ValueError:
        return False
    return True


class _PublicBackend(httpcore.AsyncNetworkBackend):
    """
    Opens upstream connections to public addresses only, and to the very address it checked.

    Each name is resolved once, here, and checked as the CONNECT listener
    checks a destination (:func:`resolve_destination`); the connection opens
    to an address that passed, so a name cannot be re-pointed between the
    check and the connection. TLS still names and verifies the URL's host:
    httpcore starts it on the returned stream with that name.

    Where private addresses are allowed, loopback and the private ranges pass
    as well, and a request in plain http (which the transport then lets
    through) is connected only when every address the name resolves to is
    one of those: a key never crosses a public network in the clear.
    """

    def __init__(
        self,
        extra_refused: Iterable[str] = (),
        *,
        resolver: Resolver = socket.getaddrinfo,
        inner: Optional[httpcore.AsyncNetworkBackend] = None,
        allow_private: bool = False,
        proxy: Optional[UpstreamProxy] = None,
        roots: Optional[OperatorRoots] = None,
    ) -> None:
        """
        Args:
            extra_refused: The cluster's pod and service ranges, refused as well.
            resolver: ``socket.getaddrinfo`` or a stand-in.
            inner: The backend that opens the connection; httpcore's anyio one by default.
            allow_private: Let loopback and the private ranges through (never
                link-local or a metadata address).
            proxy: The operator's outbound proxy (``upstream_proxy.proxy_settings``):
                a checked address is reached through it (R368); None goes direct.
            roots: The operator's CA bundles, for an ``https://`` proxy.
        """
        self._refused = tuple(extra_refused)
        self._resolver = resolver
        self._inner = inner or httpcore.AnyIOBackend()
        self._allow_private = allow_private
        self._proxy = proxy
        self._roots = roots or OperatorRoots()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: Optional[float] = None,
        local_address: Optional[str] = None,
        socket_options: Optional[Iterable[Any]] = None,
    ) -> httpcore.AsyncNetworkStream:
        """
        Resolve and check the host, then connect to the first address that answers.

        Args:
            host: The upstream's host, as the URL names it.
            port: The upstream's port.
            timeout: The connect timeout. It bounds the name's resolution, and
                each address's connect gets what remains of it.
            local_address: The local address to connect from.
            socket_options: Options for the socket.

        Returns:
            The connected stream.

        Raises:
            DestinationRefused: The host does not resolve, an address it
                resolves to is refused, or a plain-http request would reach a
                public address.
            httpcore.ConnectTimeout: The host did not resolve within the timeout,
                or the last address tried did not answer within what remained.
            httpcore.ConnectError: No address answered.
        """
        # Step 0 (R368, Rod's decision b): where only the operator's proxy
        # resolves public names, its opt-in sends a TLS connection's CONNECT
        # by name (the proxy then decides where the key goes). What this
        # server can tell it still refuses (check_proxy_name: a metadata name,
        # a name never public, one resolving here to a refused address), and a
        # name resolving here meets NO_PROXY's address entries; cleartext is
        # still resolved here, private only
        proxy = self._proxy
        if (
            proxy is not None
            and proxy.by_name
            and _SCHEME.get() not in ('http', 'ws')
            and not _is_address(host)
            and not bypasses(proxy, host, port)
        ):
            loop = asyncio.get_running_loop()
            started = loop.time()
            try:
                host, checked = await asyncio.wait_for(
                    loop.run_in_executor(
                        None,
                        lambda: check_proxy_name(
                            host,
                            port,
                            extra_refused=self._refused,
                            resolver=self._resolver,
                            allow_private=self._allow_private,
                        ),
                    ),
                    timeout,
                )
            except asyncio.TimeoutError:
                raise httpcore.ConnectTimeout(f'{host} did not resolve within the connect timeout') from None
            if tunnels_by_name(proxy, host, port, checked):
                try:
                    through_proxy(proxy, host, port, None)
                except UpstreamProxyError as error:
                    raise ProxyTunnelError(str(error)) from None
                remaining = None if timeout is None else max(timeout - (loop.time() - started), 0.0)
                return await tunnel_httpcore(proxy, self._inner, host, port, remaining, self._roots, socket_options)

        # Step 1: resolve and check, on the proxy's worker pool (resolution
        # blocks). The connect timeout bounds the lookup as well: httpcore sets
        # no deadline of its own around this call, so a stalled resolver would
        # otherwise hold the request past it
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            addresses = await asyncio.wait_for(
                loop.run_in_executor(
                    None,
                    lambda: resolve_destination(
                        host,
                        port,
                        extra_refused=self._refused,
                        resolver=self._resolver,
                        allow_private=self._allow_private,
                    ),
                ),
                timeout,
            )
        except asyncio.TimeoutError:
            raise httpcore.ConnectTimeout(f'{host} did not resolve within the connect timeout') from None
        remaining = None if timeout is None else max(timeout - (loop.time() - started), 0.0)

        # Step 2: plain http only to a private address, never across a public network
        if _SCHEME.get() in ('http', 'ws') and not all(is_private(address) for address in addresses):
            raise DestinationRefused(f'The proxy sends a key to a public address over TLS only, not to http://{host}')

        # Step 3: connect to a checked address, never to the name again: direct,
        # or through the operator's proxy with CONNECT to that very address (R368)
        # Each address gets what is left of the one connect timeout, not the whole of it
        # again (A3): n dead addresses take the timeout, never n times it, as httpcore's own
        # backend bounds every address of a name within one timeout
        failure: Optional[Exception] = None
        for address in addresses:
            if timeout is not None:
                remaining = timeout - (loop.time() - started)
                if remaining <= 0:
                    raise failure or httpcore.ConnectTimeout(f'{host} could not be reached within the connect timeout')
            try:
                tunnelled = through_proxy(proxy, host, port, address)
            except UpstreamProxyError as error:
                raise ProxyTunnelError(str(error)) from None
            try:
                if tunnelled:
                    return await tunnel_httpcore(
                        proxy, self._inner, str(address), port, remaining, self._roots, socket_options
                    )
                return await self._inner.connect_tcp(
                    str(address), port, timeout=remaining, local_address=local_address, socket_options=socket_options
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as error:
                failure = error
        raise failure or httpcore.ConnectError(f'{host} has no address to connect to')

    async def connect_unix_socket(
        self, path: str, timeout: Optional[float] = None, socket_options: Optional[Iterable[Any]] = None
    ) -> httpcore.AsyncNetworkStream:
        """
        Refused: an upstream is reached over TCP only.

        Raises:
            DestinationRefused: Always.
        """
        raise DestinationRefused('The proxy reaches an upstream over TCP only')

    async def sleep(self, seconds: float) -> None:
        """Wait between connection retries, as the inner backend waits."""
        await self._inner.sleep(seconds)


class _PublicTransport(httpx.AsyncHTTPTransport):
    """The upstream transport when only public addresses may be reached (or private ones, where allowed), and a public one only over TLS."""

    def __init__(
        self,
        *,
        http2: bool,
        verify: object,
        limits: httpx.Limits,
        extra_refused: Iterable[str],
        allow_private: bool = False,
        proxy: Optional[UpstreamProxy] = None,
        roots: Optional[OperatorRoots] = None,
    ) -> None:
        """
        Args:
            http2: Use HTTP/2 where the provider offers it.
            verify: TLS verification: True, or an ``ssl.SSLContext``.
            limits: The pool's limits.
            extra_refused: The cluster's pod and service ranges, refused as well.
            allow_private: Let loopback and the private ranges through, plain
                http included; never link-local or a metadata address.
            proxy: The operator's outbound proxy (R368), or None.
            roots: The operator's CA bundles, for an ``https://`` proxy.
        """
        super().__init__(verify=verify, http2=http2, limits=limits, trust_env=False)
        self._allow_private = allow_private
        # httpx's transport takes no network backend: its pool is built again,
        # with the same settings and the checking backend
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(verify=verify, trust_env=False),
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            http1=True,
            http2=http2,
            network_backend=_PublicBackend(extra_refused, allow_private=allow_private, proxy=proxy, roots=roots),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """
        Send a request over TLS; plain http would carry the real key in the clear.

        Where private addresses are allowed, plain http goes on to the backend,
        which connects it only to a private address.

        Raises:
            DestinationRefused: The URL is not https (or wss), and private addresses are not allowed.
        """
        scheme = request.url.scheme
        if scheme not in ('https', 'wss') and not self._allow_private:
            raise DestinationRefused(f'The proxy sends a key over TLS only, not to {scheme}://{request.url.host}')
        # The backend opens this request's connection in this task: it reads the scheme here
        token = _SCHEME.set(scheme)
        try:
            return await super().handle_async_request(request)
        finally:
            _SCHEME.reset(token)


def create_upstream_client(
    *,
    http2: bool = True,
    verify: object = True,
    public_only: bool = False,
    extra_refused: Iterable[str] = (),
    allow_private: bool = False,
    proxy: Optional[UpstreamProxy] = None,
    roots: Optional[OperatorRoots] = None,
) -> httpx.AsyncClient:
    """
    The client the relay sends upstream with, one per proxy.

    Args:
        http2: Use HTTP/2 where the provider offers it (needs the ``h2`` package).
        verify: TLS verification: True, or an ``ssl.SSLContext`` shared by the process.
        public_only: Check every upstream address: the server's service turns
            it on, since a connection may name its own origin and the proxy
            can reach the metadata address and its own network. Each host is
            resolved once, checked as the CONNECT listener checks one, and
            connected to at an address that passed; a refusal reaches the
            engine as ``403 destination_refused``. Public addresses only,
            over TLS, unless ``allow_private``.
        extra_refused: With ``public_only``, the cluster's pod and service
            ranges, refused as well.
        allow_private: With ``public_only``, let loopback and the private
            ranges through too, in plain http as well (a local model server,
            a Qdrant on the LAN): where the workspace's doors allow its
            connections its own network. Link-local and metadata addresses
            are refused all the same, and plain http to a public address.
        proxy: With ``public_only``, the operator's outbound proxy
            (``upstream_proxy.proxy_settings``): each checked address is
            reached through it with CONNECT (R368); None goes direct.
        roots: With ``proxy``, the operator's CA bundles, for an ``https://`` proxy.

    Returns:
        The client.
    """
    try:
        import h2  # noqa: F401
    except ImportError:
        http2 = False
    limits = httpx.Limits(max_connections=None, max_keepalive_connections=200, keepalive_expiry=60.0)
    transport = (
        _PublicTransport(
            http2=http2,
            verify=verify,
            limits=limits,
            extra_refused=extra_refused,
            allow_private=allow_private,
            proxy=proxy,
            roots=roots,
        )
        if public_only
        else None
    )
    return httpx.AsyncClient(
        http2=http2,
        verify=verify,
        follow_redirects=False,
        timeout=DEFAULT_TIMEOUT,
        limits=limits,
        trust_env=False,
        transport=transport,
    )
