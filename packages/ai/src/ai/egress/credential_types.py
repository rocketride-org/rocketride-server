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
Credential types: the fields a connection of each type holds, and where its key goes.

The engine is the only parser of the types' file
(``nodes/src/nodes/core/services.credentials.json``) and of a type a node
declares for itself. It hands the server ``{type: resolved type}``
(``rocketlib.getCredentialTypes``), which :func:`load_credential_types`
asks for and keeps from its first answer that holds a type (the engine
reads its services once, as it starts). This module reads from each type
what the server relies on and builds its table once: :func:`credential_types`,
one object every holder keeps. A type it cannot read is kept out of the
table with its reason, so a node that names it is refused with that reason.

The connection forms, the credentials commands, the keyring and the
credential call (a node's ``self.server.credentials(type)``, answered with
the connection's fields) read:

- ``type``: its name. ``label`` and ``description``: text for people.
- ``properties``: the connection's fields, expanded as in a resolved schema
  (``name``, ``path``, ``type``, ``secret``, ``required`` ...), in
  declaration order. A field at ``scopes`` (``<type>.scopes``, an array of
  text items) makes the type one with scopes: what a connection allows
  (empty allows nothing).
- ``oneOf``: two or more groups of the type's fields, no field in two
  (``[["user"], ["token"]]``): a connection holds exactly one group, every
  field of it non-empty (checked as it is saved and as it is read).
- ``scopePatterns``: ``true`` where a connection's or a node's target may be
  a pattern (``logs-*``, ``*``): a bucket's or a container's name.
- Where a connection's key goes, which a change to needs the key entered
  again (:func:`sending_fields`, the keyring's key guard):
  ``origin`` (a fixed ``https://host[:port]`` URL, or exactly ``$field``:
  the connection's field holding it, or a host template
  ``https://$field.<suffix>`` with ``hostLabels``), ``regions`` in its place
  (``{id, label, origin}``, the engine adding a ``region`` field),
  ``customOrigin`` (a field where a connection may name its own origin) and
  ``tls`` (``{"ca": "$field", "verify": "$field"}``, the store's own CA).

A login type is one with a ``protocol``: the database wire protocol its
connections speak (``postgres``, ``mysql``, ``mariadb``). It holds:

- ``origin``: ``{"host": V, "port": V}``, each one ``$field`` or a literal.
- ``auth``: one ``login`` entry, ``{"type": "login", "user": V,
  "password": "$field"}``; the password's field is a secret one.
- ``tiers`` (optional): ``{"read": {"user": "$field", "password": "$field"}}``,
  the read-only user a connection that allows ``read`` and not ``write``
  logs in as.
- A ``scopes`` field, required: a connection lists there ``read`` and/or
  ``write`` (its tiers) and the databases it may log in to (its targets).

The other members the engine's grammar still takes (``auth`` placements
of an HTTP type, ``allow``, ``deny``, ``bodyTargets``, ``objectPaths``,
``scopeListing``, ``usage``, ``connect``, ``transport``, ``token``,
``test`` and the rest) are accepted and not read: a node reaches its
provider itself with the fields it is handed.
"""

from __future__ import annotations

import ipaddress
import re
import ssl
import threading
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Callable, Dict, FrozenSet, Iterable, Iterator, List, Mapping, Optional, Set, Tuple
from urllib.parse import urlsplit

from .rules import (
    is_scope_pattern,
    scope_pattern_problem,
)

#: A type's name: a path segment of ``/h/<type>/`` and a scope-short name, as a node's block names it.
TYPE_NAME = re.compile(r'[a-z0-9_]{1,64}')

#: A field a placement's value names: the field's short name.
FIELD_NAME = r'[A-Za-z_][A-Za-z0-9_]*'

#: The keys a resolved type may hold.
SCHEMA_KEYS = frozenset(
    {
        'type',
        'label',
        'description',
        'properties',
        'origin',
        'auth',
        'allow',
        'deny',
        'bodyTargets',
        'usage',
        'includeUsage',
        'clientBase',
        'authorize',
        'token',
        'refresh',
        'protocol',
        'tiers',
        'regions',
        'hostLabels',
        'transport',
        'grpcServices',
        'unprefixed',
        'grpcMetadata',
        'objectPaths',
        'tls',
        # A connection's Test: one request a person asks for, on demand (R344 group 4b)
        'test',
        'testList',
        'customOrigin',
        'scopePatterns',
        'scopeListing',
        'defaultPort',
        'timeouts',
        # The groups of fields a connection holds exactly one of
        'oneOf',
        # The hosts a labelled CONNECT tunnel for a connection of the type may reach (R295)
        'connect',
    }
)

#: The field the engine adds to a type with regions: the connection's choice among them.
REGION_FIELD = 'region'

#: The most regions a type offers, and the most labels a host template's field holds.
MAX_REGIONS = 16
MAX_HOST_LABELS = 4

#: The longest host name (RFC 1035): a template's labels and its suffix together.
MAX_HOST = 253
_ONE_OF_FORM = 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'


#: The login protocols the proxy has a terminator for (:mod:`ai.egress.login`).
LOGIN_PROTOCOLS: FrozenSet[str] = frozenset({'postgres', 'mysql', 'mariadb'})

#: The login protocols the engine knows of that the proxy has no terminator
#: for yet (plan §18 R75), so a type that speaks one is refused, saying which.
UNBUILT_PROTOCOLS: FrozenSet[str] = frozenset({'clickhouse', 'redis', 'bolt', 'mongo', 'iggy'})

#: The keys a login placement holds, and a tier.
LOGIN_KEYS: FrozenSet[str] = frozenset({'type', 'user', 'password'})
TIER_KEYS: FrozenSet[str] = frozenset({'user', 'password'})

#: The members only an HTTP or gRPC type takes: they read requests, or pick
#: the relay that serves them, which the login lane never sees.
_HTTP_ONLY_KEYS = frozenset(
    {
        'allow',
        'deny',
        'bodyTargets',
        'clientBase',
        'usage',
        'includeUsage',
        'authorize',
        'token',
        'refresh',
        'transport',
        'grpcServices',
        'unprefixed',
        'grpcMetadata',
        'objectPaths',
        'tls',
        'test',
        'testList',
        'customOrigin',
        'scopePatterns',
        'scopeListing',
        'defaultPort',
        'oneOf',
        'connect',
    }
)

#: What a login origin's literal host may not hold, besides a space or a
#: control character: a scheme's "/", a path, a query, a fragment, user
#: information, a backslash, or a "$" (which only a whole "$field" holds).
_BAD_HOST = frozenset('$/?#@\\')
_TEMPLATE = re.compile(r'\$(' + FIELD_NAME + r')?')
_ORIGIN_FIELD = re.compile(r'\$(' + FIELD_NAME + r')')
_LOOPBACK = ('127.0.0.1', 'localhost', '::1')

#: A region's id: a built-in's name, as the engine reads one.
_REGION_ID = re.compile(r'[a-z0-9_-]{1,64}')

#: One lowercase DNS label, and a host template: one field as the leftmost labels, then a suffix of two or more.
_DNS_LABEL = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
_HOST_TEMPLATE = re.compile(r'https://\$(' + FIELD_NAME + r')\.(' + _DNS_LABEL + r'(?:\.' + _DNS_LABEL + r')+)')

#: What a host template's field may hold, by how many labels it may be: 1 to that many, joined by ".".
_HOST_LABELS = {
    count: re.compile(_DNS_LABEL + r'(?:\.' + _DNS_LABEL + r'){0,' + str(count - 1) + r'}')
    for count in range(1, MAX_HOST_LABELS + 1)
}

#: What a person may paste in front of a host template's labels.
_PASTED_SCHEME = re.compile(r'^https?://', re.IGNORECASE)


class CredentialTypeError(ValueError):
    """A credential type the proxy cannot serve, or a name no type has; the message says why, never a secret."""


class FieldMissing(Exception):
    """
    A placement names a field the connection does not hold.

    Attributes:
        name: The field's short name; a name, never a value.
    """

    def __init__(self, name: str) -> None:
        """
        Args:
            name: The field's short name.
        """
        super().__init__(name)
        self.name = name


class ConnectionFieldError(ValueError):
    """
    A connection's field its type cannot take: a region it does not offer, a host it cannot reach.

    Attributes:
        field: The field's path; the message names it, never its value.
    """

    def __init__(self, field: str, message: str) -> None:
        """
        Args:
            field: The field's path.
            message: Why, naming the field and never its value.
        """
        super().__init__(message)
        self.field = field


# ==== Values ==========================================================================


@dataclass(frozen=True)
class Template:
    """
    A placement's value: literal text and the fields it names, ``"Bearer $apikey"``.

    Attributes:
        text: The value as declared.
        literals: The literal text around the fields: one more than ``names``.
        names: The fields, by short name, in order.
    """

    text: str
    literals: Tuple[str, ...]
    names: Tuple[str, ...]

    @classmethod
    def parse(cls, text: Any, where: str) -> 'Template':
        """
        Read a placement's value.

        Args:
            text: The value as declared.
            where: What a refusal names.

        Returns:
            The template.

        Raises:
            CredentialTypeError: Not text, or a ``$`` that names no field (there is no escape).
        """
        if not isinstance(text, str) or not text:
            raise CredentialTypeError(f'{where} is text, such as "Bearer $apikey"')
        literals: List[str] = []
        names: List[str] = []
        position = 0
        for found in _TEMPLATE.finditer(text):
            if not found.group(1):
                raise CredentialTypeError(f'{where} has a "$" that names no field')
            literals.append(text[position : found.start()])
            names.append(found.group(1))
            position = found.end()
        literals.append(text[position:])
        return cls(text, tuple(literals), tuple(names))

    def render(self, value_of: Callable[[str], Optional[str]]) -> str:
        """
        The value with every field filled in.

        Args:
            value_of: A field's value by short name, or None when the connection has none.

        Returns:
            The text.

        Raises:
            FieldMissing: A field the connection does not hold.
        """
        parts = [self.literals[0]]
        for name, literal in zip(self.names, self.literals[1:]):
            value = value_of(name)
            if value is None:
                raise FieldMissing(name)
            parts.append(value)
            parts.append(literal)
        return ''.join(parts)

    def label_in(self, text: Optional[str], strict: bool = False) -> Optional[str]:
        """
        The label a client with no hook sent where this value's one field goes.

        The literal text around the field is taken off when it is there
        (compared without case, as ``Bearer`` is), and the rest is the label.

        Args:
            text: What the request carries in the placement's slot.
            strict: The literal text must be there: the slot is one another
                placement writes too (``bearer $token`` beside a ``basic``),
                so text without it is the other's.

        Returns:
            The label's text, or None when the slot is empty, the value names
            more than one field, or (strict) the literal text is not there.
        """
        if text is None or len(self.names) != 1:
            return None
        prefix, suffix = self.literals
        if prefix and text[: len(prefix)].lower() == prefix.lower():
            text = text[len(prefix) :]
        elif prefix and strict:
            return None
        if suffix and text[-len(suffix) :].lower() == suffix.lower():
            text = text[: -len(suffix)]
        elif suffix and strict:
            return None
        return text.strip() or None


@dataclass(frozen=True)
class LoginOrigin:
    """
    Where a login type's connection logs in: its host and its port.

    Attributes:
        host: The host: one field (``$host``), or a literal name or address.
        port: The port: one field (``$port``), or a literal number from 1 to 65535.
    """

    host: Template
    port: Template


@dataclass(frozen=True)
class LoginAuth:
    """
    The database user a login type's connection logs in as, and its password.

    Attributes:
        user: The user: one field (``$user``) or, for the login placement, a literal name.
        password: The password: one field (``$password``), never a literal.
    """

    user: Template
    password: Template


# ==== Types ===========================================================================


@dataclass(frozen=True)
class Region:
    """
    One place a type with regions serves its provider's API at.

    Attributes:
        id: What a connection's ``region`` field holds.
        label: Its name for people.
        origin: Where its requests go: a fixed origin and an optional base path.
    """

    id: str
    label: str
    origin: str


@dataclass(frozen=True)
class HostTemplate:
    """
    A type's origin as ``https://$field.<suffix>``: the connection's field as the host's leftmost labels.

    Attributes:
        field: The field holding the labels (Pipedrive's ``company``).
        suffix: The fixed suffix, always appended (``pipedrive.com``).
        labels: How many labels the field may hold (``hostLabels``).
        default: The field's declared default, taken when a connection's is empty; ``''`` for none.
    """

    field: str
    suffix: str
    labels: int = 1
    default: str = ''


@dataclass(frozen=True)
class TlsFields:
    """
    The fields a type reads its store's own TLS from (``tls``, O7).

    Attributes:
        ca: The plain field holding a CA's PEM text, trusted beside the usual roots; ``''`` for none.
        verify: The plain boolean field that turns certificate checks off
            when false (a signing type's only); ``''`` for none.
    """

    ca: str = ''
    verify: str = ''


@dataclass(frozen=True)
class CredentialType:
    """
    One credential type: the fields its connection holds, and where its key goes.

    Attributes:
        name: The type's name: what a node's block names.
        scoped: Whether a connection of this type holds scopes (a field at ``scopes``): what it allows.
        scope_patterns: Whether a connection's or a node's target of this type may be a pattern (``scopePatterns``).
        tls: The fields its store's own TLS is read from (``tls``); None
            when it is checked against the usual roots alone.
        custom_origin_field: The optional plain field where a connection may
            name its own origin (``customOrigin``); ``''`` when the type
            takes none.
        untrimmed: The fields whose value is kept exactly as given: a
            multi-line one (``"format": "textarea"``: a PEM key, a service
            account's JSON) and one declaring ``"trim": false`` (a password).
            Every other secret value loses its surrounding whitespace
            (:func:`trimmed_secrets`, R376).
        origin: The fixed upstream origin, or ``''`` when a connection's field,
            a host template or a region gives it.
        origin_field: The field holding a connection's whole origin; ``''`` otherwise.
        client_base: The path a client's base URL ends with (``/v1``), which a URL pasted into a host
            template's field may carry (:func:`_pasted_labels`).
        label: Its name for people.
        description: A sentence for people.
        fields: Its fields' short names, in declaration order.
        protocol: For a login type, the database wire protocol its connections
            speak (``postgres``, ``mysql``, ``mariadb``); None otherwise.
        login_origin: For a login type, the host and port it logs in to.
        login: For a login type, the user and password it logs in as.
        read_tier: For a login type, the read-only user and password a
            connection that allows ``read`` and not ``write`` logs in as; None
            when the type has no read tier.
        regions: The regions a connection picks among (``regions``), the
            first its default; empty for a type with an origin.
        host_template: Its origin as a host template over a connection's
            field; None for any other origin.
        one_of: The groups of fields a connection holds exactly one of
            (``oneOf``), each by short name; empty when it has none.
    """

    name: str
    scoped: bool = False
    scope_patterns: bool = False
    tls: Optional[TlsFields] = None
    custom_origin_field: str = ''
    untrimmed: FrozenSet[str] = frozenset()
    origin: str = ''
    origin_field: str = ''
    client_base: str = ''
    label: str = ''
    description: str = ''
    fields: Tuple[str, ...] = ()
    protocol: Optional[str] = None
    login_origin: Optional[LoginOrigin] = None
    login: Optional[LoginAuth] = None
    read_tier: Optional[LoginAuth] = None
    regions: Tuple[Region, ...] = ()
    host_template: Optional[HostTemplate] = None
    one_of: Tuple[Tuple[str, ...], ...] = ()

    def region(self, region_id: Any) -> Optional[Region]:
        """
        One of its regions by id; for a connection that names none, the first.

        Args:
            region_id: A connection's ``region`` field: an id, or empty (None, blank text) for the default.

        Returns:
            The region; None for a type without regions, or an id it does not offer.
        """
        if not self.regions:
            return None
        if region_id is None or (isinstance(region_id, str) and not region_id.strip()):
            return self.regions[0]
        return next((region for region in self.regions if region.id == region_id), None)


def check_fixed_origin(origin: Any, where: str = 'origin') -> str:
    """
    A type's fixed origin: exactly ``https://host[:port]``, plain http on loopback only.

    Judged by the parsed host: in ``http://127.0.0.1:80@api.example.com`` the
    text before ``@`` is user information and the host is ``api.example.com``.

    Args:
        origin: The origin as declared.
        where: What a refusal names.

    Returns:
        The origin.

    Raises:
        CredentialTypeError: Anything else: user information, a path, a query,
            a fragment, a port that is not one, plain http elsewhere.
    """
    message = f'{where} is https://host[:port] or $field, not {origin!r}'
    if not isinstance(origin, str):
        raise CredentialTypeError(message)
    try:
        url = urlsplit(origin)
        port = url.port
    except ValueError:
        raise CredentialTypeError(message) from None
    loopback = url.hostname in _LOOPBACK
    if (
        not url.hostname
        or '@' in url.netloc
        or port == 0
        or origin != f'{url.scheme}://{url.netloc}'
        or not (url.scheme == 'https' or (url.scheme == 'http' and loopback))
    ):
        raise CredentialTypeError(message)
    return origin


def check_connection_origin(origin: Any) -> Optional[str]:
    """
    A connection's own origin, as a person typed it: ``http(s)://host[:port][/base path]``.

    Where the origin may lead (no metadata or link-local address, a private
    one only where allowed, TLS to a public one) is checked when the proxy
    connects, at the address it connects to (``ai.connections.upstream._PublicBackend``).

    Args:
        origin: The field's value.

    Returns:
        The origin without a trailing ``/``, or None when it is not one:
        not text, another scheme, no host, user information, a query, a
        fragment, a port that is not one, a space or a control character.
    """
    if not isinstance(origin, str) or not origin or any(c.isspace() or ord(c) < 0x20 for c in origin):
        return None
    try:
        url = urlsplit(origin)
        port = url.port
    except ValueError:
        return None
    if url.scheme not in ('http', 'https') or not url.hostname or '@' in url.netloc or port == 0:
        return None
    if url.query or url.fragment or '?' in origin or '#' in origin:
        return None
    return origin.rstrip('/')


def check_region_origin(origin: Any, where: str = 'origin') -> str:
    """
    A region's origin: a fixed origin (:func:`check_fixed_origin`) and an optional base path.

    Args:
        origin: The origin as declared.
        where: What a refusal names.

    Returns:
        The origin.

    Raises:
        CredentialTypeError: Not a fixed origin, or a ``?``, ``#``, ``$`` or
            space anywhere in it (a base path holds none).
    """
    if not isinstance(origin, str) or any(c in '?#$' or c.isspace() for c in origin):
        raise CredentialTypeError(f'{where} is https://host[:port][/base path], holding no ?, #, $ or space')
    scheme_end = origin.find('://')
    slash = origin.find('/', scheme_end + 3) if scheme_end >= 0 else -1
    check_fixed_origin(origin if slash < 0 else origin[:slash], where)
    return origin


def host_labels(template: HostTemplate, value: Any) -> Optional[str]:
    """
    A host template's field as the relay sends it, or None when it is not one: the strict half of the field's check.

    The value is lowercased and a trailing dot taken off; it must then be 1
    to ``template.labels`` DNS labels (``[a-z0-9]``, ``-`` inside, 63 at
    most each) joined by ``.``, a host of at most 253 characters with the
    suffix. The suffix is always appended to it, so no value leaves the
    provider's domain.

    Args:
        template: The type's host template.
        value: The field's value.

    Returns:
        The labels, lowercased; None for anything else.
    """
    if not isinstance(value, str) or not value.isascii():
        return None
    labels = value.lower()
    if labels.endswith('.'):
        labels = labels[:-1]
    if not _HOST_LABELS[template.labels].fullmatch(labels) or len(labels) + 1 + len(template.suffix) > MAX_HOST:
        return None
    return labels


def login_port(value: Any) -> int:
    """
    A login connection's port as the login lane reads it, or 0 when it is no port.

    The one reading of a login's port: the relay logs in to it, and a
    connection's key guard compares it (``origins.KeyGuard``), so ``5432``,
    ``"5432"`` and ``5432.0`` (a JSON number read as a float) are one port.
    Text is read with its surrounding space taken off; a flag, a fraction,
    anything else that is no whole number, or one outside 1 to 65535, is no port.

    Args:
        value: The port field's value: text or a number.

    Returns:
        The port, 1 to 65535; 0 for anything else.
    """
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return 0
    text = str(value).strip()
    try:
        port = int(text)
    except ValueError:
        try:
            number = float(text)
        except ValueError:
            number = 0.0
        port = int(number) if number.is_integer() else 0
    return port if 1 <= port <= 65535 else 0


def _pasted_labels(ctype: CredentialType, value: str) -> str:
    """
    What a person pasted into a host template's field, reduced to the labels it names.

    In any case: a leading ``http://`` or ``https://``, a trailing ``/``,
    the type's ``clientBase`` path after the host, and the suffix are taken
    off, so ``https://acme.pipedrive.com/`` reads ``acme`` and
    ``https://x.gmi-serving.com/v1`` reads ``x``. A URL (one with a scheme)
    names a host, so its host must be on the suffix: ``https://outside.example``
    is left whole, for :func:`host_labels` to refuse, never read as the labels
    ``outside.example`` under the suffix. Labels pasted with no scheme are
    labels, the suffix always appended to them. Anything else is left for
    :func:`host_labels` to refuse.

    Args:
        ctype: The connection's type, which has a host template.
        value: The text pasted.

    Returns:
        The rest.
    """
    # Step 1: the scheme, then the path after the host: none, or the type's base path
    pasted = value.strip()
    text = _PASTED_SCHEME.sub('', pasted, count=1)
    host, slash, path = text.partition('/')
    path = (slash + path).rstrip('/')
    if path and path.lower() != ctype.client_base.rstrip('/').lower():
        return text
    # Step 2: the suffix, after a trailing dot; a URL's host must be on it
    host = host[:-1] if host.endswith('.') else host
    suffix = '.' + ctype.host_template.suffix
    if host.lower().endswith(suffix):
        return host[: -len(suffix)]
    return pasted if text != pasted else host


#: A field whose value is many lines (a PEM key or certificate, a service account's JSON): kept exactly as given.
UNTRIMMED_FORMAT = 'textarea'

#: What is taken off either end of a single-line secret's value: spaces, tabs, CR and LF (R376).
SECRET_BLANKS = ' \t\r\n'


def trimmed_secrets(ctype: Optional[CredentialType], secrets: Mapping[str, Any]) -> Dict[str, Any]:
    """
    A connection's secret fields with the whitespace around each single-line value taken off (R376).

    A key pasted with a trailing newline or a space worked before its node's
    conversion, since each node stripped its key; the keyring keeps a value
    as it is given. So every secret value loses its surrounding spaces,
    tabs, CRs and LFs, except a field the type keeps exactly (its
    ``untrimmed``): a multi-line one (``"format": "textarea"``) and one
    declaring ``"trim": false``, a password, whose whitespace is its own
    (the database nodes never stripped theirs). The one rule for a save
    (``rrext_credentials`` create and update) and for a request (the grant a
    row gives, ``task_identity.grant_for_row``), so a row saved before it
    works the same with no migration.

    Args:
        ctype: The connection's type; None (a type the proxy does not serve)
            trims nothing.
        secrets: The secret fields by name.

    Returns:
        The secret fields, each single-line text value trimmed; a value left
        empty stays empty, for the caller to refuse as any empty one.
    """
    if ctype is None:
        return dict(secrets)
    return {
        name: value.strip(SECRET_BLANKS) if isinstance(value, str) and name not in ctype.untrimmed else value
        for name, value in secrets.items()
    }


def placed_fields(ctype: CredentialType) -> FrozenSet[str]:
    """
    The plain fields that name where a connection's requests go: its origin field, its ``customOrigin`` field and a host template's field.

    Args:
        ctype: The connection's type.

    Returns:
        The fields' short names.
    """
    names: Set[str] = {name for name in (ctype.origin_field, ctype.custom_origin_field) if name}
    if ctype.host_template is not None:
        names.add(ctype.host_template.field)
    return frozenset(names)


def trimmed_placed_fields(ctype: CredentialType, fields: Mapping[str, Any]) -> Dict[str, Any]:
    """
    A connection's plain fields with the whitespace around each single-line value the type places taken off.

    :func:`trimmed_secrets` (R376) for the plain fields that name an address
    (:func:`placed_fields`: a connection's URL, its custom endpoint, a host
    template's labels): each loses its surrounding spaces, tabs, CRs and LFs.
    A field the type keeps exactly (its ``untrimmed``) and every other field
    are left as they are, and the row itself is never written: only the grant
    (``task_identity.grant_for_row``) reads the trimmed value.

    Args:
        ctype: The connection's type.
        fields: The connection's plain fields by short name.

    Returns:
        A copy of the fields, each such single-line text value trimmed; a
        value left empty stays empty.
    """
    placed = placed_fields(ctype) - ctype.untrimmed
    return {
        name: value.strip(SECRET_BLANKS) if isinstance(value, str) and name in placed else value
        for name, value in fields.items()
    }


def normalize_connection_fields(ctype: CredentialType, fields: Mapping[str, Any]) -> Dict[str, Any]:
    """
    A connection's fields as they are kept: its region one the type offers, its host template's field its labels.

    The one check of both, for every keyring (``cmd_credentials`` runs it
    on create and update); the relay holds a connection to the same rules
    (:func:`host_labels`, :meth:`CredentialType.region`). An empty field is
    kept as it is: the region's default, the template field's default.

    Args:
        ctype: The connection's type.
        fields: Its non-secret fields, by path.

    Returns:
        A copy of the fields, a host template's field reduced to its labels.

    Raises:
        ConnectionFieldError: A region the type does not offer, or a host
            template's field that is no 1 to ``hostLabels`` labels once what
            a person pastes is taken off (:func:`_pasted_labels`); the
            message names the field, never its value.
    """
    normalized = dict(fields)

    # Step 1: a region the type offers, or none (its first)
    if ctype.regions and normalized.get(REGION_FIELD) is not None and ctype.region(normalized[REGION_FIELD]) is None:
        offered = ', '.join(region.id for region in ctype.regions)
        raise ConnectionFieldError(
            REGION_FIELD, f'{REGION_FIELD} is no region a {ctype.name} connection offers: {offered}'
        )

    # Step 2: a host template's field, as pasted, reduced to its labels
    template = ctype.host_template
    held = normalized.get(template.field) if template is not None else None
    if template is not None and held is not None and not (isinstance(held, str) and not held.strip()):
        labels = host_labels(template, _pasted_labels(ctype, held)) if isinstance(held, str) else None
        if labels is None:
            raise ConnectionFieldError(
                template.field,
                f'{template.field} is 1 to {template.labels} host name labels before .{template.suffix} '
                '(letters, digits and "-"), or a URL on it',
            )
        normalized[template.field] = labels
    return normalized


def allowed_scopes(ctype: CredentialType, scopes: Iterable[str]) -> FrozenSet[str]:
    """
    What a connection of a type allows: its scopes for a type that has them, nothing for one that has none.

    Args:
        ctype: The connection's type.
        scopes: The connection's scopes (``AccountRef.scopes``).

    Returns:
        The names and targets it allows.
    """
    return frozenset(scopes) if ctype.scoped else frozenset()


# ==== Reading a schema ================================================================


def _text(schema: Mapping[str, Any], key: str, where: str) -> str:
    """A schema's optional text member, a list of lines joined; ``''`` when absent."""
    value = schema.get(key, '')
    if isinstance(value, list) and all(isinstance(line, str) for line in value):
        value = ' '.join(value)
    if not isinstance(value, str):
        raise CredentialTypeError(f'{where}: {key} is text')
    return value


def _field_names(
    properties: Any,
    names: List[str],
    where: str,
    required: Optional[Set[str]] = None,
    secret: Optional[Set[str]] = None,
    untrimmed: Optional[Set[str]] = None,
    kept: Optional[Set[str]] = None,
) -> None:
    """
    Collect the short names of a type's expanded fields that hold a value, as the engine does.

    Every field with a ``path``, inside groups and selector branches; an
    array's item is not one (the array is the value).

    Args:
        properties: The expanded fields of one level.
        names: Where each field's short name is added.
        where: What a refusal names.
        required: Where the short name of each field the type requires
            (``required: true``) is added as well; None collects none.
        secret: Where the short name of each secret field (``secret: true``)
            is added as well; None collects none.
        untrimmed: Where the short name of each field whose value is kept
            exactly (:data:`UNTRIMMED_FORMAT` or ``"trim": false``) is added
            as well (:func:`trimmed_secrets`); None collects none.
        kept: Where the short name of each field declaring ``"trim": false``
            is added as well (a login password must, :func:`_secret_password`);
            None collects none.

    Raises:
        CredentialTypeError: A field that is not an object, or names nothing,
            or holds a ``trim`` that is not ``false``.
    """
    for prop in properties:
        if not isinstance(prop, Mapping):
            raise CredentialTypeError(f'{where}: properties lists the expanded fields as objects')
        if 'path' in prop:
            if not isinstance(prop.get('name'), str) or not prop['name']:
                raise CredentialTypeError(f'{where}: a field has a path and no name')
            names.append(prop['name'])
            if required is not None and prop.get('required') is True:
                required.add(prop['name'])
            if secret is not None and prop.get('secret') is True:
                secret.add(prop['name'])
            # Only false says anything: a value's whitespace is its own (a password's)
            if 'trim' in prop and prop['trim'] is not False:
                raise CredentialTypeError(
                    f'{where}: the field {prop["name"]} has a "trim" that is not false: only "trim": false is meaningful'
                )
            if untrimmed is not None and (prop.get('trim') is False or prop.get('format') == UNTRIMMED_FORMAT):
                untrimmed.add(prop['name'])
            if kept is not None and prop.get('trim') is False:
                kept.add(prop['name'])
        if isinstance(prop.get('properties'), list):
            _field_names(prop['properties'], names, where, required, secret, untrimmed, kept)
        branches = prop.get('enum')
        if isinstance(branches, Mapping):
            for branch in branches.values():
                if isinstance(branch, Mapping) and isinstance(branch.get('properties'), list):
                    _field_names(branch['properties'], names, where, required, secret, untrimmed, kept)


def _fields(raw: Any, where: str) -> Tuple[Tuple[str, ...], bool, FrozenSet[str]]:
    """
    A type's fields, expanded by the engine: their short names, whether one is the type's scopes, and those it requires.

    Args:
        raw: ``properties`` as the engine hands it over: a list of expanded fields.
        where: What a refusal names.

    Returns:
        ``(short names, scoped, required)``: scoped when a top-level field's
        path is ``scopes`` (``<type>.scopes``, what a connection allows);
        required, the short names of the fields marked ``required: true``,
        which no optional placement may name.

    Raises:
        CredentialTypeError: Not a non-empty list of field objects, or a
            scopes field that is not a list of names.
    """
    if not isinstance(raw, list) or not raw:
        raise CredentialTypeError(f"{where}: properties lists the connection's fields")
    names: List[str] = []
    required: Set[str] = set()
    _field_names(raw, names, where, required)
    scopes = [prop for prop in raw if isinstance(prop, Mapping) and prop.get('path') == 'scopes']

    # The scopes field holds what a connection allows, a list of names, as
    # the server saves it (cmd_credentials._scope_list): a field of another
    # shape would load, and no connection of the type could be saved
    for prop in scopes:
        item = prop.get('item')
        if prop.get('type') != 'array' or (
            'item' in prop and (not isinstance(item, Mapping) or item.get('type') != 'string')
        ):
            raise CredentialTypeError(
                f'{where}: its scopes field is a list of names ("type": "array" of "string" items), '
                'where a connection lists what it allows'
            )
    return tuple(names), bool(scopes), frozenset(required)


#: The refusal of a ``tls`` member that is not one or both of its two references.
_TLS_FORM = 'has a "tls" that is not {"ca": "$field", "verify": "$field"}'


def _tls(schema: Mapping[str, Any], where: str, fields: Tuple[str, ...]) -> Optional[TlsFields]:
    """
    A type's ``tls``: the plain fields its store's own TLS is read from (O7).

    ``ca`` names a field holding a CA's PEM text, trusted beside the usual
    roots; ``verify`` a boolean field that, false, turns the certificate
    check off: only on a type whose requests are signed, since the key never
    travels (only a signature), where any other type's secret would go to
    whoever answers. A grpc type takes the CA alone (R365): it never signs. Both are plain fields, listed and shown, and two: one
    field cannot be both a CA's text and a switch. The same check
    as the engine's (services.cpp, checkTypeShape and checkTlsFields), in
    the same words.

    Args:
        schema: The type as the engine resolved it.
        where: What a refusal names.
        fields: Its fields' short names.

    Returns:
        The fields; None when the type has no ``tls``.

    Raises:
        CredentialTypeError: Another form, one field named for both, a field
            it does not have or a secret one, ``verify`` on a type that does
            not sign, or a frame type.
    """
    # Absent is none; present, even null, is checked (the engine refuses "tls": null too)
    if 'tls' not in schema:
        return None
    raw = schema['tls']
    if not isinstance(raw, Mapping) or not raw or any(key not in ('ca', 'verify') for key in raw):
        raise CredentialTypeError(f'{where} {_TLS_FORM}')
    names: Dict[str, str] = {}
    for key in ('ca', 'verify'):
        if key not in raw:
            continue
        value = raw[key]
        if not isinstance(value, str) or not value.startswith('$') or not value[1:]:
            raise CredentialTypeError(f'{where} {_TLS_FORM}')
        names[key] = value[1:]
    # A CA's PEM text and a true/false switch: one field cannot hold both
    if names.get('ca') is not None and names.get('ca') == names.get('verify'):
        raise CredentialTypeError(
            f'{where} has a "tls" whose ca and verify both read ${names["ca"]}: '
            "a CA's text and the verify switch are two fields"
        )
    sealed: Set[str] = set()
    _field_names(schema.get('properties'), [], where, secret=sealed)
    for name in names.values():
        if name not in fields:
            raise CredentialTypeError(f'{where} reads ${name}, which is none of its fields')
        if name in sealed:
            raise CredentialTypeError(
                f'{where} has a "tls" that reads ${name}, a field with "secret": true - '
                'a CA and the verify switch are plain fields'
            )
    return TlsFields(names.get('ca', ''), names.get('verify', ''))


def _custom_origin(schema: Mapping[str, Any], where: str, fields: Tuple[str, ...]) -> str:
    """
    A type's ``customOrigin``: the optional plain field where a connection may name its own origin.

    A self-hosted or private endpoint, or an emulator, which the old nodes
    reached through an environment variable (``*_BASE_URL``,
    ``API_ENDPOINT_OVERRIDE``, ``STORAGE_EMULATOR_HOST``): filled, it is
    where the connection's requests go in place of the type's origin, region
    or host template, under the destination check and TLS rules every
    connection's origin is under. Not on a frame type (its socket opens to
    its fixed origin). The same check as the engine's (services.cpp), in the
    same words.

    Args:
        schema: The type as the engine resolved it.
        where: What a refusal names.
        fields: Its fields' short names.

    Returns:
        The field's short name; ``''`` when the type takes none.

    Raises:
        CredentialTypeError: Not ``"$field"``, a field it does not have, a
            secret one or one that is not one field at its top level, or a
            frame type.
    """
    # Absent is none; present, even null, is checked (the engine refuses "customOrigin": null too)
    if 'customOrigin' not in schema:
        return ''
    raw = schema['customOrigin']
    if not isinstance(raw, str) or not raw.startswith('$') or not raw[1:]:
        raise CredentialTypeError(f'{where} has a "customOrigin" that is not "$field"')
    name = raw[1:]
    if name not in fields:
        raise CredentialTypeError(f'{where} reads ${name}, which is none of its fields')
    sealed: Set[str] = set()
    _field_names(schema.get('properties'), [], where, secret=sealed)
    if name in sealed:
        raise CredentialTypeError(
            f'{where} has a "customOrigin" that reads ${name}, a field with "secret": true - an origin is a plain field'
        )
    # One field at the type's top level: a connection's fields are kept by
    # path, and the relay reads the origin at the field's name, so one in a
    # group would never be read and its requests would go to the type's origin
    properties = schema.get('properties') or []
    found: List[Mapping[str, Any]] = []
    _fields_named(properties, name, found)
    if len(found) != 1 or not any(found[0] is prop for prop in properties) or found[0].get('path') != name:
        raise CredentialTypeError(
            f'{where} has a "customOrigin" that reads ${name}, which is not one top-level field of the type'
        )
    return name


def scope_pattern_refusal(ctype: 'CredentialType', targets: Iterable[str], field: str) -> Optional[str]:
    """
    Why a list of targets cannot be saved for a type, as a sentence naming the field; None when it can.

    On a type that takes patterns (``scopePatterns``), each target holding a
    pattern character must be a pattern (``rules.scope_pattern_problem``),
    so the proxy never holds one it reads as matching nothing. On any other
    type every target is a name, whatever it holds: nothing is refused here.

    Args:
        ctype: The connection's type.
        targets: The targets given (a connection's scopes, a node's).
        field: The argument or field that holds them; the sentence names
            it, never a value.

    Returns:
        ``fields.scopes holds a pattern where a "[" opens a class it never
        closes``, or None.
    """
    if not ctype.scope_patterns:
        return None
    for target in targets:
        if isinstance(target, str) and is_scope_pattern(target):
            reason = scope_pattern_problem(target)
            if reason is not None:
                return f'{field} holds a pattern where {reason}'
    return None


def custom_origin_problem(ctype: 'CredentialType', fields: Mapping[str, Any]) -> Optional[Tuple[str, str]]:
    """
    Why a connection's own origin cannot be used, as it is saved: the field and a sentence; None when it can.

    Args:
        ctype: The connection's type.
        fields: The plain fields given.

    Returns:
        ``(field, sentence)`` for a value that is not an http(s) URL
        (:func:`check_connection_origin`); None otherwise, an empty one
        included (the type's own origin then).
    """
    name = ctype.custom_origin_field
    value = fields.get(name) if name else None
    if value in (None, '') or check_connection_origin(value) is not None:
        return None
    return name, f'{name} is an http or https URL (scheme, host, optional port and base path), or left empty'


def pem_problem(field: str, value: Any) -> Optional[str]:
    """
    What is wrong with a connection's CA certificate field, or None when it loads (O7).

    The one check, made when a connection is saved (so the form refuses a bad
    one) and again when the relay builds the connection's TLS context.

    Args:
        field: The field's name, which the sentence names.
        value: The field's value.

    Returns:
        A sentence naming the field, never its value; None for PEM text of at
        most 64 KB holding at least one certificate.
    """
    if not isinstance(value, str):
        return f'{field} is the PEM text of one or more certificates'
    if len(value) > 64 * 1024:
        return f'{field} is over 64 KB'
    try:
        ssl.create_default_context().load_verify_locations(cadata=value)
    except (ssl.SSLError, ValueError, TypeError):
        return f'{field} is not the PEM text of a certificate'
    return None


def tls_field_problem(ctype: 'CredentialType', fields: Mapping[str, Any]) -> Optional[Tuple[str, str]]:
    """
    Why a connection's TLS fields cannot be used, as it is saved: the field and a sentence; None when they can.

    Args:
        ctype: The connection's type.
        fields: The plain fields given.

    Returns:
        ``(field, sentence)`` for a CA that is not PEM or a verify switch
        that is not true or false; None otherwise (or for a type with no ``tls``).
    """
    if ctype.tls is None:
        return None
    ca = fields.get(ctype.tls.ca) if ctype.tls.ca else None
    if ca not in (None, ''):
        problem = pem_problem(ctype.tls.ca, ca)
        if problem:
            return ctype.tls.ca, problem
    if ctype.tls.verify and ctype.tls.verify in fields and not isinstance(fields[ctype.tls.verify], bool):
        return ctype.tls.verify, f'{ctype.tls.verify} is true or false'
    return None


def held_fields(values: Mapping[str, Any]) -> FrozenSet[str]:
    """
    The fields a connection holds: those with a value that is not empty.

    Args:
        values: Its fields, plain and secret, by short name.

    Returns:
        The names of those holding something other than None, ``''``, ``[]`` or ``{}``.
    """
    return frozenset(str(name) for name, value in values.items() if value not in (None, '', [], {}))


def _group_words(groups: Iterable[Tuple[str, ...]]) -> str:
    """``oneOf`` groups for people: ``user or token``; a group of several fields in parentheses."""
    return ' or '.join(group[0] if len(group) == 1 else f'({" and ".join(group)})' for group in groups)


def one_of_problem(ctype: 'CredentialType', held: Iterable[str]) -> Optional[str]:
    """
    Why a connection does not hold exactly one of its type's ``oneOf`` groups, as a sentence; None when it does.

    The one check, made when a connection is saved (``cmd_credentials``) and
    again when its grant is built (``task_identity.grant_for_row``). A group
    is held when every field of it is (:func:`held_fields`).

    Args:
        ctype: The connection's type.
        held: The names of the fields the connection holds.

    Returns:
        ``The arangodb connection holds user and token together: a connection
        holds exactly one of user or token``, or ``... holds none of user or
        token: ...``; names its fields, never a value. None for a type with
        no ``oneOf``.
    """
    if not ctype.one_of:
        return None
    names = set(held)
    found = [group for group in ctype.one_of if all(name in names for name in group)]
    every = _group_words(ctype.one_of)
    if not found:
        return f'The {ctype.name} connection holds none of {every}: a connection holds exactly one of them'
    if len(found) > 1:
        together = ' and '.join(_group_words([group]) for group in found)
        return f'The {ctype.name} connection holds {together} together: a connection holds exactly one of {every}'
    return None


#: The fields a login type's TLS is read from: libpq's names, which the login
#: lane reads from every login connection (``login.lane``: ``sslmode``, ``sslrootcert``).
LOGIN_TLS_FIELDS: Tuple[str, ...] = ('sslmode', 'sslrootcert')


def sending_fields(ctype: 'CredentialType') -> FrozenSet[str]:
    """
    The fields that decide where a connection's secret is sent, or how safely: a change to one needs the secret again.

    Every field one of the type's members reads:

    - ``origin`` as ``"$field"``: the field holding the connection's whole
      origin (Qdrant's ``url``, S3's ``endpoint``);
    - ``customOrigin``: the field naming the connection's own origin
      (``customEndpoint``);
    - ``regions``: the ``region`` field picking among them;
    - a host template (``https://$company.pipedrive.com``): its field;
    - a login type's ``origin`` (``{"host": V, "port": V}``): each field
      its host and port read;
    - ``tls``: its ``ca`` and ``verify`` fields;
    - a login type's TLS, which the login lane reads by libpq's names
      (:data:`LOGIN_TLS_FIELDS`), those the type has.

    No other member names an address or a TLS setting: a placement's or a
    signer's values (S3's ``region``, Azure's ``account``) change what is
    signed, not where it goes; a token flow's fields (Microsoft's
    ``tenantId``) pick among its provider's own fixed endpoints; a
    ``connect`` host's field (R295) bounds a labelled tunnel, which carries
    no key (``connect.TypeConnectPolicy``); and ``defaultPort`` is the
    type's, not a field.

    Args:
        ctype: The credential type.

    Returns:
        The fields' short names (a connection's paths: each is a field at
        the type's top level); empty for a type with a fixed origin and none
        of the above.
    """
    names: Set[str] = set()
    names.update(name for name in (ctype.origin_field, ctype.custom_origin_field) if name)
    if ctype.regions:
        names.add(REGION_FIELD)
    if ctype.host_template is not None:
        names.add(ctype.host_template.field)
    if ctype.login_origin is not None:
        names.update(ctype.login_origin.host.names)
        names.update(ctype.login_origin.port.names)
    if ctype.tls is not None:
        names.update(name for name in (ctype.tls.ca, ctype.tls.verify) if name)
    if ctype.protocol is not None:
        names.update(name for name in LOGIN_TLS_FIELDS if name in ctype.fields)
    return frozenset(names)


def _fields_named(properties: Any, name: str, found: List[Mapping[str, Any]]) -> None:
    """
    Collect a type's expanded fields of one short name, where :func:`_field_names` finds them.

    Args:
        properties: The expanded fields (already checked by :func:`_fields`).
        name: The short name.
        found: Where the fields go.
    """
    for prop in properties:
        if not isinstance(prop, Mapping):
            continue
        if 'path' in prop and prop.get('name') == name:
            found.append(prop)
        if isinstance(prop.get('properties'), list):
            _fields_named(prop['properties'], name, found)
        branches = prop.get('enum')
        if isinstance(branches, Mapping):
            for branch in branches.values():
                if isinstance(branch, Mapping) and isinstance(branch.get('properties'), list):
                    _fields_named(branch['properties'], name, found)


def _one_of(
    schema: Mapping[str, Any], where: str, fields: Tuple[str, ...], required: FrozenSet[str]
) -> Tuple[Tuple[str, ...], ...]:
    """
    A type's ``oneOf``: two or more groups of its fields, a connection holding exactly one.

    The same check as the engine's (services.cpp, checkOneOf and
    resolveCredentialType), in the same words.

    Args:
        schema: The type as the engine resolved it.
        where: What a refusal names.
        fields: Its fields' short names.
        required: The short names of the fields it requires.

    Returns:
        The groups, each its fields' short names in order; empty when the type has no ``oneOf``.

    Raises:
        CredentialTypeError: Not a list of two or more non-empty lists of
            names, a field in two groups (or twice in one), a field the type
            does not have, or one it requires (every connection holds it).
    """
    if 'oneOf' not in schema:
        return ()
    raw = schema['oneOf']
    form = CredentialTypeError(f'{where} {_ONE_OF_FORM}')
    if not isinstance(raw, list) or len(raw) < 2:
        raise form
    groups: List[Tuple[str, ...]] = []
    seen: Set[str] = set()
    for group in raw:
        if not isinstance(group, list) or not group:
            raise form
        for name in group:
            if not isinstance(name, str) or not name or name in seen:
                raise form
            seen.add(name)
        groups.append(tuple(group))
    for group in groups:
        for name in group:
            if name not in fields:
                raise CredentialTypeError(f'{where} reads ${name}, which is none of its fields')
    for group in groups:
        for name in group:
            if name in required:
                raise CredentialTypeError(
                    f'{where} has a "oneOf" that names ${name}, a field the type requires - '
                    'a connection holds one group or another'
                )
    return tuple(groups)


def _regions(schema: Mapping[str, Any], where: str) -> Tuple[Region, ...]:
    """
    A type's regions, checked as the engine checks them, with the ``region`` field the engine adds.

    Args:
        schema: The resolved type.
        where: What a refusal names.

    Returns:
        The regions, in order; empty for a type without them.

    Raises:
        CredentialTypeError: Regions beside an origin; not 1 to 16 of
            ``{id, label, origin}``; an id that is no built-in's name or is
            named twice; an empty label; an origin :func:`check_region_origin`
            refuses; or a ``region`` field that is not exactly the one the
            engine adds (a type declares none).
    """
    # Step 1: in place of an origin, 1 to 16 of them
    if 'regions' not in schema:
        return ()
    if 'origin' in schema:
        raise CredentialTypeError(f'{where}: a type with regions has no origin; each region names its own')
    raw = schema['regions']
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_REGIONS:
        raise CredentialTypeError(f'{where}: regions lists 1 to {MAX_REGIONS} regions')

    # Step 2: each region: a unique id, a label, an origin with an optional base path
    regions: List[Region] = []
    for index, entry in enumerate(raw):
        at = f'{where}: region {index + 1}'
        if not isinstance(entry, Mapping) or set(entry) != {'id', 'label', 'origin'}:
            raise CredentialTypeError(f'{at} is {{id, label, origin}}')
        region_id, label = entry['id'], entry['label']
        if not isinstance(region_id, str) or not _REGION_ID.fullmatch(region_id):
            raise CredentialTypeError(f'{at} has an id of 1 to 64 lowercase letters, digits, "_" or "-"')
        if any(region.id == region_id for region in regions):
            raise CredentialTypeError(f'{at} has the id {region_id!r}, which another region has')
        if not isinstance(label, str) or not label:
            raise CredentialTypeError(f'{at} has a label')
        regions.append(Region(region_id, label, check_region_origin(entry['origin'], f'{at}: origin')))

    # Step 3: the one region field, as the engine adds it among the type's own: never one the type declares,
    # nor anything else of that name at its top level (a group has no path, but its name is the field's)
    properties = schema.get('properties') or []
    found: List[Mapping[str, Any]] = []
    _fields_named(properties, REGION_FIELD, found)
    named = [prop for prop in properties if isinstance(prop, Mapping) and prop.get('name') == REGION_FIELD]
    expected = {
        'path': REGION_FIELD,
        'type': 'string',
        'enum': [[region.id, region.label] for region in regions],
        'default': regions[0].id,
    }
    if (
        len(found) != 1
        or len(named) != 1
        or not any(found[0] is prop for prop in properties)
        or any(found[0].get(key) != value for key, value in expected.items())
        or found[0].get('secret')
    ):
        raise CredentialTypeError(
            f'{where}: a type with regions holds the {REGION_FIELD} field the engine adds, and declares none of its own'
        )
    return tuple(regions)


def _host_template(schema: Mapping[str, Any], where: str, fields: Tuple[str, ...]) -> Optional[HostTemplate]:
    """
    A type's origin as a host template, checked as the engine checks it; ``hostLabels`` only beside one.

    Args:
        schema: The resolved type.
        where: What a refusal names.
        fields: Its fields' short names.

    Returns:
        The template; None when the origin is none.

    Raises:
        CredentialTypeError: ``hostLabels`` without a template, or not 1 to
            4; an origin holding a ``$`` that is no whole field and no
            template (http, a port, path, query or user information, two
            fields, a field not the leftmost labels, a one-label suffix); a
            field the type does not declare, one that is not one field at
            its top level, or one that is no plain string.
    """
    # Step 1: an origin holding a "$" that is not the whole of it
    origin = schema.get('origin')
    is_template = isinstance(origin, str) and '$' in origin and not origin.startswith('$')
    count = schema.get('hostLabels', 1)
    if not is_template:
        if 'hostLabels' in schema:
            raise CredentialTypeError(f'{where}: hostLabels is for a host template origin only')
        return None
    if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= MAX_HOST_LABELS:
        raise CredentialTypeError(f'{where}: hostLabels is 1 to {MAX_HOST_LABELS}')

    # Step 2: https://$field.<suffix>, and nothing else
    match = _HOST_TEMPLATE.fullmatch(origin)
    if match is None:
        raise CredentialTypeError(
            f'{where}: origin is a host template https://$field.<suffix>: https, one field as the leftmost '
            'labels, a suffix of two or more lowercase DNS labels, and no port, path, query or user information'
        )
    name, suffix = match.groups()

    # Step 3: one plain string field the type declares at its top level: a connection's
    # fields are kept by path, and the field's value is read at its name
    properties = schema.get('properties') or []
    found: List[Mapping[str, Any]] = []
    _fields_named(properties, name, found)
    if name not in fields or not found:
        raise CredentialTypeError(f'{where}: origin reads {name}, which is no field of the type')
    if len(found) != 1 or not any(found[0] is prop for prop in properties) or found[0].get('path') != name:
        raise CredentialTypeError(f'{where}: origin reads {name}, which is not one top-level field of the type')
    if any(prop.get('type') != 'string' or prop.get('secret') is True for prop in found):
        raise CredentialTypeError(f'{where}: origin reads {name}, which is not a plain string field')

    default = found[0].get('default')
    return HostTemplate(name, suffix, count, default if isinstance(default, str) else '')


def parse_type(name: Any, schema: Any) -> CredentialType:
    """
    Read one type's schema, as the engine hands it over.

    Args:
        name: The type's name.
        schema: Its schema.

    Returns:
        The type.

    Raises:
        CredentialTypeError: A schema the proxy cannot serve; the message names
            the type and what is wrong, never a value of a connection.
    """
    # Step 1: a name and an object of known keys, naming itself if it names a type
    if not isinstance(name, str) or not TYPE_NAME.fullmatch(name):
        raise CredentialTypeError(
            f'A credential type is named by 1 to 64 lowercase letters, digits or "_", not {name!r}'
        )
    where = f'Credential type {name!r}'
    if not isinstance(schema, Mapping):
        raise CredentialTypeError(f'{where} is an object')
    unknown = sorted(str(key) for key in schema if key not in SCHEMA_KEYS)
    if unknown:
        raise CredentialTypeError(f'{where} holds {", ".join(unknown)}, which a credential type does not take')
    if schema.get('type', name) != name:
        raise CredentialTypeError(f'{where} names itself {schema.get("type")!r}')

    # A login type, one with a protocol, is read on its own; a read tier is a login type's alone
    if 'protocol' in schema:
        return _parse_login_type(name, schema, where)
    if 'tiers' in schema:
        raise CredentialTypeError(f'{where} holds tiers, which only a login type (one with a protocol) takes')

    # Step 2: its fields; one at "scopes" makes it a type with scopes; those
    # whose value is kept exactly (multi-line, or "trim": false, R376)
    fields, scoped, required = _fields(schema.get('properties'), where)
    untrimmed: Set[str] = set()
    _field_names(schema['properties'], [], where, untrimmed=untrimmed)

    # Step 3: the groups of fields a connection holds exactly one of
    one_of = _one_of(schema, where, fields, required)

    # Step 4: where a connection's key goes, which the keyring's key guard
    # reads (origins.KeyGuard): its origin, fixed or a connection's field, or
    # regions, or a host built from a field (a host template)
    regions = _regions(schema, where)
    host_template = _host_template(schema, where, fields)
    origin = schema.get('origin')
    field_match = _ORIGIN_FIELD.fullmatch(origin) if isinstance(origin, str) else None
    if regions or host_template is not None:
        fixed, origin_field = '', ''
    elif field_match is not None:
        fixed, origin_field = '', field_match.group(1)
        if origin_field not in fields:
            raise CredentialTypeError(f'{where}: origin reads {origin_field}, which is no field of the type')
    else:
        fixed, origin_field = check_fixed_origin(origin, f'{where}: origin'), ''

    # Step 5: whether a scope may be a pattern (a bucket's: * is every bucket in the account)
    scope_patterns = schema.get('scopePatterns', False)
    if not isinstance(scope_patterns, bool):
        raise CredentialTypeError(f'{where} has a "scopePatterns" that is not true or false')

    # Step 6: its store's own TLS fields, and a field where a connection may name its own origin
    tls = _tls(schema, where, fields)
    custom_origin_field = _custom_origin(schema, where, fields)

    return CredentialType(
        name=name,
        scoped=scoped,
        scope_patterns=scope_patterns,
        tls=tls,
        custom_origin_field=custom_origin_field,
        untrimmed=frozenset(untrimmed),
        origin=fixed,
        origin_field=origin_field,
        client_base=_text(schema, 'clientBase', where),
        label=_text(schema, 'label', where),
        description=_text(schema, 'description', where),
        fields=fields,
        regions=regions,
        host_template=host_template,
        one_of=one_of,
    )


# ==== Reading a login type ============================================================


def _field_ref(raw: Any, where: str, fields: Tuple[str, ...]) -> Optional[Template]:
    """
    A login type's value that is exactly one ``$field``, as a template reading it.

    Args:
        raw: The value as declared.
        where: What a refusal names.
        fields: The type's fields' short names: the only names it may read.

    Returns:
        The template; None when the value is not one ``$field`` (a literal, or not text).

    Raises:
        CredentialTypeError: It names a field the type does not have.
    """
    if not isinstance(raw, str) or not _ORIGIN_FIELD.fullmatch(raw):
        return None
    value = Template.parse(raw, where)
    if value.names[0] not in fields:
        raise CredentialTypeError(f'{where} reads {value.names[0]}, which is no field of the type')
    return value


def _is_literal_host(text: str) -> bool:
    """
    Whether a login origin's literal host is one the proxy can log in to: a host name or an IPv6 address.

    It holds no ``/``, ``?``, ``#``, ``@``, ``\\``, ``$``, space or control
    character, and nothing outside printable ASCII: an internationalised
    name is written in punycode (``xn--...``), so no Unicode space or
    look-alike character reaches the login, which would refuse it as
    ``bad_origin``. The proxy reads a host holding a colon as an IPv6 address
    (``task_identity``), so ``db.example.com:5432`` is no host; brackets
    stand only around a whole IPv6 address (``[::1]``). An address with a
    zone (``fe80::1%eth0``) is refused: a type never names one machine's
    interface. The engine reads a literal host by the same rule
    (``services.cpp``, ``checkLoginOrigin``).

    Args:
        text: The host as declared.

    Returns:
        Whether it is a host name or an IPv6 address, bracketed or not.
    """
    if not text or any(c in _BAD_HOST or ord(c) <= 0x20 or ord(c) >= 0x7F for c in text):
        return False
    bracketed = len(text) > 1 and text[0] == '[' and text[-1] == ']'
    bare = text[1:-1] if bracketed else text
    if '[' in bare or ']' in bare:
        return False
    if not bracketed and ':' not in bare:
        return True
    if '%' in bare:
        return False
    try:
        ipaddress.IPv6Address(bare)
    except ValueError:
        return False
    return True


def _read_login_origin(raw: Any, where: str, fields: Tuple[str, ...]) -> LoginOrigin:
    """
    A login type's origin: exactly ``{"host": V, "port": V}``, each one ``$field`` or a literal.

    A literal host is a host name or an IPv6 address, bracketed or not
    (:func:`_is_literal_host`): no scheme, no port, and no ``/``, ``?``,
    ``#``, ``@``, ``\\``, ``$``, space, control or non-ASCII character. A literal port is
    a whole number from 1 to 65535 (a JSON number, not text).

    Args:
        raw: ``origin`` as declared.
        where: What a refusal names.
        fields: The type's fields' short names.

    Returns:
        The origin, each part a template; a literal one names no field.

    Raises:
        CredentialTypeError: Anything else.
    """
    # Step 1: an object of a host and a port, and nothing else
    if not isinstance(raw, Mapping):
        raise CredentialTypeError(f'{where}: origin is {{"host": ..., "port": ...}} for a login type, not {raw!r}')
    unknown = sorted(str(key) for key in raw if key not in ('host', 'port'))
    if unknown:
        raise CredentialTypeError(f'{where}: origin holds {", ".join(unknown)}, which a login origin does not take')
    missing = [key for key in ('host', 'port') if key not in raw]
    if missing:
        raise CredentialTypeError(f'{where}: origin names no {" and no ".join(missing)}')

    # Step 2: the host, a field, a host name, or an IPv6 address
    host = _field_ref(raw['host'], f"{where}: origin's host", fields)
    if host is None:
        text = raw['host']
        if not isinstance(text, str) or not _is_literal_host(text):
            raise CredentialTypeError(
                f"{where}: origin's host is one $field, a host name, or an IPv6 address (bracketed or not), "
                f'in ASCII with no scheme or port, not {text!r}'
            )
        host = Template.parse(text, f"{where}: origin's host")

    # Step 3: the port, a field or a number from 1 to 65535 (bool is no number here)
    port = _field_ref(raw['port'], f"{where}: origin's port", fields)
    if port is None:
        number = raw['port']
        if type(number) is not int or not 1 <= number <= 65535:
            raise CredentialTypeError(f"{where}: origin's port is one $field or a port from 1 to 65535, not {number!r}")
        port = Template.parse(str(number), f"{where}: origin's port")
    return LoginOrigin(host, port)


def _secret_password(password: Template, where: str, secrets: FrozenSet[str], kept: FrozenSet[str]) -> Template:
    """
    A login password's field, refused unless it is a secret one that keeps its whitespace.

    A connection's secret fields are kept in the keyring; any other field is
    saved in plain text and listed to everyone who sees the connection, so a
    password read from one would be shown to them. And a password's
    whitespace is its own (a database takes a password with a leading or
    trailing space, and the database nodes never stripped theirs), so its
    field declares ``"trim": false``: a new login type cannot forget it, and
    no saved password is trimmed (:func:`trimmed_secrets`, R376). The engine
    refuses the same type (``services.cpp``, ``checkLoginSecrets``).

    Args:
        password: The password, one ``$field`` already checked against the type's fields.
        where: What a refusal names.
        secrets: The short names of the type's fields marked ``secret: true``.
        kept: The short names of its fields declaring ``"trim": false``.

    Returns:
        The password, as given.

    Raises:
        CredentialTypeError: Its field is not marked ``secret: true``, or does not declare ``"trim": false``.
    """
    name = password.names[0]
    if name not in secrets:
        raise CredentialTypeError(
            f'{where} reads {name}, a field without "secret": true: a password is read from a secret field only'
        )
    if name not in kept:
        raise CredentialTypeError(
            f'{where} reads {name}, a field without "trim": false: a password keeps its whitespace, '
            'so its field says so'
        )
    return password


def _read_login(
    raw: Any, where: str, fields: Tuple[str, ...], secrets: FrozenSet[str], kept: FrozenSet[str]
) -> LoginAuth:
    """
    A login type's ``auth``: exactly one login placement, ``{"type": "login", "user": V, "password": "$field"}``.

    Args:
        raw: ``auth`` as declared.
        where: What a refusal names.
        fields: The type's fields' short names.
        secrets: The short names of its fields marked ``secret: true``.
        kept: The short names of its fields declaring ``"trim": false``.

    Returns:
        The user (one ``$field`` or a literal name) and the password (one
        secret ``$field``: a password is never written in a type).

    Raises:
        CredentialTypeError: Anything else: another placement, a second one,
            a key a login placement does not take, a password read from a
            field that is not secret or does not keep its whitespace.
    """
    # Step 1: one placement, a login one, holding only its keys; the kind is
    # compared, never looked up, so a list there cannot raise TypeError
    if not isinstance(raw, list) or len(raw) != 1:
        raise CredentialTypeError(
            f'{where}: auth is one login placement, [{{"type": "login", "user": ..., "password": ...}}]'
        )
    entry, where = raw[0], f'{where}: auth entry 1'
    if not isinstance(entry, Mapping):
        raise CredentialTypeError(f'{where} is an object')
    kind = entry.get('type')
    if kind != 'login':
        raise CredentialTypeError(f'{where} is of type login, the one placement a login type takes, not {kind!r}')
    unknown = sorted(str(key) for key in entry if key not in LOGIN_KEYS)
    if unknown:
        raise CredentialTypeError(f'{where} holds {", ".join(unknown)}, which a login placement does not take')

    # Step 2: the user, a field or a literal name
    user = _field_ref(entry.get('user'), f"{where}'s user", fields)
    if user is None:
        text = entry.get('user')
        if not isinstance(text, str) or not text or '$' in text:
            raise CredentialTypeError(f'{where}\'s user is one $field or a literal name with no "$", not {text!r}')
        user = Template.parse(text, f"{where}'s user")

    # Step 3: the password, a secret field only; what it holds is never named here
    password = _field_ref(entry.get('password'), f"{where}'s password", fields)
    if password is None:
        raise CredentialTypeError(f"{where}'s password is one $field: a password is never written in a type")
    return LoginAuth(user, _secret_password(password, f"{where}'s password", secrets, kept))


def _read_tiers(
    schema: Mapping[str, Any], where: str, fields: Tuple[str, ...], secrets: FrozenSet[str], kept: FrozenSet[str]
) -> Optional[LoginAuth]:
    """
    A login type's read tier: ``tiers`` is ``{"read": {"user": "$field", "password": "$field"}}``.

    Args:
        schema: The type's schema.
        where: What a refusal names.
        fields: The type's fields' short names.
        secrets: The short names of its fields marked ``secret: true``.
        kept: The short names of its fields declaring ``"trim": false``.

    Returns:
        The read-only user and password; None when the type has no ``tiers``.

    Raises:
        CredentialTypeError: A tier other than ``read``, an empty ``tiers``,
            a tier whose user or password is not one ``$field``, or whose
            password's field is not secret.
    """
    # Step 1: an object naming the read tier and no other
    if 'tiers' not in schema:
        return None
    tiers = schema['tiers']
    if not isinstance(tiers, Mapping) or not tiers:
        raise CredentialTypeError(f'{where}: tiers is {{"read": {{"user": "$field", "password": "$field"}}}}')
    unknown = sorted(str(key) for key in tiers if key != 'read')
    if unknown:
        raise CredentialTypeError(f'{where}: tiers holds {", ".join(unknown)}; a login type has a read tier only')

    # Step 2: the read tier, a user and a password, each one field
    read, where = tiers['read'], f'{where}: the read tier'
    if not isinstance(read, Mapping):
        raise CredentialTypeError(f'{where} is {{"user": "$field", "password": "$field"}}')
    unknown = sorted(str(key) for key in read if key not in TIER_KEYS)
    if unknown:
        raise CredentialTypeError(f'{where} holds {", ".join(unknown)}, which a tier does not take')
    user = _field_ref(read.get('user'), f"{where}'s user", fields)
    password = _field_ref(read.get('password'), f"{where}'s password", fields)
    if user is None or password is None:
        raise CredentialTypeError(f"{where}'s user and password are each one $field")
    return LoginAuth(user, _secret_password(password, f"{where}'s password", secrets, kept))


def _parse_login_type(name: str, schema: Mapping[str, Any], where: str) -> CredentialType:
    """
    Read a login type's schema: one whose ``protocol`` names the database wire protocol its connections speak.

    The login lane (:mod:`ai.egress.login`) serves it: a node's own driver
    logs in to the proxy, which logs in to the database as the connection's
    user (or, for a connection that allows ``read`` and not ``write``, its
    read-only user) and relays the bytes. It reads no request, so it takes
    none of an HTTP type's members, and it resolves its origin itself, so it
    takes no regions and no host template.

    Args:
        name: The type's name, already checked.
        schema: Its schema: an object of known keys that names itself.
        where: What a refusal names.

    Returns:
        The type: no placement in ``auth``, ``origin`` ``''``, and its
        protocol, login origin, login and read tier.

    Raises:
        CredentialTypeError: A schema the proxy cannot serve; the message names
            the type and what is wrong, never a value of a connection.
    """
    # Step 1: a protocol the proxy has a terminator for; one the engine knows
    # of and the proxy does not yet is refused, saying which
    protocol = schema.get('protocol')
    if isinstance(protocol, str) and protocol in UNBUILT_PROTOCOLS:
        raise CredentialTypeError(
            f'{where} speaks {protocol}, whose login lane the proxy does not have yet: this type cannot be used'
        )
    if not isinstance(protocol, str) or protocol not in LOGIN_PROTOCOLS:
        raise CredentialTypeError(f'{where}: protocol names {protocol!r}, which is no login protocol the proxy knows')

    # Step 2: none of an HTTP type's members, which read requests the login lane never sees
    http = sorted(key for key in schema if key in _HTTP_ONLY_KEYS)
    if http:
        raise CredentialTypeError(f'{where} holds {", ".join(http)}, which a login type does not take')

    # Step 2b: no regions and no host template: the login lane resolves a login type's origin itself
    origin = schema.get('origin')
    template = isinstance(origin, str) and '$' in origin and not origin.startswith('$')
    if 'regions' in schema or 'hostLabels' in schema or template:
        raise CredentialTypeError(
            f'{where} is a login type, whose login lane resolves its origin itself: it takes no regions, '
            'host template or hostLabels'
        )

    # Step 3: its fields (the required ones matter only to an optional HTTP placement, which a login type has none of)
    fields, scoped, _required = _fields(schema.get('properties'), where)
    secret: Set[str] = set()
    untrimmed: Set[str] = set()
    kept: Set[str] = set()
    _field_names(schema['properties'], [], where, secret=secret, untrimmed=untrimmed, kept=kept)

    # Step 4: where it logs in, as whom, and as whom to read only; each
    # password is read from a secret field that keeps its whitespace
    login_origin = _read_login_origin(schema.get('origin'), where, fields)
    login = _read_login(schema.get('auth'), where, fields, frozenset(secret), frozenset(kept))
    read_tier = _read_tiers(schema, where, fields, frozenset(secret), frozenset(kept))

    # Step 5: its scopes field, at the top of its fields: a connection lists
    # there its tiers (read, write) and the databases it may log in to, so
    # a type without one could never log in
    if not scoped:
        raise CredentialTypeError(
            f'{where} has no {name}.scopes: a login connection lists there read and/or write and the '
            'databases it may log in to, so without one it could never log in'
        )

    return CredentialType(
        name=name,
        scoped=True,
        label=_text(schema, 'label', where),
        description=_text(schema, 'description', where),
        fields=fields,
        protocol=protocol,
        login_origin=login_origin,
        login=login,
        read_tier=read_tier,
        untrimmed=frozenset(untrimmed),
    )


class CredentialTypes:
    """The proxy's table of credential types by name, and why each declared type it cannot serve is left out."""

    def __init__(self, types: Iterable[CredentialType] = (), refused: Optional[Mapping[str, str]] = None) -> None:
        """
        Args:
            types: The types; a name may appear once.
            refused: Declared types left out, each with its reason.

        Raises:
            CredentialTypeError: A name appears twice.
        """
        self._types: Dict[str, CredentialType] = {}
        for ctype in types:
            if ctype.name in self._types:
                raise CredentialTypeError(f'Credential type {ctype.name!r} is declared twice')
            self._types[ctype.name] = ctype
        self._refused: Dict[str, str] = dict(refused or {})

    @classmethod
    def from_mapping(cls, raw: Any, *, strict: bool = False) -> 'CredentialTypes':
        """
        Build the table from ``{type: schema}``, as the engine hands it over.

        Args:
            raw: The schemas by type name.
            strict: Raise at the first type that cannot be served, rather
                than leave it out with its reason.

        Returns:
            The table.

        Raises:
            CredentialTypeError: ``raw`` is not an object; with ``strict``, a type the proxy cannot serve.
        """
        if not isinstance(raw, Mapping):
            raise CredentialTypeError('The credential types are an object of schemas by type name')
        types: List[CredentialType] = []
        refused: Dict[str, str] = {}
        for name, schema in raw.items():
            try:
                types.append(parse_type(name, schema))
            except CredentialTypeError as error:
                if strict:
                    raise
                refused[str(name)] = str(error)
        return cls(types, refused)

    def get(self, name: str) -> Optional[CredentialType]:
        """
        The type of that name, or None when it is unknown or cannot be served.

        Args:
            name: The type's name.

        Returns:
            The type, or None.
        """
        return self._types.get(name)

    def refusal(self, name: str) -> Optional[str]:
        """
        Why a declared type is left out of the table, or None when it is in it or not declared.

        Args:
            name: The type's name.

        Returns:
            The reason.
        """
        return self._refused.get(name)

    def __contains__(self, name: object) -> bool:
        """Whether the table serves the type."""
        return name in self._types

    def __iter__(self) -> Iterator[CredentialType]:
        """The types, in the order they were declared."""
        return iter(self._types.values())


# ==== The engine's types ==============================================================

# The engine reads its services, the shared types' file and each node's own,
# as it starts (``IServices::init``, in ``engine::init``, before any Python
# script runs) and never again, so its answer and the table built from it
# stand for the process. An empty answer is never kept: it is what a process
# with no engine gets, or one whose registry is not filled, and it is asked
# again at the next lookup, so a table taken too early can never stand for
# the process. Reentrant: building the table reads the answer under the same lock
_cache_lock = threading.RLock()
_answer: Optional[Mapping[str, Any]] = None
_built: Optional[CredentialTypes] = None


def _ask_engine() -> Mapping[str, Any]:
    """
    Ask the engine for its credential types: the one place that does.

    Returns:
        ``rocketlib.getCredentialTypes([])`` as plain dicts; ``{}`` in a
        process with no engine (the egress package run on its own).
    """
    # Imported here: the egress package stands alone, and rocketlib's binding
    # exists only inside the engine's process
    try:
        from rocketlib import IJson, getCredentialTypes
    except ImportError:
        return {}
    return IJson.toDict(getCredentialTypes([]))


def load_credential_types() -> Mapping[str, Any]:
    """
    The credential types the engine declares, ``{type: resolved type}``, asked for once per process.

    The engine parses ``services.credentials.json`` and the types the
    registered nodes declare for themselves (``rocketlib.getCredentialTypes``).
    A call's custom services are not asked for: the proxy serves the types
    every caller sees. Kept beside the table, so a caller that reads a type
    as the engine resolved it (each node's scope rule at every start,
    validation and requirements read) costs a lookup, not an engine call.
    An empty answer is not kept: the engine is asked again next time.

    Returns:
        The resolved types by name, shared by every caller: a read-only
        mapping whose types are read, never changed. Empty in a process
        with no engine, so every credential fails closed there.
    """
    global _answer
    with _cache_lock:
        if _answer is not None:
            return _answer
        answer = MappingProxyType(dict(_ask_engine()))
        if answer:
            _answer = answer
        return answer


def _engine_table() -> CredentialTypes:
    """
    The table built from the engine's answer: once, from the first answer that holds a type.

    Returns:
        The table; built afresh (and not kept) while the engine answers none.
    """
    global _built
    with _cache_lock:
        if _built is not None:
            return _built
        answer = load_credential_types()
        table = CredentialTypes.from_mapping(answer)
        if answer:
            _built = table
        return table


class _EngineTypes(CredentialTypes):
    """
    The engine's table as :func:`credential_types` hands it out: one object for the process, read at each lookup.

    A holder built as the server starts (the egress proxy, its relays and its
    account store) keeps this object, never a copy of the table, so it serves
    what the engine declares however early it was built: each lookup reads
    the table :func:`_engine_table` holds, built once from the first answer
    that holds a type.
    """

    def __init__(self) -> None:
        """Hold no types of its own: every lookup reads the engine's table."""
        super().__init__()

    def get(self, name: str) -> Optional[CredentialType]:
        """
        The type of that name in the engine's table, or None when it is unknown or cannot be served.

        Args:
            name: The type's name.

        Returns:
            The type, or None.
        """
        return _engine_table().get(name)

    def refusal(self, name: str) -> Optional[str]:
        """
        Why the engine's table leaves a declared type out, or None.

        Args:
            name: The type's name.

        Returns:
            The reason.
        """
        return _engine_table().refusal(name)

    def __contains__(self, name: object) -> bool:
        """Whether the engine's table serves the type."""
        return name in _engine_table()

    def __iter__(self) -> Iterator[CredentialType]:
        """The engine's types, in the order they were declared."""
        return iter(_engine_table())


#: The one table object every holder keeps.
_ENGINE_TYPES = _EngineTypes()


def credential_types() -> CredentialTypes:
    """
    The engine's credential types: one object for the process, built once from :func:`load_credential_types`.

    Returns:
        The table: the same object for the life of the process, which reads
        the engine's types at each lookup until they hold one, and keeps
        them from then on.
    """
    return _ENGINE_TYPES


def forget_credential_types() -> None:
    """Drop the engine's answer and the table built from it, so the next lookup asks the engine again."""
    global _answer, _built
    with _cache_lock:
        _answer = None
        _built = None
