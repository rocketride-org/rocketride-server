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
Credential types: what a connection of each type is, and how the proxy uses one (plan Appendix M.3.3).

The engine is the only parser of the types' file
(``nodes/src/nodes/core/services.credentials.json``) and of a type a node
declares for itself. It hands the proxy ``{type: resolved type}``
(``rocketlib.getCredentialTypes``), which :func:`load_credential_types`
asks for and keeps from its first answer that holds a type (the engine
reads its services once, as it starts). This module checks each type again
for what the proxy relies on (RE2 compiles every rule, the engine checks
their shape only) and builds the proxy's table from it once:
:func:`credential_types`, one object every holder keeps. A type
the proxy cannot serve (a signer or an OAuth flow it does not run yet, a rule
RE2 refuses) is kept out of the table with its reason, so a node that names
it is refused with that reason.

A resolved type holds, as the engine hands it over:

- ``type``: its name. ``label`` and ``description``: text for people.
- ``properties``: the connection's fields, expanded as in a resolved schema
  (``name``, ``path``, ``type``, ``secret`` ...), in declaration order. A
  field at ``scopes`` (``<type>.scopes``, an array of text items) makes the
  type one with scopes: what a connection allows (empty allows nothing).
- ``origin``: a fixed ``https://host[:port]`` URL, or exactly ``$field``: the
  connection's field holding it. The node never chooses it.
- ``auth``: where the credential goes, a list of placements. ``header``
  (``name``, ``value``), ``query`` (``name``, ``value``), ``url`` (``value``, a
  path prefix such as ``/bot$token``), ``frame`` (``pointer``, ``value``,
  ``when``: a WebSocket frame, Discord's IDENTIFY) and ``sign`` (``sign``, a
  named signer, and ``values``). A value such as ``"Bearer $apikey"`` names a
  connection's field by its short name after each ``$``, secret or not;
  there is no escape. A ``header`` or ``query`` placement may say
  ``"optional": true``: when a field it names is missing or empty, the whole
  placement is left out (a keyless local server's), never written half. It
  may name only fields the type does not require.
- ``allow`` and ``deny``: rules over the requests the proxy sends on
  (:mod:`ai.egress.rules`).
- ``bodyTargets``: for a type with scopes, the requests whose JSON body names
  a target, and the paths it is named at (``url``, ``method``, ``paths``):
  each value there must be one of the grant's targets (:mod:`ai.egress.rules`).
- ``objectPaths``: for an HTTP type with scopes, the paths where its provider
  takes an object's name as data after a scope (``/{scope}/{object*}``,
  ``/storage/v1/b/{scope}/o/{object}``): the scope is judged strictly and
  the name forwarded untouched (``rules.object_path_verdict``, R261).
- ``scopePatterns``: ``true`` on a type with ``objectPaths`` whose scopes are
  names that never hold ``*``, ``?``, ``[`` or ``]`` (buckets, containers): a
  connection's or a node's target may then be a pattern (``logs-*``, ``*``,
  ``[ab]*``), standing in ``$scopes`` for every name it names
  (``rules.scope_pattern_regex``). On any other type a target is a name,
  whatever it holds.
- ``scopeListing``: on a type with ``scopePatterns``, the account listing
  the relay lets through for a grant holding a pattern, its answer filtered
  to what the patterns name (``listing.LISTINGS``: ``s3-list-buckets``,
  ``azure-list-containers``).
- ``tls``: ``{"ca": "$field", "verify": "$field"}``, the store's own TLS
  (O7): a plain field holding a CA its certificate is checked against (beside
  the usual roots), and, on a type whose requests are signed only, a plain
  boolean field that turns the check off (the key never travels, only a
  signature; any other type would hand its secret to whoever answers).
- ``customOrigin``: ``"$field"``, an optional plain field where a connection
  may name its own origin (a self-hosted or private endpoint, an emulator):
  filled, it is where the connection's requests go in place of the type's
  origin, region or host template, under the same destination check and TLS
  rules as any connection's origin.
- ``defaultPort``: a port from 1 to 65535 for every scheme (Qdrant's 6333),
  or an object of them by scheme (Milvus's ``{"http": 19530}``), on a type
  whose origin is a connection's field (``"$url"``) only: a connection URL
  that names no port goes to its scheme's port there, on the HTTP and gRPC
  relays alike; a scheme it does not name keeps its 443 or 80. Not on a
  frame or login type.
- ``originList``: a whole number from 2 to 8, on an HTTP type whose origin
  is a connection's field (``"$url"``) only: that field may then hold up to
  that many origins, comma-separated, each read and checked as a single one
  is (:func:`connection_origins`). The HTTP relay sends a request to the
  connection's current origin and moves to the next only when nothing went
  out (``http_relay.CurrentOrigins``): python-arango's coordinator
  failover. Not on a frame, gRPC, login or ``customOrigin`` type, nor one
  with a fixed origin, regions or a host template.
- ``usage``: the named parser reading the provider's token counts;
  ``includeUsage``: whether the relay asks a stream to report them.
- ``clientBase``: the path a client's base URL ends with (``/v1``), so the
  value a node's config carries is a URL its SDK uses as it is.
- ``authorize``, ``token``, ``refresh``: the named OAuth flows. A ``token``
  flow's fields are the type's, and those it reads as secrets (a client
  secret, a key file) are declared ``secret: true``.
- ``regions``: in place of ``origin``, the places a connection may pick its
  provider's API at, 1 to 16 of ``{id, label, origin}``: ``id`` a built-in's
  name (lowercase letters, digits, ``_`` or ``-``), unique among them;
  ``label`` text for people; ``origin`` a fixed origin as above with an
  optional base path (``https://qianfan.baidubce.com/v2``) holding no ``?``,
  ``#``, ``$`` or space. The first is the default, the type's origin before
  it had regions, so a connection that names none keeps its endpoint. The
  engine adds the field the connection picks with, ``region`` (a string enum
  of the ids, by label, defaulting to the first); a type with regions
  declares no ``region`` of its own, and no frame placement (a frame's socket
  opens at a fixed origin). A type that signs has no base path in any region
  (its signer refuses a pathed endpoint). ``clientBase`` is the part every
  region shares.
- A host template: ``origin`` as ``https://$field.<suffix>``, the
  connection's field (one field at the type's top level, a plain string,
  never secret) as the host's leftmost labels
  and a fixed suffix of at least two lowercase DNS labels (Pipedrive's
  ``https://$company.pipedrive.com``). https only, no port, path, query or
  user information, and no regions, sign or frame placement beside it.
  ``hostLabels`` (1 to 4, default 1, only beside a template) is how many
  labels the field may hold. The suffix is always appended, so no value
  leaves the provider's domain; an empty field takes its declared default.
- ``connect``: the hosts a labelled CONNECT tunnel (open egress,
  :mod:`ai.egress.connect`) for a connection of this type may reach, and no
  other (R295): 1 to 16 host patterns, each a host name of two or more
  lowercase DNS labels (``files.1drv.com``), one with a leading dot for it and
  every name under it (``.files.1drv.com``), or one ``$field`` leading the
  first label, then optional literal text in that label and a suffix of two or
  more labels (``$tenant.sharepoint.com``, ``$tenant-my.sharepoint.com``). The
  field is one of the type's plain fields; at tunnel time its value must be one
  DNS label, or the pattern matches nothing (:meth:`ConnectHost.matches`). A
  provider's second host its node reaches with no key (SharePoint's
  pre-authenticated download and upload URLs) is reached so, bound to the
  connection's own tenant.
- ``hostPattern``: the hosts a request may name in ``x-rr-host``
  (:data:`~ai.egress.label.HOST_HEADER`, HTTP header or gRPC metadata) to be
  sent there in place of the type's origin: 1 to 4 patterns of two or more
  lowercase DNS labels, the last two literal, each before them a label or
  ``*``, a wildcard for exactly one DNS label (never a dot, never empty):
  Pinecone's per-index data plane, ``*.svc.*.pinecone.io`` and
  ``*.svc.private.*.pinecone.io``, beside its fixed control plane. A request
  that names none goes to the type's origin. The named host is IDNA-encoded
  once, lowercased, then matched label by label (:func:`pattern_host`); it is
  reached at ``https://<host>`` on 443 only, its certificate verified against
  the usual roots (never a connection's own CA or verify switch), under the
  destination check every host is under, with the type's own rules and
  placements. On either relay; not on a frame or login type, nor beside a
  ``customOrigin`` or an ``originList``. A plain-http emulator on localhost
  (Pinecone Local) has no route: a named host is reached over TLS on 443
  only, and a type with a ``hostPattern`` takes no ``customOrigin`` to point
  its connections anywhere else.
- ``grpcOrigin``: on an HTTP type whose origin is a connection's field
  (``"$url"``), its second address, where the gRPC relay sends the type's
  gRPC calls (Weaviate's v4 client: REST at its URL, gRPC beside it), the
  type's one credential written there as metadata. Then ``grpcServices``
  (required) and ``grpcMetadata`` are taken as a gRPC type takes them, and
  the type takes header placements only. The value is
  ``{"field": "$grpcUrl", "derive": [rules]}``: ``field`` an optional plain
  field holding a gRPC URL (``grpc``, ``grpcs``, ``http`` or ``https``, a
  host and an optional port; :func:`check_grpc_url`), which wins when
  filled; ``derive`` 1 to 4 rules giving the address from the REST origin
  when it is empty (:func:`derived_grpc_origin`), the first that applies
  taken. A rule is ``{"hostSuffixes": [".weaviate.cloud"], "hostPrefix":
  "grpc-", "port": 443, "tls": true}``: ``hostSuffixes`` (1 to 8, each a dot
  and two or more DNS labels) the REST host must end with; ``hostPrefix``
  (text put before the host) or ``hostInsert`` (one DNS label put after its
  first label), one at most and only beside ``hostSuffixes``; ``port``
  (required); ``tls`` (true for https, false for cleartext, absent for the
  REST origin's own). Every rule but the last names ``hostSuffixes`` and the
  last names none: the fallback, so every connection has an address. The
  address meets the destination check and TLS rules as any origin does. Not
  on a gRPC, frame or login type, nor beside a ``customOrigin``, an
  ``originList``, a ``hostPattern`` (for now) or ``bodyTargets`` (a gRPC
  call's protobuf body is judged by none).

A login type (plan §18 R75) is one with a ``protocol``: the database wire
protocol its connections speak (``postgres``, ``mysql``, ``mariadb``,
``redis``; a redis type's TLS is its boolean ``tls`` field, never an
``sslmode``, and its targets are db indexes, ``"0"``, ``"1"`` ...). The
login lane (:mod:`ai.egress.login`) serves it, not the HTTP relays: a node's
own driver logs in to the proxy, which logs in to the database and relays the
bytes. It reads no request, so it takes none of the HTTP members above
(``allow``, ``deny``, ``bodyTargets``, ``usage``, ``includeUsage``,
``clientBase``, ``authorize``, ``token``, ``refresh``), nor regions or a
host template (the login lane resolves its origin itself), and holds instead:

- ``origin``: ``{"host": V, "port": V}``, each one ``$field`` or a literal
  (a host name or an IPv6 address, in ASCII, with no scheme or port; a port
  from 1 to 65535).
- ``auth``: one ``login`` placement, ``{"type": "login", "user": V,
  "password": "$field"}``; the user may be a literal name, the password never,
  and the password's field is one with ``"secret": true``.
- ``tiers`` (optional): ``{"read": {"user": "$field", "password": "$field"}}``,
  the read-only user a connection that allows ``read`` and not ``write``
  logs in as; its password's field is a secret one too.
- A ``scopes`` field, required: a connection lists there ``read`` and/or
  ``write`` (its tiers) and the databases it may log in to (its targets).
- ``transport``: ``http`` (the default) or ``grpc``. A ``grpc`` type is served
  by the gRPC relay (:mod:`ai.egress.grpc_relay`), takes header placements
  only (written as gRPC metadata) and lists ``grpcServices``, the gRPC
  services whose streams it serves: the relay picks a stream's type by the
  service its ``:path`` names, so no service may be claimed by two types.
- ``unprefixed``: also served by the HTTP listener at a path with no
  ``/h/<type>/`` prefix, hook headers only (an SDK that cannot add one);
  header placements only.
- A header placement's ``encoding``: ``base64`` writes the rendered value's
  UTF-8 bytes in base64 (Milvus's ``authorization``).
- A header placement's ``basic``: ``{"user": "$field", "password": "$field"}``
  in place of ``value`` (and of ``encoding``): it writes ``Basic `` and the
  base64 of ``user:password`` encoded Latin-1, exactly as requests'
  ``HTTPBasicAuth`` writes it. The password's field is a secret one and may
  be empty; a user never holds ``:``. Optional, it is left out when the
  user's field is empty (an empty password does not leave it out).
- ``oneOf``: two or more groups of the type's fields, no field in two
  (``[["user"], ["token"]]``): a connection holds exactly one group, every
  field of it non-empty (checked as it is saved and as its grant is built).
  Two header placements may write the same header only when both are
  optional and each reads every field of a different group, so no
  connection ever writes both (ArangoDB's Basic user or its JWT).
- ``checks``: ``{"<secret field>": "<check>"}``, one or more of the type's
  secret fields, each naming a check of :data:`SECRET_CHECKS` made of its
  value when a connection is saved (``ai.egress.secret_checks``): a secret
  the node's client checked when it started (ArangoDB's token, judged as
  python-arango judged it) is checked there instead, since a converted
  node never holds it. Any type may declare one, a login type too.
"""

from __future__ import annotations

import base64
import ipaddress
import re
import ssl
import threading
from dataclasses import dataclass, field, replace
from itertools import combinations
from types import MappingProxyType
from typing import Any, Callable, Dict, FrozenSet, Iterable, Iterator, List, Mapping, Optional, Set, Tuple
from urllib.parse import urlsplit

from .rules import (
    SCOPES,
    BodyTarget,
    ObjectPath,
    RuleError,
    RuleSet,
    is_scope_pattern,
    parse_body_targets,
    parse_object_paths,
    parse_rules,
    scope_pattern_problem,
)
from .flows import FLOWS, TokenFlow
from .listing import LISTINGS
from .signers import SIGNERS, Signer
from .usage import USAGE_KINDS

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
        'originList',
        'timeouts',
        # The groups of fields a connection holds exactly one of
        'oneOf',
        # The hosts a labelled CONNECT tunnel for a connection of the type may reach (R295)
        'connect',
        # The named checks made of a secret field's value when a connection is saved
        'checks',
        # The hosts a request may name in x-rr-host, in place of the type's origin
        'hostPattern',
        # An HTTP type's second address, where its gRPC calls go
        'grpcOrigin',
    }
)

#: The checks a type's ``checks`` may name, each made of one secret field's value when a
#: connection is saved (``ai.egress.secret_checks`` holds what each does). The engine's
#: SecretChecks (services.cpp) is the same list: a change to one is a change to both.
SECRET_CHECKS: FrozenSet[str] = frozenset({'arangodb-jwt'})

_CHECKS_FORM = 'has a "checks" that is not an object of its secret fields, each naming a check'

#: The methods a type's HTTP test may send.
TEST_METHODS = frozenset({'GET', 'HEAD', 'POST', 'PUT'})

#: The members of a type's HTTP test, and of its gRPC test.
TEST_HTTP_KEYS = frozenset({'method', 'path', 'headers', 'body', 'expect'})
TEST_GRPC_KEYS = frozenset({'grpc', 'request', 'statusField'})

#: Where a scoped type's test names the target it is run for: one whole path segment.
TEST_SCOPE = '$scope'

#: The target a type's test is judged with against its own rules at load.
TEST_SAMPLE_SCOPE = 'rr-test-scope'

#: The unlike targets a scoped test is judged for at load: a refusal one of them escapes
#: depends on the target, and is left to the live relay (:func:`_judge_test`).
TEST_SAMPLE_SCOPES = (TEST_SAMPLE_SCOPE, 'a', 'z9', 'Sample.Target_0')

#: The one target granted when a scoped test for :data:`TEST_SAMPLE_SCOPE` is judged with
#: another target granted in its place (R374): the type's rules must refuse that request.
TEST_OTHER_SCOPE = 'rr-other-scope'

#: A gRPC test's method: ``/package.Service/Method``.
_GRPC_METHOD = re.compile(r'^/[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+/[A-Za-z_][A-Za-z0-9_]*$')

#: Why a type's test is not a form the proxy can send, by case: the words the
#: engine's parser (``services.cpp`` ``checkTypeTest``) writes too, each
#: refusal "<member>: <reason>", and the shared case table
#: ``testdata/contracts/type_test_cases.json`` pins for both parsers.
TEST_REASONS: Dict[str, str] = {
    'object': 'is not an object',
    'http_member': 'holds the member "{member}", which an HTTP test does not take',
    'grpc_member': 'holds the member "{member}", which a gRPC test does not take',
    'method': 'has a method that is not GET, HEAD, POST or PUT',
    'path': 'has a path that is not printable ASCII starting with "/", with no space or "#"',
    'scope': 'names $scope other than as one whole segment of its path (never in its query), or another $',
    'headers': 'has headers that are not an object of HTTP token names and fixed printable text with no $',
    'body': 'has a body that is not {contentType, text} or {contentType, base64}',
    'body_content_type': 'has a body whose contentType is not fixed printable text with no $',
    'body_one_of': 'has a body that holds neither or both of text and base64',
    'body_text': 'has a body whose text is not text',
    'body_base64': 'has a body whose base64 is not base64 text',
    'expect': 'has an expect that is not a list of HTTP statuses',
    'grpc_method': 'names no gRPC method /package.Service/Method',
    'grpc_request': 'has a request that is not base64 text',
    'grpc_status_field': 'has a statusField that is not true or false',
}

#: The characters of an HTTP token (RFC 9110 tchar): a test header's name.
_TOKEN_CHARS = frozenset("!#$%&'*+-.^_`|~0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")

#: The field the engine adds to a type with regions: the connection's choice among them.
REGION_FIELD = 'region'

#: The most regions a type offers, and the most labels a host template's field holds.
MAX_REGIONS = 16
MAX_HOST_LABELS = 4

#: The longest host name (RFC 1035): a template's labels and its suffix together.
MAX_HOST = 253

#: How a type's requests reach the proxy: ``http`` (the HTTP and WebSocket
#: relays, the default) or ``grpc`` (the gRPC relay, HTTP/2 end to end).
TRANSPORTS = ('http', 'grpc')

#: How a header placement's value is written: as rendered (none), or the
#: rendered text's UTF-8 bytes in base64 (Milvus's ``authorization``).
ENCODINGS = ('base64',)

#: Why a header placement's ``basic``, or a type's ``oneOf``, is not one the proxy can write:
#: the words the engine's parser (services.cpp: checkAuth, checkOneOf, checkSharedHeaders)
#: writes too.
_BASIC_FORM = 'has a "basic" that is not {"user": "$field", "password": "$field"}'
_BASIC_BESIDE = 'has a "basic" beside a "value" or an "encoding": a basic placement writes its value itself'
_BASIC_HEADER_ONLY = 'has a "basic", which only a header placement takes'
_ONE_OF_FORM = 'has a "oneOf" that is not a list of two or more groups of its fields, no field in two'
_SHARED_HEADER = (
    'has two auth entries that write the header "{name}": two may share a header only when both '
    'are optional and each reads every field of a different "oneOf" group'
)

#: Why a connection's Basic user or password cannot be written (requests' ``_basic_auth_str``
#: encodes both Latin-1, and the first ":" ends the user), naming the field, never its value.
_BASIC_COLON = '{field} holds a ":", which the user of a Basic credential cannot hold'
_BASIC_LATIN1 = '{field} holds a character outside Latin-1, which a Basic credential cannot carry'

#: A gRPC service's full name, as ``:path`` carries it: dotted identifiers
#: (``milvus.proto.milvus.MilvusService``).
_GRPC_SERVICE = re.compile(r'[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*')

#: The longest gRPC service name taken, as the engine takes it.
_GRPC_SERVICE_MAX = 256

#: Metadata a gRPC type may never let through from the engine: credential-shaped names.
_CREDENTIAL_METADATA = frozenset({'authorization', 'x-api-key', 'api-key', 'proxy-authorization', 'cookie'})

#: The keys each kind of placement holds.
PLACEMENT_KEYS: Mapping[str, FrozenSet[str]] = {
    'header': frozenset({'type', 'name', 'value', 'optional', 'encoding', 'basic'}),
    'query': frozenset({'type', 'name', 'value', 'optional'}),
    'url': frozenset({'type', 'value'}),
    'frame': frozenset({'type', 'pointer', 'when', 'value'}),
    'sign': frozenset({'type', 'sign', 'values'}),
}

#: The usage parser that may ask a stream for its usage
#: (``stream_options.include_usage``, ``includeUsage``): OpenAI-compatible
#: streams only, the one the relay knows how to ask.
INCLUDE_USAGE_PARSER = 'openai'

#: The OAuth flows the proxy runs (``authorize``, ``token``, ``refresh``):
#: none yet (plan §15, E3), so a type that names one is refused, saying which.
OAUTH_FLOWS: FrozenSet[str] = frozenset()


#: The login protocols the proxy has a terminator for (:mod:`ai.egress.login`).
LOGIN_PROTOCOLS: FrozenSet[str] = frozenset({'postgres', 'mysql', 'mariadb', 'redis'})

#: Each login protocol's whole-login bound, in seconds: the terminators' ``LOGIN_TIMEOUT``
#: (:mod:`ai.egress.login`), read from here, and the engine's (services.cpp,
#: checkTimeouts) written beside it. Each address a login dials gets the less of its
#: connect timeout and what is left of this, so a type's connect at or past it would let
#: one dead address use the whole login and no other host be tried (:func:`_timeouts`
#: refuses one). Postgres has 120: two of its type's 60-second addresses (a dead first
#: host, then a second), where libpq and psycopg set no whole-login limit at all.
#: MariaDB's drivers speak the MySQL terminator's protocol, and so share its bound. Redis
#: has MySQL's 30: one node (redis-py sets no whole-login limit either).
LOGIN_BUDGETS: Dict[str, float] = {'postgres': 120.0, 'mysql': 30.0, 'mariadb': 30.0, 'redis': 30.0}

#: The login protocols the engine knows of that the proxy has no terminator
#: for yet (plan §18 R75), so a type that speaks one is refused, saying which.
UNBUILT_PROTOCOLS: FrozenSet[str] = frozenset({'clickhouse', 'bolt', 'mongo', 'iggy'})

#: A redis type's TLS: the plain boolean field of this name (rediss), which the
#: login lane reads as on or off (``login.lane.redis_sslmode``). A redis type
#: takes no ``sslmode`` field, which the lane would never read.
REDIS_TLS_FIELD = 'tls'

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
        'originList',
        'oneOf',
        'connect',
        'hostPattern',
        'grpcOrigin',
    }
)

#: What a login origin's literal host may not hold, besides a space or a
#: control character: a scheme's "/", a path, a query, a fragment, user
#: information, a backslash, or a "$" (which only a whole "$field" holds).
_BAD_HOST = frozenset('$/?#@\\')

#: Headers a placement may never write: the request's own framing, and the proxy's.
_RESERVED_HEADERS = frozenset(
    {
        'host',
        'connection',
        'content-length',
        'transfer-encoding',
        'upgrade',
        'te',
        'trailer',
        'keep-alive',
        'proxy-authorization',
        'proxy-connection',
        'x-rr-credential',
        'x-rr-engine',
        # The host a request names for a type with a hostPattern: the proxy's to read, never sent on
        'x-rr-host',
    }
)

#: A header's and a query parameter's name, as the engine allows them.
_HEADER_NAME = re.compile(r'[A-Za-z0-9._-]{1,128}')
_QUERY_NAME = re.compile(r'[A-Za-z0-9._~-]{1,128}')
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

#: One DNS label: what a ``connect`` pattern's field must hold at tunnel time, and that value and the
#: pattern's literal text after it together.
_ONE_LABEL = re.compile(_DNS_LABEL)

#: A ``connect`` pattern (R295): a leading dot, or one ``$field`` leading the first label and literal
#: text after it in that label (``-`` first, a letter or digit last); then two or more DNS labels.
_CONNECT_PATTERN = re.compile(
    r'(?:(\.)|\$(' + FIELD_NAME + r')((?:-[a-z0-9-]*[a-z0-9])?)\.)?(' + _DNS_LABEL + r'(?:\.' + _DNS_LABEL + r')+)'
)

#: The most host patterns a type's ``connect`` lists.
MAX_CONNECT_HOSTS = 16

#: Why a type's ``connect`` is not one the proxy can judge a tunnel by: the words the engine's parser
#: (services.cpp, checkConnect and resolveCredentialType) writes too.
_CONNECT_FORM = f'has a "connect" that is not a list of 1 to {MAX_CONNECT_HOSTS} host patterns'
_CONNECT_ENTRY = (
    'has a "connect" entry {index} that is not a host pattern: a host name of two or more lowercase '
    'DNS labels ("files.1drv.com"), one with a leading dot for it and every name under it '
    '(".files.1drv.com"), or one $field leading its first label ("$tenant.sharepoint.com", '
    '"$tenant-my.sharepoint.com"), with no scheme, port, path or "*"'
)
_CONNECT_SECRET = 'has a "connect" that reads ${field}, a field with "secret": true - a host is read from a plain field'

#: A ``hostPattern`` entry: two or more lowercase DNS labels, the last two literal, each before them
#: a label or ``*`` (one wildcard label); no leading dot, no ``$``.
_HOST_PATTERN = re.compile(r'(?:(?:\*|' + _DNS_LABEL + r')\.)*' + _DNS_LABEL + r'\.' + _DNS_LABEL)

#: What a ``hostPattern`` wildcard matches: exactly one DNS label, never a dot and never empty.
_WILD_LABEL = re.compile(r'[a-z0-9-]{1,63}')

#: The most host patterns a type's ``hostPattern`` lists.
MAX_HOST_PATTERNS = 4

#: Why a type's ``hostPattern`` is not one the proxy can judge a request's host by: the words the
#: engine's parser (services.cpp, checkHostPattern) writes too.
_HOST_PATTERN_FORM = f'has a "hostPattern" that is not a list of 1 to {MAX_HOST_PATTERNS} host patterns'
_HOST_PATTERN_ENTRY = (
    'has a "hostPattern" entry {index} that is not a host pattern: two or more lowercase DNS labels, '
    'the last two literal and each before them a label or "*" for exactly one label '
    '("*.svc.*.pinecone.io"), with no scheme, port, path, leading dot or "$"'
)
_HOST_PATTERN_FRAME = 'takes its credential in a frame, so it has no "hostPattern"'
_HOST_PATTERN_BESIDE = 'has both "hostPattern" and "{other}": a connection names where its requests go one way only'

#: The most derive rules a ``grpcOrigin`` holds, and the most suffixes one rule names.
MAX_GRPC_DERIVE = 4
MAX_HOST_SUFFIXES = 8

#: A derive rule's ``hostSuffixes`` entry (a dot, then two or more DNS labels), and its ``hostPrefix``.
_HOST_SUFFIX = re.compile(r'\.' + _DNS_LABEL + r'(?:\.' + _DNS_LABEL + r')+')
_HOST_PREFIX = re.compile(r'[a-z0-9][a-z0-9-]{0,31}')

#: The members a derive rule may hold.
GRPC_DERIVE_KEYS = frozenset({'hostSuffixes', 'hostPrefix', 'hostInsert', 'port', 'tls'})

#: Why a type's ``grpcOrigin`` is not one the proxy can send gRPC by: the words the engine's parser
#: (services.cpp, checkGrpcOrigin and resolveCredentialType) writes too.
_GRPC_ORIGIN_FORM = 'has a "grpcOrigin" that is not {"field": "$field", "derive": [rules]}'
_GRPC_ORIGIN_DERIVE = (
    f'has a "grpcOrigin" whose "derive" is not a list of 1 to {MAX_GRPC_DERIVE} rules, each naming '
    '"hostSuffixes" but the last, which names none'
)
_GRPC_ORIGIN_RULE = (
    'has a "grpcOrigin" derive rule {index} that is not {{"hostSuffixes": [".domain.tld"], '
    '"hostPrefix": "text" or "hostInsert": "label", "port": 1 to 65535, "tls": true or false}}, '
    'its port required and a prefix or an insert only beside its suffixes'
)
_GRPC_ORIGIN_GRPC = 'has the transport grpc, which has no "grpcOrigin": an HTTP type names its gRPC address so'
_GRPC_ORIGIN_FRAME = 'takes its credential in a frame, so it has no "grpcOrigin"'
_GRPC_ORIGIN_HEADERS = 'has a "grpcOrigin", so it takes its credential in headers only (written as gRPC metadata)'
_GRPC_ORIGIN_NOT_FIELD = 'has a "grpcOrigin", which only a type whose origin is a connection\'s field ("$field") takes'
_GRPC_ORIGIN_BESIDE = 'has both "grpcOrigin" and "{other}": a connection names where its requests go one way only'
_GRPC_ORIGIN_BODY = 'has both "grpcOrigin" and "bodyTargets": a gRPC call\'s protobuf body is judged by no body target'
_GRPC_ORIGIN_SERVICES = 'has a "grpcOrigin" but no "grpcServices": it serves its gRPC address for the services it lists'
_GRPC_ORIGIN_SECRET = 'has a "grpcOrigin" that reads ${field}, a field with "secret": true - an origin is a plain field'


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


#: The scheme a Basic credential's header value starts with (RFC 7617), compared without case.
_BASIC_SCHEME = 'basic '


@dataclass(frozen=True)
class BasicAuth:
    """
    A header placement's ``basic``: the user and password it writes as ``Basic base64(user ":" password)``.

    Written as requests' ``_basic_auth_str`` writes it (python-arango's
    ``HTTPBasicAuth``): each encoded Latin-1, joined by ``:``, in base64.

    Attributes:
        user: The user: one ``$field``.
        password: The password: one ``$field``, a secret one; empty or missing is an empty password.
    """

    user: Template
    password: Template

    @property
    def names(self) -> Tuple[str, str]:
        """The user's field and the password's, by short name."""
        return self.user.names[0], self.password.names[0]

    def check(self, value_of: Callable[[str], Optional[str]]) -> None:
        """
        Refuse a user or password that cannot be written: a user holding ``:``, either outside Latin-1.

        Args:
            value_of: A field's value by short name, or None when the connection has none.

        Raises:
            ConnectionFieldError: Naming the field, never its value.
        """
        user_field, password_field = self.names
        for name in (user_field, password_field):
            value = value_of(name)
            if not isinstance(value, str):
                continue
            # The first ":" ends the user (RFC 7617): a user holding one would be read as another
            if name == user_field and ':' in value:
                raise ConnectionFieldError(name, _BASIC_COLON.format(field=name))
            try:
                value.encode('latin-1')
            except UnicodeEncodeError:
                raise ConnectionFieldError(name, _BASIC_LATIN1.format(field=name)) from None

    def render(self, value_of: Callable[[str], Optional[str]]) -> str:
        """
        The header's value: ``Basic `` and the base64 of ``user:password``, each encoded Latin-1.

        Args:
            value_of: A field's value by short name, or None when the connection has none.

        Returns:
            The value, ASCII.

        Raises:
            FieldMissing: The connection holds no user (or an empty one); an
                empty or missing password is written empty, as requests writes it.
            ConnectionFieldError: A user or password that cannot be written (:meth:`check`).
        """
        user_field, password_field = self.names
        user = value_of(user_field)
        if not user:
            raise FieldMissing(user_field)
        self.check(value_of)
        password = value_of(password_field) or ''
        joined = user.encode('latin-1') + b':' + password.encode('latin-1')
        return 'Basic ' + base64.b64encode(joined).decode('ascii')

    def label_in(self, text: Optional[str]) -> Optional[str]:
        """
        The label a client with no hook sent as the user: ``Basic base64(<label>:)``.

        Args:
            text: What the request carries in the placement's header.

        Returns:
            The user's part, stripped, of strict base64 of Latin-1 text after
            ``Basic `` (any case), split at its first ``:``; None for anything
            else: another scheme, base64 that is not, no ``:``, an empty user.
        """
        if text is None:
            return None
        text = text.strip()
        if text[: len(_BASIC_SCHEME)].lower() != _BASIC_SCHEME:
            return None
        try:
            decoded = base64.b64decode(text[len(_BASIC_SCHEME) :].strip(), validate=True).decode('latin-1')
        except ValueError:
            return None
        user, sep, _password = decoded.partition(':')
        if not sep:
            return None
        return user.strip() or None


@dataclass(frozen=True)
class Placement:
    """
    One place a type's credential goes.

    Attributes:
        kind: ``header``, ``query``, ``url``, ``frame`` or ``sign``.
        value: What is written there; None for ``sign``, which writes its signature.
        name: The header's or the query parameter's name.
        pointer: For ``frame``, the JSON pointer (RFC 6901) of the value in the frame.
        when: For ``frame``, the frames it goes into: pairs of a JSON pointer
            and the values it may hold (Discord: ``(('/op', (2, 6)),)``).
        signer: For ``sign``, the signer (:mod:`ai.egress.signers`).
        values: For ``sign``, what it signs with: pairs of the signer's value
            name and its template over the connection's fields.
        optional: For ``header`` and ``query``, whether the placement is
            left out whole when a field its value names is missing or
            empty (:meth:`left_out`), rather than refused.
        encoding: For ``header``, how the rendered value is written: ``''``
            as it is, ``base64`` as its UTF-8 bytes in base64 (applied after
            the :meth:`left_out` skip, so a left-out value is never encoded).
        basic: For ``header``, the user and password it writes as a Basic
            credential in place of a value; None for a placement with a value.
        shared: For ``header``, another placement writes the same header
            (each optional, a ``oneOf`` keeping them apart): a client's
            label is read from the slot only when its literal text is there
            (:meth:`slot_text`).
    """

    kind: str
    value: Optional[Template] = None
    name: str = ''
    pointer: str = ''
    when: Tuple[Tuple[str, Tuple[Any, ...]], ...] = ()
    signer: Optional[Signer] = None
    values: Tuple[Tuple[str, Template], ...] = ()
    optional: bool = False
    encoding: str = ''
    basic: Optional[BasicAuth] = None
    shared: bool = False

    @property
    def reads(self) -> Tuple[str, ...]:
        """The fields what it writes reads, by short name: its value's, or its Basic user's and password's."""
        if self.basic is not None:
            return self.basic.names
        return self.value.names if self.value is not None else ()

    @property
    def gate(self) -> FrozenSet[str]:
        """The fields an optional one is left out when one of is empty: its value's, or its Basic user alone."""
        if self.basic is not None:
            return frozenset(self.basic.names[:1])
        return frozenset(self.value.names) if self.value is not None else frozenset()

    def left_out(self, value_of: Callable[[str], Optional[str]]) -> bool:
        """
        Whether an optional placement is left out for a connection: a field its value names is missing or empty.

        A Basic one is left out when its user is: an empty password is a password.

        Args:
            value_of: A field's value by short name, or None when the connection has none.

        Returns:
            True for an optional placement naming a field the connection
            holds no text in, so nothing of it is written (never a bare
            ``Bearer``); False for every other, which is written, or refused
            for a missing field.
        """
        gate = self.gate
        return self.optional and bool(gate) and not all(value_of(name) for name in gate)

    def write(self, value_of: Callable[[str], Optional[str]]) -> str:
        """
        A header placement's value as the slot carries it, with the connection's fields written in.

        Args:
            value_of: A field's value by short name, or None when the connection has none.

        Returns:
            The Basic credential (:meth:`BasicAuth.render`), or the rendered value as :meth:`encode` writes it.

        Raises:
            FieldMissing: A field the connection does not hold.
            ConnectionFieldError: A Basic user or password that cannot be written.
        """
        if self.basic is not None:
            return self.basic.render(value_of)
        return self.encode(self.value.render(value_of))

    def encode(self, text: str) -> str:
        """
        A rendered value as the slot carries it.

        Args:
            text: The value with its fields written in.

        Returns:
            The text itself, or its UTF-8 bytes in base64 for a ``base64`` placement.
        """
        if self.encoding == 'base64':
            return base64.b64encode(text.encode('utf-8')).decode('ascii')
        return text

    def slot_text(self, text: Optional[str]) -> Optional[str]:
        """
        What a client with no hook wrote in this header slot, decoded as the placement encodes it.

        Args:
            text: The slot's value as the request carries it.

        Returns:
            The text where the key would go (:meth:`Template.label_in`; for
            a Basic one, the user's part, :meth:`BasicAuth.label_in`), or
            None when the slot is empty, does not decode as strict base64 of
            UTF-8 text, or the value names more than one field. On a shared
            header the value's literal text must be there.
        """
        if text is None:
            return None
        if self.basic is not None:
            return self.basic.label_in(text)
        if self.value is None:
            return None
        if self.encoding == 'base64':
            try:
                text = base64.b64decode(text.strip(), validate=True).decode('utf-8')
            except (ValueError, UnicodeDecodeError):
                return None
        return self.value.label_in(text, strict=self.shared)

    def split_path(self, path: str) -> Optional[Tuple[str, str]]:
        """
        For a ``url`` placement, the label a client put in the path where the key goes, and the path without it.

        ``/bot$token`` reads ``/bot<label>/sendMessage`` as the label and
        ``/sendMessage``. The label runs to the next ``/`` (or the value's
        literal end), and only text a label can be is taken.

        Args:
            path: The request's path after ``/h/<type>``, from its first ``/``.

        Returns:
            ``(label text, the rest of the path)``, or None when the path does not start with the slot.
        """
        # Step 1: one field, its prefix where the path starts
        if self.kind != 'url' or len(self.value.names) != 1:
            return None
        prefix, suffix = self.value.literals
        if not path.startswith(prefix):
            return None

        # Step 2: the label, to the literal end or the next "/"
        rest = path[len(prefix) :]
        end = rest.find(suffix) if suffix else rest.find('/')
        end = len(rest) if end < 0 else end
        text, rest = rest[:end], rest[end + len(suffix) if suffix else end :]
        if not _LABEL_SHAPED.fullmatch(text):
            return None
        return text, rest if rest.startswith('/') else '/' + rest


#: Text a label can be (``label.py``'s three parts): a url slot holds nothing else.
_LABEL_SHAPED = re.compile(r'[0-9a-f]{32}~[A-Za-z0-9_-]{1,64}~[a-z0-9_.]*')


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
class ConnectHost:
    """
    One host pattern of a type's ``connect``: where a labelled tunnel for a connection of the type may go (R295).

    Attributes:
        text: The pattern as declared (``$tenant-my.sharepoint.com``).
        host: The fixed DNS labels: the whole name, or those after the leading dot or the field's label.
        under: A leading dot: the name itself and every name under it match.
        field: The plain field whose value leads the first label; ``''`` for none.
        rest: Literal text after the field's value in that label (``-my``); ``''`` for none.
    """

    text: str
    host: str
    under: bool = False
    field: str = ''
    rest: str = ''

    def matches(self, host: str, value_of: Callable[[str], Optional[str]]) -> bool:
        """
        Whether a tunnel's host is this pattern, resolved with a connection's fields.

        The field's value is lowercased and must then be one DNS label
        (``[a-z0-9]``, ``-`` inside, 63 at most: no dot, never empty), and
        with :attr:`rest` after it still one; anything else matches nothing,
        so no value reaches beyond the one label the pattern leaves it.

        Args:
            host: The tunnel's host, lowercased.
            value_of: A connection's field by short name, or None when it holds none.

        Returns:
            True when the host is the pattern's.
        """
        # A name exactly, or (a leading dot) the name and every name under it
        if not self.field:
            return host == self.host or (self.under and host.endswith('.' + self.host))

        # The field's value: ASCII first, so lowercasing cannot make a letter of another (U+212A)
        value = value_of(self.field)
        if not isinstance(value, str) or not value.isascii():
            return False
        label = value.lower()
        if not _ONE_LABEL.fullmatch(label) or not _ONE_LABEL.fullmatch(label + self.rest):
            return False
        resolved = f'{label}{self.rest}.{self.host}'
        return len(resolved) <= MAX_HOST and host == resolved


@dataclass(frozen=True)
class HostPattern:
    """
    One pattern of a type's ``hostPattern``: a host a request may name in ``x-rr-host``.

    Attributes:
        text: The pattern as declared (``*.svc.*.pinecone.io``).
        labels: Its labels, left to right, ``*`` for a wildcard label.
    """

    text: str
    labels: Tuple[str, ...]

    def matches(self, host: str) -> bool:
        """
        Whether a host is this pattern: as many labels, each literal one equal, each wildcard exactly one DNS label.

        Args:
            host: The host as :func:`pattern_host` encoded it: ASCII, lower case, no trailing dot.

        Returns:
            True when it is.
        """
        got = host.split('.')
        if len(got) != len(self.labels):
            return False
        return all(
            _WILD_LABEL.fullmatch(label) is not None if want == '*' else label == want
            for want, label in zip(self.labels, got)
        )


@dataclass(frozen=True)
class DeriveRule:
    """
    One rule of a ``grpcOrigin``'s ``derive``: a gRPC address made from the REST origin's host.

    Attributes:
        suffixes: What the REST host must end with for the rule to apply
            (``.weaviate.cloud``); empty for the fallback, which always applies.
        prefix: Text put before the host (``grpc-``); ``''`` for none.
        insert: One DNS label put after the host's first label (``grpc``:
            ``x.weaviate.network`` to ``x.grpc.weaviate.network``); ``''`` for none.
        port: The address's port.
        tls: True for TLS, False for cleartext, None for the REST origin's own.
    """

    suffixes: Tuple[str, ...]
    prefix: str
    insert: str
    port: int
    tls: Optional[bool]


@dataclass(frozen=True)
class GrpcOrigin:
    """
    An HTTP type's second address, where the gRPC relay sends its gRPC calls (``grpcOrigin``).

    Attributes:
        field: The optional plain field holding a connection's own gRPC URL, which wins when filled.
        derive: The rules giving the address from the REST origin when it is empty, the last the fallback.
    """

    field: str
    derive: Tuple[DeriveRule, ...]


#: The longest connect timeout a type may set, in seconds.
MAX_CONNECT_TIMEOUT = 600

#: The longest read timeout a type may set, in seconds: a day, so no call holds a connection forever.
MAX_READ_TIMEOUT = 86400


@dataclass(frozen=True)
class TypeTimeouts:
    """
    A type's own upstream timeouts (``timeouts``), in seconds; None keeps the relay's own.

    Attributes:
        connect: How long the relay waits to reach the provider (the HTTP and
            gRPC relays, and the login lane): a cluster slow to accept a
            connection, as the node's client waited before its conversion.
        read: How long the HTTP relay waits between bytes of an answer (and
            for a request's body to go out): a provider that works for long
            before answering (a parse, a video's analysis). An HTTP type's only.
    """

    connect: Optional[float] = None
    read: Optional[float] = None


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
class TypeTest:
    """
    One request a connection's Test sends (``test``, ``testList``; R344 group 4b), checked at load.

    An HTTP test names ``method`` and ``path`` (``path`` may carry a query;
    a scoped type's ``test`` names :data:`TEST_SCOPE` once, as a whole path
    segment, for the target it is run for), fixed ``headers``, a fixed
    ``body`` with its ``content_type``, and the statuses that pass
    (``expect``; empty: any 2xx). A gRPC test names its unary method
    (``grpc``), a fixed request message (``request``; empty for ``{}``) and
    whether the response's first field, a ``common.Status``, must also say
    code 0 (``status_field``, Milvus's way of answering an error with gRPC OK).

    Attributes:
        method: The HTTP method; ``''`` for a gRPC test.
        path: The HTTP path and query, :data:`TEST_SCOPE` where the target goes.
        headers: Fixed request headers, each ``(name, value)``.
        body: The fixed body; empty for none.
        content_type: The body's media type; ``''`` with no body.
        expect: The statuses that pass; empty: any 2xx.
        grpc: The gRPC method, ``/package.Service/Method``; ``''`` for HTTP.
        request: The gRPC request message's bytes.
        status_field: Whether a gRPC answer's first field must say code 0.
    """

    method: str = ''
    path: str = ''
    headers: Tuple[Tuple[str, str], ...] = ()
    body: bytes = field(default=b'', repr=False)
    content_type: str = ''
    expect: Tuple[int, ...] = ()
    grpc: str = ''
    request: bytes = field(default=b'', repr=False)
    status_field: bool = False

    @property
    def scoped(self) -> bool:
        """Whether it is run once per target, :data:`TEST_SCOPE` standing for it."""
        return TEST_SCOPE in self.path.split('?', 1)[0].split('/')

    def target(self, scope: str = '') -> str:
        """The HTTP path and query it sends, its :data:`TEST_SCOPE` segment the given target."""
        path, sep, query = self.path.partition('?')
        segments = [scope if segment == TEST_SCOPE else segment for segment in path.split('/')]
        return '/'.join(segments) + sep + query


@dataclass(frozen=True)
class CredentialType:
    """
    One credential type, as the proxy serves it.

    Attributes:
        name: The type's name: ``/h/<name>/`` and what a node's block names.
        auth: Where its credential goes.
        rules: Its allow and deny rules, and whether it has scopes.
        body_targets: The requests whose JSON body names a target, and where
            (``bodyTargets``); empty when no body does.
        tls: The fields its store's own TLS is read from (``tls``); None
            when it is checked against the usual roots alone.
        custom_origin_field: The optional plain field where a connection may
            name its own origin (``customOrigin``); ``''`` when the type
            takes none.
        scope_listing: The account listing the relay filters to a grant's
            patterns (``scopeListing``, a ``listing.LISTINGS`` name); ``''``
            when the type has none.
        default_port: The port a connection's own URL goes to when it names
            none, by scheme (``defaultPort``): ``(('http', 19530),)``; a
            scheme it does not name keeps its own 443 or 80. Empty when the
            type takes none (:meth:`default_port_for`).
        origin_list: The most origins its origin field may hold,
            comma-separated (``originList``, 2 to 8), which the relay fails
            over among; 0 when the field holds one.
        timeouts: Its own upstream timeouts (``timeouts``); the relay's own
            where it sets none.
        untrimmed: The fields whose value is kept exactly as given: a
            multi-line one (``"format": "textarea"``: a PEM key, a service
            account's JSON) and one declaring ``"trim": false`` (a password).
            Every other secret value loses its surrounding whitespace
            (:func:`trimmed_secrets`, R376).
        object_paths: The paths where its provider takes an object's name
            as data after a scope (``objectPaths``, R261): on them the
            scope is judged strictly and the name forwarded untouched
            (``rules.object_path_verdict``); empty when it takes none.
        origin: The fixed upstream origin, or ``''`` when a connection's field,
            a host template or a region gives it.
        origin_field: The field holding a connection's whole origin; ``''`` otherwise.
        client_base: The path a client's base URL ends with (``/v1``).
        usage: The tap reading its token counts (``openai``, ``anthropic``, ``gemini``), or ``''``.
        include_usage: Whether the relay asks its streams to report their usage.
        label: Its name for people.
        description: A sentence for people.
        fields: Its fields' short names, in declaration order.
        token_flow: The token trade minting the fields its placements write
            for each request (``token``, :mod:`ai.egress.flows`); None when
            the keyring's fields are written as they are.
        protocol: For a login type, the database wire protocol its connections
            speak (``postgres``, ``mysql``, ``mariadb``); None for an HTTP type.
            A login type has no placement in ``auth`` and its ``origin`` is ``''``.
        login_origin: For a login type, the host and port it logs in to.
        login: For a login type, the user and password it logs in as.
        read_tier: For a login type, the read-only user and password a
            connection that allows ``read`` and not ``write`` logs in as; None
            when the type has no read tier.
        regions: The regions a connection picks among (``regions``), the
            first its default; empty for a type with an origin.
        host_template: Its origin as a host template over a connection's
            field; None for any other origin.
        transport: ``http`` or ``grpc``: the relay that serves it.
        grpc_services: For ``grpc``, the gRPC services whose streams it serves.
        grpc_metadata: For ``grpc``, the engine metadata names it lets through
            beyond gRPC's own (``grpcMetadata``); every other name is dropped.
        unprefixed: Whether the HTTP listener also serves it at a path with
            no ``/h/<type>/`` prefix (an SDK that cannot add one: weaviate-client's
            REST half), hook headers only, the engine's token required.
        test: The request a connection's Test sends (``test``); None when the
            type has no test. A scoped type's test is run once per target.
        test_list: The listing request its Test sends when a connection's
            scope is a pattern or every target (``testList``), which no single
            target could stand for; None when it has none.
        one_of: The groups of fields a connection holds exactly one of
            (``oneOf``), each by short name; empty when it has none.
        connect_hosts: The hosts a labelled CONNECT tunnel for a connection
            of the type may reach, and no other (``connect``, R295); empty
            when the type lists none, and open egress judges its tunnels as
            any label's.
        checks: Each secret field a check is made of when a connection is
            saved, with the check's name (``checks``, :data:`SECRET_CHECKS`),
            by field; empty when it names none.
        host_patterns: The hosts a request may name in ``x-rr-host`` to go
            there in place of the type's origin (``hostPattern``,
            :func:`pattern_host`); empty when the type takes none, and a
            request naming one is refused.
        grpc_origin: For an HTTP type that also serves gRPC (``grpcOrigin``),
            where its gRPC calls go: a connection's own field, else derived
            from its REST origin; None for any other type. Its
            ``grpc_services`` and ``grpc_metadata`` are then read as a gRPC
            type's are.
    """

    name: str
    auth: Tuple[Placement, ...]
    rules: RuleSet = field(default_factory=RuleSet)
    body_targets: Tuple[BodyTarget, ...] = ()
    object_paths: Tuple[ObjectPath, ...] = ()
    tls: Optional[TlsFields] = None
    custom_origin_field: str = ''
    scope_listing: str = ''
    default_port: Tuple[Tuple[str, int], ...] = ()
    origin_list: int = 0
    timeouts: TypeTimeouts = field(default_factory=TypeTimeouts)
    untrimmed: FrozenSet[str] = frozenset()
    origin: str = ''
    origin_field: str = ''
    client_base: str = ''
    usage: str = ''
    include_usage: bool = False
    label: str = ''
    description: str = ''
    fields: Tuple[str, ...] = ()
    token_flow: Optional[TokenFlow] = None
    protocol: Optional[str] = None
    login_origin: Optional[LoginOrigin] = None
    login: Optional[LoginAuth] = None
    read_tier: Optional[LoginAuth] = None
    regions: Tuple[Region, ...] = ()
    host_template: Optional[HostTemplate] = None
    transport: str = 'http'
    grpc_services: Tuple[str, ...] = ()
    unprefixed: bool = False
    grpc_metadata: Tuple[str, ...] = ()
    test: Optional[TypeTest] = None
    test_list: Optional[TypeTest] = None
    one_of: Tuple[Tuple[str, ...], ...] = ()
    connect_hosts: Tuple[ConnectHost, ...] = ()
    checks: Tuple[Tuple[str, str], ...] = ()
    host_patterns: Tuple[HostPattern, ...] = ()
    grpc_origin: Optional[GrpcOrigin] = None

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

    def default_port_for(self, scheme: str) -> Optional[int]:
        """
        The port a connection URL of this scheme goes to when it names none (``defaultPort``).

        Args:
            scheme: The URL's scheme (``http``, ``https``).

        Returns:
            The type's port for it; None when the scheme keeps its own (443 or 80).
        """
        return next((port for named, port in self.default_port if named == scheme), None)

    @property
    def scoped(self) -> bool:
        """Whether a connection of this type holds scopes: what it allows."""
        return self.rules.scoped

    @property
    def scope_patterns(self) -> bool:
        """Whether a connection's or a node's target of this type may be a pattern (``scopePatterns``)."""
        return self.rules.patterns

    @property
    def signing(self) -> Optional[Placement]:
        """Its ``sign`` placement, the only one a type that signs has; None for a type whose credential is placed."""
        return next((p for p in self.auth if p.kind == 'sign'), None)

    @property
    def frames(self) -> Tuple[Placement, ...]:
        """Its ``frame`` placements: a type with any takes its credential inside a WebSocket's frames only."""
        return tuple(p for p in self.auth if p.kind == 'frame')

    def placements(self, kind: str) -> Tuple[Placement, ...]:
        """
        Its placements of one kind.

        Args:
            kind: ``header``, ``query``, ``url`` or ``frame``.

        Returns:
            Those placements, in declaration order.
        """
        return tuple(p for p in self.auth if p.kind == kind)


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
    connects, at the address it connects to (``http_relay._PublicBackend``).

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


#: What separates the origins a list field holds (``originList``).
ORIGIN_SEPARATOR = ','

#: The fewest and the most origins an ``originList`` lets a field hold (one is no list).
MIN_ORIGIN_LIST = 2
MAX_ORIGIN_LIST = 8

#: The port a scheme's origin goes to when it names none and its type sets none.
_SCHEME_PORTS = {'http': 80, 'https': 443}


def connection_origins(ctype: CredentialType, value: Any) -> Tuple[str, ...]:
    """
    The origins a connection's origin field holds: up to its type's ``originList``, comma-separated, each checked as one is.

    The spaces around each origin are taken off; each is then read by
    :func:`check_connection_origin`, the one check of a single origin (the
    type's ``defaultPort`` is written in where the grant is built,
    ``task_identity``, and where each may lead is checked as the proxy
    connects to it). Two that name the same scheme, host, port (the type's
    or the scheme's when one names none) and base path are one origin
    listed twice. The one check of a list, made when a connection is saved
    (:func:`normalize_connection_fields`) and when its grant is built.

    Args:
        ctype: The connection's type (``origin_list``: how many it takes;
            one for a type with no list).
        value: The field's value.

    Returns:
        The origins, in the order listed, each without a trailing ``/``.

    Raises:
        ConnectionFieldError: Not text, an empty item, more origins than
            the type takes, one that is not an http or https URL, or one
            listed twice; the message names the field and the origin's
            place, never a value.
    """
    name = ctype.origin_field
    most = max(ctype.origin_list, 1)
    form = f'{name} is up to {most} http or https URLs, separated by commas'
    if not isinstance(value, str):
        raise ConnectionFieldError(name, form)
    items = [item.strip() for item in value.split(ORIGIN_SEPARATOR)]

    # Step 1: how many, and none empty
    if len(items) > most:
        raise ConnectionFieldError(
            name, f'{name} lists {len(items)} origins, and the {ctype.name} type takes {most} at most'
        )
    if any(not item for item in items):
        raise ConnectionFieldError(name, f'{name} holds an empty origin between its commas: {form}')

    # Step 2: each one as a single origin is read, and none twice
    origins: List[str] = []
    seen: Dict[Tuple[str, str, int, str], int] = {}
    for place, item in enumerate(items, start=1):
        origin = check_connection_origin(item)
        which = 'its origin' if len(items) == 1 else f'its origin {place}'
        if origin is None:
            raise ConnectionFieldError(
                name,
                f'{name} holds {which} that is not an http or https URL (scheme, host, optional port and base path)',
            )
        parts = urlsplit(origin)
        port = parts.port or ctype.default_port_for(parts.scheme) or _SCHEME_PORTS[parts.scheme]
        key = (parts.scheme, parts.hostname or '', port, parts.path.rstrip('/'))
        if key in seen:
            raise ConnectionFieldError(name, f'{name} lists one origin twice: its origins {seen[key]} and {place}')
        seen[key] = place
        origins.append(origin)
    return tuple(origins)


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


def normalize_connection_fields(ctype: CredentialType, fields: Mapping[str, Any]) -> Dict[str, Any]:
    """
    A connection's fields as they are kept: its region one the type offers, its host template's field its labels, its origins a list it takes.

    The one check of each, for every keyring (``cmd_credentials`` runs it
    on create and update); the relay holds a connection to the same rules
    (:func:`host_labels`, :meth:`CredentialType.region`,
    :func:`connection_origins`). An empty field is kept as it is: the
    region's default, the template field's default, no origin.

    Args:
        ctype: The connection's type.
        fields: Its non-secret fields, by path.

    Returns:
        A copy of the fields, a host template's field reduced to its labels.

    Raises:
        ConnectionFieldError: A region the type does not offer, or a host
            template's field that is no 1 to ``hostLabels`` labels once what
            a person pastes is taken off (:func:`_pasted_labels`), or an
            origin list it does not take (:func:`connection_origins`); the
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

    # Step 3: an origin field that holds a list (originList): each origin
    # checked as one is, none empty, none twice, no more than the type
    # takes. Kept as given: the grant reads it with the same check
    listed = normalized.get(ctype.origin_field) if ctype.origin_list and ctype.origin_field else None
    if listed is not None and not (isinstance(listed, str) and not listed.strip()):
        connection_origins(ctype, listed)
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


def _tls(
    schema: Mapping[str, Any], where: str, fields: Tuple[str, ...], placements: Tuple[Placement, ...]
) -> Optional[TlsFields]:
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
        placements: Its placements.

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
    if any(p.kind == 'frame' for p in placements):
        raise CredentialTypeError(f'{where} takes its credential in a frame, so it has no "tls"')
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
    if 'verify' in names and not any(p.kind == 'sign' for p in placements):
        raise CredentialTypeError(
            f'{where} has a "tls" verify, which only a type whose requests are signed may name: '
            'any other would send its secret to whoever answers'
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


def _timeouts(schema: Mapping[str, Any], where: str, *, protocol: Optional[str]) -> TypeTimeouts:
    """
    A type's ``timeouts``: ``{"connect": seconds, "read": seconds}``, either or both.

    ``connect`` 1 to :data:`MAX_CONNECT_TIMEOUT`, and on a login type under
    its protocol's whole-login budget (:data:`LOGIN_BUDGETS`); ``read`` 1 to
    :data:`MAX_READ_TIMEOUT`, on an HTTP type only (a gRPC call carries its
    own deadline, and a login connection has none). The same check as the
    engine's (services.cpp, checkTimeouts), in the same words.

    Args:
        schema: The type as the engine resolved it.
        where: What a refusal names.
        protocol: A login type's protocol; None for an HTTP or gRPC type.

    Returns:
        The timeouts; none set when the type has no ``timeouts``.

    Raises:
        CredentialTypeError: Another form, a value that is not a number of
            seconds in its range (a boolean is none), ``read`` on a gRPC or a
            login type, or a login type's ``connect`` at or past its budget.
    """
    login = protocol is not None
    if 'timeouts' not in schema:
        return TypeTimeouts()
    raw = schema['timeouts']
    if not isinstance(raw, Mapping) or not raw or any(key not in ('connect', 'read') for key in raw):
        raise CredentialTypeError(f'{where} has a "timeouts" that is not {{"connect": seconds, "read": seconds}}')
    values: Dict[str, float] = {}
    for key, cap in (('connect', MAX_CONNECT_TIMEOUT), ('read', MAX_READ_TIMEOUT)):
        if key not in raw:
            continue
        value = raw[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1 <= value <= cap:
            raise CredentialTypeError(f'{where} has a "timeouts" {key} that is not a number of seconds from 1 to {cap}')
        values[key] = float(value)
    if 'read' in values and (login or schema.get('transport') == 'grpc'):
        raise CredentialTypeError(
            f'{where} has a "timeouts" read, which only an HTTP type takes: '
            'a gRPC call carries its own deadline, and a login connection has none'
        )
    # Each address a login dials gets the less of its connect and what is left of the whole
    # login: a connect at or past the budget would let one dead address use it all, and no
    # other host be tried. A protocol with no budget (no terminator yet) is refused elsewhere
    budget = LOGIN_BUDGETS.get(protocol) if protocol is not None else None
    if budget is not None and values.get('connect', 0.0) >= budget:
        raise CredentialTypeError(
            f'{where} has a "timeouts" connect of {values["connect"]:g} seconds, which a {protocol} login '
            f'cannot wait: its whole login has {budget:g} seconds'
        )
    return TypeTimeouts(**values)


def _custom_origin(
    schema: Mapping[str, Any], where: str, fields: Tuple[str, ...], placements: Tuple[Placement, ...]
) -> str:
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
        placements: Its placements.

    Returns:
        The field's short name; ``''`` when the type takes none.

    Raises:
        CredentialTypeError: Not ``"$field"``, a field it does not have or a
            secret one, or a frame type.
    """
    raw = schema.get('customOrigin')
    if raw is None:
        return ''
    if not isinstance(raw, str) or not raw.startswith('$') or not raw[1:]:
        raise CredentialTypeError(f'{where} has a "customOrigin" that is not "$field"')
    if any(p.kind == 'frame' for p in placements):
        raise CredentialTypeError(f'{where} takes its credential in a frame, so it has no "customOrigin"')
    name = raw[1:]
    if name not in fields:
        raise CredentialTypeError(f'{where} reads ${name}, which is none of its fields')
    sealed: Set[str] = set()
    _field_names(schema.get('properties'), [], where, secret=sealed)
    if name in sealed:
        raise CredentialTypeError(
            f'{where} has a "customOrigin" that reads ${name}, a field with "secret": true - an origin is a plain field'
        )
    return name


#: The schemes a ``defaultPort`` object may name, in the order both parsers check them.
DEFAULT_PORT_SCHEMES: Tuple[str, ...] = ('http', 'https')


def _is_port(value: Any) -> bool:
    """Whether a JSON value is a port: an integer from 1 to 65535 (a bool or a real is none)."""
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 65535


def _default_port(
    schema: Mapping[str, Any], where: str, origin_field: str, placements: Tuple[Placement, ...]
) -> Tuple[Tuple[str, int], ...]:
    """
    A type's ``defaultPort``: the port a connection's own URL goes to when it names none.

    Either one port for every scheme (Qdrant's 6333: its old node always
    added it, and Qdrant Cloud answers on it as on 443), or an object of
    ports by scheme, a scheme it does not name keeping its own 443 or 80
    (Milvus's ``{"http": 19530}``: its old local profile dialled
    ``http://host:19530``, its cloud profile ``https://host`` on 443). A
    port is a whole number from 1 to 65535 (a JSON integer: a bool or a real
    is none). Only on a type whose origin is a connection's field
    (``"$url"``): a fixed origin, a region's or a host template's names its
    own port. Not on a frame type. A login type takes none
    (``_HTTP_ONLY_KEYS``). The same check as the engine's (services.cpp,
    checkTypeShape), in the same words.

    Args:
        schema: The type as the engine resolved it.
        where: What a refusal names.
        origin_field: The field holding a connection's whole origin; ``''`` for any other origin.
        placements: Its placements.

    Returns:
        ``((scheme, port), ...)`` for the schemes it sets; empty when the type takes none.

    Raises:
        CredentialTypeError: Neither a port nor an object of them, an object
            naming no scheme or one but http and https, a scheme's port not
            one, on a frame type, or on a type whose origin is not a
            connection's field.
    """
    # Present is checked, as the engine checks it: a null is no port, never "none"
    if 'defaultPort' not in schema:
        return ()
    raw = schema['defaultPort']
    if _is_port(raw):
        ports = tuple((scheme, raw) for scheme in DEFAULT_PORT_SCHEMES)
    elif isinstance(raw, Mapping):
        if not raw or any(key not in DEFAULT_PORT_SCHEMES for key in raw):
            raise CredentialTypeError(
                f'{where} has a "defaultPort" whose schemes are not one or both of http and https'
            )
        for scheme in DEFAULT_PORT_SCHEMES:
            if scheme in raw and not _is_port(raw[scheme]):
                raise CredentialTypeError(
                    f'{where} has a "defaultPort" whose port for {scheme} is not one from 1 to 65535'
                )
        ports = tuple((scheme, raw[scheme]) for scheme in DEFAULT_PORT_SCHEMES if scheme in raw)
    else:
        raise CredentialTypeError(
            f'{where} has a "defaultPort" that is neither a port from 1 to 65535 nor an object of them by scheme'
        )
    if any(p.kind == 'frame' for p in placements):
        raise CredentialTypeError(f'{where} takes its credential in a frame, so it has no "defaultPort"')
    if not origin_field:
        raise CredentialTypeError(
            f'{where} has a "defaultPort", which only a type whose origin is a connection\'s field ("$field") takes'
        )
    return ports


def _origin_list(schema: Mapping[str, Any], where: str, origin_field: str, placements: Tuple[Placement, ...]) -> int:
    """
    A type's ``originList``: how many origins its connection's origin field may hold, comma-separated.

    python-arango's endpoint list: the old graph_arango node passed a
    comma-separated endpoint, and its client failed over between the
    ArangoDB coordinators it named. A whole number from
    :data:`MIN_ORIGIN_LIST` to :data:`MAX_ORIGIN_LIST` (a JSON integer: a
    bool or a real is none), only on a type whose origin is exactly one
    connection's field (``"$url"``): a fixed origin, a region's or a host
    template's is one. Not on a frame type (its socket opens to its fixed
    origin), nor beside a ``customOrigin`` (one way to name where requests
    go). A gRPC type takes none (``_transport``), nor a login type
    (``_HTTP_ONLY_KEYS``). The same check as the engine's (services.cpp,
    checkOriginList), in the same words and order.

    Args:
        schema: The type as the engine resolved it.
        where: What a refusal names.
        origin_field: The field holding a connection's whole origin; ``''`` for any other origin.
        placements: Its placements.

    Returns:
        The most origins the field holds; 0 when the type takes no list.

    Raises:
        CredentialTypeError: Not a whole number from 2 to 8, on a frame
            type, on a type whose origin is not a connection's field, or
            beside a ``customOrigin``.
    """
    # Present is checked, as the engine checks it: a null is no number, never "none"
    if 'originList' not in schema:
        return 0
    raw = schema['originList']
    if isinstance(raw, bool) or not isinstance(raw, int) or not MIN_ORIGIN_LIST <= raw <= MAX_ORIGIN_LIST:
        raise CredentialTypeError(
            f'{where} has an "originList" that is not a whole number from {MIN_ORIGIN_LIST} to {MAX_ORIGIN_LIST}'
        )
    if any(p.kind == 'frame' for p in placements):
        raise CredentialTypeError(f'{where} takes its credential in a frame, so it has no "originList"')
    if not origin_field:
        raise CredentialTypeError(
            f'{where} has an "originList", which only a type whose origin is a connection\'s field ("$field") takes'
        )
    if 'customOrigin' in schema:
        raise CredentialTypeError(
            f'{where} has both "originList" and "customOrigin": a connection names where its requests go one way only'
        )
    return raw


def _connect(schema: Mapping[str, Any], where: str, fields: Tuple[str, ...]) -> Tuple[ConnectHost, ...]:
    """
    A type's ``connect``: the hosts a labelled CONNECT tunnel for a connection of the type may reach (R295).

    1 to :data:`MAX_CONNECT_HOSTS` patterns, each a host name of two or more
    lowercase DNS labels, one with a leading dot (the suffix itself and every
    name under it), or one ``$field`` leading the first label, then optional
    literal text in that label (``-my``) and a suffix of two or more labels; at
    most 253 characters. A scheme, a port, a path, a ``*``, an upper-case
    letter, a trailing dot or a second ``$`` is none. The field is one of the
    type's plain fields: a secret one would let a tunnel's host spell the
    secret. Every entry's form is checked before any field, as the engine
    checks them (services.cpp, checkConnect, then resolveCredentialType once
    the fields are expanded), in the same words. A login type takes none
    (``_HTTP_ONLY_KEYS``).

    Args:
        schema: The type as the engine resolved it.
        where: What a refusal names.
        fields: Its fields' short names.

    Returns:
        The patterns, in declaration order; empty when the type has no ``connect``.

    Raises:
        CredentialTypeError: Not a list of 1 to 16, an entry that is not a
            pattern, a field the type does not have, or a secret one.
    """
    # Present is checked, as the engine checks it: a null is no list, never "none"
    if 'connect' not in schema:
        return ()
    raw = schema['connect']
    if not isinstance(raw, list) or not raw or len(raw) > MAX_CONNECT_HOSTS:
        raise CredentialTypeError(f'{where} {_CONNECT_FORM}')

    # Step 1: each entry's form, a field named or not
    hosts: List[ConnectHost] = []
    for index, text in enumerate(raw):
        found = _CONNECT_PATTERN.fullmatch(text) if isinstance(text, str) and len(text) <= MAX_HOST else None
        if found is None:
            raise CredentialTypeError(f'{where} {_CONNECT_ENTRY.format(index=index + 1)}')
        dot, name, rest, host = found.groups()
        hosts.append(ConnectHost(text, host, under=dot is not None, field=name or '', rest=rest or ''))

    # Step 2: each field one of the type's plain ones
    sealed: Set[str] = set()
    _field_names(schema.get('properties'), [], where, secret=sealed)
    for pattern in hosts:
        if pattern.field and pattern.field not in fields:
            raise CredentialTypeError(f'{where} reads ${pattern.field}, which is none of its fields')
    for pattern in hosts:
        if pattern.field in sealed:
            raise CredentialTypeError(f'{where} {_CONNECT_SECRET.format(field=pattern.field)}')
    return tuple(hosts)


def _host_pattern(schema: Mapping[str, Any], where: str, placements: Tuple[Placement, ...]) -> Tuple[HostPattern, ...]:
    """
    A type's ``hostPattern``: the hosts a request may name in ``x-rr-host`` to go there in place of its origin.

    1 to :data:`MAX_HOST_PATTERNS` patterns, each two or more lowercase DNS
    labels, at most 253 characters, the last two literal and each before
    them a label or ``*`` (a wildcard for exactly one label): R295's host
    grammar with a wildcard label in place of a field. A scheme, a port, a
    path, a leading or trailing dot, an upper-case letter, a ``$`` or a
    ``*`` inside a label is none. Not on a frame type (its socket opens to
    its fixed origin), nor beside a ``customOrigin`` or an ``originList``
    (one way to name where requests go). A login type takes none
    (``_HTTP_ONLY_KEYS``). The same check as the engine's (services.cpp,
    checkHostPattern), in the same words and order.

    Args:
        schema: The type as the engine resolved it.
        where: What a refusal names.
        placements: Its placements.

    Returns:
        The patterns, in declaration order; empty when the type has no ``hostPattern``.

    Raises:
        CredentialTypeError: Not a list of 1 to 4, an entry that is not a
            pattern, a frame type, or beside a ``customOrigin`` or an ``originList``.
    """
    # Present is checked, as the engine checks it: a null is no list, never "none"
    if 'hostPattern' not in schema:
        return ()
    raw = schema['hostPattern']
    if not isinstance(raw, list) or not raw or len(raw) > MAX_HOST_PATTERNS:
        raise CredentialTypeError(f'{where} {_HOST_PATTERN_FORM}')
    patterns: List[HostPattern] = []
    for index, text in enumerate(raw):
        if not isinstance(text, str) or len(text) > MAX_HOST or not _HOST_PATTERN.fullmatch(text):
            raise CredentialTypeError(f'{where} {_HOST_PATTERN_ENTRY.format(index=index + 1)}')
        patterns.append(HostPattern(text, tuple(text.split('.'))))
    if any(p.kind == 'frame' for p in placements):
        raise CredentialTypeError(f'{where} {_HOST_PATTERN_FRAME}')
    for other in ('customOrigin', 'originList'):
        if other in schema:
            raise CredentialTypeError(f'{where} {_HOST_PATTERN_BESIDE.format(other=other)}')
    return tuple(patterns)


#: What a host named in ``x-rr-host`` may not hold before it is encoded: a port's ``:``, a path,
#: a query, user information, an IPv6 literal's brackets, an escape or a backslash.
_NOT_IN_HOST = frozenset(':/?#@[]%\\')


def pattern_host(ctype: CredentialType, text: Any) -> Optional[str]:
    """
    The host a request names in ``x-rr-host``, as the relay sends to it, when one of its type's ``hostPattern`` matches.

    The text must be a host name alone: no port, path, user information or
    trailing dot, no space or control, and not an address literal. It is
    IDNA-encoded once and lowercased, as ``destination.host_name`` encodes
    a name (nameprep may rewrite a character: the encoded form is what is
    matched and what is sent, so a look-alike, a Cyrillic letter in
    ``pinecone``, matches nothing), then matched label by label
    (:meth:`HostPattern.matches`).

    Args:
        ctype: The request's type.
        text: The header's value.

    Returns:
        The encoded host; None when it is not a host name, does not encode,
        or matches none of the type's patterns (or the type has none).
    """
    if not ctype.host_patterns or not isinstance(text, str) or not text or len(text) > MAX_HOST:
        return None
    if text.endswith('.') or any(c in _NOT_IN_HOST or c.isspace() or ord(c) < 0x20 or c == '\x7f' for c in text):
        return None
    try:
        ipaddress.ip_address(text)
        return None
    except ValueError:
        pass
    try:
        host = text.encode('idna').decode('ascii').lower()
    except UnicodeError:
        return None
    if len(host) > MAX_HOST or not any(pattern.matches(host) for pattern in ctype.host_patterns):
        return None
    return host


def _derive_rule(raw: Any) -> Optional[DeriveRule]:
    """One ``grpcOrigin`` derive rule as declared, or None when it is not one (:data:`_GRPC_ORIGIN_RULE`)."""
    if not isinstance(raw, Mapping) or any(key not in GRPC_DERIVE_KEYS for key in raw):
        return None
    suffixes = raw.get('hostSuffixes', [])
    if 'hostSuffixes' in raw and (
        not isinstance(suffixes, list)
        or not 1 <= len(suffixes) <= MAX_HOST_SUFFIXES
        or any(not isinstance(s, str) or len(s) > MAX_HOST or not _HOST_SUFFIX.fullmatch(s) for s in suffixes)
    ):
        return None
    prefix, insert = raw.get('hostPrefix', ''), raw.get('hostInsert', '')
    if 'hostPrefix' in raw and (not isinstance(prefix, str) or not _HOST_PREFIX.fullmatch(prefix)):
        return None
    if 'hostInsert' in raw and (not isinstance(insert, str) or not _ONE_LABEL.fullmatch(insert)):
        return None
    # one rewrite of the host at most, and only of a host its suffixes name (never an address)
    if ('hostPrefix' in raw and 'hostInsert' in raw) or (('hostPrefix' in raw or 'hostInsert' in raw) and not suffixes):
        return None
    tls = raw.get('tls')
    if not _is_port(raw.get('port')) or ('tls' in raw and not isinstance(tls, bool)):
        return None
    return DeriveRule(tuple(suffixes), prefix, insert, raw['port'], tls)


def _grpc_origin(
    schema: Mapping[str, Any],
    where: str,
    fields: Tuple[str, ...],
    placements: Tuple[Placement, ...],
    origin_field: str,
) -> Optional[GrpcOrigin]:
    """
    A type's ``grpcOrigin``: its second address, where the gRPC relay sends its gRPC calls.

    Weaviate's v4 client speaks REST at its URL and gRPC beside it: on
    Weaviate Cloud ``grpc-<host>:443`` (``<label>.grpc.<rest>`` on the old
    ``.weaviate.network``), self-hosted the same host on 50051. The type's
    one credential serves both lanes. The member's form is checked first,
    then where it may stand: on an HTTP type only, whose origin is a
    connection's field (``"$url"``), with header placements only (written
    as gRPC metadata; a frame type named as such), never beside a
    ``customOrigin``, an ``originList``, a ``hostPattern`` (for now) or
    ``bodyTargets`` (a gRPC call's protobuf body is judged by none), and
    with ``grpcServices`` beside it (read in :func:`_transport`). Its field
    is one of the type's plain ones. A login type takes none
    (``_HTTP_ONLY_KEYS``). The same check as the engine's (services.cpp,
    checkGrpcOrigin, then resolveCredentialType for its field), in the same
    words and order.

    Args:
        schema: The type as the engine resolved it.
        where: What a refusal names.
        fields: Its fields' short names.
        placements: Its placements.
        origin_field: The field holding a connection's whole origin; ``''`` for any other origin.

    Returns:
        The member read; None when the type has none.

    Raises:
        CredentialTypeError: A form that is not one, or a place it may not stand.
    """
    # Present is checked, as the engine checks it: a null is no object, never "none"
    if 'grpcOrigin' not in schema:
        return None
    raw = schema['grpcOrigin']

    # Step 1: {"field": "$field", "derive": [rules]}, the last rule the fallback
    field_ref = raw.get('field') if isinstance(raw, Mapping) else None
    if (
        not isinstance(raw, Mapping)
        or set(raw) != {'field', 'derive'}
        or not isinstance(field_ref, str)
        or not _ORIGIN_FIELD.fullmatch(field_ref)
    ):
        raise CredentialTypeError(f'{where} {_GRPC_ORIGIN_FORM}')
    derive = raw['derive']
    if not isinstance(derive, list) or not 1 <= len(derive) <= MAX_GRPC_DERIVE:
        raise CredentialTypeError(f'{where} {_GRPC_ORIGIN_DERIVE}')
    rules: List[DeriveRule] = []
    for index, entry in enumerate(derive):
        rule = _derive_rule(entry)
        if rule is None:
            raise CredentialTypeError(f'{where} {_GRPC_ORIGIN_RULE.format(index=index + 1)}')
        rules.append(rule)
    if any(not rule.suffixes for rule in rules[:-1]) or rules[-1].suffixes:
        raise CredentialTypeError(f'{where} {_GRPC_ORIGIN_DERIVE}')

    # Step 2: where it may stand
    if schema.get('transport') == 'grpc':
        raise CredentialTypeError(f'{where} {_GRPC_ORIGIN_GRPC}')
    if any(p.kind == 'frame' for p in placements):
        raise CredentialTypeError(f'{where} {_GRPC_ORIGIN_FRAME}')
    if any(p.kind != 'header' for p in placements):
        raise CredentialTypeError(f'{where} {_GRPC_ORIGIN_HEADERS}')
    if not origin_field or 'regions' in schema:
        raise CredentialTypeError(f'{where} {_GRPC_ORIGIN_NOT_FIELD}')
    for other in ('customOrigin', 'originList', 'hostPattern'):
        if other in schema:
            raise CredentialTypeError(f'{where} {_GRPC_ORIGIN_BESIDE.format(other=other)}')
    if 'bodyTargets' in schema:
        raise CredentialTypeError(f'{where} {_GRPC_ORIGIN_BODY}')
    if 'grpcServices' not in schema:
        raise CredentialTypeError(f'{where} {_GRPC_ORIGIN_SERVICES}')

    # Step 3: its field, one of the type's plain ones
    name = field_ref[1:]
    if name not in fields:
        raise CredentialTypeError(f'{where} reads ${name}, which is none of its fields')
    sealed: Set[str] = set()
    _field_names(schema.get('properties'), [], where, secret=sealed)
    if name in sealed:
        raise CredentialTypeError(f'{where} {_GRPC_ORIGIN_SECRET.format(field=name)}')
    return GrpcOrigin(name, tuple(rules))


#: A gRPC URL's schemes, and the scheme each is sent as: grpcs and https over TLS, grpc and http cleartext.
GRPC_URL_SCHEMES: Mapping[str, str] = MappingProxyType(
    {'grpcs': 'https', 'https': 'https', 'grpc': 'http', 'http': 'http'}
)


def grpc_address(host: str, port: int, tls: bool) -> str:
    """
    A gRPC address as the gRPC relay takes an origin: ``https://host[:port]`` or ``http://host[:port]``.

    Args:
        host: The host: a name, or an address (an IPv6 one without brackets).
        port: The port; left out when it is the scheme's own (443, 80).
        tls: TLS (https) or cleartext (http).

    Returns:
        The origin.
    """
    scheme = 'https' if tls else 'http'
    netloc = f'[{host}]' if ':' in host else host
    return f'{scheme}://{netloc}' + ('' if port == _SCHEME_PORTS[scheme] else f':{port}')


def check_grpc_url(value: Any) -> Optional[str]:
    """
    A connection's own gRPC URL (a ``grpcOrigin`` field), as the gRPC relay sends to it.

    ``grpc``, ``grpcs``, ``http`` or ``https``, a host and an optional port
    (443 for TLS, 80 for cleartext when it names none), and nothing else:
    no user information, path, query or fragment. Where it may lead is
    checked as the relay connects, as for every origin.

    Args:
        value: The field's value.

    Returns:
        ``https://host[:port]`` or ``http://host[:port]``; None when it is not one.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or any(c.isspace() or ord(c) < 0x20 or c in '?#' for c in text):
        return None
    try:
        url = urlsplit(text)
        port = url.port
    except ValueError:
        return None
    scheme = GRPC_URL_SCHEMES.get(url.scheme)
    if scheme is None or not url.hostname or '@' in url.netloc or port == 0 or url.path not in ('', '/'):
        return None
    return grpc_address(url.hostname, port or _SCHEME_PORTS[scheme], scheme == 'https')


def derived_grpc_origin(spec: GrpcOrigin, origin: str) -> Optional[str]:
    """
    The gRPC address a ``grpcOrigin``'s rules give for a REST origin: the first rule that applies.

    A rule with suffixes applies when the REST host ends with one of them;
    the last, with none, always does. Its host is the REST host, with the
    rule's prefix before it or its label inserted after the first label;
    its port the rule's; TLS as the rule says, else as the REST origin's
    scheme. The unconverted weaviate node's own defaults:
    ``connect_to_weaviate_cloud`` (``grpc-<host>:443``, and
    ``<label>.grpc.<rest>:443`` on ``.weaviate.network``) and
    ``connect_to_local`` (the same host on ``grpc_port``, 50051).

    Args:
        spec: The type's ``grpcOrigin``.
        origin: The connection's REST origin (``https://host[:port][/base path]``).

    Returns:
        The address; None when the origin names no host.
    """
    parts = urlsplit(origin)
    host = parts.hostname or ''
    if not host:
        return None
    for rule in spec.derive:
        if rule.suffixes and not any(host.endswith(suffix) for suffix in rule.suffixes):
            continue
        name = host
        if rule.prefix:
            name = rule.prefix + host
        elif rule.insert:
            first, _, rest = host.partition('.')
            name = f'{first}.{rule.insert}.{rest}'
        return grpc_address(name, rule.port, rule.tls if rule.tls is not None else parts.scheme == 'https')
    return None


def grpc_origin_problem(ctype: 'CredentialType', fields: Mapping[str, Any]) -> Optional[Tuple[str, str]]:
    """
    Why a connection's own gRPC URL (``grpcOrigin``'s field) cannot be used, as it is saved: the field and a sentence.

    Args:
        ctype: The connection's type.
        fields: The plain fields given.

    Returns:
        ``(field, sentence)`` for a value that is not a gRPC URL
        (:func:`check_grpc_url`); None otherwise, an empty one included (the
        address is then derived from the connection's REST origin).
    """
    if ctype.grpc_origin is None:
        return None
    name = ctype.grpc_origin.field
    value = fields.get(name)
    if value is None or (isinstance(value, str) and not value.strip()) or check_grpc_url(value) is not None:
        return None
    return name, f'{name} is a gRPC URL (grpc, grpcs, http or https, a host and an optional port), or left empty'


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


def basic_auth_problem(ctype: 'CredentialType', values: Mapping[str, Any]) -> Optional[Tuple[str, str]]:
    """
    Why a connection's Basic user or password cannot be written: the field and a sentence; None when it can.

    The one check, made when a connection is saved (on the values given) and
    again when its grant is built and its placement written.

    Args:
        ctype: The connection's type.
        values: Its fields, plain and secret, by short name.

    Returns:
        ``(field, sentence)`` for a user holding ``:`` or a user or password
        outside Latin-1 (:meth:`BasicAuth.check`), naming the field, never
        its value; None otherwise, or for a type with no ``basic`` placement.
    """
    for placement in ctype.auth:
        if placement.basic is None:
            continue
        try:
            placement.basic.check(values.get)
        except ConnectionFieldError as error:
            return error.field, f"The {ctype.name} connection's {error}"
    return None


def _builtin(schema: Mapping[str, Any], key: str, where: str, known: FrozenSet[str], what: str) -> str:
    """
    A named built-in the type relies on (an OAuth flow), refused unless the proxy runs it.

    Returns:
        The name; ``''`` when the type names none.

    Raises:
        CredentialTypeError: A name that is not text, or one the proxy does not run, saying which.
    """
    # Text before the lookup: a list would raise TypeError, which
    # from_mapping(strict=False) does not catch
    name = schema.get(key, '')
    if not isinstance(name, str) or (name and name not in known):
        raise CredentialTypeError(f'{where}: {key} names {name!r}, which is no {what} the proxy runs yet')
    return name


def _when(raw: Any, where: str) -> Tuple[Tuple[str, Tuple[Any, ...]], ...]:
    """
    A frame placement's condition: ``{pointer: [values]}``, held as pairs of tuples so the type stays hashable.

    Raises:
        CredentialTypeError: Not a non-empty object of JSON pointers to non-empty lists of JSON scalars.
    """
    if not isinstance(raw, Mapping) or not raw:
        raise CredentialTypeError(f'{where} names the frames the key goes into: {{"/op": [2, 6]}}')
    pairs = []
    for pointer, values in raw.items():
        if not isinstance(pointer, str) or not pointer.startswith('/'):
            raise CredentialTypeError(f'{where} names frames by JSON pointer, not {pointer!r}')
        if (
            not isinstance(values, list)
            or not values
            or not all(v is None or isinstance(v, (str, int, float, bool)) for v in values)
        ):
            raise CredentialTypeError(f'{where} lists the values {pointer} may hold')
        pairs.append((pointer, tuple(values)))
    return tuple(pairs)


def _basic(
    raw: Mapping[str, Any], where: str, fields: Tuple[str, ...], secret: FrozenSet[str], kept: FrozenSet[str]
) -> BasicAuth:
    """
    A header placement's ``basic``: ``{"user": "$field", "password": "$field"}``, in place of its value.

    Its password is read as a login password is (:func:`_secret_password`):
    from a secret field, which declares ``"trim": false`` (a password's
    whitespace is its own, so a saved one is never trimmed, R376). The same
    check as the engine's (services.cpp, checkAuth and checkBasicPasswords),
    in the same words.

    Args:
        raw: The entry, a header placement holding ``basic``.
        where: What a refusal names.
        fields: The type's fields' short names.
        secret: The short names of its fields marked ``secret: true``.
        kept: The short names of its fields declaring ``"trim": false``.

    Returns:
        The user and password.

    Raises:
        CredentialTypeError: ``basic`` beside a value or an encoding; not
            exactly a user and a password each one ``$field``; a field the
            type does not have; a password read from a field that is not
            secret, or does not declare ``"trim": false``.
    """
    if 'value' in raw or 'encoding' in raw:
        raise CredentialTypeError(f'{where} {_BASIC_BESIDE}')
    basic = raw['basic']
    if not isinstance(basic, Mapping) or set(basic) != {'user', 'password'}:
        raise CredentialTypeError(f'{where} {_BASIC_FORM}')
    parts = []
    for key in ('user', 'password'):
        text = basic[key]
        if not isinstance(text, str) or not _ORIGIN_FIELD.fullmatch(text):
            raise CredentialTypeError(f'{where} {_BASIC_FORM}')
        parts.append(Template.parse(text, f"{where}'s basic {key}"))
    user, password = parts
    for template in parts:
        if template.names[0] not in fields:
            raise CredentialTypeError(f'{where} reads ${template.names[0]}, which is none of its fields')
    # A password is kept in the keyring, never in a plain field listed to everyone who sees the connection
    if password.names[0] not in secret:
        raise CredentialTypeError(
            f'{where} has a "basic" whose password reads ${password.names[0]}, a field without "secret": true - '
            'a password is read from a secret field only'
        )
    if password.names[0] not in kept:
        raise CredentialTypeError(
            f'{where} has a "basic" whose password reads ${password.names[0]}, a field without "trim": false - '
            'a password keeps its whitespace, so its field says so'
        )
    return BasicAuth(user, password)


def _placement(
    raw: Any,
    where: str,
    fields: Tuple[str, ...],
    required: FrozenSet[str] = frozenset(),
    secret: FrozenSet[str] = frozenset(),
    kept: FrozenSet[str] = frozenset(),
) -> Placement:
    """
    Read one ``auth`` entry.

    Args:
        raw: The entry.
        where: What a refusal names.
        fields: The type's fields' short names: the only names a value may read.
        required: The short names of the fields the type requires: none of
            them may be read by an optional placement.
        secret: The short names of its fields marked ``secret: true``: a
            ``basic`` password's field is one.
        kept: The short names of its fields declaring ``"trim": false``: a
            ``basic`` password's field is one.

    Returns:
        The placement.

    Raises:
        CredentialTypeError: An entry the proxy cannot apply: ``optional``
            on a placement that is not a ``header`` or ``query``, not true
            or false, or on one that reads a field the type requires; a
            ``basic`` that is not a header's, or not one the proxy can write
            (:func:`_basic`), among the rest.
    """
    # Step 1: an object of a known kind, holding only that kind's keys; the
    # kind is text before the lookup, which a list would make raise TypeError.
    # A Basic credential is a header's alone, said in the engine's words
    if not isinstance(raw, Mapping):
        raise CredentialTypeError(f'{where} is an object')
    kind = raw.get('type')
    if not isinstance(kind, str) or kind not in PLACEMENT_KEYS:
        raise CredentialTypeError(f'{where} is of type {", ".join(sorted(PLACEMENT_KEYS))}, not {kind!r}')
    if 'basic' in raw and kind != 'header':
        raise CredentialTypeError(f'{where} {_BASIC_HEADER_ONLY}')
    unknown = sorted(str(key) for key in raw if key not in PLACEMENT_KEYS[kind])
    if unknown:
        raise CredentialTypeError(f'{where} holds {", ".join(unknown)}, which a {kind} placement does not take')

    # Step 2: a signer the proxy runs, and the values it signs with, each a
    # template over the type's fields: every one it needs, none it does not take
    if kind == 'sign':
        name = raw.get('sign')
        signer = SIGNERS.get(name) if isinstance(name, str) else None
        if signer is None:
            raise CredentialTypeError(f'{where} names {name!r}, which is no signer the proxy knows')
        raw_values = raw.get('values', {})
        if not isinstance(raw_values, Mapping):
            raise CredentialTypeError(f'{where}\'s values are an object of templates, such as {{"key": "$apikey"}}')
        missing = sorted(signer.required - set(raw_values))
        if missing:
            raise CredentialTypeError(f'{where} gives the {name} signer no {", ".join(missing)}')
        extra = sorted(str(key) for key in raw_values if key not in signer.required | signer.optional)
        if extra:
            raise CredentialTypeError(f'{where} gives the {name} signer {", ".join(extra)}, which it does not take')
        values = []
        for key in sorted(raw_values):
            template = Template.parse(raw_values[key], f"{where}'s value {key}")
            unread = sorted(set(template.names) - set(fields))
            if unread:
                raise CredentialTypeError(
                    f"{where}'s value {key} reads {', '.join(unread)}, which is no field of the type"
                )
            values.append((key, template))
        return Placement(kind, signer=signer, values=tuple(values))

    # Step 3: the value (or a header's Basic user and password), reading only the type's fields, then where it goes
    basic = _basic(raw, where, fields, secret, kept) if 'basic' in raw else None
    value = None
    if basic is None:
        value = Template.parse(raw.get('value'), f"{where}'s value")
        unknown = sorted(set(value.names) - set(fields))
        if unknown:
            raise CredentialTypeError(f"{where}'s value reads {', '.join(unknown)}, which is no field of the type")
    reads = basic.names if basic is not None else value.names
    if kind in ('header', 'query'):
        # Optional: left out whole when a field it reads is missing or empty,
        # so it reads none the type requires. Said outright, never inferred
        # from "required", so no type takes keyless requests by an omission
        optional = raw.get('optional', False)
        if not isinstance(optional, bool):
            raise CredentialTypeError(f"{where}'s optional is true or false")
        demanded = sorted(set(reads) & required) if optional else []
        if demanded:
            raise CredentialTypeError(
                f'{where} is optional, but its value reads {", ".join(demanded)}, which the type requires'
            )
        name = raw.get('name')
        if not isinstance(name, str) or not name:
            raise CredentialTypeError(f'{where} names its {kind}')
        if kind == 'query' and not _QUERY_NAME.fullmatch(name):
            raise CredentialTypeError(f'{where} names {name!r}, which is not a query parameter name')
        encoding = ''
        if kind == 'header':
            if not _HEADER_NAME.fullmatch(name):
                raise CredentialTypeError(f'{where} names {name!r}, which is not a header name')
            if name.lower() in _RESERVED_HEADERS:
                raise CredentialTypeError(f'{where} names {name!r}, a header the proxy writes itself')
            name = name.lower()
            # Given, it names an encoding: an empty one is refused, as the engine refuses it
            encoding = raw.get('encoding', '')
            if 'encoding' in raw and encoding not in ENCODINGS:
                raise CredentialTypeError(f'{where} has the encoding {encoding!r}, not {", ".join(ENCODINGS)}')
        return Placement(kind, value, name=name, optional=optional, encoding=encoding, basic=basic)
    if kind == 'url':
        if not value.text.startswith('/') or any(c in value.text for c in '?#'):
            raise CredentialTypeError(f'{where}\'s value is a path prefix starting with "/", such as "/bot$token"')
        return Placement(kind, value)
    pointer = raw.get('pointer')
    if not isinstance(pointer, str) or not pointer.startswith('/'):
        raise CredentialTypeError(f'{where} names a JSON pointer, such as "/d/token", not {pointer!r}')
    return Placement(kind, value, pointer=pointer, when=_when(raw.get('when'), where))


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


def _checks(
    schema: Mapping[str, Any], where: str, fields: Tuple[str, ...], secret: FrozenSet[str]
) -> Tuple[Tuple[str, str], ...]:
    """
    Read a type's ``checks``: ``{"<secret field>": "<check>"}``, each check one of :data:`SECRET_CHECKS`.

    The same check as the engine's (services.cpp, checkChecks and
    resolveCredentialType), in the same words and order: the member's
    shape, then each check's name, then each field the type has, then each
    one secret. Fields are read in name order, as the engine's JSON lists
    an object's members.

    Args:
        schema: The type's schema.
        where: What a refusal names.
        fields: The type's fields' short names.
        secret: The short names of its fields marked ``secret: true``.

    Returns:
        Each field and its check, by field; empty when the type names none.

    Raises:
        CredentialTypeError: Not an object of one or more fields, each
            naming a check as text; a check that is none of
            :data:`SECRET_CHECKS`; a field the type does not have, or one
            that is not secret.
    """
    raw = schema.get('checks')
    if raw is None:
        return ()
    if not isinstance(raw, Mapping) or not raw or any(not isinstance(check, str) for check in raw.values()):
        raise CredentialTypeError(f'{where} {_CHECKS_FORM}')
    names = sorted(raw)
    for name in names:
        if raw[name] not in SECRET_CHECKS:
            raise CredentialTypeError(
                f'{where} has a "checks" naming {raw[name]}, which is no check the proxy makes '
                f'({", ".join(sorted(SECRET_CHECKS))})'
            )
    for name in names:
        if name not in fields:
            raise CredentialTypeError(f'{where} reads ${name}, which is none of its fields')
    for name in names:
        if name not in secret:
            raise CredentialTypeError(
                f'{where} has a "checks" on ${name}, a field without "secret": true - '
                'a check is made of a secret field only'
            )
    return tuple((name, raw[name]) for name in names)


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


def _shared_headers(
    placements: Tuple[Placement, ...], one_of: Tuple[Tuple[str, ...], ...], where: str
) -> Tuple[Placement, ...]:
    """
    Refuse two placements writing one header unless no connection can write both, and mark the ones that share.

    Two may share a header only when both are optional and each reads every
    field of a different ``oneOf`` group (:attr:`Placement.gate`): a
    connection writing one holds that one's group, and holds exactly one,
    so never both (ArangoDB's Basic user beside its ``bearer $token``). The
    same check as the engine's (services.cpp, checkSharedHeaders), in the
    same words.

    Args:
        placements: The type's placements, read.
        one_of: Its ``oneOf`` groups.
        where: What a refusal names.

    Returns:
        The placements, each one on a shared header marked ``shared``.

    Raises:
        CredentialTypeError: Two placements on one header that a connection could write together.
    """
    by_name: Dict[str, List[int]] = {}
    for index, placement in enumerate(placements):
        if placement.kind == 'header':
            by_name.setdefault(placement.name, []).append(index)

    def groups_of(placement: Placement) -> List[Tuple[str, ...]]:
        """The groups whose every field the placement's gate reads."""
        return [group for group in one_of if set(group) <= placement.gate]

    shared: Set[int] = set()
    for name, indexes in by_name.items():
        for first, second in combinations(indexes, 2):
            one, two = placements[first], placements[second]
            apart = any(a != b for a in groups_of(one) for b in groups_of(two))
            if not (one.optional and two.optional and apart):
                raise CredentialTypeError(f'{where} {_SHARED_HEADER.format(name=name)}')
            shared.update((first, second))
    return tuple(replace(p, shared=True) if index in shared else p for index, p in enumerate(placements))


def _regions(schema: Mapping[str, Any], where: str, placements: Tuple[Placement, ...]) -> Tuple[Region, ...]:
    """
    A type's regions, checked as the engine checks them, with the ``region`` field the engine adds.

    Args:
        schema: The resolved type.
        where: What a refusal names.
        placements: Its placements, already read.

    Returns:
        The regions, in order; empty for a type without them.

    Raises:
        CredentialTypeError: Regions beside an origin or a frame placement;
            not 1 to 16 of ``{id, label, origin}``; an id that is no
            built-in's name or is named twice; an empty label; an origin
            :func:`check_region_origin` refuses; a base path in any region
            of a type that signs; or a ``region`` field that is not exactly
            the one the engine adds (a type declares none).
    """
    # Step 1: in place of an origin, 1 to 16 of them; a frame's socket opens at a fixed origin
    if 'regions' not in schema:
        return ()
    if 'origin' in schema:
        raise CredentialTypeError(f'{where}: a type with regions has no origin; each region names its own')
    raw = schema['regions']
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_REGIONS:
        raise CredentialTypeError(f'{where}: regions lists 1 to {MAX_REGIONS} regions')
    if any(p.kind == 'frame' for p in placements):
        raise CredentialTypeError(
            f'{where}: a type that takes its credential in a frame has a fixed origin, not regions'
        )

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

    # Step 3: a type that signs reaches a service's root in every region: its
    # signer refuses a pathed endpoint at every request, so it is refused here
    if any(p.kind == 'sign' for p in placements):
        for region in regions:
            if urlsplit(region.origin).path not in ('', '/'):
                raise CredentialTypeError(
                    f"{where}: region {region.id}'s origin has a base path, which a signing type's requests "
                    'cannot carry (the signer refuses a pathed endpoint)'
                )

    # Step 4: the one region field, as the engine adds it among the type's own: never one the type declares,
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


def _host_template(
    schema: Mapping[str, Any], where: str, fields: Tuple[str, ...], placements: Tuple[Placement, ...]
) -> Optional[HostTemplate]:
    """
    A type's origin as a host template, checked as the engine checks it; ``hostLabels`` only beside one.

    Args:
        schema: The resolved type.
        where: What a refusal names.
        fields: Its fields' short names.
        placements: Its placements, already read.

    Returns:
        The template; None when the origin is none.

    Raises:
        CredentialTypeError: ``hostLabels`` without a template, or not 1 to
            4; an origin holding a ``$`` that is no whole field and no
            template (http, a port, path, query or user information, two
            fields, a field not the leftmost labels, a one-label suffix); a
            field the type does not declare, one that is not one field at
            its top level, or one that is no plain string; a sign or a frame
            placement beside it.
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

    # Step 4: placed, never signed or framed (regions beside it are refused by _regions)
    if any(p.kind in ('sign', 'frame') for p in placements):
        raise CredentialTypeError(f'{where}: a host template origin takes no sign or frame placement')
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

    # Step 3: where its credential goes; an optional placement reads no field it requires,
    # and a Basic password is read from a secret field that keeps its whitespace
    auth = schema.get('auth')
    if not isinstance(auth, list) or not auth:
        raise CredentialTypeError(f'{where}: auth lists where the credential goes')
    sealed_fields: Set[str] = set()
    kept_fields: Set[str] = set()
    _field_names(schema.get('properties'), [], where, secret=sealed_fields, kept=kept_fields)
    placements = tuple(
        _placement(
            entry,
            f'{where}: auth entry {index + 1}',
            fields,
            required,
            frozenset(sealed_fields),
            frozenset(kept_fields),
        )
        for index, entry in enumerate(auth)
    )
    frames = [p for p in placements if p.kind == 'frame']
    if frames and len(frames) != len(placements):
        raise CredentialTypeError(f'{where}: a type that takes its credential in a frame takes it nowhere else')
    if len([p for p in placements if p.kind == 'url']) > 1:
        raise CredentialTypeError(f'{where}: auth holds one url placement at most')
    if any(p.kind == 'sign' for p in placements) and len(placements) != 1:
        raise CredentialTypeError(f'{where}: a type whose requests are signed takes its credential nowhere else')

    # Step 3b: the groups of fields a connection holds exactly one of, and the headers two
    # placements write, each kept apart by them
    one_of = _one_of(schema, where, fields, required)
    placements = _shared_headers(placements, one_of, where)

    # Step 3c: the checks made of its secret fields when a connection is saved
    checks = _checks(schema, where, fields, frozenset(sealed_fields))

    # Step 4: its origin, fixed or a connection's field; a frame socket opens before any grant, so it is fixed.
    # A type may instead offer regions, or build its host from a field (a host template)
    regions = _regions(schema, where, placements)
    host_template = _host_template(schema, where, fields, placements)
    origin = schema.get('origin')
    field_match = _ORIGIN_FIELD.fullmatch(origin) if isinstance(origin, str) else None
    if regions or host_template is not None:
        fixed, origin_field = '', ''
    elif field_match is not None:
        if frames:
            raise CredentialTypeError(f'{where}: a type that takes its credential in a frame has a fixed origin')
        fixed, origin_field = '', field_match.group(1)
        if origin_field not in fields:
            raise CredentialTypeError(f'{where}: origin reads {origin_field}, which is no field of the type')
    else:
        fixed, origin_field = check_fixed_origin(origin, f'{where}: origin'), ''

    # Step 5: the client's base path
    client_base = _text(schema, 'clientBase', where)
    if client_base and (not client_base.startswith('/') or any(c.isspace() or c in '?#' for c in client_base)):
        raise CredentialTypeError(f'{where}: clientBase is a path starting with "/", not {client_base!r}')

    # Step 6: its rules and where its bodies name targets; $scopes, and a
    # body's targets, only where there are scopes to stand for
    try:
        allow = parse_rules(schema['allow'], 'allow', allow=True) if 'allow' in schema else None
        deny = parse_rules(schema.get('deny', []), 'deny', allow=False)
        body_targets = parse_body_targets(schema['bodyTargets'], 'bodyTargets') if 'bodyTargets' in schema else ()
        object_paths = parse_object_paths(schema['objectPaths'], 'objectPaths') if 'objectPaths' in schema else ()
    except RuleError as error:
        raise CredentialTypeError(f'{where}: {error}') from None
    if object_paths and not scoped:
        raise CredentialTypeError(
            f'{where}: objectPaths names where an object follows a scope, but the type has no {name}.scopes'
        )
    if object_paths and frames:
        raise CredentialTypeError(f'{where}: a type that takes its credential in a frame has no objectPaths')
    if not scoped and any(rule.url and SCOPES in rule.url for rule in (*(allow or ()), *deny)):
        raise CredentialTypeError(f'{where}: a rule names {SCOPES}, but the type has no {name}.scopes')
    if not scoped and body_targets:
        raise CredentialTypeError(
            f'{where}: bodyTargets names where a body names a target, but the type has no {name}.scopes'
        )
    # Patterns only where a scope is a path segment the object path judges
    # strictly, before any rule (a bucket, a container); the engine says the same
    scope_patterns = schema.get('scopePatterns', False)
    if not isinstance(scope_patterns, bool):
        raise CredentialTypeError(f'{where} has a "scopePatterns" that is not true or false')
    if scope_patterns and not object_paths:
        raise CredentialTypeError(
            f'{where} has "scopePatterns" but no "objectPaths": a pattern names the scope an object path starts with'
        )
    # The account's listing, filtered to a grant's patterns: one the relay knows, on a type that takes patterns
    scope_listing = schema.get('scopeListing', '')
    if not isinstance(scope_listing, str) or (scope_listing and scope_listing not in LISTINGS):
        raise CredentialTypeError(
            f'{where} has a "scopeListing" that names no listing the proxy filters '
            '(s3-list-buckets or azure-list-containers)'
        )
    if scope_listing and not scope_patterns:
        raise CredentialTypeError(
            f'{where} has "scopeListing" but no "scopePatterns": a listing is filtered to the connection\'s patterns'
        )

    # Step 7: the named built-ins: its usage parser, whether it asks a stream
    # for its usage, and its OAuth flows
    usage = schema.get('usage', '')
    if not isinstance(usage, str) or (usage and usage not in USAGE_KINDS):
        raise CredentialTypeError(f'{where}: usage names {usage!r}, which is no usage parser the proxy runs')
    include_usage = schema.get('includeUsage', False)
    if not isinstance(include_usage, bool):
        raise CredentialTypeError(f'{where}: includeUsage is true or false')
    if include_usage and usage != INCLUDE_USAGE_PARSER:
        raise CredentialTypeError(
            f'{where}: includeUsage asks a stream for its usage, which the proxy does for {INCLUDE_USAGE_PARSER} only'
        )
    # Step 8: its token trade, which reads fields the type declares and mints
    # fields its placements write; then the person's sign-in and its refresh,
    # which the proxy does not run yet
    token_flow = None
    flow_name = schema.get('token', '')
    if not isinstance(flow_name, str):
        raise CredentialTypeError(f'{where}: token names {flow_name!r}, which is no OAuth flow the proxy runs yet')
    if flow_name:
        token_flow = FLOWS.get(flow_name)
        if token_flow is None:
            raise CredentialTypeError(f'{where}: token names {flow_name!r}, which is no OAuth flow the proxy runs yet')
        undeclared = sorted((token_flow.required | token_flow.provides) - set(fields))
        if undeclared:
            raise CredentialTypeError(
                f'{where}: its {flow_name} token flow reads or mints {", ".join(undeclared)}, which is no field of the type'
            )
        # A field the flow reads as a secret (a client secret, a key file) is
        # declared secret: a plain one would be stored unsealed and listed (R318)
        sealed: Set[str] = set()
        _field_names(schema.get('properties'), [], where, secret=sealed)
        plain = sorted(token_flow.secret - sealed)
        if plain:
            raise CredentialTypeError(
                f'{where}: its {flow_name} token flow reads {", ".join(plain)} as a secret, which the type '
                'declares as a plain field ("secret": true is missing)'
            )
    for key in ('authorize', 'refresh'):
        _builtin(schema, key, where, OAUTH_FLOWS, 'OAuth flow')

    # Step 8b: its transport. A gRPC type's credential is gRPC metadata, so
    # header placements only; its requests are protobuf streams to fixed
    # method paths, so no client base, no body targets, no usage tap and no
    # query; and the services it lists are how the gRPC relay picks it
    transport, grpc_services, grpc_metadata = _transport(
        schema, where, placements, allow, deny, client_base, body_targets, usage
    )
    # No regions or host template on a gRPC type yet (R269 beside E4): the
    # relay's origin rules were built for one fixed or field origin
    if transport == 'grpc' and (regions or host_template is not None):
        raise CredentialTypeError(f'{where}: a grpc type takes no regions or host template (yet)')

    # Step 8c: served unprefixed on the HTTP listener as well. Such a request
    # names no type, so its label comes from the hooks' header only: a type
    # whose key goes in a query or the path (where a label could sit in a
    # request no hook built), in a frame or a signature, is not served so
    unprefixed = schema.get('unprefixed', False)
    if not isinstance(unprefixed, bool):
        raise CredentialTypeError(f'{where}: unprefixed is true or false')
    if unprefixed:
        kinds = sorted({p.kind for p in placements if p.kind != 'header'})
        if kinds:
            raise CredentialTypeError(
                f'{where}: an unprefixed type takes its credential in headers only, not {", ".join(kinds)}'
            )

    # Step 8d: its store's own TLS (O7): a CA, and on a signing type the switch that turns the check off
    tls = _tls(schema, where, fields, placements)

    # Step 8e: a field where a connection may name its own origin (a self-hosted endpoint, an emulator)
    custom_origin_field = _custom_origin(schema, where, fields, placements)

    # Step 8f: the port a connection's own URL goes to when it names none
    default_port = _default_port(schema, where, origin_field, placements)

    # Step 8f2: how many origins a connection's origin field may hold, which the relay fails over among
    origin_list = _origin_list(schema, where, origin_field, placements)

    # Step 8f3: the hosts a request may name in x-rr-host, in place of the type's origin
    host_patterns = _host_pattern(schema, where, placements)

    # Step 8f4: an HTTP type's second address, where its gRPC calls go (Weaviate's gRPC beside its REST)
    grpc_origin = _grpc_origin(schema, where, fields, placements, origin_field)

    # Step 8g: its own upstream timeouts, where its provider is slower than the relay's defaults
    timeouts = _timeouts(schema, where, protocol=None)

    # Step 8h: the hosts a labelled CONNECT tunnel for its connection may reach (R295)
    connect_hosts = _connect(schema, where, fields)

    # Step 9: what its rules judge is what the relay holds when it judges: a
    # request is judged before a token is minted (with a stand-in where the
    # minted fields go, so a refused request mints nothing) and before it is
    # signed. A rule on a header or query parameter a placement writes from
    # a minted field would judge the stand-in, and one on a header the signer
    # writes would judge nothing, refusing what the request as sent passes
    judged = {
        (kind, name.lower())
        for rule in (*(allow or ()), *deny)
        for kind, conditions in (('header', rule.headers), ('query', rule.query))
        for name, _ in conditions
    }
    if token_flow is not None:
        minted_at = {
            (placement.kind, placement.name.lower())
            for placement in placements
            if placement.kind in ('header', 'query') and set(placement.reads) & token_flow.provides
        }
        clash = sorted(f'{kind} {name}' for kind, name in minted_at & judged)
        if clash:
            raise CredentialTypeError(
                f'{where}: a rule judges the {", ".join(clash)} its {flow_name} token flow mints, '
                'which the proxy judges before the token is minted'
            )
    signer = next((p.signer for p in placements if p.kind == 'sign' and p.signer is not None), None)
    if signer is not None:
        clash = sorted(name for kind, name in judged if kind == 'header' and name in signer.drops)
        if clash:
            raise CredentialTypeError(
                f'{where}: a rule judges the {", ".join(clash)} header, which the {signer.name} signer '
                'writes after the rules judge a request'
            )

    # Step 9: its Test (R344 group 4b): requests a person asks for, of a form the proxy can send
    rule_set = RuleSet(allow, deny, scoped, scope_patterns)
    # Absent is none; present, even null, is read (the engine refuses "test": null too)
    test = _read_test(schema, 'test', f'{where}: test', transport, scoped, listing=False)
    test_list = _read_test(schema, 'testList', f'{where}: testList', transport, scoped, listing=True)
    if test_list is not None and not scoped:
        raise CredentialTypeError(f'{where}: testList lists what a scope names, but the type has no {name}.scopes')

    # Step 9b (R374): a scoped test is run for each target a connection grants, and only an
    # allow rule whose url names $scopes ties a request to those targets: without one, the
    # type's rules could let its test reach a target the connection does not grant. Before
    # the test is judged (Step 10), so both parsers refuse such a type in these same words
    # (services.cpp, checkTypeShape)
    for key, read in (('test', test), ('testList', test_list)):
        if read is not None and read.scoped and not any(rule.url and SCOPES in rule.url for rule in allow or ()):
            raise CredentialTypeError(
                f'{where} has a scoped "{key}" but no "allow" rule whose url names {SCOPES}, '
                'so its test could reach a target the connection does not grant'
            )

    ctype = CredentialType(
        name=name,
        auth=placements,
        rules=rule_set,
        test=test,
        test_list=test_list,
        body_targets=body_targets,
        object_paths=object_paths,
        tls=tls,
        custom_origin_field=custom_origin_field,
        scope_listing=scope_listing,
        default_port=default_port,
        origin_list=origin_list,
        timeouts=timeouts,
        untrimmed=frozenset(untrimmed),
        origin=fixed,
        origin_field=origin_field,
        client_base=client_base,
        usage=usage,
        include_usage=include_usage,
        label=_text(schema, 'label', where),
        description=_text(schema, 'description', where),
        fields=fields,
        token_flow=token_flow,
        regions=regions,
        host_template=host_template,
        transport=transport,
        grpc_services=grpc_services,
        grpc_metadata=grpc_metadata,
        unprefixed=unprefixed,
        one_of=one_of,
        connect_hosts=connect_hosts,
        checks=checks,
        host_patterns=host_patterns,
        grpc_origin=grpc_origin,
    )

    # Step 10: each test judged by the very function a live request is, so a test
    # can never do what the type forbids
    _judge_test(ctype, test, f'{where}: test', judged)
    _judge_test(ctype, test_list, f'{where}: testList', judged)
    return ctype


def _token(text: str) -> bool:
    """Whether a header name is an HTTP token (RFC 9110's tchar), as the engine's parser checks one."""
    return bool(text) and all(c in _TOKEN_CHARS for c in text)


def _fixed_text(text: str) -> bool:
    """Whether a header value is fixed printable ASCII text: a space, no other control, no ``$`` (no field)."""
    return all(' ' <= c <= '~' for c in text) and '$' not in text


def _read_test(
    schema: Mapping[str, Any], key: str, where: str, transport: str, scoped: bool, *, listing: bool
) -> Optional[TypeTest]:
    """
    A type's ``test`` or ``testList``: one fixed request of a form the proxy can send.

    The engine's parser (``services.cpp`` ``checkTypeTest``) refuses exactly
    the same forms with the same reason (:data:`TEST_REASONS`), as the shared
    case table ``testdata/contracts/type_test_cases.json`` pins for both.
    Whether a scoped type's test names its target, and whether the type's own
    rules permit it (:func:`_judge_test`, once the type is built), are this
    parser's alone: the engine has no rule evaluator.

    Args:
        schema: The type as authored.
        key: The member: ``test`` or ``testList``. Absent, there is none;
            present, even null, it is read (null is no object).
        where: What a refusal names (``... test`` or ``... testList``).
        transport: The type's transport: an HTTP test for ``http``, a gRPC one for ``grpc``.
        scoped: Whether the type has scopes: its ``test`` then names
            :data:`TEST_SCOPE`, and its ``testList`` never does.
        listing: It is ``testList``.

    Returns:
        The test, or None when absent.

    Raises:
        CredentialTypeError: A member the form does not take, a method, path,
            header, body, status or gRPC method it cannot send, or a target
            named where it may not be or missing where it must be.
    """
    if key not in schema:
        return None
    raw = schema[key]

    def refuse(reason: str) -> CredentialTypeError:
        return CredentialTypeError(f'{where}: {reason}')

    if not isinstance(raw, Mapping):
        raise refuse(TEST_REASONS['object'])

    # The gRPC form: a unary method, a fixed message
    if transport == 'grpc':
        unknown = sorted(str(key) for key in raw if key not in TEST_GRPC_KEYS)
        if unknown:
            raise refuse(TEST_REASONS['grpc_member'].format(member=unknown[0]))
        method = raw.get('grpc')
        if not isinstance(method, str) or not _GRPC_METHOD.fullmatch(method):
            raise refuse(TEST_REASONS['grpc_method'])
        request = _test_bytes(raw.get('request', ''))
        if request is None:
            raise refuse(TEST_REASONS['grpc_request'])
        status_field = raw.get('statusField', False)
        if not isinstance(status_field, bool):
            raise refuse(TEST_REASONS['grpc_status_field'])
        return TypeTest(grpc=method, request=request, status_field=status_field)

    # The HTTP form
    unknown = sorted(str(key) for key in raw if key not in TEST_HTTP_KEYS)
    if unknown:
        raise refuse(TEST_REASONS['http_member'].format(member=unknown[0]))
    method = raw.get('method')
    # A string first: a list is no method, and no TypeError from the set (CodeRabbit)
    if not isinstance(method, str) or method not in TEST_METHODS:
        raise refuse(TEST_REASONS['method'])
    path = raw.get('path')
    if not isinstance(path, str) or not path.startswith('/') or any(not ('!' <= c <= '~') or c == '#' for c in path):
        raise refuse(TEST_REASONS['path'])
    segments = path.split('?', 1)[0].split('/')
    named = segments.count(TEST_SCOPE)
    # Every $scope written is one whole segment of the route: none in a segment's text or the query
    if '$' in path.replace(TEST_SCOPE, '') or named > 1 or path.count(TEST_SCOPE) != named:
        raise refuse(TEST_REASONS['scope'])
    headers_raw = raw.get('headers', {})
    if not isinstance(headers_raw, Mapping) or not all(
        isinstance(name, str) and _token(name) and isinstance(value, str) and _fixed_text(value)
        for name, value in headers_raw.items()
    ):
        raise refuse(TEST_REASONS['headers'])
    headers = tuple((name.lower(), value) for name, value in headers_raw.items())
    body, content_type = b'', ''
    if 'body' in raw:
        body_raw = raw['body']
        if not isinstance(body_raw, Mapping) or set(body_raw) - {'contentType', 'text', 'base64'}:
            raise refuse(TEST_REASONS['body'])
        content_type = body_raw.get('contentType')
        if not isinstance(content_type, str) or not content_type or not _fixed_text(content_type):
            raise refuse(TEST_REASONS['body_content_type'])
        if ('text' in body_raw) == ('base64' in body_raw):
            raise refuse(TEST_REASONS['body_one_of'])
        if 'text' in body_raw:
            if not isinstance(body_raw['text'], str):
                raise refuse(TEST_REASONS['body_text'])
            body = body_raw['text'].encode('utf-8')
        else:
            decoded = _test_bytes(body_raw['base64'])
            if decoded is None:
                raise refuse(TEST_REASONS['body_base64'])
            body = decoded
    expect = raw.get('expect', [])
    if not isinstance(expect, list) or not all(
        isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599 for status in expect
    ):
        raise refuse(TEST_REASONS['expect'])

    # This parser's alone: where the target goes (the engine reads no scopes)
    if scoped and not listing and not named:
        raise refuse(f"a scoped type's test names {TEST_SCOPE}, the target it is run for")
    if named and (listing or not scoped):
        raise refuse(f"names {TEST_SCOPE}, which only a scoped type's test, not a listing, may name")
    return TypeTest(
        method=method,
        path=path,
        headers=headers,
        body=body,
        content_type=content_type,
        expect=tuple(expect),
    )


def _judge_test(ctype: CredentialType, test: Optional[TypeTest], where: str, judged: Set[Tuple[str, str]]) -> None:
    """
    Refuse a type whose own rules would refuse its test, judged by the very function a live request is.

    :func:`~ai.egress.http_relay.check_request` with the request as the Test
    sends it: a scoped test for each of several unlike targets granted
    (:data:`TEST_SAMPLE_SCOPES`), any other with none; its fixed headers and
    content type; for a gRPC test ``POST`` and its method's path, as the gRPC
    relay judges one. So its deny readings (a decoded or merged path, R337;
    an object path's most lenient reading and its refusals, R261) and its
    ambiguity checks apply, and a test can never do what the type forbids.

    Only a refusal that does not rest on a connection refuses the type:
    one that some sample target escapes depends on the target, and one that
    lifts once the conditions on what the credential writes (its headers
    and query parameters, absent until a connection is there) are set aside
    depends on the credential. The live relay decides both, per request. A
    gRPC test names a service the type serves.

    A scoped test must also be refused for a target the connection does not
    grant (R374): judged for :data:`TEST_SAMPLE_SCOPE` with no target granted,
    and with only :data:`TEST_OTHER_SCOPE` granted, on the rules as they are
    and with the conditions on what the credential writes set aside, a
    request any of those lets through refuses the type.

    Args:
        ctype: The type, as parsed.
        test: Its test or listing test; None for none.
        where: What a refusal names.
        judged: ``(kind, name)`` of every header and query parameter the type's rules judge.

    Raises:
        CredentialTypeError: The type's rules refuse the request, let a
            scoped one through for a target not granted, or a gRPC test
            names a service the type does not serve.
    """
    if test is None:
        return
    # The relay's own judgement, imported here: the relay imports this module
    from .http_relay import Refused, check_request, header_values_in

    if test.grpc:
        # The gRPC relay finds a call's type by its service: one the type does not serve reaches none
        service = test.grpc.split('/')[1]
        if service not in ctype.grpc_services:
            raise CredentialTypeError(f'{where}: names the gRPC service {service}, which the type does not serve')
    headers = [*test.headers, *([('content-type', test.content_type)] if test.content_type else [])]
    method = 'POST' if test.grpc else test.method

    def refusal(
        judged_type: CredentialType, scope: Optional[str], granted: Optional[Tuple[str, ...]] = None
    ) -> Optional[Any]:
        """
        The relay's refusal of the test as sent for one target (None: unscoped), or None when it passes.

        The grant is that target alone, or none for an unscoped test; ``granted``,
        when given, names the targets granted in its place (R374).
        """
        if test.grpc:
            path, query = test.grpc, ''
        else:
            path, _, query = test.target(scope or '').partition('?')
        if granted is None:
            granted = (scope,) if scope is not None else ()
        try:
            check_request(judged_type, granted, method, path, header_values_in(headers), query)
        except Refused as refused:
            return refused
        return None

    # The type's rules with every condition on what the credential writes (its headers and
    # query parameters, absent until a connection is there) set aside, when any rule has one;
    # None when none does
    headers_written = {placement.name.lower() for placement in ctype.placements('header')}
    query_written = {placement.name.lower() for placement in ctype.placements('query')}
    loosened: Optional[CredentialType] = None
    if any(
        (kind == 'header' and name in headers_written) or (kind == 'query' and name in query_written)
        for kind, name in judged
    ):
        loosened = replace(ctype, rules=_without_credential(ctype.rules, headers_written, query_written))

    # R374: a scoped test is sent only for a target the connection grants, so the type's own
    # rules must refuse it for a target granted none (no target, or only another one). Judged
    # first, before any verdict below lets the type through, on the rules as they are and,
    # where they judge what the credential writes, with those conditions set aside as well:
    # a live request carries the credential, so a rule that needs it may let one through there
    if test.scoped:
        for judged_type in (ctype,) if loosened is None else (ctype, loosened):
            for granted in ((), (TEST_OTHER_SCOPE,)):
                if refusal(judged_type, TEST_SAMPLE_SCOPE, granted) is None:
                    raise CredentialTypeError(
                        f"{where}: the type's own rules let its test reach a target the connection "
                        f'does not grant ({method} {test.path})'
                    )

    # A scoped test is judged for several unlike targets, any of which a connection may
    # list: a refusal some target escapes depends on the target (a deny on a name, say),
    # so the live relay decides it per target; one that holds for every target does not
    # (CodeRabbit on #3705)
    scopes: Tuple[Optional[str], ...] = TEST_SAMPLE_SCOPES if test.scoped else (None,)
    refused = [refusal(ctype, scope) for scope in scopes]
    if not all(refused):
        return

    # A rule on a header or query parameter the credential writes judges a value only a
    # connection has. Judged again with those conditions set aside (an allow rule's
    # dropped, a deny rule holding one left out), a test some target then passes was
    # refused over the credential alone: the live relay decides it, and the type is not
    # refused here (CodeRabbit on #3705)
    if loosened is not None and not all(refusal(loosened, scope) for scope in scopes):
        return

    raise CredentialTypeError(
        f"{where}: the type's own rules refuse its test, {method} {test.grpc or test.path} ({refused[0].code})"
    )


def _without_credential(rules: RuleSet, headers: Set[str], query: Set[str]) -> RuleSet:
    """
    A type's rules with every condition on what the credential writes set aside.

    An allow rule's conditions on these headers and query parameters are
    dropped; a deny rule holding one is left out. The result is a request's
    verdict when nothing turns on the values the credential writes
    (:func:`_judge_test`).
    """

    def loosen(rule: Any) -> Any:
        return replace(
            rule,
            headers=tuple((name, expression) for name, expression in rule.headers if name not in headers),
            query=tuple((name, expression) for name, expression in rule.query if name not in query),
        )

    def holds_one(rule: Any) -> bool:
        return any(name in headers for name, _ in rule.headers) or any(name in query for name, _ in rule.query)

    allow = None if rules.allow is None else tuple(loosen(rule) for rule in rules.allow)
    deny = tuple(rule for rule in rules.deny if not holds_one(rule))
    return RuleSet(allow, deny, rules.scoped)


def _test_bytes(raw: Any) -> Optional[bytes]:
    """A test's fixed bytes, written as base64 (empty text is none); None for text that is not base64."""
    if not isinstance(raw, str):
        return None
    try:
        return base64.b64decode(raw, validate=True)
    except (ValueError, TypeError):
        return None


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


def _redis_tls_field(properties: Any, where: str) -> None:
    """
    Check a redis type's TLS field: its plain boolean ``tls`` flag (:data:`REDIS_TLS_FIELD`), and no ``sslmode``.

    Redis's TLS is direct (rediss), on or off: the login lane reads the flag
    (``login.lane.redis_sslmode``), on as ``verify-full``. An ``sslmode``
    field would be shown on the connection's form and never read, so a
    connection's owner could pick verify-full and get plain text. The same
    check as the engine's (services.cpp), in the same words.

    Args:
        properties: The type's expanded fields, already read by :func:`_fields`.
        where: What a refusal names.

    Raises:
        CredentialTypeError: An ``sslmode`` field, or a ``tls`` field that is
            not ``"type": "boolean"`` or is secret.
    """
    found: List[Mapping[str, Any]] = []
    _fields_named(properties, 'sslmode', found)
    if found:
        raise CredentialTypeError(
            f'{where} speaks redis, whose TLS is its boolean {REDIS_TLS_FIELD} field (rediss): it takes no sslmode field'
        )
    _fields_named(properties, REDIS_TLS_FIELD, found)
    if any(prop.get('type') != 'boolean' or prop.get('secret') is True for prop in found):
        raise CredentialTypeError(
            f"{where} has a {REDIS_TLS_FIELD} field that is not a plain boolean: a redis type's TLS is on or off"
        )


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

    # Step 3b: a redis type's TLS is its boolean tls flag, never an sslmode the lane would not read
    if protocol == 'redis':
        _redis_tls_field(schema['properties'], where)

    # Step 3c: the checks made of its secret fields when a connection is saved
    checks = _checks(schema, where, fields, frozenset(secret))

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
        auth=(),
        rules=RuleSet(scoped=True),
        label=_text(schema, 'label', where),
        description=_text(schema, 'description', where),
        fields=fields,
        protocol=protocol,
        login_origin=login_origin,
        login=login,
        read_tier=read_tier,
        timeouts=_timeouts(schema, where, protocol=protocol),
        untrimmed=frozenset(untrimmed),
        checks=checks,
    )


def _transport(
    schema: Mapping[str, Any],
    where: str,
    placements: Tuple[Placement, ...],
    allow: Any,
    deny: Any,
    client_base: str,
    body_targets: Tuple[BodyTarget, ...],
    usage: str,
) -> Tuple[str, Tuple[str, ...], Tuple[str, ...]]:
    """
    Read a type's ``transport`` and, for ``grpc`` or an HTTP type with a ``grpcOrigin``, its ``grpcServices`` and ``grpcMetadata``.

    Args:
        schema: The type's schema.
        where: What a refusal names.
        placements: Its placements, read.
        allow: Its allow rules, read (None when it has none).
        deny: Its deny rules, read.
        client_base: Its client base, read.
        body_targets: Its body targets, read.
        usage: Its usage parser's name, read.

    Returns:
        ``(transport, the gRPC services it serves, the engine metadata it lets through)``.

    Raises:
        CredentialTypeError: A transport the proxy has no relay for; a
            ``grpcServices`` or ``grpcMetadata`` on an HTTP type with no
            ``grpcOrigin``; a gRPC type
            with a non-header placement, a client base, body targets (an
            empty list included), a usage parser, a rule on the query, no
            well-formed services, metadata names that are not header names,
            or that name a credential, a slot or a header the proxy writes;
            or one that is also unprefixed.
    """
    # Step 1: the transport, HTTP unless it says otherwise
    transport = schema.get('transport', 'http')
    if not isinstance(transport, str) or transport not in TRANSPORTS:
        raise CredentialTypeError(f'{where}: transport is {" or ".join(TRANSPORTS)}, not {transport!r}')
    if transport == 'http':
        # An HTTP type that serves its gRPC address too (grpcOrigin) lists its services and
        # metadata as a gRPC type does; with none listed, _grpc_origin refuses it
        if 'grpcOrigin' in schema:
            if 'grpcServices' not in schema:
                return transport, (), ()
            services, names = _grpc_lists(schema, where, placements)
            return transport, services, names
        for key in ('grpcServices', 'grpcMetadata'):
            if key in schema:
                raise CredentialTypeError(f'{where}: {key} is for a type whose transport is grpc')
        return transport, (), ()

    # Step 2: what a gRPC stream can carry: metadata, and nothing of HTTP's.
    # Never served unprefixed too: that route is HTTP's, and would carry a
    # query a gRPC type's rules never judge
    kinds = sorted({p.kind for p in placements if p.kind != 'header'})
    if kinds:
        raise CredentialTypeError(f'{where}: a grpc type takes its credential in headers only, not {", ".join(kinds)}')
    if schema.get('unprefixed') is True:
        raise CredentialTypeError(f'{where}: a grpc type is not served unprefixed (that route is HTTP)')
    if client_base:
        raise CredentialTypeError(f'{where}: a grpc type has no clientBase')
    if body_targets or 'bodyTargets' in schema:
        raise CredentialTypeError(f'{where}: a grpc type has no bodyTargets (its bodies are protobuf)')
    if 'objectPaths' in schema:
        raise CredentialTypeError(f'{where}: a grpc type has no objectPaths (its paths are fixed methods)')
    # A grpc type's "tls" is a CA only (R365): "verify" is refused by _tls, since a grpc type never signs
    if 'customOrigin' in schema:
        raise CredentialTypeError(f'{where} has the transport grpc, which has no "customOrigin"')
    # One origin a stream goes to: the gRPC relay fails over to no other
    if 'originList' in schema:
        raise CredentialTypeError(f'{where} has the transport grpc, which has no "originList"')
    if 'scopePatterns' in schema:
        raise CredentialTypeError(f'{where} has the transport grpc, which has no "scopePatterns"')
    if 'scopeListing' in schema:
        raise CredentialTypeError(f'{where} has the transport grpc, which has no "scopeListing"')
    if usage:
        raise CredentialTypeError(f'{where}: a grpc type has no usage parser')
    if any(rule.query or rule.query_names is not None for rule in (*(allow or ()), *deny)):
        raise CredentialTypeError(f"{where}: a grpc type's rules judge no query (a gRPC request has none)")

    services, names = _grpc_lists(schema, where, placements)
    return transport, services, names


def _grpc_lists(
    schema: Mapping[str, Any], where: str, placements: Tuple[Placement, ...]
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """
    A type's ``grpcServices`` and ``grpcMetadata``: a gRPC type's, or an HTTP type's that has a ``grpcOrigin``.

    Args:
        schema: The type's schema.
        where: What a refusal names.
        placements: Its placements, read.

    Returns:
        ``(the gRPC services it serves, the engine metadata it lets through)``.

    Raises:
        CredentialTypeError: No well-formed services, a service twice,
            metadata names that are not lower-case header names, or that
            name a credential, a slot or a header the proxy writes.
    """
    # Step 3: the services it serves, each a full name, none twice
    services = schema.get('grpcServices')
    if not isinstance(services, list) or not services:
        raise CredentialTypeError(f'{where}: a grpc type lists the gRPC services it serves in grpcServices')
    for service in services:
        if not isinstance(service, str) or len(service) > _GRPC_SERVICE_MAX or not _GRPC_SERVICE.fullmatch(service):
            raise CredentialTypeError(
                f'{where}: grpcServices holds {service!r}, which is not a gRPC service name '
                '(dotted identifiers, such as "milvus.proto.milvus.MilvusService")'
            )
    if len(set(services)) != len(services):
        raise CredentialTypeError(f'{where}: grpcServices names a service twice')

    # Step 4: the engine metadata it lets through beyond gRPC's own: header
    # names, none a credential, one of its slots or one the proxy writes
    metadata = schema.get('grpcMetadata', [])
    if not isinstance(metadata, list):
        raise CredentialTypeError(f'{where}: grpcMetadata lists the metadata names the proxy lets through')
    # A slot's name in any case: the relay writes it lower-cased, as the engine compares it
    slots = {p.name.lower() for p in placements if p.kind == 'header'}
    names = []
    for entry in metadata:
        if not isinstance(entry, str) or not _HEADER_NAME.fullmatch(entry) or entry != entry.lower():
            raise CredentialTypeError(f'{where}: grpcMetadata holds {entry!r}, which is not a lower-case header name')
        if entry in _RESERVED_HEADERS or entry in _CREDENTIAL_METADATA or entry in slots:
            raise CredentialTypeError(
                f'{where}: grpcMetadata names {entry!r}, a credential, one of its slots or a header the proxy writes'
            )
        names.append(entry)
    if len(set(names)) != len(names):
        raise CredentialTypeError(f'{where}: grpcMetadata names a header twice')
    return tuple(services), tuple(names)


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

        # The gRPC relay picks a stream's type by its service: a service two
        # types claim would make that choice ambiguous, so every type that
        # claims it is left out, each with the reason (none is preferred)
        claims: Dict[str, List[str]] = {}
        for ctype in self._types.values():
            for service in ctype.grpc_services:
                claims.setdefault(service, []).append(ctype.name)
        for service, names in claims.items():
            if len(names) > 1:
                for name in names:
                    self._types.pop(name, None)
                    self._refused[name] = (
                        f'Credential type {name!r} claims the gRPC service {service!r}, '
                        f'as {" and ".join(repr(n) for n in names if n != name)} also does'
                    )
        self._by_service: Dict[str, CredentialType] = {
            service: ctype for ctype in self._types.values() for service in ctype.grpc_services
        }

    def for_grpc_service(self, service: str) -> Optional[CredentialType]:
        """
        The one gRPC type that serves a service, or None when no type served here does.

        Args:
            service: The service's full name, from a stream's ``:path``.

        Returns:
            The type, or None.
        """
        return self._by_service.get(service)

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

    The list of custom services is always explicit: the definitions of the
    nodes the server serves (``ai.modules.task.node_store.custom()``), the
    list validation passes. An empty list would not mean "none": the engine
    reads it as a call that brings no custom services, and keeps the custom
    services of any call already active on the asking thread (services.cpp,
    "Custom services"). Asked with the served list, which replaces whatever
    is active there, the proxy's table is the shared types, the registered
    nodes' and the served nodes' own, whichever thread asks first: what
    validation sees, so a served node's own type is in it. Only a server
    serving no node still passes an empty list.

    Returns:
        ``rocketlib.getCredentialTypes(node_store.custom())`` as plain
        dicts; ``{}`` in a process with no engine (the egress package run
        on its own).
    """
    # Imported here: the egress package stands alone, and rocketlib's binding
    # exists only inside the engine's process
    try:
        from rocketlib import IJson, getCredentialTypes
    except ImportError:
        return {}

    # The served nodes' definitions, imported here as well: none when the
    # egress package runs without the server's task module
    try:
        from ai.modules.task import node_store

        served = node_store.custom()
    except ImportError:
        served = []
    return IJson.toDict(getCredentialTypes(served))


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

    def for_grpc_service(self, service: str) -> Optional[CredentialType]:
        """
        The one gRPC type in the engine's table that serves a service, or None.

        Args:
            service: The service's full name.

        Returns:
            The type, or None.
        """
        return _engine_table().for_grpc_service(service)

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
