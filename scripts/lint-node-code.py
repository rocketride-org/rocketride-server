#!/usr/bin/env python3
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
"""Lint a node package's Python against the node contract (plan 4.1, 4.3).

Static, deterministic, stdlib only: it parses every ``.py`` under a node
directory and never imports it. One check per rule of the contract:

  module-cache     a module-level mutable container written from function code,
                   a module global rebound from config, or an ``lru_cache`` /
                   ``cache`` function called with config-derived arguments.
                   Module scope holds constants, fixed tables and singletons
                   shared by every control; nothing per control lives there.
  bag-write        a write into the endpoint ``bag`` (item store or delete, or
                   a mutating method). A control's objects live on its IGlobal.
  class-mutable    a mutable container assigned in the class body of an
                   ``IGlobal`` / ``IInstance``: it is shared by every control
                   and every binding. Initialise it in ``__init__`` / ``begin*``.
  print-logging    ``print`` or the ``logging`` module in node code. Output goes
                   through rocketlib's ``debug`` / ``warning`` / ``error``.
  global-unclosed  ``beginGlobal`` stores a built object on ``self`` that
                   ``endGlobal`` never touches (best-effort pairing by attribute
                   name, following ``self.<method>()`` calls inside the class).
  param-in-global  ``beginGlobal`` reads a ``param``-flagged key through
                   ``self.config``: a parameter is per call (``self.settings``).
  caller-write     a class-level ``caller`` / ``_caller`` or any assignment to
                   ``.caller`` / ``._caller``: the engine binds the caller once.
  identity-persist a caller identity field (``self.caller.userId`` and the
                   other identity fields, or a name assigned from one) that
                   reaches a call, a container, an attribute or a return:
                   whatever a node keeps per owner lives in ``self.state`` /
                   ``self.files``, which the server keys by the binding's
                   owner (plan 5.7). Logging and the two doors are not sinks.
  introspection    ``gc``, ``inspect.stack`` or ``sys.modules`` of another
                   package: a node never reaches past its own objects.
  glb-pipetype     any ``.glb`` or ``.pipeType`` read: the node's identity is
                   ``self.config.node`` (plan 5.6.4).
  state-key        a state key the node names statically (a string literal, a
                   module constant spelled from literals, or the known start
                   of an f-string or a ``+``) in ``self.state.<op>(...)`` or
                   ``self.state.at(...).<op>(...)`` that does not start with
                   one of the node's own providers and a dot: every node of
                   a scope shares one pool of keys, so a key is named
                   ``<provider>.<key>``. A key built at run time is not checked.
  closing-hook     a node instance class defining ``closing``: the hook is
                   named ``flush`` (the engine reaches ``closing`` only as the
                   older name of the same hook).
  flush-release    a release inside a node's ``flush``, or in a method it calls
                   through ``self.<m>()``: closing a file, connection or client,
                   stopping a process or thread, deleting a temporary file or
                   folder, ``del self.<attr>``. ``flush`` may run more than once
                   per object; releases belong in ``close``, which always runs.
                   A line whose comment carries ``# flush-release-ok: <why>``,
                   with a reason, is exempt.
  close-unguarded  a release call in a node's ``close`` (or a method it calls
                   through ``self.<m>()``) that no ``try``/``except`` guards:
                   a ``close`` that raises skips its own releases after the
                   raise and fails the object's close (the nodes after it
                   still close), so each release is guarded and its failure
                   logged. A guard's handler catches the release's failure
                   (not only exceptions no release raises, such as
                   ``ValueError``) and raises nothing; a handler naming a
                   name spelled like one of those that may be a library's own
                   (``client_errors.ValueError``, or one the module or method
                   imports from anywhere but ``builtins``) leaves its try
                   unguarded when it raises, and passes the failure on to the
                   next handler when it does not.
  model-load       an import of a model library or tensor runtime (``torch``,
                   ``transformers``, ``mediapipe``, ``kokoro`` and the rest of
                   ``MODEL_LIBRARIES``, by ``import``, ``from ... import``,
                   ``importlib.import_module`` or ``__import__``), or a
                   ``from_pretrained`` call on anything not imported from
                   ``ai.common.models``: a model loads only through
                   ``ai.common.models``, which keeps one copy per process and
                   runs it on the model server when one is configured (R27).
  other-node-import  an import of another node's code (``nodes.<other>``, or a
                   relative import that climbs out of the node's package).
                   Code two nodes share lives in ``nodes.core`` or
                   ``ai.common``.
  instance-shared  an instance class storing ``self``, its pipe
                   (``self.instance``), a bound method of its own or a closure
                   over ``self`` on something another binding reaches:
                   ``self.IGlobal`` (every binding of a caller),
                   ``self.IEndpoint`` (every caller), the class, or a module
                   global or imported name. Assignment, ``setattr`` and a
                   container's storing methods are read; passing ``self`` to
                   a call is not a store.
  unsupported-construct  a ``match`` statement or a ``try`` with ``except*``
                   anywhere in node code, and a function, lambda or class
                   defined in a node's ``close`` or a method it calls through
                   ``self.<m>()``: the rules above do not follow them, so each
                   is refused instead of modelled.
  outbound-client  a client's environment, trust roots or verification
                   written in node code: a ``trust_env`` or ``verify``
                   keyword, dict key or subscript; ``ssl=False``, and a
                   ``verify_certs``, ``cert_reqs`` or ``verify_ssl`` that
                   turns checking off; a ``.verify_mode`` or
                   ``.check_hostname`` set on a context; a call to
                   ``certifi.where``, ``ssl.create_default_context``,
                   ``ssl.SSLContext`` or ``ssl._create_unverified_context``
                   (read through the file's imports); urllib's ``urlopen``,
                   ``build_opener``, ``install_opener``, ``OpenerDirector``,
                   ``ProxyHandler`` or ``HTTPSHandler`` (a node sends on
                   ``urllib_opener``); and a star import from ssl, certifi or
                   urllib.request. They come from
                   ``ai.common.utils.outbound``, so the operator's outbound
                   proxy and CA bundle apply. It reads what is written and
                   cannot see an omission: a client given none of these,
                   whose library then ignores the operator's setting, passes.
                   One omission it checks, per file: an aiohttp session whose
                   requests never spread ``aiohttp_kwargs``. A site that is
                   not a client's own trust or environment is a named
                   exception in ``OUTBOUND_EXCEPTIONS``, as narrow as its
                   reason.

The checks are best-effort static analysis: they refuse the patterns, they do
not prove their absence. The runtime half is the two-replica test (plan 4.3).

Usage: lint-node-code.py <node-dir> [<node-dir> ...]
       lint-node-code.py --all nodes/src/nodes
"""

import ast
import json
import re
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path
from typing import AbstractSet, Dict, FrozenSet, Iterable, Iterator, List, NamedTuple, Optional, Set, Tuple

# =============================================================================
# Vocabulary
# =============================================================================

#: Call names that build a mutable container.
MUTABLE_FACTORIES = {
    'dict',
    'list',
    'set',
    'bytearray',
    'defaultdict',
    'OrderedDict',
    'deque',
    'Counter',
    'ChainMap',
    'WeakValueDictionary',
    'WeakKeyDictionary',
    'WeakSet',
    'Cache',
    'FIFOCache',
    'LFUCache',
    'LRUCache',
    'RRCache',
    'TTLCache',
    'TLRUCache',
    'SimpleNamespace',
}

#: Methods that mutate a container in place.
MUTATORS = {
    'append',
    'appendleft',
    'extend',
    'extendleft',
    'insert',
    'add',
    'update',
    'setdefault',
    'pop',
    'popitem',
    'popleft',
    'remove',
    'discard',
    'clear',
    '__setitem__',
    '__delitem__',
}

#: Builtins whose call makes a new object: rebinding an alias to one cuts it from the module's container.
_FRESH_CONSTRUCTORS = {'dict', 'list', 'set', 'tuple', 'frozenset', 'bytearray'}

#: Methods that put a value into a container (MUTATORS less the ones that take one out), and a queue's put: what
#: instance-shared reads as a store
STORERS = {
    'append',
    'appendleft',
    'extend',
    'extendleft',
    'insert',
    'add',
    'update',
    'setdefault',
    '__setitem__',
    'put',
    'put_nowait',
}

#: Decorators that memoise a function on its arguments for the life of the process.
MEMO_DECORATORS = {'lru_cache', 'cache', 'cached'}

#: Names whose value is the node's configuration (the taint sources).
CONFIG_NAMES = {'config', 'settings', 'connConfig'}

#: What a credential reaches node code through: the server's call for one, the fields it holds, the
#: node's own list of them, and the names a node keeps them under. A memoised function called with a
#: value from any of these holds a credential for the life of the process, keyed across controls --
#: the same rule as the config one, and worse, because the key is the secret itself.
CREDENTIAL_NAMES = {'credentials', 'creds', 'secrets', 'apikey', 'api_key', 'token', 'secret'}

#: A name that is a credential only when it is read off one: a schema's own ``fields`` is a schema's,
#: so ``SCHEMA.fields`` is nothing of the kind, while ``creds.fields['pat']`` is.
CREDENTIAL_OF_A_CREDENTIAL = {'fields'}

#: The HTTP clients a node builds for itself, by the name the call is written with: httpx's and
#: httpx2's own, and the wrappers the OpenAI and Anthropic SDKs offer around them. Every one of
#: these takes ``trust_env`` and ``cookies``, so every one of them is given both.
HTTPX_CLIENTS = {'Client', 'AsyncClient', 'DefaultHttpxClient', 'DefaultAsyncHttpxClient'}

#: The two of those that are an httpx client whoever offers them: the OpenAI and Anthropic SDKs
#: both export the same wrapper, and neither name means anything else.
HTTPX_WRAPPERS = {'DefaultHttpxClient', 'DefaultAsyncHttpxClient'}

#: The modules whose ``Client`` and ``AsyncClient`` are HTTP clients. A ``Client`` from anywhere
#: else (google-cloud-storage's, firestore's) is a different thing and takes neither argument.
HTTPX_MODULES = {'httpx', 'httpx2'}

#: What a cookie argument may name for the store to be one that keeps nothing: the shared helpers,
#: and aiohttp's jar that holds nothing by construction. A jar spelled out in the node is read for
#: its POLICY instead (see ``refusing_policy``), because ``CookieJar()`` takes the library's
#: default, whose ``allowed_domains`` is unset and admits every domain.
NO_COOKIE_SOURCES = {'no_cookies', 'cookies_refused', 'no_cookie_session', 'DummyCookieJar'}

#: The jars a node may build itself, which answer the rule only with the refusing policy on them.
COOKIE_JARS = {'CookieJar', 'FileCookieJar', 'MozillaCookieJar', 'LWPCookieJar'}

#: A header that carries a credential and is NOT ``Authorization``, which httpx and httpx2 drop by
#: themselves when a redirect leaves the origin. One of these on a client that follows redirects
#: travels to whatever host the redirect names unless the node takes it off itself.
CREDENTIAL_HEADERS = ('api-key', 'apikey', 'api_key', 'x-api', 'token', 'secret', 'x-auth', 'cookie', 'session')

#: The ways ``requests`` sends without a session. Each builds a session for the one call, with the
#: environment read and the default cookie policy, and throws it away -- so a node that reaches for
#: one gets neither of the two rules a node's client follows, and gets no session to set them on.
REQUESTS_VERBS = {'get', 'post', 'put', 'patch', 'delete', 'head', 'options', 'request'}

#: How a ``requests`` session is built. ``requests.session()`` is the lower-case factory the
#: library still exports, and it returns the same class as ``requests.Session()`` -- so a rule that
#: read only the capital would be answered by six characters.
REQUESTS_SESSIONS = {'Session', 'session'}

#: The submodules that carry the same API as the package: ``requests.api`` holds the verbs and
#: ``requests.sessions`` holds the session. The others -- ``codes``, ``adapters``, ``utils``,
#: ``models``, ``exceptions`` -- hold other things, and reading a name off one of them is not a
#: request: ``requests.codes.get('ok')`` is a lookup in a table of status names.
REQUESTS_API_SUBMODULES = {'api', 'sessions'}

#: The tags that say a name IS the library's. A binding inside an import guard's handler must not
#: take one of these away: ``except ImportError: import shim as requests`` is a fallback for the
#: library being absent, and reading it as the truth about the name silenced every call below it.
LIBRARY_TAGS = {'httpx-client', 'httpx-module', 'requests-module', 'requests-session', 'requests-verb'}

#: The caller's identity fields (plan 4.1 rule 7): who a call is for. Whatever a
#: node persists by identity is keyed by the SERVER (self.state / self.files).
IDENTITY_FIELDS = {'userId', 'teamId', 'orgId', 'address', 'controlId'}

#: The two attributes the caller record is read through.
CALLER_NAMES = {'caller', '_caller'}

#: Calls that only convert, test or log a value: an identity passed to one persists nothing.
IDENTITY_SAFE_CALLS = {
    'str',
    'repr',
    'len',
    'bool',
    'format',
    'isinstance',
    'debug',
    'info',
    'warning',
    'error',
    'sendSSE',
}

#: The doors whose identity the server stamps (plan 5.7).
DOOR_NAMES = {'state', 'files'}

#: The ``self.state`` methods whose first argument is a state key.
STATE_KEY_METHODS = {'get', 'put', 'delete', 'incr', 'lock'}

#: Name words of a beginGlobal call that opens something (a connection, a client, a worker).
OPENER_WORDS = {
    'connect',
    'open',
    'start',
    'client',
    'session',
    'pool',
    'load',
    'spawn',
    'launch',
    'popen',
    'thread',
    'subscribe',
    'listen',
}

#: Capitalised callees that build a value, not a resource.
VALUE_TYPES = {
    'Decimal',
    'Fraction',
    'Path',
    'PurePath',
    'UUID',
    'Lock',
    'RLock',
    'Event',
    'Condition',
    'Semaphore',
    'BoundedSemaphore',
}

#: Class names whose body the class-mutable rule inspects.
NODE_CLASSES = ('IGlobal', 'IInstance')

#: Name endings of a node's instance class, or of the class it is built on, for
#: the flush and close rules (``IInstance``, a shared ``MediaInstance``, ``IInstanceBase``).
INSTANCE_CLASS_ENDINGS = ('Instance', 'InstanceBase')

#: Methods whose call releases what a node holds, on any receiver: a file, a
#: connection or a client, a process or a thread, a lock, a temporary file or folder.
RELEASE_METHODS = {
    'close',
    'disconnect',
    'shutdown',
    'terminate',
    'kill',
    'stop',
    'release',
    'unlink',
    'rmdir',
    'cleanup',
}

#: Functions that delete files or folders, read only on the module that owns
#: them (``os.remove``, never a list's ``remove``).
RELEASE_FUNCTIONS = {'os': {'remove', 'removedirs', 'rmdir', 'unlink'}, 'shutil': {'rmtree'}}

#: The same functions called by a bare imported name.
RELEASE_NAMES = {'rmtree'}

#: Model libraries and tensor runtimes no node imports (model-load): a model loads only through
#: ai.common.models (R27), and a tensor runtime is what an engine with a model server never loads.
#: spaCy is absent on purpose: preprocessor_langchain's small pipeline runs on thinc/numpy, no tensor runtime.
MODEL_LIBRARIES = frozenset(
    {
        'accelerate',
        'ctranslate2',
        'cupy',
        'diffusers',
        'doctr',
        'easyocr',
        'faster_whisper',
        'gliner',
        'jax',
        'keras',
        'kokoro',
        'mediapipe',
        'onnxruntime',
        'rfdetr',
        'sentence_transformers',
        'surya',
        'tensorflow',
        'timm',
        'torch',
        'torchaudio',
        'torchvision',
        'transformers',
        'ultralytics',
        'whisper',
    }
)

#: Built-in exceptions a release does not raise. An ``except`` naming only these
#: (``except ValueError``) lets a release's own failure (an ``OSError``, a driver's
#: error) through, so it guards nothing for close-unguarded.
NOT_RELEASE_FAILURES = frozenset(
    {
        'ArithmeticError',
        'AssertionError',
        'AttributeError',
        'FloatingPointError',
        'GeneratorExit',
        'ImportError',
        'IndexError',
        'KeyError',
        'KeyboardInterrupt',
        'LookupError',
        'ModuleNotFoundError',
        'NameError',
        'NotImplementedError',
        'OverflowError',
        'RecursionError',
        'StopAsyncIteration',
        'StopIteration',
        'SyntaxError',
        'SystemExit',
        'TypeError',
        'UnboundLocalError',
        'UnicodeDecodeError',
        'UnicodeEncodeError',
        'UnicodeError',
        'UnicodeTranslateError',
        'ValueError',
        'ZeroDivisionError',
    }
)

#: The comment that exempts one line from flush-release; a reason must follow it.
FLUSH_RELEASE_OK = '# flush-release-ok:'

#: Statements the rules that follow statements in order never look inside, by AST class name, with what
#: to write instead: each is refused as unsupported-construct (``TryStar`` is ``except*``, Python 3.11+).
UNSUPPORTED_STATEMENTS = {'Match': 'match statements; use if/elif', 'TryStar': 'except*; use except'}

#: Calls that pick a client's trust roots, and client keywords or attributes that pick its environment or
#: verification: node code takes them from ai.common.utils.outbound, so the operator's proxy and CA apply. A call
#: is read through the file's imports (``from ssl import create_default_context``, ``import ssl as s``).
OUTBOUND_ROOT_CALLS = {
    'certifi.where',
    'ssl.create_default_context',
    'ssl.SSLContext',
    'ssl._create_unverified_context',
}
#: A client's environment or verification, as a keyword, a dict key or a subscript (httpx and requests' ``verify``
#: and ``trust_env``), refused whatever its value outside the helpers
OUTBOUND_KEYWORDS = {'trust_env', 'verify'}
#: Other libraries' keywords for the same switch, refused only when they turn checking off: aiohttp's ``ssl`` (a
#: literal False; given a context it is a context like any other, and one built by hand is refused where it is
#: built), and Elasticsearch and OpenSearch's ``verify_certs``, urllib3's ``cert_reqs`` and aiohttp's older
#: ``verify_ssl`` (refused unless the value is a literal that keeps checking on, outbound_turns_off)
OUTBOUND_OFF_KEYWORDS = {'ssl', 'verify_certs', 'cert_reqs', 'verify_ssl'}
#: The values of an OUTBOUND_OFF_KEYWORDS keyword that keep checking on: a literal, or ssl's own constant
OUTBOUND_ON_VALUES = {True, 'CERT_REQUIRED', 'required', 'REQUIRED'}
#: urllib's ways to send, and the two handlers that pick where and over what TLS it sends: node code sends on the
#: opener ai.common.utils.outbound.urllib_opener builds, which carries the operator's proxy and CA (read through the
#: file's imports, as the root calls are). A handler of the node's own (a redirect handler) is given to the helper.
OUTBOUND_URLLIB_CALLS = {
    'urllib.request.urlopen',
    'urllib.request.build_opener',
    'urllib.request.install_opener',
    'urllib.request.OpenerDirector',
    'urllib.request.ProxyHandler',
    'urllib.request.HTTPSHandler',
}
#: Modules whose star import is refused: it hides a root call (OUTBOUND_ROOT_CALLS) or one of urllib's
#: (OUTBOUND_URLLIB_CALLS) behind a bare name
OUTBOUND_STAR_MODULES = {'ssl', 'certifi', 'urllib.request'}
#: A TLS context's own switches: ``context.verify_mode = ssl.CERT_NONE`` and ``context.check_hostname = False``
#: turn checking off on a context the helpers built
OUTBOUND_ATTRIBUTES = OUTBOUND_KEYWORDS | {'verify_mode', 'check_hostname'}
OUTBOUND_ADVICE = (
    "take a client's settings from ai.common.utils.outbound (httpx_kwargs; no_cookie_session or requests_kwargs; "
    "aiohttp_kwargs; ssl_context; roots_pem; with_operator_roots; urllib_opener), so the operator's outbound proxy "
    "and CA bundle apply. A site that is not a client's own trust or environment is a named exception in OUTBOUND_EXCEPTIONS "
    '(scripts/lint-node-code.py), with its reason, as narrow as that reason: see "Named exceptions" in '
    'docs/development/nodes/index.md'
)
#: What the file-local aiohttp check says: an aiohttp session takes its proxy and verification per request
OUTBOUND_AIOHTTP_ADVICE = (
    'aiohttp takes its proxy and TLS context per request: spread **aiohttp_kwargs() (ai.common.utils.outbound) into '
    "each request, or keep its answer and spread that, so the operator's outbound proxy and CA bundle apply"
)
#: What a urllib call in node code is told: an opener built or used by hand takes neither the operator's proxy nor
#: its CA bundle
OUTBOUND_URLLIB_ADVICE = (
    "send on ai.common.utils.outbound.urllib_opener(*handlers), giving it any handler of the node's own, so the "
    "operator's outbound proxy and CA bundle apply and nothing is read from the environment"
)

#: The module whose httpx_kwargs a client may be given (**httpx_kwargs(...)) in place of trust_env=False.
OUTBOUND_MODULE = 'ai.common.utils.outbound'
#: The helpers of ai.common.utils.outbound whose keywords and values ARE the outbound settings: a
#: ``verify=`` given to one of them, or one of them given as a client's ``verify=``, is taken from there
OUTBOUND_HELPERS = frozenset(
    {
        'httpx_kwargs',
        'requests_kwargs',
        'aiohttp_kwargs',
        'ssl_context',
        'roots_pem',
        'with_operator_roots',
        'connection_context',
        'connection_httpx_kwargs',
        'connection_aiohttp_kwargs',
        'connection_roots_pem',
    }
)
#: The helpers whose answer is an httpx client's keywords (trust_env=False always), and an aiohttp request's
HTTPX_HELPERS = ('httpx_kwargs', 'connection_httpx_kwargs')
AIOHTTP_HELPERS = ('aiohttp_kwargs', 'connection_aiohttp_kwargs')

#: The definitions whose body is a scope of its own (a comprehension's variables are counted in the scope around it).
OUTBOUND_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


class OutboundException(NamedTuple):
    """One named exception to outbound-client: a site that matches is not a client's own trust or environment."""

    #: The node folder the exception holds in.
    node: str
    #: The file's name within it, or None for any of its files.
    file: Optional[str]
    #: What the site is on, by dotted name: the call a keyword is given to (``http.request``), the object an
    #: attribute is set on (``context`` in ``context.verify_mode =``), or the dict a key is written in (``kwargs``).
    #: A dotted name matches exactly; a bare one (``db``) is also any ``<something>.db``.
    calls: Tuple[str, ...]
    #: The keyword, attribute or key it covers, or None for the call itself (a call OUTBOUND_ROOT_CALLS names).
    keyword: Optional[str]
    #: The function the site must sit in, or None for anywhere in the file.
    function: Optional[str]
    #: Why the site is not what the rule is about, said where a reader of the rule looks.
    reason: str
    #: The one name the site's value must be, or None for any value: a parameter of the function the site sits in,
    #: which that function never binds again, so a literal, a constant or another variable is still refused.
    value: Optional[str] = None


#: The outbound-client rule's named exceptions. Each is as narrow as its reason: one node, the calls the reason is
#: about, and where it says so, one file and one function. The same code anywhere else is still a finding.
OUTBOUND_EXCEPTIONS: Tuple[OutboundException, ...] = (
    OutboundException(
        node='graph_arango',
        file='IValidator.py',
        calls=('client.db',),
        keyword='verify',
        function='open_database',
        reason="python-arango's db(..., verify=) pings the server and authenticates now; it is not certificate "
        'checking, whatever its value',
    ),
    OutboundException(
        node='graph_arango',
        file='IGlobal.py',
        calls=('open_database',),
        keyword='verify',
        function='beginGlobal',
        reason="the node's own open_database, which hands verify= to python-arango's db() (its ping, not "
        'certificate checking)',
    ),
    OutboundException(
        node='tool_google_workspace',
        file='google_client.py',
        calls=('certifi.where',),
        keyword=None,
        function='_ca_certs',
        reason="the roots of the Google API transports, which reach only Google's own public API and token hosts: "
        "certifi's, the ones httplib2 picks itself when the environment names none",
    ),
    OutboundException(
        node='tool_n8n',
        file='n8n_client.py',
        calls=('http.request',),
        keyword='verify',
        function='call',
        reason="the n8n connection's Verify TLS field (verifyTls), off only when the user turns it off",
        value='verify_tls',
    ),
    OutboundException(
        node='tool_n8n',
        file='n8n_client.py',
        calls=('http.get',),
        keyword='verify',
        function='preflight',
        reason="the n8n connection's Verify TLS field (verifyTls), off only when the user turns it off",
        value='verify_tls',
    ),
    OutboundException(
        node='tool_n8n',
        file='n8n_client.py',
        calls=('kwargs',),
        keyword='verify',
        function='trigger_webhook',
        reason="the n8n connection's Verify TLS field (verifyTls), off only when the user turns it off, in the "
        'request arguments trigger_webhook builds as a dict',
        value='verify_tls',
    ),
    OutboundException(
        node='tool_guild',
        file='guild_client.py',
        calls=('http.request',),
        keyword='verify',
        function='call',
        reason="the Guild connection's Verify TLS field (verifyTls), off only when the user turns it off",
        value='verify_tls',
    ),
    OutboundException(
        node='db_mysql',
        file='IGlobal.py',
        calls=('context',),
        keyword='verify_mode',
        function='_tls_context',
        reason="the connection's own TLS mode (sslmode), libpq's meanings: require checks no certificate (the "
        'value is computed from the mode, so it is not pinned)',
    ),
    OutboundException(
        node='db_mysql',
        file='IGlobal.py',
        calls=('context',),
        keyword='check_hostname',
        function='_tls_context',
        reason="the connection's own TLS mode (sslmode), libpq's meanings: only verify-full checks the host name "
        '(the value is computed from the mode, so it is not pinned)',
    ),
    OutboundException(
        node='store_weaviate',
        file='weaviate.py',
        calls=('AdditionalConfig',),
        keyword='trust_env',
        function='_additional_config',
        reason="the weaviate SDK's own knob that keeps its clients off the environment; the operator's proxy "
        '(Proxies) and CA (the gRPC roots) are given to the same AdditionalConfig from ai.common.utils.outbound',
    ),
)

#: Rules whose findings are printed and not yet counted: a run with only these exits 0. A new rule starts here
#: while the nodes it finds are converted, and leaves once none is left outside its named exceptions.
WARN_RULES: frozenset = frozenset()


# =============================================================================
# Findings
# =============================================================================


@dataclass(frozen=True)
class Finding:
    """One contract violation at one source line."""

    rule: str
    path: str
    line: int
    message: str

    def __str__(self) -> str:
        """Render as ``path:line: [rule] message``."""
        return f'{self.path}:{self.line}: [{self.rule}] {self.message}'


# =============================================================================
# services*.json: param-flagged leaf names
# =============================================================================


def strip_jsonc(s: str) -> str:
    """Remove ``//`` comments and trailing commas from a JSONC document (never inside a string)."""
    out, i, n, instr = [], 0, len(s), False
    while i < n:
        c = s[i]
        if instr:
            out.append(c)
            if c == '\\' and i + 1 < n:
                out.append(s[i + 1])
                i += 2
                continue
            if c == '"':
                instr = False
            i += 1
            continue
        if c == '"':
            instr = True
            out.append(c)
            i += 1
            continue
        if c == '/' and i + 1 < n and s[i + 1] == '/':
            while i < n and s[i] != '\n':
                i += 1
            continue
        out.append(c)
        i += 1
    return _drop_trailing_commas(''.join(out))


def _drop_trailing_commas(s: str) -> str:
    """Drop each comma that only whitespace separates from a closing brace or bracket, outside strings."""
    out, i, n, instr = [], 0, len(s), False
    while i < n:
        c = s[i]
        if instr:
            out.append(c)
            if c == '\\' and i + 1 < n:
                out.append(s[i + 1])
                i += 2
                continue
            if c == '"':
                instr = False
            i += 1
            continue
        if c == '"':
            instr = True
        elif c == ',':
            j = i + 1
            while j < n and s[j].isspace():
                j += 1
            if j < n and s[j] in '}]':
                i += 1
                continue
        out.append(c)
        i += 1
    return ''.join(out)


def param_names(node_dir: Path) -> Set[str]:
    """
    Return the leaf names the node's services*.json flag ``param: true``.

    A leaf's name is its ``name`` when it carries one, else the last dotted
    segment of the definition key or the ``base`` it aliases (services-schema:
    the final property name is the last component of the reference).
    """
    names: Set[str] = set()

    def visit(value, key: Optional[str]) -> None:
        # Step 1: a dict flagged param contributes its leaf name.
        if isinstance(value, dict):
            if value.get('param') is True:
                name = value.get('name') or value.get('base') or key
                if isinstance(name, str) and name:
                    names.add(name.rsplit('.', 1)[-1])
            # Step 2: walk on; a propertyDefinitions entry is named by its key.
            for k, v in value.items():
                visit(v, k)
        elif isinstance(value, list):
            for v in value:
                visit(v, None)

    for f in sorted(node_dir.rglob('services*.json')):
        try:
            visit(json.loads(strip_jsonc(f.read_text(encoding='utf-8'))), None)
        except (OSError, ValueError):
            continue
    return names


def provider_names(node_dir: Path) -> Set[str]:
    """
    Return the names the node's services*.json declare: each ``protocol`` up to its ``:``, without its namespace.

    The protocol is how the engine names the node (``config.node.provider``,
    ``rocketride.anomaly_detector``), and a node package may declare several.
    A node's state keys start with the name alone (``anomaly_detector.``).
    """
    providers: Set[str] = set()
    for f in sorted(node_dir.rglob('services*.json')):
        # Step 1: one definition; an unreadable file declares nothing
        try:
            service = json.loads(strip_jsonc(f.read_text(encoding='utf-8')))
        except (OSError, ValueError):
            continue

        # Step 2: its name ('rocketride.anomaly_detector://' -> 'anomaly_detector')
        protocol = service.get('protocol') if isinstance(service, dict) else None
        name = protocol.split(':', 1)[0].rpartition('.')[2] if isinstance(protocol, str) else ''
        if name:
            providers.add(name)
    return providers


# =============================================================================
# AST helpers
# =============================================================================


def call_name(node: ast.AST) -> Optional[str]:
    """Return the called name of a Call (``f`` for ``f()`` and ``a.b.f()``)."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def dotted_name(node: ast.AST) -> Optional[str]:
    """The name an expression spells, dots included (``certifi.where`` for ``certifi.where``); None for any other."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted_name(node.value)
        return f'{base}.{node.attr}' if base else None
    return None


def file_imports(tree: ast.AST) -> Dict[str, str]:
    """
    Each name an import anywhere in the file binds, mapped to the dotted name it stands for.

    ``import ssl as s`` maps ``s`` to ``ssl``; ``from ssl import create_default_context as cdc`` maps ``cdc`` to
    ``ssl.create_default_context``. A plain ``import ssl`` maps nothing: the name already is the module's. Read
    file-wide, not scope by scope: it names what a call can be, for a rule that refuses the call.

    Args:
        tree: The file's tree.

    Returns:
        The names and what each stands for.
    """
    names: Dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    names[alias.asname] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            for alias in node.names:
                if alias.name != '*':
                    names[alias.asname or alias.name] = f'{node.module}.{alias.name}'
    return names


def resolve_imported(name: Optional[str], imports: Dict[str, str]) -> Optional[str]:
    """``name`` with its first part read through the file's imports (file_imports): ``s.SSLContext`` -> ``ssl.SSLContext``."""
    if not name:
        return name
    head, dot, rest = name.partition('.')
    full = imports.get(head)
    return f'{full}{dot}{rest}' if full else name


def is_false(node: Optional[ast.AST]) -> bool:
    """Whether an expression is the literal False."""
    return isinstance(node, ast.Constant) and node.value is False


def outbound_turns_off(keyword: str, value: Optional[ast.AST], imports: Optional[Dict[str, str]] = None) -> bool:
    """
    Whether an OUTBOUND_OFF_KEYWORDS keyword's value turns checking off, as far as the rule can tell.

    ``ssl`` only when it is a literal False (a context there is a context like any other). The others unless the
    value is a literal that keeps checking on (OUTBOUND_ON_VALUES) or ssl's ``CERT_REQUIRED``, under any name the
    file imports it by (``from ssl import CERT_REQUIRED as REQUIRED``).

    Args:
        keyword: The keyword, dict key or subscript.
        value: Its value.
        imports: The file's imports (file_imports), to read an imported name through.

    Returns:
        True when the site is refused.
    """
    if keyword == 'ssl':
        return is_false(value)
    # A bool or a text only: 1 == True, and an integer is no spelling of these settings
    if isinstance(value, ast.Constant) and isinstance(value.value, (bool, str)) and value.value in OUTBOUND_ON_VALUES:
        return False
    name = resolve_imported(dotted_name(value), imports or {}) if value is not None else None
    return not (name and name.endswith('CERT_REQUIRED'))


#: The methods of an aiohttp session that make a request
AIOHTTP_REQUESTS = frozenset({'get', 'post', 'put', 'patch', 'delete', 'head', 'options', 'request', 'ws_connect'})


def session_variable(call: ast.Call, parents: Dict[ast.AST, ast.AST]) -> Optional[str]:
    """The dotted name an aiohttp session is bound to: an assignment's one target, or an ``async with ... as``."""
    parent = parents.get(call)
    if isinstance(parent, ast.Assign) and len(parent.targets) == 1:
        return dotted_name(parent.targets[0])
    if isinstance(parent, ast.AnnAssign):
        return dotted_name(parent.target)
    if isinstance(parent, ast.withitem) and parent.optional_vars is not None:
        return dotted_name(parent.optional_vars)
    return None


def subscript_key(target: ast.AST) -> Optional[str]:
    """The constant text key a subscript target writes (``kwargs['verify'] = ...``); None for any other target."""
    if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant):
        key = target.slice.value
        return key if isinstance(key, str) else None
    return None


def dict_owner(node: ast.Dict, parents: Dict[ast.AST, ast.AST]) -> Optional[str]:
    """The dotted name a dict literal is assigned to (``kwargs`` in ``kwargs = {...}``); None when it is not."""
    parent = parents.get(node)
    if isinstance(parent, ast.Assign) and parent.value is node and len(parent.targets) == 1:
        return dotted_name(parent.targets[0])
    if isinstance(parent, ast.AnnAssign) and parent.value is node:
        return dotted_name(parent.target)
    return None


def own_statements(body: List[ast.stmt]) -> Iterator[ast.stmt]:
    """Every statement of ONE scope: into if / try / with / for, never into a nested def or class.

    A name imported inside a function is that function's, so the statements a scope's own imports
    can be read from are these and no others.
    """
    for stmt, _guard in own_statements_guarded(body):
        yield stmt


def own_statements_guarded(body: List[ast.stmt], guard: bool = False) -> Iterator[tuple]:
    """``own_statements``, saying of each whether it stands in an import guard's handler.

    A name bound in ``except ImportError:`` is not a shadow, it is a fallback:

        try:
            from requests import get
        except ImportError:
            get = None

    That ``get = None`` says what to do when the library is absent, not that this file's ``get``
    is something else -- so it must not take the import's meaning away, or every call below it
    goes unreported. A binding anywhere else IS a shadow and does take it away, which is what
    tells this apart from ``for requests in things`` or a local ``requests = {}``.
    """
    for stmt in body:
        yield stmt, guard
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for field in ('body', 'orelse', 'finalbody'):
            yield from own_statements_guarded(getattr(stmt, field, None) or [], guard)
        for handler in getattr(stmt, 'handlers', None) or []:
            yield from own_statements_guarded(handler.body, guard or catches_missing_import(handler))


def catches_missing_import(handler: ast.excepthandler) -> bool:
    """Whether this handler is one an import guard uses.

    ``ImportError`` and ``ModuleNotFoundError`` name it outright, and a handler that catches
    everything catches a missing import too: ``except Exception``, ``except BaseException`` and a
    bare ``except:`` are all written as import guards in the wild. Reading only the two exact names
    left those spellings as ordinary rebindings, so a ``requests = None`` fallback under one of
    them took the module's meaning away and every call in the file went unreported -- silence where
    the rule had reported, which is worse than the false positive it was fixing.
    """
    if handler.type is None:
        return True
    names = {'ImportError', 'ModuleNotFoundError', 'Exception', 'BaseException'}
    for sub in ast.walk(handler.type):
        if isinstance(sub, ast.Name) and sub.id in names:
            return True
        if isinstance(sub, ast.Attribute) and sub.attr in names:
            return True
    return False


def _is_type_checking_test(test: ast.expr) -> bool:
    """Whether an ``if``'s test is the ``TYPE_CHECKING`` flag, by either spelling.

    ``TYPE_CHECKING`` is False whenever the program actually runs; only a type checker reads the
    branch as taken. Both ``from typing import TYPE_CHECKING`` and ``typing.TYPE_CHECKING`` are
    read. A negated or compound test (``if not TYPE_CHECKING``, ``if TYPE_CHECKING and x``) is
    deliberately NOT read as one: this answer takes a name's run-time binding away, so it is only
    given for the shape whose meaning is beyond doubt.
    """
    if isinstance(test, ast.Name):
        return test.id == 'TYPE_CHECKING'
    if isinstance(test, ast.Attribute):
        return test.attr == 'TYPE_CHECKING'
    return False


def _collect_import_names(
    body: List[ast.stmt], type_only: bool, under_guard: set, at_run_time: set, aliases: tuple
) -> None:
    """Sort this scope's imported names into those only a type checker sees and those that run."""
    for stmt in body:
        # A name assigned from importlib is bound at RUN TIME, as surely as an import statement
        # binds one -- it is the same library under the same name, which is why the rule below
        # gives it the module's tag. Counting only statements here made the two rules in this
        # change contradict each other: `if TYPE_CHECKING: import requests` beside
        # `requests = importlib.import_module('requests')` in a try with a None fallback went
        # silent, where the same file without the TYPE_CHECKING lines was reported.
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and _import_module_root(getattr(stmt, 'value', None), aliases):
            targets = [stmt.target] if isinstance(stmt, ast.AnnAssign) else stmt.targets
            for target in targets:
                (under_guard if type_only else at_run_time).update(assigned_names(target))
            continue
        if isinstance(stmt, ast.Import):
            (under_guard if type_only else at_run_time).update(
                alias.asname or alias.name.split('.')[0] for alias in stmt.names
            )
            continue
        if isinstance(stmt, ast.ImportFrom):
            (under_guard if type_only else at_run_time).update(alias.asname or alias.name for alias in stmt.names)
            continue
        # A nested function or class is its own scope, as in own_statements_guarded
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(stmt, ast.If) and _is_type_checking_test(stmt.test):
            # The body is type-only; the `else` is what runs, so it keeps the enclosing answer
            _collect_import_names(stmt.body, True, under_guard, at_run_time, aliases)
            _collect_import_names(stmt.orelse, type_only, under_guard, at_run_time, aliases)
            continue
        for field in ('body', 'orelse', 'finalbody'):
            _collect_import_names(getattr(stmt, field, None) or [], type_only, under_guard, at_run_time, aliases)
        for handler in getattr(stmt, 'handlers', None) or []:
            _collect_import_names(handler.body, type_only, under_guard, at_run_time, aliases)


def type_only_imports(body: List[ast.stmt]) -> set:
    """Names this scope imports ONLY under a ``TYPE_CHECKING`` guard, so nothing binds them at all.

    The distinction this draws is between two bindings that look identical and mean opposite
    things::

        if TYPE_CHECKING:          try:
            import requests            import requests
        else:                      except OSError:
            requests = None            requests = None

    On the left, the ``else`` is the only branch that ever runs: the name is None every time the
    program executes, a call through it raises ``AttributeError``, and no request is made and no
    credential goes anywhere -- which is what these rules are about, so silence is the right
    answer. On the right the import normally SUCCEEDS; the fallback is for the rare failure, so
    the name does hold the library and the call below it really does reach out.

    Keying on the value alone cannot tell them apart, and a pinned fixture for the left-hand shape
    is what caught it: ``test_a_type_checking_guard_leaves_the_name_none_at_run_time``, whose
    docstring says that if it ever starts reporting, that is a change of mind and not a bug fix.
    """
    under_guard: set = set()
    at_run_time: set = set()
    _collect_import_names(body, False, under_guard, at_run_time, importlib_aliases(body))
    return under_guard - at_run_time


def http_bindings(body: List[ast.stmt], inherited: Dict[str, str], aliases: Optional[tuple] = None) -> Dict[str, str]:
    """What each name in this scope is bound to, as far as the HTTP-client rules care.

    One word can be two classes in one file -- httpx's ``Client`` in one function and a storage
    SDK's in another -- so what a call builds is decided by the import visible where the call is
    written, not by the file's imports as a set. A name bound to anything else is recorded too, so
    that it shadows a binding of the same name from an enclosing scope.
    """
    bound = dict(inherited)
    #: Names nothing binds at run time, so a None beside them is the whole truth, not a fallback
    type_only = type_only_imports(body)
    #: What `importlib` and its `import_module` are called in this FILE, so the rule below can
    #: ask whether a call IS importlib's rather than whether it is spelled like it. The file's,
    #: not this scope's: `import importlib` sits at the top and the call is inside a function, so
    #: a scope-local answer found no alias and silently tagged nothing at all.
    if aliases is None:
        aliases = importlib_aliases(body)
    for stmt, guarded in own_statements_guarded(body):
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                root = alias.name.split('.')[0]
                name = alias.asname or root
                # A guard's handler may import a stand-in under the same name. That says what to
                # use when the library is absent, not what the name means, so it does not take a
                # library tag away -- the same reading the shadow branch below already applies.
                if guarded and bound.get(name) in LIBRARY_TAGS:
                    continue
                bound[name] = (
                    'httpx-module' if root in HTTPX_MODULES else 'requests-module' if root == 'requests' else 'other'
                )
        elif isinstance(stmt, ast.ImportFrom):
            module = (stmt.module or '').split('.')[0]
            for alias in stmt.names:
                name = alias.asname or alias.name
                # As above: a fallback import in a guard's handler does not unmake the library's.
                if guarded and bound.get(name) in LIBRARY_TAGS:
                    continue
                if alias.name in HTTPX_WRAPPERS:
                    bound[name] = 'httpx-client'
                elif module in HTTPX_MODULES and alias.name in HTTPX_CLIENTS:
                    bound[name] = 'httpx-client'
                elif module == 'requests' and alias.name in REQUESTS_SESSIONS:
                    bound[name] = 'requests-session'
                elif module == 'requests' and alias.name in REQUESTS_VERBS:
                    bound[name] = 'requests-verb'
                elif module == 'requests' and alias.name in REQUESTS_API_SUBMODULES:
                    # `from requests import sessions` then `sessions.Session()`: the submodule
                    # carries the same API, so the name it is imported under carries it too
                    bound[name] = 'requests-module'
                else:
                    bound[name] = 'other'
        elif isinstance(stmt, ast.ClassDef):
            # class Ours(requests.Session) builds a session as surely as requests.Session does, and
            # a rule that read only the library's own name would be answered by a subclass.
            #
            # The bases are resolved BEFORE the class's own name is bound, because a class may be
            # named after what it extends: `class Session(Session)` is a subclass of the imported
            # one, and binding the word first made the base resolve to the class being defined.
            tag = 'other'
            for base in stmt.bases:
                if isinstance(base, ast.Name) and bound.get(base.id) == 'requests-session':
                    tag = 'requests-session'
                elif (
                    isinstance(base, ast.Attribute)
                    and base.attr in REQUESTS_SESSIONS
                    # the same receiver test the call check uses, so the two cannot disagree
                    and bound.get(module_receiver(base.value, bound) or '') == 'requests-module'
                ):
                    tag = 'requests-session'
            # And a stand-in class defined in a guard's handler does not unmake the library's name
            # either: `except ImportError: class Session: ...` is what to use when it is absent.
            if guarded and bound.get(stmt.name) in LIBRARY_TAGS:
                continue
            bound[stmt.name] = tag
        else:
            # Anything else that binds a name SHADOWS an import of that name, and the shadow is
            # what the call site means: `from requests import get` beside a `def get(...)`, or a
            # local assignment, is the node's own `get` -- reporting it would fail valid code.
            shadowed = []
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                shadowed.append(stmt.name)
            for target in write_targets(stmt):
                shadowed.extend(assigned_names(target))
            if isinstance(stmt, (ast.For, ast.AsyncFor)):
                shadowed.extend(assigned_names(stmt.target))
            if isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    if item.optional_vars is not None:
                        shadowed.extend(assigned_names(item.optional_vars))
            value = getattr(stmt, 'value', None)
            for name in shadowed:
                # A binding in an import guard's handler is a fallback, not a shadow: it says what
                # to do when the library is absent. Taking the import's meaning away there left
                # every call below it unreported, for `requests` and for `from requests import get`
                # alike. Reading the handler rather than the tag is what tells this apart from a
                # real shadow of the same word -- `for requests in things` and a local
                # `requests = {}` still mean the node's own, and are still not reported.
                if guarded:
                    continue
                # Nor does assigning None to the library's own name, wherever it is written. That
                # is a fallback whatever handler holds it, which is what the handler list cannot
                # say: `except OSError: requests = None`, or `except _IMPORT_ERRORS:` naming a
                # tuple constant, is as much a fallback as `except ImportError:` and used to take
                # the tag away, leaving every call below it silent. Nothing is lost by keeping the
                # tag: if the import really failed, `requests.get(...)` fails on None at run time,
                # and a finding on the call is the right answer either way.
                #
                # EXCEPT when nothing binds the name at run time in the first place. Under a
                # `if TYPE_CHECKING:` guard the `else` is the only branch that ever executes, so
                # the name is None on every run, no call through it can reach the library, and
                # there is no credential going anywhere to report. That shape and an import
                # guard's fallback are written identically and mean opposite things, which is why
                # this asks type_only_imports rather than reading the value again.
                if bound.get(name) in LIBRARY_TAGS and _is_none_literal(value) and name not in type_only:
                    continue
                # A name bound from importlib carries what it imported: `requests =
                # importlib.import_module('requests')` is the library under its own name, and the
                # call below it is a call on the library.
                imported = _import_module_root(value, aliases)
                if imported is not None:
                    bound[name] = (
                        'httpx-module'
                        if imported in HTTPX_MODULES
                        else 'requests-module'
                        if imported == 'requests'
                        else 'other'
                    )
                    continue
                # Nor does a binding shadow the name its own value reads: `session = session()`
                # calls the imported one and then rebinds the word to what it returned.
                if value is not None and any(isinstance(sub, ast.Name) and sub.id == name for sub in ast.walk(value)):
                    continue
                bound[name] = 'other'
    return bound


def literal_keys(mapping: ast.Dict) -> Set[str]:
    """The string keys of a dictionary literal, lower-cased; the others cannot be read."""
    return {key.value.lower() for key in mapping.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)}


def header_mappings(body: List[ast.stmt], visible: Dict[str, Set[str]]) -> Dict[str, Set[str]]:
    """The header names each name in this scope is bound to, where that can be read at all.

    ``headers = {...}`` on the line above the call is the same mapping as one written inline, and
    a rule that read only the inline form would report the shorter half of the same code. A name
    assigned more than once is dropped instead of guessed at: this walker is not flow-sensitive,
    so the second assignment could be anything, and a finding on a guess is worse than a miss.
    """
    bound: Dict[str, Set[str]] = dict(visible)
    assigned: Dict[str, int] = {}
    for stmt in own_statements(body):
        targets = stmt.targets if isinstance(stmt, ast.Assign) else []
        if isinstance(stmt, ast.AnnAssign):
            targets = [stmt.target]
        for target in targets:
            if isinstance(target, ast.Name):
                assigned[target.id] = assigned.get(target.id, 0) + 1
                value = getattr(stmt, 'value', None)
                bound[target.id] = literal_keys(value) if isinstance(value, ast.Dict) else set()
            # headers['x-api-key'] = key, which builds the same mapping a line later
            elif (
                isinstance(target, ast.Subscript)
                and isinstance(target.value, ast.Name)
                and target.value.id in bound
                and isinstance(target.slice, ast.Constant)
                and isinstance(target.slice.value, str)
            ):
                bound[target.value.id] = bound[target.value.id] | {target.slice.value.lower()}
    for name, times in assigned.items():
        if times > 1:
            bound.pop(name, None)
    return bound


def root_name(node: ast.AST) -> Optional[str]:
    """Return the left-most Name of an attribute / subscript / call chain."""
    while True:
        if isinstance(node, ast.Attribute):
            node = node.value
        elif isinstance(node, ast.Subscript):
            node = node.value
        elif isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Name):
            return node.id
        else:
            return None


def is_mutable(expr: Optional[ast.AST], imports: Optional[Dict[str, str]] = None) -> bool:
    """True when ``expr`` builds a mutable container or attribute holder."""
    if isinstance(expr, (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)):
        return True
    if not isinstance(expr, ast.Call):
        return False
    if call_name(expr) in MUTABLE_FACTORIES:
        return True
    spelled = dotted_name(expr.func)
    if not spelled:
        return False
    resolved = resolve_imported(spelled, imports) if imports else spelled
    return resolved == 'threading.local' or resolved.rsplit('.', 1)[-1] in MUTABLE_FACTORIES


def is_thread_local(expr: Optional[ast.AST], imports: Optional[Dict[str, str]] = None) -> bool:
    """True when ``expr`` builds a ``threading.local()``."""
    if not isinstance(expr, ast.Call):
        return False
    spelled = dotted_name(expr.func)
    if not spelled:
        return False
    return (resolve_imported(spelled, imports) if imports else spelled) == 'threading.local'


def mentions_names(expr: ast.AST, names: Set[str], tainted: Set[str]) -> bool:
    """True when ``expr`` reads one of ``names``, as an attribute or a name, or a tainted name."""
    for sub in ast.walk(expr):
        if isinstance(sub, ast.Attribute) and sub.attr in names:
            return True
        if isinstance(sub, ast.Name) and (sub.id in names or sub.id in tainted):
            return True
    return False


def mentions_config(expr: ast.AST, tainted: Set[str]) -> bool:
    """True when ``expr`` reads the node's configuration or a name derived from it."""
    return mentions_names(expr, CONFIG_NAMES, tainted)


def mentions_credential(expr: ast.AST, tainted: Set[str]) -> bool:
    """True when ``expr`` reads a credential the node fetched, or a name derived from one.

    ``fields`` counts only when it is read off a credential: a schema with its own ``fields``
    tuple is not one, and a lint that said so would refuse code that holds no credential at all.
    """
    if mentions_names(expr, CREDENTIAL_NAMES, tainted):
        return True
    for sub in ast.walk(expr):
        if isinstance(sub, ast.Attribute) and sub.attr in CREDENTIAL_OF_A_CREDENTIAL:
            if mentions_names(sub.value, CREDENTIAL_NAMES, tainted):
                return True
    return False


def assigned_names(target: ast.AST) -> Iterator[str]:
    """Yield the plain names bound by an assignment target."""
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            yield from assigned_names(elt)


def flat_targets(target: ast.AST) -> Iterator[ast.AST]:
    """Yield each single target of an assignment target, descending into unpacking."""
    if isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            yield from flat_targets(elt)
    elif isinstance(target, ast.Starred):
        yield from flat_targets(target.value)
    else:
        yield target


def write_targets(stmt: ast.AST) -> List[ast.AST]:
    """Return every single target a statement writes (an annotation without a value writes nothing)."""
    if isinstance(stmt, (ast.Assign, ast.Delete)):
        roots = stmt.targets
    elif isinstance(stmt, ast.AugAssign):
        roots = [stmt.target]
    elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
        roots = [stmt.target]
    else:
        return []
    return [t for root in roots for t in flat_targets(root)]


def assigned_value(stmt: ast.AST) -> Optional[ast.AST]:
    """Return the value an Assign / AnnAssign stores, else None."""
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        return stmt.value
    return None


def _is_none_literal(value: Optional[ast.AST]) -> bool:
    """Whether a binding's value is the literal ``None``: the shape every import fallback uses."""
    return isinstance(value, ast.Constant) and value.value is None


def importlib_aliases(body: List[ast.stmt]) -> tuple:
    """The names in this file that mean ``importlib``, and those that mean its ``import_module``.

    Read so that the rule below can ask whether a call IS importlib's, rather than whether it is
    spelled like it. ``import importlib.util`` binds ``importlib`` as well, and either name may be
    aliased.
    """
    modules, functions = set(), set()
    for stmt in ast.walk(ast.Module(body=list(body), type_ignores=[])):
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.name.split('.')[0] != 'importlib':
                    continue
                # `import importlib as il` binds il; `import importlib.util` binds importlib
                modules.add(alias.asname or alias.name.split('.')[0])
        elif isinstance(stmt, ast.ImportFrom) and (stmt.module or '') == 'importlib':
            for alias in stmt.names:
                if alias.name == 'import_module':
                    functions.add(alias.asname or alias.name)
    return frozenset(modules), frozenset(functions)


def _import_module_root(value: Optional[ast.AST], aliases: tuple = ((), ())) -> Optional[str]:
    """The root module an ``importlib.import_module('x.y')`` call imports, when it can be read.

    A name bound from one of these is the module, under whatever name the node chose for it, so it
    carries the module's tag. Only a constant argument can be read; ``import_module(name)`` with a
    variable says nothing, and returns None here so the binding is treated as any other.

    The callee must RESOLVE to importlib's function, not merely be spelled like it. Any callee
    named ``import_module`` used to qualify, so a node's own helper of that name --
    ``table = import_module('requests')`` over a mapping of readers -- tagged an ordinary
    dictionary as the requests module and reported ``table.get('ok')`` as an HTTP call. A lint that
    reports working code gets switched off, which costs more than the rule earns.
    """
    if not isinstance(value, ast.Call) or not value.args:
        return None
    modules, functions = aliases
    func = value.func
    if isinstance(func, ast.Attribute):
        # `importlib.import_module(...)`, or an alias of importlib
        if func.attr != 'import_module' or not isinstance(func.value, ast.Name) or func.value.id not in modules:
            return None
    elif isinstance(func, ast.Name):
        # a bare name, only when `from importlib import import_module` bound it
        if func.id not in functions:
            return None
    else:
        return None
    first = value.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value.split('.')[0]
    return None


def module_receiver(expr: ast.AST, bound: Dict[str, str]) -> Optional[str]:
    """The module name a receiver chain is rooted at, when the chain is nothing but names.

    ``requests.get``, ``requests.api.get`` and ``requests.sessions.Session`` all name something the
    library exports, so each is read as the module's. Anything else in the chain means the receiver
    is no longer the module:

    * a call -- ``requests.Session().get(...)`` is a method on a session the node BUILT, which is
      the right thing to do and is already answered by the finding on the constructor;
    * a subscript, which is a lookup in something the module happens to hold;
    * ``__dict__``, which is the module's mapping rather than its API: ``requests.__dict__.get``
      is a dictionary read, not a request.

    An intermediate link has to be a submodule that carries the same API: ``requests.api.get`` and
    ``requests.sessions.Session`` are the library's, while ``requests.codes.get('ok')`` is a
    lookup in a table of status names and ``requests.Session.request`` is a method read off a
    class. Only :data:`REQUESTS_API_SUBMODULES` pass.

    That restriction is about ``requests``, whose API is those two submodules and nothing else.
    Applying it to every root took away what the rule used to report: httpx's client is reached
    through private submodules -- ``httpx._client.Client()`` -- that no fixed list can enumerate,
    so for a root that is not ``requests`` the chain's links are not restricted.

    Args:
        expr: the receiver of the call or attribute being read.
        bound: what each name in scope is bound to, which says whether the root is ``requests``.

    Returns:
        The root name, or None when the chain is not a plain one rooted at a name, or when it is
        rooted at ``requests`` and reaches through something that is not part of its API.
    """
    # This is handed the RECEIVER, not the name being called, so every link in it is an intermediate.
    links = []
    while isinstance(expr, ast.Attribute):
        links.append(expr.attr)
        expr = expr.value
    if not isinstance(expr, ast.Name):
        return None
    if bound.get(expr.id) == 'requests-module' and any(link not in REQUESTS_API_SUBMODULES for link in links):
        return None
    return expr.id


def own_expressions(stmt: ast.stmt) -> Iterator[ast.AST]:
    """Yield the expression nodes that belong to ``stmt`` itself, not to statements inside it.

    Iterative, and stopping at each nested statement, so walking a chain of several hundred
    ``elif``s costs what its own tests cost rather than the square of the chain.
    """
    todo = [sub for sub in ast.iter_child_nodes(stmt) if not isinstance(sub, (ast.stmt, ast.excepthandler))]
    while todo:
        current = todo.pop()
        yield current
        todo.extend(sub for sub in ast.iter_child_nodes(current) if not isinstance(sub, (ast.stmt, ast.excepthandler)))


def definition_header(node: ast.AST) -> List[ast.AST]:
    """The parts of a def, lambda or class that run in the scope around it: decorators, defaults, annotations, bases."""
    parts: List[Optional[ast.AST]] = list(getattr(node, 'decorator_list', []))
    if isinstance(node, ast.ClassDef):
        parts.extend(node.bases)
        parts.extend(keyword.value for keyword in node.keywords)
    else:
        arguments = node.args
        parts.extend(arguments.defaults)
        parts.extend(arguments.kw_defaults)
        if not isinstance(node, ast.Lambda):
            params = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs, arguments.vararg, arguments.kwarg]
            parts.extend(param.annotation for param in params if param is not None)
            parts.append(node.returns)
    return [part for part in parts if part is not None]


def outbound_imports(imported: ast.AST, base: str) -> Set[str]:
    """The dotted names, starting with ``base``, through which one import brings ai.common.utils.outbound's helpers."""
    names: Set[str] = set()
    if isinstance(imported, ast.ImportFrom) and imported.level == 0:
        for alias in imported.names:
            if (alias.asname or alias.name) != base:
                continue
            if imported.module == OUTBOUND_MODULE and alias.name in OUTBOUND_HELPERS:
                names.add(base)
            elif imported.module == OUTBOUND_MODULE.rsplit('.', 1)[0] and alias.name == 'outbound':
                names.update(f'{base}.{helper}' for helper in OUTBOUND_HELPERS)
    elif isinstance(imported, ast.Import):
        for alias in imported.names:
            if alias.name != OUTBOUND_MODULE:
                continue
            if alias.asname == base:
                names.update(f'{base}.{helper}' for helper in OUTBOUND_HELPERS)
            elif alias.asname is None and base == OUTBOUND_MODULE.split('.')[0]:
                names.update(f'{OUTBOUND_MODULE}.{helper}' for helper in OUTBOUND_HELPERS)
    return names


def own_nodes(scope: ast.AST) -> Iterator[ast.AST]:
    """Yield the nodes of ``scope``'s own body, never entering a nested function, lambda or class."""
    todo = list(ast.iter_child_nodes(scope))
    while todo:
        sub = todo.pop()
        yield sub
        if not isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            todo.extend(ast.iter_child_nodes(sub))


def comprehension_targets(scope: ast.AST) -> Set[int]:
    """The ids of the names a comprehension's ``for`` binds under ``scope``: each binds only inside the comprehension."""
    return {id(name) for sub in ast.walk(scope) if isinstance(sub, ast.comprehension) for name in ast.walk(sub.target)}


def comprehension_bound(scope: ast.AST) -> Dict[int, Set[str]]:
    """
    For each node inside a comprehension under ``scope``, the names that comprehension's ``for`` clauses bind there.

    A comprehension's targets bind only inside it, so a read of one of those
    names there is the comprehension's own value, never the module's of that
    spelling. Its first iterable runs in the enclosing scope, so the nodes of
    that iterable are left out. A node inside nested comprehensions has the
    names of each.
    """
    bound: Dict[int, Set[str]] = {}
    for comp in own_nodes(scope):
        # Step 1: a comprehension and the names all its for clauses bind
        if not isinstance(comp, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        # (only the names a target binds: ``for KEY[0] in ...`` reads KEY, it binds nothing)
        names = set().union(*(_bound_names(gen.target) for gen in comp.generators))

        # Step 2: every node it runs in its own scope: the element (or key and value), every target (a target
        # like ``KEY[KEY.get('n')]`` evaluates there), the conditions and every iterable after the first
        inside: List[ast.AST] = [getattr(comp, field) for field in ('elt', 'key', 'value') if hasattr(comp, field)]
        for index, gen in enumerate(comp.generators):
            inside.append(gen.target)
            inside.extend(gen.ifs)
            if index:
                inside.append(gen.iter)
        for root in inside:
            for node in ast.walk(root):
                bound.setdefault(id(node), set()).update(names)
    return bound


def local_names(func: ast.AST) -> Set[str]:
    """Return the names ``func`` binds in its own scope: parameters, assignments, imports, defs."""
    # Step 1: its parameters
    names: Set[str] = set()
    args = func.args
    for a in args.posonlyargs + args.args + args.kwonlyargs + [args.vararg, args.kwarg]:
        if a is not None:
            names.add(a.arg)

    # Step 2: every name its own body binds; a comprehension's target binds only inside the comprehension,
    # so it does not hide the module's name of that spelling from the rest of the function (a read inside
    # the comprehension is its own: comprehension_bound)
    inner = comprehension_targets(func)
    declared: Set[str] = set()
    for sub in own_nodes(func):
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, (ast.Store, ast.Del)) and id(sub) not in inner:
            names.add(sub.id)
        elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(sub.name)
        elif isinstance(sub, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split('.')[0] for a in sub.names)
        elif isinstance(sub, ast.Global):
            declared.update(sub.names)

    # Step 3: a name declared global is the module's, not this scope's
    return names - declared


def global_names(func: ast.AST) -> Set[str]:
    """Return the names ``func`` declares ``global`` in its own scope."""
    return {n for sub in own_nodes(func) if isinstance(sub, ast.Global) for n in sub.names}


def function_scopes(node: ast.AST, enclosing: frozenset = frozenset()) -> Iterator[tuple]:
    """
    Yield ``(function, bound)`` for every function under ``node``.

    ``bound`` holds the names the function or an enclosing function binds: a
    name outside it resolves to the module. Class scopes are not enclosing.
    """
    for sub in own_nodes(node):
        if isinstance(sub, ast.ClassDef):
            yield from function_scopes(sub, enclosing)
        elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            bound = (enclosing - global_names(sub)) | local_names(sub)
            yield sub, bound
            yield from function_scopes(sub, bound)


def taint_from(func: ast.AST, names: Set[str], seed: Iterable[str] = ()) -> Set[str]:
    """The names of ``func`` assigned from ``names``, iterated until no new name is tainted."""
    tainted: Set[str] = set(seed)
    while True:
        before = len(tainted)
        for sub in ast.walk(func):
            value = assigned_value(sub)
            if value is not None and mentions_names(value, names, tainted):
                for t in write_targets(sub):
                    tainted.update(assigned_names(t))
            elif isinstance(sub, (ast.For, ast.comprehension)) and mentions_names(sub.iter, names, tainted):
                tainted.update(assigned_names(sub.target))
        if len(tainted) == before:
            return tainted


def function_taint(func: ast.AST, seed: Iterable[str] = ()) -> Set[str]:
    """Return the names of ``func`` assigned from config, iterated until no new name is tainted."""
    return taint_from(func, CONFIG_NAMES, seed=seed)


def credential_taint(func: ast.AST, seed: Iterable[str] = ()) -> Set[str]:
    """Return the names of ``func`` assigned from a credential the node fetched."""
    return taint_from(func, CREDENTIAL_NAMES | CREDENTIAL_OF_A_CREDENTIAL, seed=seed)


def is_caller_record(expr: ast.AST) -> bool:
    """True when ``expr`` is the caller record: ``<x>.caller``, ``<x>._caller`` or ``getattr(<x>, 'caller')``."""
    if isinstance(expr, ast.Attribute) and expr.attr in CALLER_NAMES:
        return True
    return (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Name)
        and expr.func.id == 'getattr'
        and len(expr.args) >= 2
        and isinstance(expr.args[1], ast.Constant)
        and expr.args[1].value in CALLER_NAMES
    )


def names_identity_field(expr: ast.AST) -> bool:
    """True when ``expr`` is a string constant naming an identity field."""
    return isinstance(expr, ast.Constant) and expr.value in IDENTITY_FIELDS


def reads_identity(expr: ast.AST, tainted: Set[str]) -> bool:
    """
    True when ``expr`` reads a caller identity field, or a name assigned from one.

    The field may be read as an attribute (``self.caller.userId``), an item or
    a ``get`` of the record (``caller['userId']``, ``caller.get('userId')``)
    or through ``getattr(self.caller, 'userId')``.
    """
    for sub in ast.walk(expr):
        if isinstance(sub, ast.Attribute) and sub.attr in IDENTITY_FIELDS and is_caller_record(sub.value):
            return True
        if isinstance(sub, ast.Subscript) and names_identity_field(sub.slice):
            if any(is_caller_record(s) for s in ast.walk(sub.value)):
                return True
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == 'get':
            if (
                sub.args
                and names_identity_field(sub.args[0])
                and any(is_caller_record(s) for s in ast.walk(sub.func.value))
            ):
                return True
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == 'getattr':
            if len(sub.args) >= 2 and names_identity_field(sub.args[1]):
                if any(is_caller_record(s) for s in ast.walk(sub.args[0])):
                    return True
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load) and sub.id in tainted:
            return True
    return False


def _own_walk(node: ast.AST) -> Iterator[ast.AST]:
    """Yield ``node`` and its descendants, never entering a nested function, lambda or class."""
    yield node
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
        yield from own_nodes(node)


def _bound_names(target: Optional[ast.AST]) -> Set[str]:
    """The plain names an assignment target binds, unpacking included."""
    if target is None:
        return set()
    return {name for t in flat_targets(target) for name in assigned_names(t)}


def _imports_outbound(sub: ast.AST, name: str) -> Optional[bool]:
    """
    Whether an import statement binds ``name`` to the outbound module or one of its helpers (True), binds it to
    something else (False), or does not bind it (None).
    """
    if isinstance(sub, ast.ImportFrom):
        for alias in sub.names:
            if (alias.asname or alias.name) != name:
                continue
            if sub.level == 0 and sub.module == OUTBOUND_MODULE and alias.name in (*HTTPX_HELPERS, *AIOHTTP_HELPERS):
                return True
            # ``from ai.common.utils import outbound``: the module itself
            return sub.level == 0 and sub.module == OUTBOUND_MODULE.rsplit('.', 1)[0] and alias.name == 'outbound'
    elif isinstance(sub, ast.Import):
        for alias in sub.names:
            if alias.asname is None and '.' in alias.name:
                root = alias.name.split('.')[0]
                if root != name:
                    continue
                if root == OUTBOUND_MODULE.split('.')[0]:
                    # ``import ai.common.utils`` binds the package ``ai`` itself: the same object every other import
                    # of it binds, the outbound one included, so it does not decide what the name is
                    continue
                # ``import outbound.other`` binds ``outbound`` to another package, whatever the file aliased
                return False
            if (alias.asname or alias.name) == name:
                return alias.name == OUTBOUND_MODULE
    return None


def _scope_binds(scope: ast.AST, name: str) -> Optional[bool]:
    """
    What a function or lambda makes ``name`` in its own body: the outbound module or a helper of it (True: a local
    import of one, or a global declaration, so the file's import), something else (False: a parameter, an assignment,
    a definition or another import of that spelling), or None when it does not bind the name.
    """
    nodes = list(own_nodes(scope))
    if any(isinstance(sub, ast.Global) and name in sub.names for sub in nodes):
        return True
    params = scope.args
    declared = [*params.posonlyargs, *params.args, *params.kwonlyargs, params.vararg, params.kwarg]
    if name in {a.arg for a in declared if a}:
        return False
    in_comprehension = comprehension_targets(scope)
    for sub in nodes:
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store) and sub.id == name:
            if id(sub) not in in_comprehension:
                return False
        elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and sub.name == name:
            return False
        elif isinstance(sub, (ast.Import, ast.ImportFrom)):
            found = _imports_outbound(sub, name)
            if found is not None:
                return found
    return None


def outbound_import_at(name: str, node: ast.AST, parents: Dict[ast.AST, ast.AST]) -> bool:
    """
    Whether ``name`` (a helper's spelling, or the outbound module's) read at ``node`` is the outbound import, not a
    comprehension's, function's or lambda's own binding of that spelling (a parameter defaulting to a stand-in, say).

    Walked from ``node`` out: a comprehension whose ``for`` binds the name decides (its first iterable runs in the
    scope around it); a function or lambda that binds it decides, by what it binds it to (a default or decorator runs
    in the scope around its function). Reaching the module, it is the file's import.

    Args:
        name: The first part of the spelling at the call (``connection_httpx_kwargs``, or ``outbound``).
        node: Where it is read (the helper's call).
        parents: Every node's parent in the file.

    Returns:
        True when the name there is the outbound import.
    """
    child, parent = node, parents.get(node)
    while parent is not None:
        if isinstance(parent, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            in_first = any(sub is node for sub in ast.walk(parent.generators[0].iter))
            if not in_first and any(name in _bound_names(gen.target) for gen in parent.generators):
                return False
        elif isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            in_header = child is parent.args or child in getattr(parent, 'decorator_list', [])
            found = None if in_header else _scope_binds(parent, name)
            if found is not None:
                return found
        child, parent = parent, parents.get(parent)
    return True


def identity_taint(func: ast.AST) -> Dict[int, FrozenSet[str]]:
    """
    The names holding a caller identity where each node of ``func`` runs, followed in statement order.

    An assignment from an identity taints the names it binds and any other
    assignment to a name clears it, so a name reused for something else is
    clean again. A branch keeps a name tainted when either way taints it, a
    loop body is followed until the taint at its head stops growing (a
    ``break`` skips the loop's ``else``), an exception handler sees every state
    its try body passed through, and a ``finally`` also every state an
    ``else`` or a handler passed through. A ``match`` and a ``try`` with
    ``except*`` are not followed: unsupported-construct refuses each.

    Returns:
        The taint in effect BEFORE each node of the function's own statements
        runs, by ``id(node)``.
    """
    taint_of: Dict[int, FrozenSet[str]] = {}
    loops: List[Dict[str, Set[str]]] = []

    def mark(nodes: Iterable[Optional[ast.AST]], tainted: Set[str]) -> None:
        frozen = frozenset(tainted)
        for node in nodes:
            if node is None:
                continue
            for sub in _own_walk(node):
                taint_of[id(sub)] = taint_of.get(id(sub), frozenset()) | frozen

    def bind(names: Set[str], value: Optional[ast.AST], tainted: Set[str], keep: bool = False) -> Set[str]:
        if value is not None and reads_identity(value, tainted):
            return tainted | names
        return set(tainted) if keep else tainted - names

    def block(statements: List[ast.stmt], tainted: Set[str]) -> Set[str]:
        for stmt in statements:
            tainted = statement(stmt, tainted)
        return tainted

    def passed_through(statements: List[ast.stmt], start: Set[str], end: Set[str]) -> Set[str]:
        """Every state ``statements`` passed through: their start, the state before each node, their end."""
        states = set(start) | end
        for inner in statements:
            for sub in _own_walk(inner):
                states |= taint_of.get(id(sub), frozenset())
        return states

    def statement(stmt: ast.stmt, tainted: Set[str]) -> Set[str]:
        """Mark the taint before each node ``stmt`` runs; return the taint after it."""
        # Step 1: a nested definition is its own scope; it rebinds its name. A match or a try with except*
        # is refused on its own (unsupported-construct), so it is not followed and changes nothing here
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            mark(stmt.decorator_list, tainted)
            return tainted - {stmt.name}
        if type(stmt).__name__ in UNSUPPORTED_STATEMENTS:
            return tainted

        # Step 2: compound statements: their header runs before the body
        if isinstance(stmt, ast.If):
            mark([stmt.test], tainted)
            return block(stmt.body, set(tainted)) | block(stmt.orelse, set(tainted))
        if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            # The loop head joins the entry with every pass's end (and every
            # continue) until that stops growing: a value carried round the
            # loop any number of times is seen (the set of names is finite, so
            # this ends). The else runs only when the loop is exhausted; a
            # break leaves past it and joins after it
            names = _bound_names(stmt.target) if isinstance(stmt, (ast.For, ast.AsyncFor)) else set()
            head = set(tainted)
            frame: Dict[str, Set[str]] = {'break': set(), 'continue': set()}
            loops.append(frame)
            try:
                while True:
                    if isinstance(stmt, ast.While):
                        mark([stmt.test], head)
                        end = block(stmt.body, set(head))
                    else:
                        mark([stmt.iter, stmt.target], head)
                        end = block(stmt.body, bind(names, stmt.iter, set(head)))
                    end |= frame['continue']
                    if end <= head:
                        break
                    head |= end
            finally:
                loops.pop()
            return block(stmt.orelse, head) | frame['break']
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                mark([item.context_expr, item.optional_vars], tainted)
                tainted = bind(_bound_names(item.optional_vars), item.context_expr, tainted)
            return block(stmt.body, tainted)
        if isinstance(stmt, ast.Try):
            body = block(stmt.body, set(tainted))
            # An exception can leave the body before any of its nodes: a
            # handler sees every state the body passed through, not just its
            # entry and its end
            raised = passed_through(stmt.body, tainted, body)
            orelse = block(stmt.orelse, set(body))
            merged = set(orelse)
            # A finally on an exception's path sees, besides those, every state
            # the else and each handler passed through (one can raise partway)
            exceptional = raised | passed_through(stmt.orelse, body, orelse)
            for handler in stmt.handlers:
                mark([handler.type], raised)
                start = raised - ({handler.name} if handler.name else set())
                end = block(handler.body, set(start))
                merged |= end
                exceptional |= passed_through(handler.body, start, end)
            if stmt.finalbody:
                block(stmt.finalbody, exceptional | merged)
            return block(stmt.finalbody, merged)

        # Step 3: a simple statement runs with the taint before it, then binds;
        # a break or continue hands its state to its loop and ends the block
        mark([stmt], tainted)
        if isinstance(stmt, (ast.Break, ast.Continue)) and loops:
            loops[-1]['break' if isinstance(stmt, ast.Break) else 'continue'] |= tainted
            return set()
        if isinstance(stmt, ast.AugAssign):
            return bind(_bound_names(stmt.target), stmt.value, tainted, keep=True)
        if isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.Delete)):
            names = {name for t in write_targets(stmt) for name in assigned_names(t)}
            return bind(names, assigned_value(stmt), tainted)
        return tainted

    if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
        block(func.body, set())
    return taint_of


def is_identity_safe_call(call: ast.Call) -> bool:
    """True for a call that only converts, tests or logs, and for a call on the node's own ``self.state`` / ``self.files``."""
    if call_name(call) in IDENTITY_SAFE_CALLS:
        return True
    receiver = call.func.value if isinstance(call.func, ast.Attribute) else None
    return (
        isinstance(receiver, ast.Attribute)
        and receiver.attr in DOOR_NAMES
        and isinstance(receiver.value, ast.Name)
        and receiver.value.id == 'self'
    )


def paired_values(target: ast.AST, value: ast.AST) -> Iterator[tuple]:
    """
    Yield ``(name, value)`` for each plain name an assignment binds.

    A literal unpacking (``a, b = [], {}``) pairs each name with its own value;
    any other unpacking yields the names with the whole value, which is mutable
    only when the value itself is a container.
    """
    if isinstance(target, ast.Name):
        yield target.id, value
    elif isinstance(target, (ast.Tuple, ast.List)):
        if (
            isinstance(value, (ast.Tuple, ast.List))
            and len(value.elts) == len(target.elts)
            and not any(isinstance(e, ast.Starred) for e in target.elts + value.elts)
        ):
            for t, v in zip(target.elts, value.elts):
                yield from paired_values(t, v)
        else:
            for name in assigned_names(target):
                yield name, None


def functions(tree: ast.AST) -> Iterator[ast.AST]:
    """Yield every function and method in a module, at any depth."""
    for sub in ast.walk(tree):
        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            yield sub


def reached_nodes(func: ast.AST) -> List[ast.AST]:
    """
    Return the nodes a function runs: its own body, plus the local functions it calls by name.

    A nested function that is defined but never called contributes nothing; one
    the body calls directly (``close_client()``) runs, and so does whatever it
    calls by name in turn.
    """
    reached: List[ast.AST] = []
    seen: Set[int] = set()
    todo = [func]
    while todo:
        scope = todo.pop()
        if id(scope) in seen:
            continue
        seen.add(id(scope))
        body = list(own_nodes(scope))
        reached.extend(body)
        local_defs = {sub.name: sub for sub in body if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef))}
        called = {sub.func.id for sub in body if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)}
        todo.extend(local_defs[name] for name in sorted(called & set(local_defs)))
    return reached


def self_attrs(node: ast.AST) -> Set[str]:
    """Return every ``self.<attr>`` a method reaches (not an uncalled nested function's)."""
    return {
        sub.attr
        for sub in reached_nodes(node)
        if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) and sub.value.id == 'self'
    }


def self_calls(node: ast.AST) -> Set[str]:
    """Return the names of the ``self.<method>(...)`` calls a method reaches."""
    return {
        sub.func.attr
        for sub in reached_nodes(node)
        if isinstance(sub, ast.Call)
        and isinstance(sub.func, ast.Attribute)
        and isinstance(sub.func.value, ast.Name)
        and sub.func.value.id == 'self'
    }


def method_closure(methods: Dict[str, ast.AST], start: str) -> List[ast.AST]:
    """Return ``start`` and every same-class method it reaches through ``self.<m>()``."""
    seen, order, todo = set(), [], [start]
    while todo:
        name = todo.pop()
        if name in seen or name not in methods:
            continue
        seen.add(name)
        order.append(methods[name])
        todo.extend(sorted(self_calls(methods[name]), reverse=True))
    return order


def alias_flow(
    body: List[ast.stmt], aliases: Set[str], is_source, scan, trace: Optional[List[Set[str]]] = None
) -> Set[str]:
    """
    Walk ``body`` in execution order, tracking the names that may alias a source; return the set after it.

    ``scan(expr, aliases)`` is called on every expression with the alias set
    that holds where it runs. Both arms of a branch are walked and their sets
    merged by union (a name aliases after the join if it may on any path); a
    loop is walked as zero or more passes, and a ``while`` condition is scanned
    again with what the body carries back; an exception handler starts from
    every state the ``try`` body passed through, and ``finally`` is scanned
    with those exceptional states as well as the normal exits, while only the
    normal exits flow past the ``try`` and an exception leaving it carries the
    state its ``finally`` left; a plain rebinding on the straight line ends
    the alias. Nested function and class bodies do not run here, and a
    ``match`` or a ``try`` with ``except*`` is not walked: unsupported-construct
    refuses each. ``trace``, when given, receives the set after every statement.

    Limits (a static pass, not an interpreter): only plain names alias; an
    alias stored in an attribute, a container or passed through a call is not
    followed, and an exception is assumed possible after any statement (in a
    ``finally``, after each of its own statements: one raised by its first
    statement before that statement binds is not modelled).
    """
    # Step 1: a copy, so the caller's set is never changed under it
    aliases = set(aliases)

    def walk(stmts: List[ast.stmt], state: Set[str]) -> Set[str]:
        """Walk a nested block from ``state`` with this walk's source test, scan and trace."""
        return alias_flow(stmts, state, is_source, scan, trace)

    # Step 2: each statement in execution order; a nested definition runs nothing where it stands, and a
    # match or a try with except* is refused on its own (unsupported-construct), so it is not walked
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if type(stmt).__name__ in UNSUPPORTED_STATEMENTS:
            continue
        if isinstance(stmt, ast.If):
            # A branch: its test runs first, and a name aliases after the join if either arm leaves it so
            scan(stmt.test, aliases)
            aliases = walk(stmt.body, aliases) | walk(stmt.orelse, aliases)
        elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            # A loop: its header runs once before the first pass, the body zero or more times, then the else
            is_for = isinstance(stmt, (ast.For, ast.AsyncFor))
            scan(stmt.iter if is_for else stmt.test, aliases)
            entry = set(aliases)
            for _ in range(2):  # a second pass carries what one iteration leaves into the next
                begin = set(entry)
                if is_for:
                    begin -= set(assigned_names(stmt.target))
                entry |= walk(stmt.body, begin)
            if not is_for:
                # The condition runs again after every iteration, with what the body left
                scan(stmt.test, entry)
            aliases = walk(stmt.orelse, entry)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            # A with: each context expression runs, and its target, bound to what entering returned, aliases nothing
            for item in stmt.items:
                scan(item.context_expr, aliases)
                if item.optional_vars is not None:
                    aliases -= set(assigned_names(item.optional_vars))
            aliases = walk(stmt.body, aliases)
        elif isinstance(stmt, ast.Try):
            # A handler may start from any point the body reached, not only its entry or end
            points: List[Set[str]] = [set(aliases)]
            after = alias_flow(stmt.body, aliases, is_source, scan, points)
            anywhere = set().union(after, *points)

            # A handler's type is evaluated as an exception reaches it: with any state the body passed through
            for handler in stmt.handlers:
                if handler.type is not None:
                    scan(handler.type, anywhere)

            # The else arm and the handlers can raise too: their points are exceptional states as well
            raised: List[Set[str]] = list(points)
            outs = [alias_flow(stmt.orelse, after, is_source, scan, raised)]
            outs += [alias_flow(h.body, set(anywhere), is_source, scan, raised) for h in stmt.handlers]
            normal = set().union(*outs)

            # finally runs on every exit: scan it with the normal and the exceptional states alike (one
            # pass over their union is exact: every transfer is a per-name gen/kill). An exception
            # leaves the try only after finally has run over it, so the enclosing trace gets the
            # states finally passes through and ends in, never the states before it. What flows past
            # the try comes from the normal continuations only (an exit by exception never reaches
            # the next statement).
            leaving: List[Set[str]] = []
            ended = alias_flow(stmt.finalbody, set().union(normal, *raised), is_source, scan, leaving)
            if trace is not None:
                trace.extend(leaving + [ended])
            aliases = walk(stmt.finalbody, normal)
        else:
            # A simple statement: its reads run before its bindings.
            scan(stmt, aliases)
            value = assigned_value(stmt)
            for t in write_targets(stmt):
                if isinstance(t, ast.Name):
                    # Assign and a value-bearing AnnAssign bind alike; write_targets skips a bare annotation
                    if value is not None and is_source(value):
                        aliases.add(t.id)
                    else:
                        aliases.discard(t.id)
        # The state after this statement, for a caller that traces every point
        if trace is not None:
            trace.append(set(aliases))

    # Step 3: what may alias a source once the block has run
    return aliases


def opens(value: ast.AST, tainted: Set[str]) -> bool:
    """
    True when an assigned value opens something: a constructed object or an opener call.

    A constructor (a capitalised callee other than a value type) or a callee whose
    name says it connects, opens, starts, loads or spawns. A call made on the
    configuration (``cfg.base_url.strip()``) computes a value and never opens.
    """
    if not isinstance(value, ast.Call):
        return False
    root = root_name(value.func)
    if root in CONFIG_NAMES or root in tainted:
        return False
    if isinstance(value.func, ast.Attribute):
        inner = value.func.value
        if isinstance(inner, ast.Attribute) and inner.attr in CONFIG_NAMES:
            return False
    name = call_name(value) or ''
    if name[:1].isupper():
        return name not in VALUE_TYPES
    words = {w.lower() for w in re.findall(r'[A-Z]?[a-z]+|[A-Z]+(?![a-z])', name)}
    return bool(words & OPENER_WORDS)


def is_instance_class(cls: ast.ClassDef) -> bool:
    """True for a node's instance class: named like one (``IInstance``) or built on one (``IInstanceBase``)."""
    # Step 1: the class's own name and the plain names of its bases
    names = [cls.name]
    for base in cls.bases:
        if isinstance(base, ast.Name):
            names.append(base.id)
        elif isinstance(base, ast.Attribute):
            names.append(base.attr)

    # Step 2: any of them ending like an instance class makes this one
    return any(name.endswith(INSTANCE_CLASS_ENDINGS) for name in names)


def released(node: ast.AST, deletes: bool = True) -> Optional[str]:
    """
    Name the release ``node`` performs, or None.

    A call of a release method on any receiver (``f.close()``, ``proc.kill()``),
    of a deleting function on its module (``os.remove()``, ``shutil.rmtree()``)
    or by its bare imported name (``rmtree()``); with ``deletes``, also
    ``del self.<attr>``.
    """
    # Step 1: dropping one of the node's own attributes
    if isinstance(node, ast.Delete):
        if not deletes:
            return None
        for target in node.targets:
            if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == 'self':
                return f'del self.{target.attr}'
        return None

    # Step 2: a call, judged by what it calls; a module function only on its own module
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Attribute):
        owner = func.value.id if isinstance(func.value, ast.Name) else None
        if func.attr in RELEASE_FUNCTIONS.get(owner, ()):
            return f'{owner}.{func.attr}()'
        if func.attr in RELEASE_METHODS:
            return f'.{func.attr}()'
    elif isinstance(func, ast.Name) and func.id in RELEASE_NAMES:
        return f'{func.id}()'
    return None


def line_comments(path: Path) -> Dict[int, str]:
    """The comment each line of a source file ends in, by line number; a ``#`` inside a string is no comment."""
    # Step 1: the file's own tokens, so a string that holds a ``#`` is read as the string it is
    with path.open(encoding='utf-8') as source:
        tokens = list(tokenize.generate_tokens(source.readline))

    # Step 2: each comment token, by the line it is on
    return {token.start[0]: token.string for token in tokens if token.type == tokenize.COMMENT}


def self_method_called(node: ast.AST, methods: Dict[str, ast.AST]) -> Optional[str]:
    """Return the same-class method ``node`` calls through ``self.<m>()``, else None."""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == 'self'
        and node.func.attr in methods
    ):
        return node.func.attr
    return None


def handler_types(handler: ast.ExceptHandler) -> Optional[List[str]]:
    """The names of the exceptions ``handler`` catches, as written (``psycopg2.Error``), None for all."""
    # Step 1: a bare ``except:`` catches everything
    if handler.type is None:
        return None

    # Step 2: one type or a tuple of them, each as written, so a qualified name is never read as a built-in
    named = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    names = []
    for node in named:
        if isinstance(node, ast.Name):
            names.append(node.id)
        elif isinstance(node, ast.Attribute):
            names.append(ast.unparse(node))
        else:
            return None  # a type computed at run time: it may catch anything
    return names


def guards_releases(handlers: List[ast.ExceptHandler], imported: AbstractSet[str] = frozenset()) -> bool:
    """
    Whether a ``try`` with ``handlers`` contains a release's failure raised in its body.

    A release's failure is of a type no static check can name (an ``OSError``,
    a driver's or an SDK's own error), so a handler may receive one unless
    every type it names is a built-in exception no release raises
    (``NOT_RELEASE_FAILURES``). Python hands an exception to the first
    handler that matches it, so the first handler that surely may receive the
    failure (one catching everything, or naming another type) decides: it
    contains it when it raises nothing, and one with a ``raise`` in it, a
    re-raise included, lets the failure out of ``close`` again whatever a
    later handler would have done.

    A name spelled like one of those built-ins that may be a library's own
    error (qualified, ``client_errors.ValueError``, or bound by an import in
    the file, ``from client_errors import ValueError``) cannot be told apart
    from the built-in: a handler naming only such names and listed built-ins
    may receive the failure or not. Re-raising, it may let the failure out,
    so the try guards nothing; raising nothing, it contains the failure if it
    receives it and passes it on if not, so the next handler decides.

    Args:
        handlers: The try's handlers, in order.
        imported: The names the file binds by import (a bare name among them
            that spells a listed built-in may be a library's own error).
    """
    for handler in handlers:
        names = handler_types(handler)
        raises = any(isinstance(sub, ast.Raise) for statement in handler.body for sub in _own_walk(statement))

        # Step 1: a handler catching everything receives the failure and decides
        if names is None:
            return not raises

        # Step 2: each type named: a listed built-in, a name that may be one or a library's own, or another
        ambiguous = [
            name
            for name in names
            if ('.' in name and name.rsplit('.', 1)[1] in NOT_RELEASE_FAILURES)
            or (name in imported and name in NOT_RELEASE_FAILURES)
        ]
        builtin = [name for name in names if name in NOT_RELEASE_FAILURES and name not in imported]

        # Step 3: another type may be the release's failure: this handler decides, containing it unless it raises
        if len(ambiguous) + len(builtin) < len(names):
            return not raises

        # Step 4: one that may be a library's own error, re-raising, may let the failure out: no guard
        if ambiguous and raises:
            return False

        # Step 5: otherwise the failure is contained here or passes on: the next handler decides

    # Step 6: no handler surely receives a release's failure, so it may leave the try
    return False


def imported_names(scope: ast.AST) -> Set[str]:
    """
    The names the imports of ``scope``'s own body bind (not a nested function's or class's).

    A name imported from ``builtins`` is the built-in itself, so it is left out:
    only an import from elsewhere may stand for a library's own exception.
    """
    return {
        (alias.asname or alias.name).split('.')[0]
        for sub in own_nodes(scope)
        if isinstance(sub, (ast.Import, ast.ImportFrom))
        and not (isinstance(sub, ast.ImportFrom) and sub.module == 'builtins' and not sub.level)
        for alias in sub.names
    }


def _imports_by_name(func: ast.AST, aliases: AbstractSet[str] = frozenset()) -> bool:
    """
    Whether a call's function imports a module named by a string.

    ``importlib.import_module`` (through any name the module is bound to),
    ``__import__``, ``import_module``, and each of ``aliases``: the names a
    ``from importlib import import_module as <name>`` binds.
    """
    if isinstance(func, ast.Name):
        return func.id in ('__import__', 'import_module') or func.id in aliases
    return isinstance(func, ast.Attribute) and func.attr == 'import_module'


def _dotted(expr: ast.AST) -> str:
    """``a.b.c`` for a chain of attributes on a name; '' for any other expression."""
    parts: List[str] = []
    while isinstance(expr, ast.Attribute):
        parts.append(expr.attr)
        expr = expr.value
    if not isinstance(expr, ast.Name):
        return ''
    parts.append(expr.id)
    return '.'.join(reversed(parts))


def _is_models_module(name: str) -> bool:
    """Whether ``name`` is ``ai.common.models`` or a module inside it."""
    return name == 'ai.common.models' or name.startswith('ai.common.models.')


def facade_bindings(scope: ast.AST) -> Dict[str, str]:
    """
    What each name the imports of ``scope``'s own body bind stands for, for the model-load rule.

    ``facade``: a name imported from ai.common.models (``from ai.common.models import CLIPModel``).
    ``facade-module``: ai.common.models itself, or a module inside it, under a name
    (``import ai.common.models as models``, ``from ai.common import models``).
    ``ai-package``: the ``ai`` an ``import ai.common.models`` binds; only a chain that
    goes on through ``ai.common.models.`` reaches a facade through it.
    ``other``: anything else.
    """
    found: Dict[str, str] = {}
    for sub in own_nodes(scope):
        if isinstance(sub, ast.ImportFrom):
            module = '' if sub.level else (sub.module or '')
            for alias in sub.names:
                if _is_models_module(module):
                    kind = 'facade'
                elif _is_models_module(f'{module}.{alias.name}'):
                    kind = 'facade-module'
                else:
                    kind = 'other'
                found[alias.asname or alias.name] = kind
        elif isinstance(sub, ast.Import):
            for alias in sub.names:
                if alias.asname:
                    found[alias.asname] = 'facade-module' if _is_models_module(alias.name) else 'other'
                    continue
                # `import a.b.c` binds `a`; for `ai` the chain at the call decides
                root = alias.name.split('.')[0]
                if _is_models_module(alias.name):
                    found[root] = 'ai-package'
                else:
                    found.setdefault(root, 'other')
    return found


def unguarded_releases(
    method: ast.AST, methods: Dict[str, ast.AST], imported: AbstractSet[str] = frozenset()
) -> Iterator[tuple]:
    """
    Yield ``(node, release, method name)`` for each release call ``method`` runs outside a guard.

    A guard is the body of a ``try`` whose first handler that may receive a
    release's failure contains it (``guards_releases``): nothing it runs, the
    methods it calls included, raises past it. That try's handlers (their
    types as well as their bodies), ``else`` and ``finally`` are not guarded,
    and neither is the body of a try whose handlers let the failure through.
    A ``self.<m>()`` call outside a guard is followed into that method of the
    class, once. A function, lambda or class defined in ``close`` or a method
    it reaches, a ``match`` and a ``try`` with ``except*`` are not followed:
    unsupported-construct refuses each. Removing an attribute (``del self.x``)
    is not a release that fails.
    """
    seen: Set[str] = {method.name}
    local_imports: Dict[str, Set[str]] = {}

    def visible(owner: str) -> Set[str]:
        """The names the imports of method ``owner`` bind, read once."""
        if owner not in local_imports:
            local_imports[owner] = imported_names(methods[owner]) if owner in methods else set()
        return local_imports[owner]

    def scan(expr: ast.AST, owner: str) -> Iterator[tuple]:
        """Yield the releases ``expr`` runs, following the self-calls it makes."""
        # An expression runs whole: report its releases and follow its self-calls
        for sub in _own_walk(expr):
            # A release made right here
            what = released(sub, deletes=False)
            if what is not None:
                yield sub, what, owner
            # A method of the class it calls, followed once
            name = self_method_called(sub, methods)
            if name is not None and name not in seen:
                seen.add(name)
                yield from block(methods[name].body, name)

    def block(statements: List[ast.stmt], owner: str) -> Iterator[tuple]:
        """Yield the releases ``statements`` run outside a guard, following the self-calls they make."""
        for stmt in statements:
            # Step 1: a nested definition runs nothing where it stands; it, a match and a try with except* are
            # refused on their own (unsupported-construct), so none is looked inside
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if type(stmt).__name__ in UNSUPPORTED_STATEMENTS:
                continue

            # Step 2: a try whose first handler that may receive a release's failure contains it guards
            # its body; the rest of the try, and the body of a try whose handlers let the failure
            # through, are not guarded
            if isinstance(stmt, ast.Try):
                # The names a handler sees bound by imports: the module's, and its own method's
                if not guards_releases(stmt.handlers, imported | visible(owner)):
                    yield from block(stmt.body, owner)
                for handler in stmt.handlers:
                    # A handler's type is evaluated as an exception reaches it, outside this try's guard
                    if handler.type is not None:
                        yield from scan(handler.type, owner)
                    yield from block(handler.body, owner)
                yield from block(stmt.orelse, owner)
                yield from block(stmt.finalbody, owner)
                continue

            # Step 3: a compound statement runs its header, then its bodies
            bodies = [
                getattr(stmt, field) for field in ('body', 'orelse') if isinstance(getattr(stmt, field, None), list)
            ]
            if bodies:
                for child in ast.iter_child_nodes(stmt):
                    if not isinstance(child, ast.stmt):
                        yield from scan(child, owner)
                for body in bodies:
                    yield from block(body, owner)
                continue

            # Step 4: a simple statement runs whole
            yield from scan(stmt, owner)

    yield from block(method.body, method.name)


# =============================================================================
# The rules
# =============================================================================


def is_state_door(expr: ast.AST) -> bool:
    """True for ``self.state`` and for a scoped door of it, ``self.state.at(...)``."""
    # Step 1: a scoped door is a call of ``at`` on the door
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.func.attr == 'at':
        expr = expr.func.value

    # Step 2: the door itself
    return (
        isinstance(expr, ast.Attribute)
        and expr.attr == 'state'
        and isinstance(expr.value, ast.Name)
        and expr.value.id == 'self'
    )


def module_bindings(stmt: ast.AST) -> Set[str]:
    """The names a module-level statement binds in the module's scope: assigned, imported, defined or caught."""
    names: Set[str] = set()
    inner = comprehension_targets(stmt)
    for sub in _own_walk(stmt):
        # Step 1: an assignment of any shape, a loop or ``with`` target, a walrus, a ``del``; a comprehension's
        # target binds only inside the comprehension, so the module's name of that spelling keeps its value
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, (ast.Store, ast.Del)) and id(sub) not in inner:
            names.add(sub.id)
        # Step 2: a def or class, an import and an ``except ... as`` name
        elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(sub.name)
        elif isinstance(sub, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split('.')[0] for a in sub.names)
        elif isinstance(sub, ast.ExceptHandler) and sub.name:
            names.add(sub.name)
    return names


def module_strings(tree: ast.Module) -> Dict[str, str]:
    """
    The module-level names bound to a string known whole, the last binding winning.

    A string is known whole as ``static_text`` reads a key: a literal
    (``_LOADS_KEY = 'loads'``), a name already bound to one, or an f-string or
    a ``+`` of such pieces. A name the module binds any other way after it (a
    value not known whole, an unpacking, an augmented assignment, an import, a
    def, a binding inside an ``if``, a loop or a ``try``) is known only at
    run time from there on, so it is dropped rather than kept at its stale
    text. An annotation without a value (``KEY: str``) assigns nothing and
    keeps it.
    """
    bound: Dict[str, str] = {}
    for stmt in tree.body:
        # Step 1: a plain or annotated assignment to one name of a string known whole binds it to that text
        name, value = None, None
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            name, value = stmt.targets[0].id, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            name, value = stmt.target.id, stmt.value
        text, whole = static_text(value, bound) if name is not None else ('', False)
        if name is not None and whole:
            bound[name] = text
            continue

        # Step 2: every name the statement binds any other way is no longer a known literal; a name
        # annotated without a value keeps its value, so only what its annotation binds is dropped
        runs: ast.AST = stmt
        if isinstance(stmt, ast.AnnAssign) and stmt.value is None and isinstance(stmt.target, ast.Name):
            runs = stmt.annotation
        for dropped in module_bindings(runs):
            bound.pop(dropped, None)
    return bound


def static_text(expr: Optional[ast.AST], constants: Dict[str, str]) -> 'tuple[str, bool]':
    """
    The text a key expression is known to start with, and whether that text is the whole key.

    A literal, and a module constant bound to one, is known whole. An
    f-string and a ``+`` are their pieces in order, each read the same way:
    the known text runs on to the first piece not known whole, and the key
    is whole when every piece is. ``('', False)`` for a key built at run
    time (a local, a call, an f-string that opens with one).
    """
    # Step 1: a literal, or a module constant bound to one
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value, True
    if isinstance(expr, ast.Name) and expr.id in constants:
        return constants[expr.id], True

    # Step 2: an f-string or a concatenation is its pieces in order; anything else is built at run time
    if isinstance(expr, ast.JoinedStr):
        pieces = list(expr.values)
    elif isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        pieces = [expr.left, expr.right]
    else:
        return '', False

    # Step 3: each piece's known text, up to the first piece not known whole; a formatted value is
    # its expression's text, unless a conversion or a format spec makes it something else
    text = ''
    for piece in pieces:
        value: Optional[ast.AST] = piece
        if isinstance(piece, ast.FormattedValue):
            value = piece.value if piece.conversion == -1 and piece.format_spec is None else None
        known, whole = static_text(value, constants)
        text += known
        if not whole:
            return text, False
    return text, True


def _is_iglobal_class(node: ast.ClassDef) -> bool:
    """True when ``node`` defines an ``IGlobal`` subclass."""
    return node.name == 'IGlobal' or any(
        (isinstance(b, ast.Name) and b.id == 'IGlobalBase')
        or (isinstance(b, ast.Attribute) and b.attr == 'IGlobalBase')
        for b in node.bases
    )


def _method_receiver(fn: ast.AST, imports: Optional[Dict[str, str]] = None) -> Optional[str]:
    """First positional parameter of a non-static method (typically ``self``), or None."""
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    imp = imports or {}
    for dec in fn.decorator_list:
        raw = dotted_name(dec)
        if raw == 'staticmethod' and (raw not in imp or imp[raw] == 'builtins.staticmethod'):
            return None
        if raw and resolve_imported(raw, imp) == 'builtins.staticmethod':
            return None
    pos = list(fn.args.posonlyargs) + list(fn.args.args)
    return pos[0].arg if pos else None


def _receiver_scopes(method: ast.AST, recv: str) -> List[Tuple[Optional[int], List[ast.AST], Set[str], Set[str]]]:
    """
    Iteratively collect scopes inside ``method`` where ``recv`` refers to the method's receiver.

    Returns ``(parent_idx, own_body, own_locals, nonlocal_decls)`` per scope so nested locals stay
    out of the enclosing scope's taint set while genuine captures flow inward.
    """
    scopes: List[Tuple[Optional[int], List[ast.AST], Set[str], Set[str]]] = []
    stack: List[Tuple[ast.AST, Optional[int]]] = [(method, None)]
    while stack:
        current, parent_idx = stack.pop()
        idx = len(scopes)
        body: List[ast.AST] = []
        nested: List[ast.AST] = []
        nonlocals: Set[str] = set()
        for sub in own_nodes(current):
            if isinstance(sub, ast.ClassDef):
                continue
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                if recv not in local_names(sub):
                    nested.append(sub)
                continue
            if isinstance(sub, ast.Nonlocal):
                nonlocals.update(sub.names)
            body.append(sub)
        own_locals = local_names(current) - nonlocals if parent_idx is not None else set()
        scopes.append((parent_idx, body, own_locals, nonlocals))
        for child in reversed(nested):
            stack.append((child, idx))
    return scopes


def _reads_self_attr(expr: ast.AST, attrs: Set[str], recv: str = 'self') -> bool:
    """True when ``expr`` reads ``<recv>.<attr>`` for any attribute in ``attrs`` without shadowing ``recv``."""
    if not attrs:
        return False
    todo = [expr]
    while todo:
        sub = todo.pop()
        if isinstance(sub, ast.Lambda) and recv in local_names(sub):
            continue
        if (
            isinstance(sub, ast.Attribute)
            and sub.attr in attrs
            and isinstance(sub.value, ast.Name)
            and sub.value.id == recv
        ):
            return True
        todo.extend(ast.iter_child_nodes(sub))
    return False


class _MemoTables(NamedTuple):
    """The memoised names of one file (``_memo_tables``)."""

    memo_scopes: Dict[int, Set[str]]
    class_memo: Dict[str, Set[str]]
    iglobal_classes: Set[str]
    scope_parent: Dict[int, Optional[int]]
    scope_locals: Dict[int, Set[str]]
    scope_globals: Dict[int, Set[str]]

    def is_memo_name(self, name: str, scope_id: int) -> bool:
        """Whether ``name``, read in the scope ``scope_id``, is a memoised function."""
        memo_scopes, scope_parent = self.memo_scopes, self.scope_parent
        scope_locals, scope_globals = self.scope_locals, self.scope_globals
        cur: Optional[int] = scope_id
        while cur is not None:
            if name in scope_globals.get(cur, ()):
                return name in memo_scopes.get(0, ())
            if name in memo_scopes.get(cur, ()):
                return True
            if cur != 0 and name in scope_locals.get(cur, ()):
                return False
            cur = scope_parent.get(cur)
        return False

    def iglobal_memo(self) -> Set[str]:
        """The memoised methods of the file's ``IGlobal`` classes."""
        return {name for cls in self.iglobal_classes for name in self.class_memo.get(cls, ())}


def _memo_tables(tree: ast.Module) -> _MemoTables:
    """Find the memoised functions and methods of ``tree``: by decorator, by assignment, through aliases."""
    imports = file_imports(tree)
    imported_roots = set(imports)
    for imp in ast.walk(tree):
        if isinstance(imp, ast.Import):
            for alias in imp.names:
                imported_roots.add((alias.asname or alias.name).split('.')[0])

    def _is_memo_callable(expr: ast.AST, *, require_imported: bool = False) -> bool:
        raw = dotted_name(expr)
        if not raw:
            return False
        if require_imported and raw.partition('.')[0] not in imported_roots:
            return False
        resolved = resolve_imported(raw, imports)
        return bool(resolved and resolved.rpartition('.')[2] in MEMO_DECORATORS)

    memo_decs: Set[str] = set()
    memo_scopes: Dict[int, Set[str]] = {0: set()}
    class_memo: Dict[str, Set[str]] = {}
    class_defs: Dict[str, Set[str]] = {}
    iglobal_classes: Set[str] = set()
    scope_parent: Dict[int, Optional[int]] = {0: None}
    scope_locals: Dict[int, Set[str]] = {0: set()}
    scope_globals: Dict[int, Set[str]] = {0: set()}
    scoped_assigns: List[Tuple[ast.AST, int, frozenset, Optional[str], bool]] = []
    func_by_scope: List[Tuple[ast.AST, int, Optional[str], bool]] = []
    tables = _MemoTables(memo_scopes, class_memo, iglobal_classes, scope_parent, scope_locals, scope_globals)
    _is_memo_name = tables.is_memo_name

    def _collect_memo_scopes(
        node: ast.AST,
        scope_id: int = 0,
        bound: frozenset = frozenset(),
        cls_name: Optional[str] = None,
        in_class_body: bool = False,
    ) -> None:
        for sub in own_nodes(node):
            if isinstance(sub, ast.ClassDef):
                if _is_iglobal_class(sub):
                    iglobal_classes.add(sub.name)
                _collect_memo_scopes(sub, scope_id, bound, sub.name, True)
            elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if in_class_body and cls_name is not None:
                    class_defs.setdefault(cls_name, set()).add(sub.name)
                func_by_scope.append((sub, scope_id, cls_name, in_class_body))
                sid = id(sub)
                scope_parent[sid] = scope_id
                declared = global_names(sub)
                scope_globals[sid] = declared
                scope_locals[sid] = local_names(sub) - declared
                next_bound = (bound - declared) | local_names(sub)
                _collect_memo_scopes(sub, sid, next_bound, cls_name, False)
            elif isinstance(sub, ast.Lambda):
                sid = id(sub)
                scope_parent[sid] = scope_id
                scope_locals[sid] = local_names(sub)
                next_bound = bound | local_names(sub)
                _collect_memo_scopes(sub, sid, next_bound, cls_name, False)
            elif assigned_value(sub) is not None:
                if in_class_body and cls_name is not None:
                    for t in write_targets(sub):
                        class_defs.setdefault(cls_name, set()).update(assigned_names(t))
                scoped_assigns.append((sub, scope_id, bound, cls_name, in_class_body))

    def _record_memo(names_written: Iterable[str], scope_id: int, cls_name: Optional[str], in_class_body: bool) -> None:
        if in_class_body and cls_name is not None:
            class_memo.setdefault(cls_name, set()).update(names_written)
        else:
            memo_scopes.setdefault(scope_id, set()).update(names_written)

    _collect_memo_scopes(tree)
    while True:
        before = (
            len(memo_decs),
            sum(len(s) for s in memo_scopes.values()),
            sum(len(s) for s in class_memo.values()),
        )
        for func, scope_id, cls_name, in_class_body in func_by_scope:
            for dec in func.decorator_list:
                target = dec.func if isinstance(dec, ast.Call) else dec
                if _is_memo_callable(target) or (isinstance(target, ast.Name) and target.id in memo_decs):
                    _record_memo((func.name,), scope_id, cls_name, in_class_body)
        for sub, scope_id, bound, cls_name, in_class_body in scoped_assigns:
            val = assigned_value(sub)
            if val is None:
                continue
            if _is_memo_callable(val, require_imported=True) or (
                isinstance(val, ast.Name) and val.id in memo_decs and val.id not in bound
            ):
                for t in write_targets(sub):
                    memo_decs.update(assigned_names(t))
            elif isinstance(val, ast.Name) and (
                (in_class_body and cls_name is not None and val.id in class_memo.get(cls_name, ()))
                or (
                    not (in_class_body and cls_name is not None and val.id in class_defs.get(cls_name, ()))
                    and _is_memo_name(val.id, scope_id)
                )
            ):
                for t in write_targets(sub):
                    _record_memo(assigned_names(t), scope_id, cls_name, in_class_body)
            elif isinstance(val, ast.Call):
                fn = val.func
                if isinstance(fn, ast.Call) and (
                    _is_memo_callable(fn.func, require_imported=True)
                    or (isinstance(fn.func, ast.Name) and fn.func.id in memo_decs)
                ):
                    for t in write_targets(sub):
                        _record_memo(assigned_names(t), scope_id, cls_name, in_class_body)
                elif _is_memo_callable(fn, require_imported=True):
                    # ``lru_cache(fn)`` / ``cache(fn)`` wraps a callable; ``lru_cache(maxsize=None)`` or
                    # ``lru_cache(128)`` builds a decorator factory.
                    is_wrapped = val.args and not val.keywords and not isinstance(val.args[0], ast.Constant)
                    for t in write_targets(sub):
                        names_written = assigned_names(t)
                        if is_wrapped:
                            _record_memo(names_written, scope_id, cls_name, in_class_body)
                        else:
                            memo_decs.update(names_written)
                elif isinstance(fn, ast.Name) and fn.id in memo_decs:
                    for t in write_targets(sub):
                        _record_memo(assigned_names(t), scope_id, cls_name, in_class_body)
        if (
            len(memo_decs),
            sum(len(s) for s in memo_scopes.values()),
            sum(len(s) for s in class_memo.values()),
        ) == before:
            break
    return tables


def iglobal_memo_methods(trees: Iterable[ast.Module]) -> Set[str]:
    """The memoised methods of every ``IGlobal`` class of a node's files, for a call made from another file."""
    return {name for tree in trees for name in _memo_tables(tree).iglobal_memo()}


def _collect_iglobal_methods(
    tree: ast.Module,
) -> List[Tuple[str, List[Tuple[Optional[int], List[ast.AST], Set[str], Set[str]]]]]:
    """Collect receiver-bearing methods of ``IGlobal`` subclasses in ``tree``."""
    imports = file_imports(tree)
    methods: List[Tuple[str, List[Tuple[Optional[int], List[ast.AST], Set[str], Set[str]]]]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef) or not _is_iglobal_class(node):
            continue
        for item in node.body:
            recv = _method_receiver(item, imports)
            if recv is not None:
                methods.append((recv, _receiver_scopes(item, recv)))
    return methods


def iglobal_tainted_attrs(trees: Iterable[ast.Module]) -> Tuple[Set[str], Set[str]]:
    """Attributes assigned from config or credentials on ``IGlobal`` (``self.<attr> = ...``)."""
    methods = [m for tree in trees for m in _collect_iglobal_methods(tree)]
    return _solve_iglobal_tainted_attrs(methods)


def _solve_iglobal_tainted_attrs(
    methods: List[Tuple[str, List[Tuple[Optional[int], List[ast.AST], Set[str], Set[str]]]]],
) -> Tuple[Set[str], Set[str]]:
    """Fixed-point propagation of config and credential taint onto ``IGlobal`` receiver attributes."""
    config_attrs: Set[str] = set()
    cred_attrs: Set[str] = set()
    state = [(recv, scopes, [set() for _ in scopes], [set() for _ in scopes]) for recv, scopes in methods]
    while True:
        before = (len(config_attrs), len(cred_attrs))
        for recv, scopes, cfg_taints, crd_taints in state:
            while True:
                taint_before = sum(len(s) for s in cfg_taints) + sum(len(s) for s in crd_taints)
                for idx, (parent_idx, body, own_locals, nonlocals) in enumerate(scopes):
                    cfg_taint = cfg_taints[idx]
                    crd_taint = crd_taints[idx]
                    if parent_idx is not None:
                        cfg_taint.update(cfg_taints[parent_idx] - own_locals)
                        crd_taint.update(crd_taints[parent_idx] - own_locals)
                    for sub in body:
                        val = assigned_value(sub)
                        if val is not None:
                            is_cfg = mentions_config(val, cfg_taint) or _reads_self_attr(val, config_attrs, recv)
                            is_crd = mentions_credential(val, crd_taint) or _reads_self_attr(val, cred_attrs, recv)
                            if not (is_cfg or is_crd):
                                continue
                            for t in write_targets(sub):
                                if (
                                    isinstance(t, ast.Attribute)
                                    and isinstance(t.value, ast.Name)
                                    and t.value.id == recv
                                ):
                                    if is_cfg:
                                        config_attrs.add(t.attr)
                                    if is_crd:
                                        cred_attrs.add(t.attr)
                                else:
                                    written = set(assigned_names(t))
                                    if is_cfg:
                                        cfg_taint.update(written)
                                        if parent_idx is not None and nonlocals:
                                            cfg_taints[parent_idx].update(written & nonlocals)
                                    if is_crd:
                                        crd_taint.update(written)
                                        if parent_idx is not None and nonlocals:
                                            crd_taints[parent_idx].update(written & nonlocals)
                        elif isinstance(sub, (ast.For, ast.comprehension)):
                            is_cfg = mentions_config(sub.iter, cfg_taint) or _reads_self_attr(
                                sub.iter, config_attrs, recv
                            )
                            is_crd = mentions_credential(sub.iter, crd_taint) or _reads_self_attr(
                                sub.iter, cred_attrs, recv
                            )
                            if is_cfg or is_crd:
                                written = set(assigned_names(sub.target))
                                if is_cfg:
                                    cfg_taint.update(written)
                                    if isinstance(sub, ast.For) and parent_idx is not None and nonlocals:
                                        cfg_taints[parent_idx].update(written & nonlocals)
                                if is_crd:
                                    crd_taint.update(written)
                                    if isinstance(sub, ast.For) and parent_idx is not None and nonlocals:
                                        crd_taints[parent_idx].update(written & nonlocals)
                if sum(len(s) for s in cfg_taints) + sum(len(s) for s in crd_taints) == taint_before:
                    break
        if (len(config_attrs), len(cred_attrs)) == before:
            break
    return config_attrs, cred_attrs


# -----------------------------------------------------------------------------
# module-cache: its three checks, each on its own (FileLint.module_cache runs them)
# -----------------------------------------------------------------------------


def _unwrap_subscripts(expr: ast.AST) -> Tuple[Optional[ast.AST], bool]:
    """The expression under ``expr``'s subscripts and whether there were any; (None, False) for a slice."""
    subscripted = False
    while isinstance(expr, ast.Subscript):
        if isinstance(expr.slice, ast.Slice) and not subscripted:
            return None, False
        subscripted = True
        expr = expr.value
    return expr, subscripted


def _record_alias_targets(stmt: ast.AST, hit: Tuple[str, bool]) -> Iterator[Tuple[str, Tuple[str, bool]]]:
    """The names an assignment binds to the container ``hit``; an unpacked one aliases no item directly."""
    roots = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
    for t in roots:
        if isinstance(t, ast.Name):
            yield t.id, hit
        elif isinstance(t, (ast.Tuple, ast.List)):
            for name in assigned_names(t):
                yield name, (hit[0], False)


def _subscript_yields_mutable(container_stmt: ast.AST, expr: ast.AST) -> bool:
    """Whether the constant subscripts of ``expr`` reach a mutable item of the container's literal value."""
    keys: List[object] = []
    cur: ast.AST = expr
    while isinstance(cur, ast.Subscript):
        if not isinstance(cur.slice, ast.Constant):
            return False
        keys.append(cur.slice.value)
        cur = cur.value
    if not keys:
        return False
    node = assigned_value(container_stmt)
    for key in reversed(keys):
        if isinstance(node, ast.Dict):
            matched = None
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value == key and type(k.value) is type(key):
                    matched = v
                    break
            if matched is None:
                return False
            node = matched
        elif isinstance(node, (ast.List, ast.Tuple)) and type(key) is int:
            if not (-len(node.elts) <= key < len(node.elts)):
                return False
            node = node.elts[key]
        else:
            return False
    return is_mutable(node)


class _ContainerWrites:
    """module-cache, check 1: module-level containers written from function code.

    The four tables the check reads, each filled once from the tree in ``__init__``:

    - ``containers``: the module-level names bound to a mutable container, to the statement binding each;
    - ``module_bound``: the names the module rebinds itself (``def dict(): ...`` at top level, or
      ``global list`` in a function that assigns it): a call to one is no longer the builtin;
    - ``class_aliases``: (class, attribute) -> the container a class attribute is bound to
      (``tally = _SHARED``) and whether it is the container itself, not an item of it;
    - ``enclosing_class``: each method's class, by the function node's id.
    """

    def __init__(self, tree: ast.Module) -> None:
        """Fill the tables from ``tree``.

        Args:
            tree: The parsed file.
        """
        self.tree = tree
        imports = file_imports(tree)
        self.containers: Dict[str, ast.AST] = {}
        # Every name a module-level assignment binds: a subscript or attribute write onto one
        # (``_H.active = x`` on a plain object) keeps state at module scope too
        self.module_names: Set[str] = set()
        # A module-level threading.local() holds one value per thread, so a call that parks a
        # transient value on it (a deadline, a re-entrancy guard) shares nothing. Only a write of
        # config is a per-control object kept at module scope: the next control on that thread sees it.
        self.thread_locals: Set[str] = set()
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign):
                mutable = is_mutable(stmt.value, imports)
                for t in stmt.targets:
                    for name in assigned_names(t):
                        self.module_names.add(name)
                        if mutable:
                            self.containers[name] = stmt
                        if isinstance(t, ast.Name) and is_thread_local(stmt.value, imports):
                            self.thread_locals.add(name)
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                mutable = is_mutable(stmt.value, imports)
                for name in assigned_names(stmt.target):
                    self.module_names.add(name)
                    if mutable:
                        self.containers[name] = stmt
                    if is_thread_local(stmt.value, imports):
                        self.thread_locals.add(name)

        # A top-level class's own mutable attribute (``class Registry: by_url = {}``), by
        # ``Class.attr``: a write through the class name reaches the one object every control shares
        self.class_containers: Dict[str, ast.AST] = {}
        for stmt in tree.body:
            if isinstance(stmt, ast.ClassDef):
                for cstmt in stmt.body:
                    value = assigned_value(cstmt)
                    if value is None:
                        continue
                    roots = cstmt.targets if isinstance(cstmt, ast.Assign) else [cstmt.target]
                    for root in roots:
                        for attr, item in paired_values(root, value):
                            if is_mutable(item, imports):
                                self.class_containers[f'{stmt.name}.{attr}'] = cstmt

        self.module_bound: Set[str] = set()
        for stmt in tree.body:
            self.module_bound |= module_bindings(stmt)
        for func, _ in function_scopes(tree):
            self.module_bound |= global_names(func)

        self.class_aliases: Dict[Tuple[str, str], Tuple[str, bool]] = {}
        self.enclosing_class: Dict[int, str] = {}
        self._collect_classes(tree)

    def _collect_classes(self, node: ast.AST, cls_name: Optional[str] = None, bound: frozenset = frozenset()) -> None:
        """Fill ``class_aliases`` and ``enclosing_class`` from the classes under ``node``."""
        for sub in own_nodes(node):
            if isinstance(sub, ast.ClassDef):
                for stmt in sub.body:
                    val = assigned_value(stmt)
                    if val is not None:
                        base, subscripted = _unwrap_subscripts(val)
                        if isinstance(base, ast.Name) and base.id in self.containers and base.id not in bound:
                            direct = not subscripted or _subscript_yields_mutable(self.containers[base.id], val)
                            for attr, alias_hit in _record_alias_targets(stmt, (base.id, direct)):
                                self.class_aliases[(sub.name, attr)] = alias_hit
                        else:
                            for t in write_targets(stmt):
                                for attr in assigned_names(t):
                                    self.class_aliases.pop((sub.name, attr), None)
                self._collect_classes(sub, sub.name, bound)
            elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                if cls_name is not None:
                    self.enclosing_class[id(sub)] = cls_name
                self._collect_classes(sub, cls_name, (bound - global_names(sub)) | local_names(sub))

    def _resolve_container(
        self,
        expr: ast.AST,
        bound: Set[str],
        local: Iterable[str],
        aliases: Dict[str, Tuple[str, bool]],
        cls_name: Optional[str],
    ) -> Optional[Tuple[str, bool]]:
        """The module container ``expr`` reaches and whether it is the container itself, or None."""
        base, subscripted = _unwrap_subscripts(expr)
        if isinstance(base, ast.Name):
            if base.id in local:
                return None
            if base.id in aliases:
                return aliases[base.id][0], aliases[base.id][1] and not subscripted
            if base.id in self.containers and base.id not in bound:
                direct = not subscripted or _subscript_yields_mutable(self.containers[base.id], expr)
                return base.id, direct
        elif isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name):
            owner = (
                cls_name
                if base.value.id in ('self', 'cls')
                else (None if base.value.id in bound or base.value.id in local else base.value.id)
            )
            hit = self.class_aliases.get((owner, base.attr)) if owner else None
            if hit:
                return hit[0], hit[1] and not subscripted
        return None

    def _function_aliases(
        self, func: ast.AST, bound: Set[str], inner: Dict[int, Set[str]], cls_name: Optional[str]
    ) -> Dict[str, Tuple[str, bool]]:
        """The names ``func`` binds to a module container, directly or through another such name."""
        aliases: Dict[str, Tuple[str, bool]] = {}
        while True:
            before = len(aliases)
            for sub in own_nodes(func):
                val = assigned_value(sub)
                if val is None:
                    continue
                local = inner.get(id(sub), ())
                hit = self._resolve_container(val, bound, local, aliases, cls_name)
                if hit is not None:
                    for name, alias_hit in _record_alias_targets(sub, hit):
                        if name not in local and name not in aliases:
                            aliases[name] = alias_hit
            if len(aliases) == before:
                return aliases

    def _fresh_value(self, expr: ast.AST, bound: Set[str]) -> bool:
        """Whether ``expr`` makes a new object, never the module's container.

        A literal, a comprehension, a constant, or a builtin constructor neither the function nor the
        module rebinds.
        """
        if isinstance(
            expr,
            (
                ast.Dict,
                ast.List,
                ast.Set,
                ast.Tuple,
                ast.DictComp,
                ast.ListComp,
                ast.SetComp,
                ast.GeneratorExp,
                ast.Constant,
                ast.JoinedStr,
            ),
        ):
            return True
        return (
            isinstance(expr, ast.Call)
            and isinstance(expr.func, ast.Name)
            and expr.func.id in _FRESH_CONSTRUCTORS
            and expr.func.id not in bound
            and expr.func.id not in self.module_bound
        )

    def _alias_rebound_before(
        self,
        name: str,
        write: ast.AST,
        func: ast.AST,
        bound: Set[str],
        aliases: Dict[str, Tuple[str, bool]],
        cls_name: Optional[str],
    ) -> bool:
        """Whether the function's straight-line body rebinds the alias ``name`` to a new object before ``write``.

        A write through it then reaches the fresh object, not the container
        (``tmp = _SHARED; tmp = {}; tmp['x'] = 1``). Only a rebinding among the function's top-level
        statements is definite: one in a branch or a loop may not run, so there the alias stays.
        """
        body = func.body if isinstance(func.body, list) else []
        at = next((index for index, stmt in enumerate(body) if any(n is write for n in ast.walk(stmt))), None)
        if at is None:
            return False
        for index in range(at - 1, -1, -1):
            stmt = body[index]
            if not any(
                isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id == name for n in ast.walk(stmt)
            ):
                continue
            # The nearest earlier binding of the name decides; it must be a plain rebinding to no
            # container, and nothing from there up to the write may bind the name again
            if not (
                isinstance(stmt, (ast.Assign, ast.AnnAssign))
                and stmt.value is not None
                # The whole value, not one item of an unpacking (``tmp, n = _SHARED, 0``)
                and any(
                    isinstance(t, ast.Name) and t.id == name
                    for t in (stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target])
                )
                and self._resolve_container(stmt.value, bound, (), aliases, cls_name) is None
                # Only a value known to be a new object: ``_SHARED if flag else {}`` or a call can
                # still hand back the container, so the alias stays
                and self._fresh_value(stmt.value, bound)
            ):
                return False
            return not any(
                isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id == name for n in ast.walk(body[at])
            )
        return False

    @staticmethod
    def _written(sub: ast.AST) -> List[Tuple[ast.AST, bool]]:
        """What ``sub`` writes into, each with whether only a direct hit counts (an augmented name)."""
        targets: List[Tuple[ast.AST, bool]] = [
            (t.value, False) for t in write_targets(sub) if isinstance(t, ast.Subscript)
        ]
        if isinstance(sub, ast.AugAssign) and not isinstance(sub.target, ast.Subscript):
            targets.append((sub.target, True))
        if isinstance(sub, ast.Call):
            if isinstance(sub.func, ast.Attribute) and sub.func.attr in MUTATORS:
                targets.append((sub.func.value, False))
            elif (
                isinstance(sub.func, ast.Call)
                and isinstance(sub.func.func, ast.Name)
                and sub.func.func.id == 'getattr'
                and len(sub.func.args) >= 2
                and isinstance(sub.func.args[1], ast.Constant)
                and sub.func.args[1].value in MUTATORS
            ):
                targets.append((sub.func.args[0], False))
        return targets

    def findings(self) -> Iterator[Tuple[ast.AST, str]]:
        """Each first write of a module container from function code, with the container's name.

        A name the function (or an enclosing one) binds itself is not the module's.
        """
        reported: Set[str] = set()
        for func, bound in function_scopes(self.tree):
            inner = comprehension_bound(func)
            cls_name = self.enclosing_class.get(id(func))
            aliases = self._function_aliases(func, bound, inner, cls_name)
            taint: Optional[Set[str]] = None
            for sub in own_nodes(func):
                local = inner.get(id(sub), ())
                holders, classes, written_value = self._holder_writes(sub)
                for expr, direct_only in self._written(sub):
                    hit = self._resolve_container(expr, bound, local, aliases, cls_name)
                    alias_base, _ = _unwrap_subscripts(expr)
                    if (
                        hit
                        and isinstance(alias_base, ast.Name)
                        and alias_base.id in aliases
                        and self._alias_rebound_before(alias_base.id, sub, func, bound, aliases, cls_name)
                    ):
                        continue
                    # A thread-local's own item written directly is checked below, as a holder write
                    if hit and hit[0] in self.thread_locals and hit[0] in holders:
                        continue
                    if hit and (not direct_only or hit[1]) and hit[0] not in reported:
                        reported.add(hit[0])
                        yield sub, hit[0]
                for name in holders:
                    if name not in self.module_names or name in bound or name in local or name in reported:
                        continue
                    if name in self.thread_locals:
                        if taint is None:
                            taint = function_taint(func)
                        if written_value is None or not mentions_config(written_value, taint):
                            continue
                    reported.add(name)
                    yield sub, name
                for cls_attr, owner in classes:
                    if (
                        cls_attr in self.class_containers
                        and owner not in bound
                        and owner not in local
                        and cls_attr not in reported
                    ):
                        reported.add(cls_attr)
                        yield sub, cls_attr

    @staticmethod
    def _holder_writes(sub: ast.AST) -> Tuple[List[str], List[Tuple[str, str]], Optional[ast.AST]]:
        """The module names and class attributes ``sub`` writes an item or attribute of, and the value written.

        ``X[k] = v``, ``X.a = v`` and ``setattr(X, 'a', v)`` write onto the module name ``X``;
        ``C.attr[k] = v``, ``C.attr.a = v``, ``C.attr.append(v)`` and ``setattr(C.attr, ...)`` onto
        ``C.attr`` (returned as ``('C.attr', 'C')``).
        """
        written_value = sub.value if isinstance(sub, ast.AugAssign) else assigned_value(sub)
        holders: List[str] = []
        classes: List[Tuple[str, str]] = []

        def onto(expr: ast.AST) -> None:
            if isinstance(expr, ast.Name):
                holders.append(expr.id)
            elif isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
                classes.append((f'{expr.value.id}.{expr.attr}', expr.value.id))

        for t in write_targets(sub):
            if isinstance(t, (ast.Subscript, ast.Attribute)):
                onto(t.value)
        if isinstance(sub, ast.Call):
            if isinstance(sub.func, ast.Attribute) and sub.func.attr in MUTATORS:
                if isinstance(sub.func.value, ast.Attribute):
                    onto(sub.func.value)
            elif isinstance(sub.func, ast.Name) and sub.func.id == 'setattr' and sub.args:
                written_value = sub.args[2] if len(sub.args) > 2 else None
                onto(sub.args[0])
        return holders, classes, written_value


def _scope_imports(node: ast.AST) -> Dict[str, str]:
    """The absolute imports ``node``'s own body makes: local name -> dotted target."""
    scoped: Dict[str, str] = {}
    for sub in own_nodes(node):
        if isinstance(sub, ast.Import):
            for alias in sub.names:
                local_name = (alias.asname or alias.name).split('.')[0]
                scoped[local_name] = alias.name if alias.asname else alias.name.split('.')[0]
        elif isinstance(sub, ast.ImportFrom) and sub.level == 0 and sub.module:
            for alias in sub.names:
                if alias.name != '*':
                    scoped[alias.asname or alias.name] = f'{sub.module}.{alias.name}'
    return scoped


def _module_env(tree: ast.Module) -> Dict[str, Optional[str]]:
    """The module's names: an import's dotted target, None for a name the module binds otherwise."""
    module_env: Dict[str, Optional[str]] = dict(_scope_imports(tree))
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            module_env[stmt.name] = None
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            for t in write_targets(stmt):
                for name in assigned_names(t):
                    module_env[name] = None
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                local_name = (alias.asname or alias.name).split('.')[0]
                module_env[local_name] = alias.name if alias.asname else alias.name.split('.')[0]
        elif isinstance(stmt, ast.ImportFrom) and stmt.level == 0 and stmt.module:
            for alias in stmt.names:
                if alias.name != '*':
                    module_env[alias.asname or alias.name] = f'{stmt.module}.{alias.name}'
    return module_env


def _resolve_in_env(raw: str, env: Dict[str, Optional[str]]) -> Optional[str]:
    """The dotted name ``raw`` with its head resolved through ``env``, or None."""
    head, dot, rest = raw.partition('.')
    target = env.get(head)
    if target is None:
        return None
    return f'{target}{dot}{rest}'


def _is_builtin(expr: ast.AST, name: str, env: Dict[str, Optional[str]]) -> bool:
    """Whether ``expr`` is the builtin ``name`` in ``env``."""
    if isinstance(expr, ast.Name):
        if expr.id in env:
            return env[expr.id] == f'builtins.{name}'
        return expr.id == name
    raw = dotted_name(expr)
    return bool(raw and _resolve_in_env(raw, env) == f'builtins.{name}')


def _is_module_ref(expr: ast.AST, env: Dict[str, Optional[str]]) -> bool:
    """Whether ``expr`` is ``sys.modules[...]``."""
    if not isinstance(expr, ast.Subscript):
        return False
    raw = dotted_name(expr.value)
    return bool(raw and _resolve_in_env(raw, env) == 'sys.modules')


def _is_globals_dict(expr: ast.AST, env: Dict[str, Optional[str]]) -> bool:
    """Whether ``expr`` is a module's namespace: ``globals()``, ``vars(sys.modules[...])`` or its ``__dict__``."""
    if isinstance(expr, ast.Call):
        if _is_builtin(expr.func, 'globals', env) and not expr.args:
            return True
        if _is_builtin(expr.func, 'vars', env) and len(expr.args) == 1 and _is_module_ref(expr.args[0], env):
            return True
    return isinstance(expr, ast.Attribute) and expr.attr == '__dict__' and _is_module_ref(expr.value, env)


def _str_or_dynamic(expr: ast.AST) -> str:
    """A constant string's value, else ``<dynamic>``."""
    return expr.value if isinstance(expr, ast.Constant) and isinstance(expr.value, str) else '<dynamic>'


def _global_rebinds(
    node: ast.AST,
    module_env: Dict[str, Optional[str]],
    enclosing_tainted: Set[str],
    enclosing_env: Dict[str, Optional[str]],
) -> Iterator[Tuple[ast.AST, str]]:
    """module-cache, check 2: each module global a function under ``node`` rebinds from config, with its name.

    Args:
        node: The tree, or a class or function in it.
        module_env: The module's names (``_module_env``).
        enclosing_tainted: The config-tainted names the enclosing functions pass down.
        enclosing_env: The names in scope at ``node``.
    """
    for child in own_nodes(node):
        if isinstance(child, ast.ClassDef):
            yield from _global_rebinds(child, module_env, enclosing_tainted, enclosing_env)
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            declared = set() if isinstance(child, ast.Lambda) else global_names(child)
            locals_here = local_names(child)
            func_imports = _scope_imports(child)
            func_env = dict(enclosing_env)
            for name in declared:
                if name in module_env:
                    func_env[name] = module_env[name]
                else:
                    func_env.pop(name, None)
            for name in locals_here - set(func_imports):
                func_env[name] = None
            func_env.update(func_imports)
            captured = enclosing_tainted - locals_here
            tainted = function_taint(child, seed=captured)
            for sub in own_nodes(child):
                if isinstance(sub, (ast.Assign, ast.AugAssign, ast.AnnAssign)) and sub.value is not None:
                    if not mentions_config(sub.value, tainted):
                        continue
                    for t in write_targets(sub):
                        if isinstance(t, ast.Name) and t.id in declared:
                            yield sub, t.id
                        elif isinstance(t, ast.Subscript) and _is_globals_dict(t.value, func_env):
                            yield sub, _str_or_dynamic(t.slice)
                        elif isinstance(t, ast.Attribute) and _is_module_ref(t.value, func_env):
                            yield sub, t.attr
                elif isinstance(sub, ast.Call):
                    if (
                        _is_builtin(sub.func, 'setattr', func_env)
                        and len(sub.args) >= 3
                        and _is_module_ref(sub.args[0], func_env)
                        and mentions_config(sub.args[2], tainted)
                    ):
                        yield sub, _str_or_dynamic(sub.args[1])
                    elif (
                        isinstance(sub.func, ast.Attribute)
                        and sub.func.attr in ('update', 'setdefault')
                        and _is_globals_dict(sub.func.value, func_env)
                    ):
                        args = list(sub.args) + [k.value for k in sub.keywords]
                        if any(mentions_config(a, tainted) for a in args):
                            label = (
                                _str_or_dynamic(sub.args[0])
                                if sub.func.attr == 'setdefault' and sub.args
                                else (
                                    sub.keywords[0].arg or '<dynamic>'
                                    if len(sub.keywords) == 1 and not sub.args
                                    else '<dynamic>'
                                )
                            )
                            yield sub, label
            yield from _global_rebinds(child, module_env, tainted, func_env)


def _reads_iglobal(expr: ast.AST, attrs: Set[str], in_iglobal: bool, recv: Optional[str]) -> bool:
    """Whether ``expr`` reads one of the IGlobal attributes ``attrs`` (``self.IGlobal.<attr>``, ``IGlobal.<attr>``).

    Inside an IGlobal class the method's receiver counts too, unless a lambda rebinds it.
    """
    if not attrs:
        return False
    todo: List[Tuple[ast.AST, Optional[str]]] = [(expr, recv)]
    while todo:
        sub, active_recv = todo.pop()
        if isinstance(sub, ast.Lambda) and active_recv is not None and active_recv in local_names(sub):
            active_recv = None
        if isinstance(sub, ast.Attribute) and sub.attr in attrs:
            owner = sub.value
            if isinstance(owner, ast.Attribute) and owner.attr == 'IGlobal':
                return True
            if isinstance(owner, ast.Name) and (
                owner.id == 'IGlobal' or (in_iglobal and active_recv is not None and owner.id == active_recv)
            ):
                return True
        for child_node in ast.iter_child_nodes(sub):
            todo.append((child_node, active_recv))
    return False


class _MemoCalls:
    """module-cache, check 3: a memoised function called with config- or credential-derived arguments."""

    def __init__(
        self,
        tree: ast.Module,
        iglobal_memo_methods: AbstractSet[str],
        iglobal_config_attrs: Set[str],
        iglobal_cred_attrs: Set[str],
    ) -> None:
        """Read the file's memoised names.

        Args:
            tree: The parsed file.
            iglobal_memo_methods: The cached methods of the node's IGlobal defined in its other files.
            iglobal_config_attrs: The IGlobal attributes built from config.
            iglobal_cred_attrs: The IGlobal attributes built from a credential.
        """
        self.tree = tree
        self.imports = file_imports(tree)
        self.tables = _memo_tables(tree)
        # A cached method of the node's IGlobal, defined in this file or another of the node
        self.iglobal_memo = self.tables.iglobal_memo() | set(iglobal_memo_methods)
        self.iglobal_config_attrs = iglobal_config_attrs
        self.iglobal_cred_attrs = iglobal_cred_attrs

    def _is_memo_call(
        self, call: ast.Call, scope_id: int, cls_name: Optional[str], recv: Optional[str]
    ) -> Optional[str]:
        """The name of the memoised function ``call`` calls, or None."""
        func_expr = call.func
        if isinstance(func_expr, ast.Name):
            return func_expr.id if self.tables.is_memo_name(func_expr.id, scope_id) else None
        if isinstance(func_expr, ast.Attribute):
            if isinstance(func_expr.value, ast.Name):
                if (recv is not None and func_expr.value.id == recv) or func_expr.value.id in ('self', 'cls'):
                    owner = cls_name
                else:
                    owner = func_expr.value.id
                if owner and func_expr.attr in self.tables.class_memo.get(owner, ()):
                    return func_expr.attr
            elif (
                isinstance(func_expr.value, ast.Attribute)
                and func_expr.value.attr == 'IGlobal'
                # The node's own IGlobal (``self.IGlobal``), not another object's
                and isinstance(func_expr.value.value, ast.Name)
                and func_expr.value.value.id in (recv, 'self')
                and func_expr.attr in self.iglobal_memo
            ):
                return func_expr.attr
        return None

    def _propagate_iglobal_reads(
        self, own_body: List[ast.AST], tainted: Set[str], credentials: Set[str], in_iglobal: bool, recv: Optional[str]
    ) -> None:
        """Taint the local names bound from a config- or credential-built IGlobal attribute (``u = self.IGlobal.url``)."""
        for extra, attrs in ((tainted, self.iglobal_config_attrs), (credentials, self.iglobal_cred_attrs)):
            if not attrs:
                continue
            while True:
                before_extra = len(extra)
                for sub in own_body:
                    val = assigned_value(sub)
                    if val is not None and (
                        _reads_iglobal(val, attrs, in_iglobal, recv) or mentions_names(val, set(), extra)
                    ):
                        for t in write_targets(sub):
                            extra.update(assigned_names(t))
                if len(extra) == before_extra:
                    break

    def findings(self) -> Iterator[Tuple[ast.AST, str]]:
        """Each memoised call with a config or credential argument, with the finding's message."""
        tables = self.tables
        if not (any(tables.memo_scopes.values()) or any(tables.class_memo.values()) or self.iglobal_memo):
            return
        yield from self._check(self.tree, set(), set())

    def _check(
        self,
        node: ast.AST,
        enclosing_tainted: Set[str],
        enclosing_creds: Set[str],
        cls_name: Optional[str] = None,
        in_iglobal: bool = False,
        in_class_body: bool = False,
        recv: Optional[str] = None,
    ) -> Iterator[Tuple[ast.AST, str]]:
        """The memoised calls under ``node``, given what the enclosing scopes taint."""
        for child in own_nodes(node):
            if isinstance(child, ast.ClassDef):
                yield from self._check(
                    child,
                    enclosing_tainted,
                    enclosing_creds,
                    child.name,
                    in_iglobal or _is_iglobal_class(child),
                    True,
                    None,
                )
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                locals_here = local_names(child)
                cur_recv = (
                    _method_receiver(child, self.imports)
                    if in_class_body
                    else (None if (recv is not None and recv in locals_here) else recv)
                )
                tainted = function_taint(child, seed=enclosing_tainted - locals_here)
                credentials = credential_taint(child, seed=enclosing_creds - locals_here)
                own_body = list(own_nodes(child))
                self._propagate_iglobal_reads(own_body, tainted, credentials, in_iglobal, cur_recv)
                scope_id = id(child)
                for sub in own_body:
                    if not isinstance(sub, ast.Call):
                        continue
                    called = self._is_memo_call(sub, scope_id, cls_name, cur_recv)
                    if called is None:
                        continue
                    args = list(sub.args) + [k.value for k in sub.keywords]
                    if any(
                        mentions_config(a, tainted)
                        or _reads_iglobal(a, self.iglobal_config_attrs, in_iglobal, cur_recv)
                        for a in args
                    ):
                        yield (
                            sub,
                            f'"{called}" is memoised for the life of the process and called with '
                            'config: the cache is keyed across controls',
                        )
                    elif any(
                        mentions_credential(a, credentials)
                        or _reads_iglobal(a, self.iglobal_cred_attrs, in_iglobal, cur_recv)
                        for a in args
                    ):
                        yield (
                            sub,
                            f'"{called}" is memoised for the life of the process and called with '
                            "a credential: the cache is keyed across controls, by the caller's own secret; "
                            'keep the store on the IGlobal and drop it in endGlobal',
                        )
                yield from self._check(child, tainted, credentials, cls_name, in_iglobal, False, cur_recv)


class FileLint:
    """Run every rule over one parsed source file."""

    def __init__(
        self,
        path: Path,
        rel: str,
        tree: ast.Module,
        params: Set[str],
        providers: Set[str],
        *,
        iglobal_config_attrs: Optional[Set[str]] = None,
        iglobal_cred_attrs: Optional[Set[str]] = None,
        iglobal_memo_methods: Optional[AbstractSet[str]] = None,
    ):
        """Hold the file's tree, its display path, the node's param names and its providers.

        ``iglobal_memo_methods`` names the memoised methods of the node's ``IGlobal`` classes in its other files
        (``iglobal_memo_methods()``), so ``self.IGlobal.<method>(...)`` is checked where ``IGlobal`` is not defined.
        """
        self.path = path
        self.rel = rel
        self.tree = tree
        self.params = params
        self.providers = providers
        if iglobal_config_attrs is None or iglobal_cred_attrs is None:
            local_cfg, local_crd = iglobal_tainted_attrs((tree,))
            self.iglobal_config_attrs = local_cfg if iglobal_config_attrs is None else iglobal_config_attrs
            self.iglobal_cred_attrs = local_crd if iglobal_cred_attrs is None else iglobal_cred_attrs
        else:
            self.iglobal_config_attrs = iglobal_config_attrs
            self.iglobal_cred_attrs = iglobal_cred_attrs
        self.iglobal_memo_methods: AbstractSet[str] = iglobal_memo_methods or frozenset()
        self.findings: List[Finding] = []
        # Findings of a rule that only warns (WARN_RULES): kept apart, so a caller counting findings sees none
        self.warnings: List[Finding] = []

    def add(self, rule: str, node: ast.AST, message: str) -> None:
        """Record one finding at ``node``'s line; one of a rule that only warns, among the warnings."""
        found = Finding(rule, self.rel, getattr(node, 'lineno', 0), message)
        (self.warnings if rule in WARN_RULES else self.findings).append(found)

    def run(self) -> List[Finding]:
        """Run every rule; return the findings in line order."""
        self.module_cache()
        self.bag_write()
        self.class_mutable()
        self.print_logging()
        self.urllib_proxy()
        self.http_client()
        self.global_unclosed()
        self.param_in_global()
        self.caller_write()
        self.identity_persist()
        self.introspection()
        self.glb_pipetype()
        self.state_key()
        self.closing_hook()
        self.flush_release()
        self.close_unguarded()
        self.model_load()
        self.other_node_import()
        self.instance_shared()
        self.unsupported_construct()
        self.outbound_client()
        return sorted(self.findings, key=lambda f: (f.line, f.rule))

    # -------------------------------------------------------------------------
    # outbound-client (a client's settings come from ai.common.utils.outbound)
    # -------------------------------------------------------------------------

    def scope_of(self, node: ast.AST, parents: Dict[ast.AST, ast.AST]) -> ast.AST:
        """
        The scope a node runs in: the innermost function, lambda or class whose BODY holds it, or the module.

        A definition's header (its decorators, defaults, annotations, a class's bases and keywords) runs in
        the scope around the definition, so a node there belongs to that outer scope.
        """
        child, scope = node, parents.get(node)
        while scope is not None and not isinstance(scope, ast.Module):
            if isinstance(scope, OUTBOUND_SCOPES):
                body = [scope.body] if isinstance(scope, ast.Lambda) else scope.body
                if any(child is statement for statement in body):
                    return scope
            child, scope = scope, parents.get(scope)
        return self.tree

    def scope_bindings(
        self, scope: ast.AST, name: str, parents: Dict[ast.AST, ast.AST]
    ) -> List[Tuple[str, Optional[ast.AST]]]:
        """
        Every binding of ``name`` in one scope, as (kind, node): ``value`` with the value an assignment or a
        walrus gives a plain name, ``import`` with the import, ``other`` for any other binding.

        Counted: parameters, assignments (plain, annotated, augmented, unpacking), for, with and except
        targets, comprehension variables, walrus targets, match captures, imports, a nested def or class of
        that name, and a global or nonlocal declaration. The walk is iterative and never enters a nested
        body, but it does read a nested definition's header, which runs in this scope.
        """
        key = (id(scope), name)
        cached = self._bindings.get(key)
        if cached is not None:
            return cached
        found: List[Tuple[str, Optional[ast.AST]]] = []
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            arguments = scope.args
            params = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs, arguments.vararg, arguments.kwarg]
            found.extend(('other', None) for param in params if param is not None and param.arg == name)
        todo: List[ast.AST] = [scope.body] if isinstance(scope, ast.Lambda) else list(getattr(scope, 'body', []))
        while todo:
            sub = todo.pop()
            if isinstance(sub, OUTBOUND_SCOPES):
                if getattr(sub, 'name', None) == name:
                    found.append(('other', None))
                todo.extend(definition_header(sub))
                continue
            todo.extend(ast.iter_child_nodes(sub))
            if isinstance(sub, ast.Name) and sub.id == name and isinstance(sub.ctx, (ast.Store, ast.Del)):
                holder = parents.get(sub)
                if isinstance(holder, ast.Assign) and any(sub is target for target in holder.targets):
                    found.append(('value', holder.value))
                elif (
                    isinstance(holder, (ast.NamedExpr, ast.AnnAssign))
                    and holder.target is sub
                    and holder.value is not None
                ):
                    found.append(('value', holder.value))
                else:
                    found.append(('other', None))
            elif isinstance(sub, ast.ExceptHandler) and sub.name == name:
                found.append(('other', None))
            elif isinstance(sub, (ast.Import, ast.ImportFrom)):
                found.extend(
                    ('import', sub) for alias in sub.names if (alias.asname or alias.name.split('.')[0]) == name
                )
            elif isinstance(sub, (ast.Global, ast.Nonlocal)) and name in sub.names:
                found.append(('other', None))
            elif isinstance(sub, (ast.MatchAs, ast.MatchStar)) and sub.name == name:
                found.append(('other', None))
            elif isinstance(sub, ast.MatchMapping) and sub.rest == name:
                found.append(('other', None))
        self._bindings[key] = found
        return found

    def is_outbound_helper(self, call: ast.Call, parents: Dict[ast.AST, ast.AST]) -> bool:
        """
        Whether a call, where it stands, calls one of ai.common.utils.outbound's helpers (OUTBOUND_HELPERS).

        The name is looked up as Python does: the call's own scope, then each enclosing function (a class
        body is skipped), then the module. The first scope that binds it decides, and it is the helper
        only when every binding there is an import that brings it (``from ai.common.utils.outbound import
        ssl_context``, ``from ai.common.utils import outbound`` for ``outbound.ssl_context``, ``import
        ai.common.utils.outbound``). A parameter, an assignment or a node's own function of that name is
        not the helper.
        """
        name = dotted_name(call.func)
        if not name:
            return False
        base = name.split('.')[0]
        scope = self.scope_of(call, parents)
        local = True
        while True:
            if local or not isinstance(scope, ast.ClassDef):
                found = self.scope_bindings(scope, base, parents)
                if found:
                    if any(kind != 'import' for kind, _ in found):
                        return False
                    brought = [imported for _, imported in found if name in outbound_imports(imported, base)]
                    # Another plain ``import ai.x`` binds the same package name and changes nothing
                    others = [
                        imported
                        for _, imported in found
                        if imported not in brought
                        and not (
                            isinstance(imported, ast.Import) and all(alias.asname is None for alias in imported.names)
                        )
                    ]
                    return bool(brought) and not others
            if isinstance(scope, ast.Module):
                return False
            scope = self.scope_of(scope, parents)
            local = False

    def helper_trust(self, value: Optional[ast.AST], parents: Dict[ast.AST, ast.AST]) -> bool:
        """Whether a value is an outbound helper's call that keeps certificate checking on (no literal False given)."""
        if not isinstance(value, ast.Call) or not self.is_outbound_helper(value, parents):
            return False
        given = [*value.args, *(keyword.value for keyword in value.keywords if keyword.arg in OUTBOUND_KEYWORDS)]
        return not any(isinstance(arg, ast.Constant) and arg.value is False for arg in given)

    def bound_only_from_helpers(self, use: ast.Name, parents: Dict[ast.AST, ast.AST]) -> bool:
        """
        Whether the scope that reads ``use`` binds that name only from an outbound helper's call.

        The scope is the one the read runs in (see scope_of): a binding elsewhere in the file never vouches
        for it, and a scope that binds the name nowhere (a closure's or a global's read) is not known to
        hold the helper's trust. Every binding there must be an assignment or walrus whose value is a
        helper's call that keeps checking on (see helper_trust).
        """
        found = self.scope_bindings(self.scope_of(use, parents), use.id, parents)
        return bool(found) and all(kind == 'value' and self.helper_trust(value, parents) for kind, value in found)

    def outbound_excepted(
        self,
        site: ast.AST,
        name: Optional[str],
        keyword: Optional[str],
        parents: Dict[ast.AST, ast.AST],
        value: Optional[ast.AST] = None,
    ) -> bool:
        """
        Whether a site is one of OUTBOUND_EXCEPTIONS: its node, file, receiver, keyword, enclosing function and,
        where the exception names one, its value all match.

        Args:
            site: The call, the attribute target or the dict key at the site.
            name: The dotted name of what the site is on: the call, the object or the dict.
            keyword: The keyword, attribute or key at the site, or None for the call itself.
            parents: Each node's parent in this file's tree.
            value: What the site gives the keyword, attribute or key; None for a call itself.

        Returns:
            True when a named exception covers the site.
        """
        if not name:
            return False
        node, _, file = self.rel.partition('/')
        # The function the site runs in, not the one it is written under: a default or a decorator runs in the
        # scope around its def (scope_of), so a default of _ca_certs is module code and one of a function
        # nested in _ca_certs is _ca_certs's own
        scope = self.scope_of(site, parents)
        function = scope.name if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)) else None
        for exception in OUTBOUND_EXCEPTIONS:
            if exception.node != node or exception.keyword != keyword:
                continue
            if exception.file is not None and exception.file != file:
                continue
            if exception.function is not None and exception.function != function:
                continue
            if exception.value is not None and not self.is_own_parameter(value, exception.value, scope):
                continue
            if any(
                name == covered or ('.' not in covered and name.endswith('.' + covered)) for covered in exception.calls
            ):
                return True
        return False

    @staticmethod
    def is_own_parameter(value: Optional[ast.AST], parameter: str, scope: Optional[ast.AST]) -> bool:
        """
        Whether ``value`` is the name ``parameter``, a parameter of ``scope`` that its body never binds again.

        A Name alone is no proof it is the setting (``VERIFY = False`` at module level is a Name too), so the name
        must be the function's own parameter, as the caller gives it.

        Args:
            value: The site's value.
            parameter: The parameter's name the exception pins.
            scope: The function the site sits in.

        Returns:
            True when the value is that parameter, unchanged.
        """
        if not isinstance(value, ast.Name) or value.id != parameter:
            return False
        if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return False
        arguments = scope.args
        params = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
        if parameter not in {param.arg for param in params}:
            return False
        # Its default is read too: a literal False there turns checking off for every caller that passes nothing
        positional = [*arguments.posonlyargs, *arguments.args]
        defaults = dict(
            zip([param.arg for param in positional[len(positional) - len(arguments.defaults) :]], arguments.defaults)
        )
        defaults.update((param.arg, default) for param, default in zip(arguments.kwonlyargs, arguments.kw_defaults))
        if is_false(defaults.get(parameter)):
            return False
        # Bound again anywhere in the function (an assignment, a for or with target, a walrus, an import, a
        # del, a nested def's or class's name, or a global or nonlocal that makes it some other scope's)
        for sub in ast.walk(scope):
            if sub is scope:
                continue
            if isinstance(sub, ast.Name) and sub.id == parameter and isinstance(sub.ctx, (ast.Store, ast.Del)):
                return False
            if isinstance(sub, (ast.Global, ast.Nonlocal)) and parameter in sub.names:
                return False
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and sub.name == parameter:
                return False
            if isinstance(sub, (ast.Import, ast.ImportFrom)) and any(
                (alias.asname or alias.name.split('.')[0]) == parameter for alias in sub.names
            ):
                return False
        return True

    def outbound_client(self) -> None:
        """A client's environment, trust roots or verification written in node code, not taken from outbound.

        The outbound helpers' own keywords (``httpx_kwargs(verify=True)``) and a client's ``verify=`` given
        one of them (``verify=ssl_context(extra_pem=ca)``), directly or through a name its own scope binds
        only from one, ARE taken from there, so neither is a finding. A literal False still is, given to a
        helper or passed through one (``with_operator_roots(False)``): that turns certificate checking off.

        What it reads is what is WRITTEN: a keyword (OUTBOUND_KEYWORDS, and OUTBOUND_OFF_KEYWORDS when they
        turn checking off), an attribute set on any object (OUTBOUND_ATTRIBUTES), a dict literal's key or a
        subscript written with one of the keywords, and a call that picks roots (OUTBOUND_ROOT_CALLS, read through
        the file's imports). It cannot see an omission: a client built with none of these, whose library then
        ignores the operator's setting, passes. So a clean run says no node writes its own trust or environment,
        not that every client takes the operator's proxy and CA. One omission it does check, file by file: an
        aiohttp session whose file never spreads aiohttp_kwargs (aiohttp takes its proxy and TLS context per
        request, and its session reads nothing from the environment). A session bound to a variable passes when
        every request this file makes on it spreads the kwargs (or it was built with them); one that is not, or
        whose requests are made in another file, passes when the file spreads them anywhere. That check is
        file-local: a session built in one file and used in another is not followed.

        Also not seen, since none of it is written as a client setting: a root call reached through a relative
        import of another file of the node (``from .tls import create_default_context``), an assignment alias
        (``make = ssl.create_default_context``), ``getattr(ssl, ...)``, a subclass of ``ssl.SSLContext``, one name
        imported as two different modules in two scopes of a file (the file's last import of it is read), a
        positional False given to a client, and ``.verify_flags``. A star import from ssl, certifi or urllib.request
        is refused outright (OUTBOUND_STAR_MODULES), since it would hide every root call.

        urllib is read by the call: an opener built or used by hand (OUTBOUND_URLLIB_CALLS) is refused whatever its
        handlers, since only the helper's carries the operator's proxy and CA. Not seen: a node's own subclass of
        ProxyHandler or HTTPSHandler, built by its own name and handed to the helper, and an opener reached through
        ``urllib.request._opener`` or another file's relative import.
        """
        parents = {child: node for node in ast.walk(self.tree) for child in ast.iter_child_nodes(node)}
        self._bindings: Dict[Tuple[int, str], List[Tuple[str, Optional[ast.AST]]]] = {}
        imports = file_imports(self.tree)
        aiohttp_sessions: List[Tuple[ast.Call, str, Optional[str], bool]] = []
        aiohttp_spread = False
        requests: Dict[str, List[bool]] = {}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in OUTBOUND_STAR_MODULES:
                if any(alias.name == '*' for alias in node.names):
                    self.add('outbound-client', node, f'from {node.module} import * in node code: {OUTBOUND_ADVICE}')
                continue
            if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                if isinstance(node, ast.AnnAssign) and node.value is None:
                    # An annotation alone (self.verify_mode: int) writes nothing
                    continue
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value = node.value
                for target in targets:
                    if isinstance(target, ast.Attribute) and target.attr in OUTBOUND_ATTRIBUTES:
                        receiver = dotted_name(target.value)
                        if not self.outbound_excepted(target, receiver, target.attr, parents, value):
                            self.add('outbound-client', target, f'.{target.attr} = in node code: {OUTBOUND_ADVICE}')
                    key = subscript_key(target)
                    if key in OUTBOUND_KEYWORDS or (
                        key in OUTBOUND_OFF_KEYWORDS and outbound_turns_off(key, value, imports)
                    ):
                        if not self.outbound_excepted(target, dotted_name(target.value), key, parents, value):
                            self.add('outbound-client', target, f"['{key}'] = in node code: {OUTBOUND_ADVICE}")
                continue
            if isinstance(node, ast.Dict):
                owner = dict_owner(node, parents)
                for key_node, value in zip(node.keys, node.values):
                    if key_node is None:
                        aiohttp_spread = aiohttp_spread or self.is_aiohttp_kwargs(value, imports, parents)
                        continue
                    key = key_node.value if isinstance(key_node, ast.Constant) else None
                    if key in OUTBOUND_KEYWORDS or (
                        key in OUTBOUND_OFF_KEYWORDS and outbound_turns_off(key, value, imports)
                    ):
                        if not self.outbound_excepted(key_node, owner, key, parents, value):
                            self.add('outbound-client', key_node, f"'{key}': in node code: {OUTBOUND_ADVICE}")
                continue
            if not isinstance(node, ast.Call):
                continue
            name = dotted_name(node.func)
            full = resolve_imported(name, imports)
            spreads = any(
                keyword.arg is None and self.is_aiohttp_kwargs(keyword.value, imports, parents)
                for keyword in node.keywords
            )
            if full == 'aiohttp.ClientSession':
                aiohttp_sessions.append(
                    (node, name or 'aiohttp.ClientSession', session_variable(node, parents), spreads)
                )
            if spreads and full != 'aiohttp.ClientSession':
                aiohttp_spread = True
            if isinstance(node.func, ast.Attribute) and node.func.attr in AIOHTTP_REQUESTS:
                receiver = dotted_name(node.func.value)
                if receiver:
                    requests.setdefault(receiver, []).append(spreads)
            if full in OUTBOUND_ROOT_CALLS:
                if not self.outbound_excepted(node, name, None, parents):
                    self.add('outbound-client', node, f'{name}() in node code: {OUTBOUND_ADVICE}')
                continue
            if full in OUTBOUND_URLLIB_CALLS:
                # urllib's own opener, or a handler that picks its proxy or TLS: the helper's opener carries both
                if not self.outbound_excepted(node, name, None, parents):
                    self.add('outbound-client', node, f'{name}() in node code: {OUTBOUND_URLLIB_ADVICE}')
                continue
            helper = None
            for keyword in node.keywords:
                if keyword.arg in OUTBOUND_OFF_KEYWORDS:
                    if outbound_turns_off(keyword.arg, keyword.value, imports) and not self.outbound_excepted(
                        node, name, keyword.arg, parents, keyword.value
                    ):
                        self.add('outbound-client', keyword.value, f'{keyword.arg}= in node code: {OUTBOUND_ADVICE}')
                    continue
                if keyword.arg not in OUTBOUND_KEYWORDS:
                    continue
                if helper is None:
                    helper = self.is_outbound_helper(node, parents)
                if helper and not is_false(keyword.value):
                    # The helper's own keyword: the settings it answers, not a client's own. A literal
                    # False turns certificate checking off, so that one is still a finding
                    continue
                if keyword.arg == 'verify' and self.helper_trust(keyword.value, parents):
                    # The trust a helper built: the operator's roots are in it
                    continue
                if keyword.arg == 'verify' and isinstance(keyword.value, ast.Name):
                    if self.bound_only_from_helpers(keyword.value, parents):
                        # The same, through a name its own scope binds only from a helper's call
                        continue
                if self.outbound_excepted(node, name, keyword.arg, parents, keyword.value):
                    # A named exception (OUTBOUND_EXCEPTIONS): not a client's own trust or environment
                    continue
                self.add('outbound-client', keyword.value, f'{keyword.arg}= in node code: {OUTBOUND_ADVICE}')

        # An aiohttp session whose requests take neither the operator's proxy nor its CA, and nothing written says
        # so. A session handed the kwargs when it is built is refused: aiohttp's ClientSession takes no ssl
        # keyword, so it raises once the operator names a CA. One bound to a variable whose requests this file
        # makes passes when every one of them spreads the kwargs. Any other (unbound, or its requests made in
        # another file) passes when this file spreads them on a request anywhere (file-local: see the docstring)
        for session, written, variable, built_with in aiohttp_sessions:
            if built_with:
                self.add(
                    'outbound-client',
                    session,
                    f'{written}(**aiohttp_kwargs()) in node code: a ClientSession takes no ssl keyword, so it '
                    'raises once the operator names a CA; spread aiohttp_kwargs on each request instead',
                )
                continue
            made = requests.get(variable, []) if variable else []
            if all(made) if made else aiohttp_spread:
                continue
            self.add('outbound-client', session, f'{written}() in node code: {OUTBOUND_AIOHTTP_ADVICE}')

    def is_aiohttp_kwargs(self, value: ast.AST, imports: Dict[str, str], parents: Dict[ast.AST, ast.AST]) -> bool:
        """
        Whether a spread (``**value``) is the answer of one of the aiohttp helpers (``AIOHTTP_HELPERS``): the call
        itself, or a name or attribute this file binds from that call (``self._outbound = aiohttp_kwargs(...)``, then
        ``**self._outbound``) and binds from nothing else: a name the file also binds to any other value (rebound,
        augmented, unpacked into, a loop or ``with`` target) is not the helper's answer, whichever binding a
        request sees.

        A helper's call counts only where its name is the outbound import: a parameter or local of that spelling
        (outbound_import_at) is not the helper, whatever the file imports.

        Args:
            value: The spread's value.
            imports: The file's imports (file_imports).
            parents: Every node's parent in the file.

        Returns:
            True when the spread carries an aiohttp helper's answer.
        """
        helpers = {f'{OUTBOUND_MODULE}.{name}' for name in AIOHTTP_HELPERS}

        def is_helper_call(call: Optional[ast.AST]) -> bool:
            # The helper's call, its name the outbound import where it is called
            if not isinstance(call, ast.Call):
                return False
            spelled = dotted_name(call.func)
            return resolve_imported(spelled, imports) in helpers and outbound_import_at(
                spelled.split('.')[0], call, parents
            )

        if isinstance(value, ast.Call):
            return is_helper_call(value)
        name = dotted_name(value)
        if not name:
            return False
        bound = getattr(self, '_aiohttp_bound', None)
        if bound is None:
            helper: Set[str] = set()
            other: Set[str] = set()

            def names(target: ast.AST) -> List[str]:
                # A target's dotted names; an unpacking binds each of its elements
                if isinstance(target, (ast.Tuple, ast.List)):
                    return [name for elt in target.elts for name in names(elt)]
                if isinstance(target, ast.Starred):
                    return names(target.value)
                spelled = dotted_name(target)
                return [spelled] if spelled else []

            # A name bound from the helper's call, its name the outbound import there (is_helper_call, above)
            for node in ast.walk(self.tree):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        # Only a plain name or attribute takes the helper's answer whole; an unpacking does not
                        whole = not isinstance(target, (ast.Tuple, ast.List)) and is_helper_call(node.value)
                        (helper if whole else other).update(names(target))
                elif isinstance(node, ast.AnnAssign) and node.value is not None:
                    (helper if is_helper_call(node.value) else other).update(names(node.target))
                elif isinstance(node, (ast.AugAssign, ast.For, ast.AsyncFor)):
                    other.update(names(node.target))
                elif isinstance(node, ast.NamedExpr):
                    (helper if is_helper_call(node.value) else other).update(names(node.target))
                elif isinstance(node, (ast.With, ast.AsyncWith)):
                    for item in node.items:
                        if item.optional_vars is not None:
                            other.update(names(item.optional_vars))
            bound = helper - other
            self._aiohttp_bound = bound
        return name in bound

    # -------------------------------------------------------------------------
    # module-cache
    # -------------------------------------------------------------------------

    def module_cache(self) -> None:
        """Module-level containers written from functions, globals rebound from config, memoised config.

        Each check is its own: ``_ContainerWrites``, ``_global_rebinds`` and ``_MemoCalls``.
        """
        for node, name in _ContainerWrites(self.tree).findings():
            if '.' in name:
                self.add(
                    'module-cache',
                    node,
                    f'class-level container "{name}" is written from function code: class scope is '
                    'shared by every control; keep per-control objects on the IGlobal',
                )
                continue
            self.add(
                'module-cache',
                node,
                f'module-level container "{name}" is written from function code: module scope is '
                'shared by every control; keep per-control objects on the IGlobal',
            )
        module_env = _module_env(self.tree)
        for node, name in _global_rebinds(self.tree, module_env, set(), module_env):
            self.add(
                'module-cache',
                node,
                f'module global "{name}" is built from config: it outlives the control; '
                'build it in beginGlobal and keep it on the IGlobal',
            )
        memo = _MemoCalls(self.tree, self.iglobal_memo_methods, self.iglobal_config_attrs, self.iglobal_cred_attrs)
        for node, message in memo.findings():
            self.add('module-cache', node, message)

    # -------------------------------------------------------------------------
    # bag-write
    # -------------------------------------------------------------------------

    def bag_write(self) -> None:
        """Writes into the endpoint bag."""

        def is_bag(expr: ast.AST) -> bool:
            return (isinstance(expr, ast.Name) and expr.id == 'bag') or (
                isinstance(expr, ast.Attribute) and expr.attr == 'bag'
            )

        for sub in ast.walk(self.tree):
            for t in write_targets(sub):
                if isinstance(t, ast.Subscript) and is_bag(t.value):
                    self.add('bag-write', sub, 'write into the endpoint bag: keep the object on the IGlobal')
            if (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Attribute)
                and sub.func.attr in MUTATORS
                and is_bag(sub.func.value)
            ):
                self.add('bag-write', sub, 'write into the endpoint bag: keep the object on the IGlobal')

    # -------------------------------------------------------------------------
    # class-mutable
    # -------------------------------------------------------------------------

    def class_mutable(self) -> None:
        """Mutable containers in the class body of an IGlobal / IInstance."""
        imports = file_imports(self.tree)
        for cls in ast.walk(self.tree):
            if not isinstance(cls, ast.ClassDef) or not cls.name.endswith(NODE_CLASSES):
                continue
            for stmt in cls.body:
                value = assigned_value(stmt)
                if value is None:
                    continue
                roots = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
                for root in roots:
                    for name, item in paired_values(root, value):
                        if is_mutable(item, imports):
                            self.add(
                                'class-mutable',
                                stmt,
                                f'{cls.name}.{name} is a class-level mutable shared by every control and binding: '
                                'initialise it in __init__ / begin*',
                            )

    # -------------------------------------------------------------------------
    # print-logging
    # -------------------------------------------------------------------------

    def print_logging(self) -> None:
        """``print`` calls and the ``logging`` module."""
        for sub in ast.walk(self.tree):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == 'print':
                self.add('print-logging', sub, 'print in node code: use rocketlib debug / warning / error')
            elif isinstance(sub, ast.Import) and any(a.name.split('.')[0] == 'logging' for a in sub.names):
                self.add('print-logging', sub, 'logging in node code: use rocketlib debug / warning / error')
            elif isinstance(sub, ast.ImportFrom) and (sub.module or '').split('.')[0] == 'logging' and not sub.level:
                self.add('print-logging', sub, 'logging in node code: use rocketlib debug / warning / error')

    # -------------------------------------------------------------------------
    # http-client
    # -------------------------------------------------------------------------

    def http_client(self) -> None:
        """Every HTTP client a node builds reads nothing from the environment and keeps no cookies.

        A node's client carries its connection's credential, lives as long as the caller that
        built it, and sends every one of that caller's requests. So it is given
        ``trust_env=False`` -- no proxy, no .netrc and no trust roots from the engine's
        environment -- and a cookie store that keeps none, through ``ai.common.utils``. Both were
        swept by hand once and both came back the next time a client was added, which is why they
        are read here instead.

        A ``requests`` session is built by ``no_cookie_session()``, which holds its own store and
        every store it makes for a redirect to the same policy.
        """

        def argument(call: ast.Call, name: str):
            """The value of ``name`` in the call, or None."""
            return next((k.value for k in call.keywords if k.arg == name), None)

        # The names under which this file reaches ai.common.utils.outbound's httpx_kwargs: imported from the
        # module itself, or the module imported (from ai.common.utils, or by its dotted path). A node's own
        # function of that name is not it
        outbound_helpers: Set[str] = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                for alias in node.names:
                    if node.module == OUTBOUND_MODULE and alias.name in HTTPX_HELPERS:
                        outbound_helpers.add(alias.asname or alias.name)
                    elif node.module == OUTBOUND_MODULE.rsplit('.', 1)[0] and alias.name == 'outbound':
                        outbound_helpers.update(f'{alias.asname or alias.name}.{helper}' for helper in HTTPX_HELPERS)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == OUTBOUND_MODULE:
                        outbound_helpers.update(f'{alias.asname or alias.name}.{helper}' for helper in HTTPX_HELPERS)

        # Every node's parent, so a helper's name is resolved where it is called (outbound_import_at)
        parents: Dict[ast.AST, ast.AST] = {
            child: node for node in ast.walk(self.tree) for child in ast.iter_child_nodes(node)
        }

        def takes_outbound(call: ast.Call) -> bool:
            """
            Whether the call is given ``**httpx_kwargs(...)`` (ai.common.utils.outbound).

            That helper always answers ``trust_env=False``, with the operator's
            proxy and roots when set, so a client built with it reads nothing
            from the environment. A call whose helper name is bound to
            something else where it is called (a parameter, a local) is not given it.
            """
            for k in call.keywords:
                if k.arg is None and isinstance(k.value, ast.Call):
                    name = dotted_name(k.value.func)
                    if name in outbound_helpers and outbound_import_at(name.split('.')[0], k.value, parents):
                        return True
            return False

        def mentions(expr, names) -> bool:
            """Whether the expression names one of ``names`` anywhere inside it."""
            if expr is None:
                return False
            for sub in ast.walk(expr):
                if isinstance(sub, ast.Name) and sub.id in names:
                    return True
                if isinstance(sub, ast.Attribute) and sub.attr in names:
                    return True
            return False

        def builds(call: ast.Call, bound: Dict[str, str]) -> Optional[str]:
            """What this call builds -- ``'httpx'``, ``'requests'`` or nothing -- by what is bound here.

            An alias is a name for the same class, so ``from httpx import Client as HC`` and
            ``import httpx as h`` are read through what they are bound to rather than by their
            spelling; and a ``Client`` bound to a storage SDK's is that SDK's, not httpx's.
            """
            target = call.func
            if isinstance(target, ast.Name):
                tag = bound.get(target.id)
                if tag == 'httpx-client':
                    return 'httpx'
                if tag == 'requests-session':
                    return 'requests'
                if tag == 'requests-verb':
                    return 'sessionless'
                # A wrapper nobody imported, built from a name of its own, is still that wrapper
                if tag is None and target.id in HTTPX_WRAPPERS:
                    return 'httpx'
                return None
            if isinstance(target, ast.Attribute):
                if target.attr in HTTPX_WRAPPERS:
                    return 'httpx'
                # The receiver must be the module's own API: a chain of names rooted at it, and
                # nothing else. Reading the left-most name instead made
                # `requests.__dict__.get('Session')` a network call and gave
                # `requests.Session().get(...)` a sessionless finding on top of the constructor's;
                # requiring a bare name went too far the other way and dropped
                # `requests.api.get(...)` and `requests.sessions.Session()`.
                base = module_receiver(target.value, bound)
                tag = bound.get(base) if base else None
                if tag == 'httpx-module' and target.attr in HTTPX_CLIENTS:
                    return 'httpx'
                if tag == 'requests-module' and target.attr in REQUESTS_SESSIONS:
                    return 'requests'
                if tag == 'requests-module' and target.attr in REQUESTS_VERBS:
                    return 'sessionless'
            return None

        def refusing_policy(call: ast.Call) -> bool:
            """Whether this builds the cookie policy that admits no domain at all."""
            if (call_name(call) or '') != 'DefaultCookiePolicy':
                return False
            allowed = argument(call, 'allowed_domains')
            return isinstance(allowed, (ast.List, ast.Tuple, ast.Set)) and not allowed.elts

        def refuses_cookies(expr) -> bool:
            """Whether this cookie argument is a store that keeps nothing.

            Naming a jar's class is not the promise: ``CookieJar()`` takes the library's default
            policy, whose ``allowed_domains`` is unset, which admits every domain. A jar a node
            spells out answers the rule only with the refusing policy ON it.
            """
            if expr is None:
                return False
            if mentions(expr, NO_COOKIE_SOURCES):
                return True
            if isinstance(expr, ast.Call) and (call_name(expr) or '') in COOKIE_JARS:
                policy = argument(expr, 'policy')
                return isinstance(policy, ast.Call) and refusing_policy(policy)
            return False

        def has_request_hook(expr) -> bool:
            """Whether a hook configuration holds a hook that runs BEFORE a request leaves.

            What takes a credential header off a redirect is a request hook, so an empty map
            configures no protection and neither does one holding only response hooks. A
            configuration built elsewhere cannot be read from here, and is left alone rather than
            reported on a guess.
            """
            if expr is None:
                return False
            if not isinstance(expr, ast.Dict):
                return True
            for key, value in zip(expr.keys, expr.values):
                if isinstance(key, ast.Constant) and key.value == 'request':
                    return not (isinstance(value, (ast.List, ast.Tuple, ast.Set)) and not value.elts)
            return False

        def credential_header(expr, mappings: Dict[str, Set[str]]) -> bool:
            """Whether a headers mapping NAMES a credential header other than ``Authorization``.

            The keys are the headers; the values are whatever the node happened to call its
            locals. Reading the whole expression would let a node clear the rule by renaming a
            variable, and would report ``{'Authorization': token}``, which httpx takes off itself.

            A mapping built just above the call and passed by name is the same mapping, so a name
            bound once to a literal in this scope is read through -- otherwise the inline form
            would be reported and the two-line form, which is how most of these are written,
            would not.
            """
            if isinstance(expr, ast.Name):
                headers = mappings.get(expr.id)
            elif isinstance(expr, ast.Dict):
                headers = literal_keys(expr)
            else:
                headers = None
            if not headers:
                return False
            return any(
                header != 'authorization' and any(name in header for name in CREDENTIAL_HEADERS) for header in headers
            )

        # Read once for the file: see http_bindings on why this cannot be per-scope
        file_aliases = importlib_aliases(self.tree.body)

        def scope(
            body: List[ast.stmt],
            inherited: Dict[str, str],
            visible: Dict[str, Set[str]],
            shares: bool = True,
        ) -> None:
            """Read one scope's calls with its own bindings, then each scope inside it.

            A class body's imports are the class's: its methods see what the class saw, not what
            the class body bound, which is what ``shares`` is for.
            """
            bound = http_bindings(body, inherited, file_aliases)
            mappings = header_mappings(body, visible)
            for stmt in own_statements(body):
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    # A definition's own header runs where the definition stands: a decorator, a
                    # default, an annotation, a base. A client built in one of those belongs to
                    # this scope, and recursing straight into the body walked past it. One inside
                    # an if or a try was read only by accident of the wide walk below, which
                    # narrowing that walk takes away, so it is read deliberately here.
                    for sub in own_expressions(stmt):
                        if isinstance(sub, ast.Call):
                            check(sub, builds(sub, bound), mappings)
                    if isinstance(stmt, ast.ClassDef):
                        scope(stmt.body, bound, mappings, shares=False)
                    else:
                        # A parameter shadows an import for the whole body: `def fetch(get, url)`
                        # beside `from requests import get` means the caller's callback
                        args = stmt.args
                        taken = [*args.posonlyargs, *args.args, *args.kwonlyargs]
                        taken += [a for a in (args.vararg, args.kwarg) if a is not None]
                        inner = {**(bound if shares else inherited), **{a.arg: 'other' for a in taken}}
                        scope(stmt.body, inner, mappings if shares else visible)
                    continue
                # The statement's OWN expressions. own_statements already yields the statements
                # inside an if / try / with / for, so walking the whole subtree here reached a
                # call in one of those twice and reported it twice
                own = list(own_expressions(stmt))
                # A handler's type belongs to the handler, not to the Try and not to its body, so
                # nothing else reaches it: `except errors.get(httpx.Client()):` built a client
                # that no pass over this file would have looked at
                for handler in getattr(stmt, 'handlers', None) or []:
                    # own_expressions yields the handler's type and what is under it, and stops at
                    # its body, so this adds each node once -- appending the type as well would
                    # bring back the double report this helper is here to prevent
                    own.extend(own_expressions(handler))
                for sub in own:
                    if isinstance(sub, ast.Call):
                        check(sub, builds(sub, bound), mappings)

        def check(sub: ast.Call, kind: Optional[str], mappings: Dict[str, Set[str]]) -> None:
            """Read one client-building call against both rules."""
            if kind == 'httpx':
                trust = argument(sub, 'trust_env')
                if not (isinstance(trust, ast.Constant) and trust.value is False) and not takes_outbound(sub):
                    self.add(
                        'http-client',
                        sub,
                        "an HTTP client built without trust_env=False: it would follow the engine's HTTP_PROXY "
                        'and take its trust roots from SSL_CERT_FILE; what a credential is sent with and where '
                        "it goes is the node's and its connection's",
                    )
                cookies = argument(sub, 'cookies')
                if not refuses_cookies(cookies):
                    self.add(
                        'http-client',
                        sub,
                        'an HTTP client built with no cookie store that refuses: a client one caller shares '
                        'would send a cookie the provider set on one request with every later one; pass '
                        'cookies=no_cookies() (ai.common.utils)',
                    )
                follows = argument(sub, 'follow_redirects')
                if (
                    isinstance(follows, ast.Constant)
                    and follows.value is True
                    and not has_request_hook(argument(sub, 'event_hooks'))
                    and credential_header(argument(sub, 'headers'), mappings)
                ):
                    self.add(
                        'http-client',
                        sub,
                        'a client that follows redirects carries these headers to whatever host a redirect '
                        'names: httpx drops Authorization by itself and nothing else, so take the rest off '
                        'off-origin with an event hook (as tool_mcp_client does) or do not follow redirects',
                    )
            elif kind == 'requests':
                self.add(
                    'http-client',
                    sub,
                    'a requests session built directly: use ai.common.utils.no_cookie_session(), which keeps no '
                    'cookie through a redirect either and reads nothing from the environment',
                )
            elif kind == 'sessionless':
                self.add(
                    'http-client',
                    sub,
                    'a requests call with no session: requests builds one for this call alone, reading the '
                    "engine's proxy and netrc and keeping a cookie through a redirect, and throws it away, so "
                    'neither rule can be set on it; send through the session the control already holds '
                    '(ai.common.utils.no_cookie_session)',
                )

        scope(self.tree.body, {}, {})

    # -------------------------------------------------------------------------
    # urllib-proxy
    # -------------------------------------------------------------------------

    def urllib_proxy(self) -> None:
        """An opener built without an empty ProxyHandler, or a bare urlopen.

        urllib's default handlers include a ProxyHandler built from HTTP_PROXY, HTTPS_PROXY and
        NO_PROXY in the engine's environment, so a variable on the host would decide where a node's
        request goes -- and a node's requests carry a credential. Every client a converted node
        builds reads nothing from the environment (``trust_env=False`` for httpx and requests);
        urllib says the same with ``ProxyHandler({})`` among its handlers.
        """

        def empty_proxy_handler(call: ast.Call) -> bool:
            """Whether one of the call's arguments is a ProxyHandler holding no proxies."""
            for argument in call.args:
                if not (
                    isinstance(argument, ast.Call) and call_name(argument) in ('ProxyHandler', 'request.ProxyHandler')
                ):
                    continue
                if argument.args and isinstance(argument.args[0], ast.Dict) and not argument.args[0].keys:
                    return True
            return False

        for sub in ast.walk(self.tree):
            if not isinstance(sub, ast.Call):
                continue
            name = call_name(sub)
            if name in ('build_opener', 'request.build_opener', 'install_opener', 'request.install_opener'):
                if not empty_proxy_handler(sub):
                    self.add(
                        'urllib-proxy',
                        sub,
                        'a urllib opener built without ProxyHandler({}): it would follow HTTP(S)_PROXY from the '
                        "engine's environment; the address a node sends to is its connection's",
                    )
            elif name in ('urlopen', 'request.urlopen'):
                self.add(
                    'urllib-proxy',
                    sub,
                    "urlopen sends on urllib's default opener, which follows HTTP(S)_PROXY from the engine's "
                    'environment: build an opener with ProxyHandler({}) and send on that',
                )

    # -------------------------------------------------------------------------
    # global-unclosed
    # -------------------------------------------------------------------------

    def global_unclosed(self) -> None:
        """Objects beginGlobal builds on self that endGlobal never touches."""
        for cls in ast.walk(self.tree):
            if not isinstance(cls, ast.ClassDef):
                continue
            methods = {m.name: m for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
            if 'beginGlobal' not in methods:
                continue

            # Step 1: the attributes beginGlobal (and the methods it calls) build.
            built: Dict[str, ast.AST] = {}
            for method in method_closure(methods, 'beginGlobal'):
                tainted = function_taint(method)
                for sub in ast.walk(method):
                    value = assigned_value(sub)
                    if value is None or not opens(value, tainted):
                        continue
                    for t in write_targets(sub):
                        if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == 'self':
                            # The earliest build of an attribute is the one reported, whatever the visit order
                            if t.attr not in built or sub.lineno < built[t.attr].lineno:
                                built[t.attr] = sub
            if not built:
                continue

            # Step 2: what endGlobal (and the methods it calls) touches.
            touched: Set[str] = set()
            for method in method_closure(methods, 'endGlobal'):
                touched |= self_attrs(method)
            for attr, stmt in built.items():
                if attr not in touched:
                    self.add(
                        'global-unclosed',
                        stmt,
                        f'beginGlobal builds self.{attr} and endGlobal never closes or drops it',
                    )

    # -------------------------------------------------------------------------
    # param-in-global
    # -------------------------------------------------------------------------

    def param_in_global(self) -> None:
        """A param-flagged key read through self.config inside beginGlobal."""
        if not self.params:
            return
        for cls in ast.walk(self.tree):
            if not isinstance(cls, ast.ClassDef):
                continue
            for method in cls.body:
                if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) or method.name != 'beginGlobal':
                    continue

                def is_self_config(expr: ast.AST) -> bool:
                    return (
                        isinstance(expr, ast.Attribute)
                        and expr.attr == 'config'
                        and isinstance(expr.value, ast.Name)
                        and expr.value.id == 'self'
                    )

                # Each read is judged against the names that MAY alias self.config where it
                # runs: branches merge by union, a straight-line rebinding ends the alias.
                found: Dict[int, tuple] = {}

                def scan(expr: ast.AST, aliases: Set[str]) -> None:
                    def is_config(e: ast.AST) -> bool:
                        return is_self_config(e) or (isinstance(e, ast.Name) and e.id in aliases)

                    for sub in ast.walk(expr):
                        key = None
                        if isinstance(sub, ast.Attribute) and is_config(sub.value):
                            key = sub.attr
                        elif isinstance(sub, ast.Subscript) and is_config(sub.value):
                            if isinstance(sub.slice, ast.Constant) and isinstance(sub.slice.value, str):
                                key = sub.slice.value
                        elif (
                            isinstance(sub, ast.Call)
                            and isinstance(sub.func, ast.Attribute)
                            and sub.func.attr == 'get'
                            and is_config(sub.func.value)
                            and sub.args
                            and isinstance(sub.args[0], ast.Constant)
                        ):
                            key = sub.args[0].value
                        if key in self.params:
                            found[id(sub)] = (sub, key)

                alias_flow(method.body, set(), is_self_config, scan)
                for sub, key in sorted(found.values(), key=lambda f: (f[0].lineno, f[0].col_offset)):
                    self.add(
                        'param-in-global',
                        sub,
                        f'"{key}" is a parameter: beginGlobal cannot know a per-call value; '
                        'read it from self.settings in IInstance',
                    )

    # -------------------------------------------------------------------------
    # caller-write
    # -------------------------------------------------------------------------

    def caller_write(self) -> None:
        """Class-level caller / _caller, and any assignment to .caller / ._caller."""
        names = ('caller', '_caller')
        for sub in ast.walk(self.tree):
            if isinstance(sub, ast.ClassDef):
                for stmt in sub.body:
                    if any(isinstance(t, ast.Name) and t.id in names for t in write_targets(stmt)):
                        self.add('caller-write', stmt, f'class-level caller on {sub.name}: the engine binds it')
            for t in write_targets(sub):
                if isinstance(sub, ast.Delete):
                    continue
                if isinstance(t, ast.Attribute) and t.attr in names:
                    self.add('caller-write', sub, f'assignment to .{t.attr}: the caller is bound once by the engine')
            if (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Name)
                and sub.func.id == 'setattr'
                and len(sub.args) >= 2
                and isinstance(sub.args[1], ast.Constant)
                and sub.args[1].value in names
            ):
                self.add('caller-write', sub, 'setattr of the caller: the caller is bound once by the engine')

    # -------------------------------------------------------------------------
    # identity-persist
    # -------------------------------------------------------------------------

    def identity_persist(self) -> None:
        """
        A caller identity that reaches anything a node keeps: a call, a container, an attribute, a return.

        Whose data a node keeps is decided by the SERVER from the binding
        (``self.state`` / ``self.files`` stamp the owner, plan 5.7); an identity
        the node reads off ``self.caller`` keys nothing. Best-effort, per
        function: names assigned from an identity field are followed in
        statement order (a reassignment to anything else clears them); logging
        and converting calls and calls on ``self.state`` / ``self.files`` are
        not sinks.
        """
        for func in functions(self.tree):
            taint_of = identity_taint(func)
            for sub in own_nodes(func):
                tainted = taint_of.get(id(sub), frozenset())
                if isinstance(sub, ast.Call) and not is_identity_safe_call(sub):
                    values = list(sub.args) + [k.value for k in sub.keywords]
                    if any(reads_identity(v, tainted) for v in values):
                        self.add(
                            'identity-persist',
                            sub,
                            f'caller identity passed to {call_name(sub) or "a call"}(): '
                            'keep per-owner data in self.state / self.files, which the server keys by owner',
                        )
                elif isinstance(sub, ast.Return) and sub.value is not None and reads_identity(sub.value, tainted):
                    self.add(
                        'identity-persist',
                        sub,
                        f'caller identity returned from {getattr(func, "name", "a lambda")}(): '
                        'a key built from self.caller is a key the node chose; use self.state / self.files',
                    )
                for target in write_targets(sub):
                    value = assigned_value(sub)
                    if isinstance(target, ast.Subscript) and (
                        reads_identity(target.slice, tainted) or (value is not None and reads_identity(value, tainted))
                    ):
                        self.add('identity-persist', sub, 'caller identity stored in a container: use self.state')
                    elif isinstance(target, ast.Attribute) and value is not None and reads_identity(value, tainted):
                        self.add(
                            'identity-persist',
                            sub,
                            f'caller identity stored on .{target.attr}: use self.state / self.files',
                        )

    # -------------------------------------------------------------------------
    # introspection
    # -------------------------------------------------------------------------

    def introspection(self) -> None:
        """gc, inspect.stack and sys.modules reaching another package."""

        def is_sys_modules(expr: ast.AST) -> bool:
            return (
                isinstance(expr, ast.Attribute)
                and expr.attr == 'modules'
                and isinstance(expr.value, ast.Name)
                and expr.value.id == 'sys'
            )

        def is_own_name(expr: Optional[ast.AST]) -> bool:
            return isinstance(expr, ast.Name) and expr.id == '__name__'

        # Step 1: sys.modules[__name__] and sys.modules.get(__name__) look up this module itself.
        own: Set[int] = set()
        for sub in ast.walk(self.tree):
            if isinstance(sub, ast.Subscript) and is_sys_modules(sub.value) and is_own_name(sub.slice):
                own.add(id(sub.value))
            elif (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Attribute)
                and sub.func.attr == 'get'
                and is_sys_modules(sub.func.value)
                and sub.args
                and is_own_name(sub.args[0])
            ):
                own.add(id(sub.func.value))

        # Step 2: everything else.
        for sub in ast.walk(self.tree):
            if isinstance(sub, ast.Import) and any(a.name == 'gc' for a in sub.names):
                self.add('introspection', sub, 'gc in node code: a node never walks other objects')
            elif isinstance(sub, ast.ImportFrom) and sub.module in ('gc',) and not sub.level:
                self.add('introspection', sub, 'gc in node code: a node never walks other objects')
            elif isinstance(sub, ast.ImportFrom) and sub.module == 'inspect' and not sub.level:
                if any(a.name == 'stack' for a in sub.names):
                    self.add('introspection', sub, 'inspect.stack in node code: a node never reads other frames')
            elif (
                isinstance(sub, ast.Attribute)
                and sub.attr == 'stack'
                and isinstance(sub.value, ast.Name)
                and sub.value.id == 'inspect'
            ):
                self.add('introspection', sub, 'inspect.stack in node code: a node never reads other frames')
            elif is_sys_modules(sub) and id(sub) not in own:
                self.add('introspection', sub, 'sys.modules in node code: a node never reaches another package')

    # -------------------------------------------------------------------------
    # glb-pipetype
    # -------------------------------------------------------------------------

    def glb_pipetype(self) -> None:
        """Any .glb or .pipeType read; a plain write or delete reads nothing, an augmented one does."""
        augmented = {id(sub.target) for sub in ast.walk(self.tree) if isinstance(sub, ast.AugAssign)}
        for sub in ast.walk(self.tree):
            if (
                isinstance(sub, ast.Attribute)
                and sub.attr in ('glb', 'pipeType')
                and (isinstance(sub.ctx, ast.Load) or id(sub) in augmented)
            ):
                self.add(
                    'glb-pipetype',
                    sub,
                    f'.{sub.attr} read: the node identity is self.config.node (id, name, provider, physicalType)',
                )

    # -------------------------------------------------------------------------
    # state-key
    # -------------------------------------------------------------------------

    def state_key(self) -> None:
        """A state key named statically that does not start with one of the node's providers and a dot."""
        # Step 1: nothing to check against for a node that declares no provider
        if not self.providers:
            return
        prefixes = sorted(f'{provider}.' for provider in self.providers)
        constants = module_strings(self.tree)

        # Step 2: each scope with the module constants its names still reach: a name the
        # function (or an enclosing one) binds, a parameter among them, is its own value,
        # known only at run time, so it is never read as the module's constant
        scopes = [(self.tree, frozenset())] + list(function_scopes(self.tree))
        for scope, bound in scopes:
            visible = {name: text for name, text in constants.items() if name not in bound}
            inner = comprehension_bound(scope)

            # Step 3: every call of a key method on the state door, scoped or not, and the key it names
            for call in own_nodes(scope):
                if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
                    continue
                if call.func.attr not in STATE_KEY_METHODS or not is_state_door(call.func.value):
                    continue
                key = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == 'key'), None)
                # A comprehension's own target of a constant's spelling is its own value, known only at run time
                local = inner.get(id(call))
                names = {name: text for name, text in visible.items() if name not in local} if local else visible
                text, whole = static_text(key, names)

                # Step 4: a known start that opens with a provider and a dot passes; so does a key
                # whose known start a provider's prefix can still follow (an unknown key's start is
                # empty). A key known whole is checked as it stands, the empty key included
                if any(text.startswith(prefix) for prefix in prefixes):
                    continue
                if not whole and any(prefix.startswith(text) for prefix in prefixes):
                    continue
                shown = text if whole else f'{text}...'
                self.add(
                    'state-key',
                    call,
                    f'state key "{shown}" does not start with this node\'s provider ({" or ".join(prefixes)}): '
                    'every node of a scope shares one pool of keys, so a key is named <provider>.<key>',
                )

    # -------------------------------------------------------------------------
    # closing-hook
    # -------------------------------------------------------------------------

    def closing_hook(self) -> None:
        """A node instance class that defines ``closing``: the flush hook is named ``flush``."""
        for cls in ast.walk(self.tree):
            # Step 1: only a node's instance class carries the hook
            if not isinstance(cls, ast.ClassDef) or not is_instance_class(cls):
                continue

            # Step 2: a method named closing in its own body is the hook under its older name
            for method in cls.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name == 'closing':
                    self.add(
                        'closing-hook',
                        method,
                        f'{cls.name}.closing: name the hook flush; it may run more than once per object '
                        'and releases nothing, which close does',
                    )

    # -------------------------------------------------------------------------
    # flush-release
    # -------------------------------------------------------------------------

    def flush_release(self) -> None:
        """A release in a node's ``flush``, or in a method it calls through ``self.<m>()``, unless its line's comment says why."""
        comments: Optional[Dict[int, str]] = None
        for cls in ast.walk(self.tree):
            # Step 1: a node instance class that defines flush
            if not isinstance(cls, ast.ClassDef) or not is_instance_class(cls):
                continue
            methods = {m.name: m for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
            if 'flush' not in methods:
                continue

            # Step 2: every release flush runs, in its own body or in a method it reaches
            for method in method_closure(methods, 'flush'):
                for sub in reached_nodes(method):
                    what = released(sub)
                    if what is None:
                        continue

                    # Step 3: a release whose line ends in a comment carrying the marker and a reason after
                    # it is exempt; the marker in a string, or with no reason, exempts nothing
                    if comments is None:
                        comments = line_comments(self.path)
                    if comments.get(sub.lineno, '').partition(FLUSH_RELEASE_OK)[2].strip():
                        continue
                    where = 'flush' if method.name == 'flush' else f'{method.name}, which flush calls'
                    self.add(
                        'flush-release',
                        sub,
                        f'{what} in {where}: flush may run more than once per object and releases nothing; '
                        'release in close, which always runs',
                    )

    # -------------------------------------------------------------------------
    # close-unguarded
    # -------------------------------------------------------------------------

    def close_unguarded(self) -> None:
        """A release call in a node's ``close`` that no ``try``/``except`` guards."""
        for cls in ast.walk(self.tree):
            # Step 1: a node instance class that defines close
            if not isinstance(cls, ast.ClassDef) or not is_instance_class(cls):
                continue
            methods = {m.name: m for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
            if 'close' not in methods:
                continue

            # Step 2: each release close runs outside a guard, in its body or in a method it reaches; a bare
            # name the module imports (or the handler's own method does) may be a library's own exception
            # (guards_releases); an import in an unrelated function binds nothing the handler sees
            imported = imported_names(self.tree)
            for sub, what, owner in unguarded_releases(methods['close'], methods, imported):
                where = 'close' if owner == 'close' else f'{owner}, which close calls'
                self.add(
                    'close-unguarded',
                    sub,
                    f'{what} in {where} is outside try/except: a close that raises skips its own releases '
                    "after the raise and fails the object's close; guard each release and log its failure",
                )

    # -------------------------------------------------------------------------
    # model-load
    # -------------------------------------------------------------------------

    def model_load(self) -> None:
        """An import of a model library or tensor runtime, or a ``from_pretrained`` not on an ai.common.models facade."""
        # Step 1: every name the file binds to importlib.import_module, in any scope: a call through one
        # imports by name as surely as import_module itself
        importers: Set[str] = {
            alias.asname or alias.name
            for sub in ast.walk(self.tree)
            if isinstance(sub, ast.ImportFrom) and not sub.level and sub.module == 'importlib'
            for alias in sub.names
            if alias.name == 'import_module'
        }

        # Step 2: what a name stands for at a call: the import of the innermost function around it (or of the
        # module) that binds it; an import in another function binds nothing there
        parents = {child: parent for parent in ast.walk(self.tree) for child in ast.iter_child_nodes(parent)}
        bound: Dict[ast.AST, Dict[str, str]] = {}

        def visible(node: ast.AST, name: str) -> str:
            scope = parents.get(node)
            while scope is not None:
                if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
                    if scope not in bound:
                        bound[scope] = facade_bindings(scope)
                    if name in bound[scope]:
                        return bound[scope][name]
                scope = parents.get(scope)
            return 'none'

        for sub in ast.walk(self.tree):
            # Step 3: a model library imported by statement, or by name through importlib / __import__
            roots: List[str] = []
            if isinstance(sub, ast.Import):
                roots = [alias.name.split('.')[0] for alias in sub.names]
            elif isinstance(sub, ast.ImportFrom) and not sub.level and sub.module:
                roots = [sub.module.split('.')[0]]
            elif isinstance(sub, ast.Call) and _imports_by_name(sub.func, importers) and sub.args:
                first = sub.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    roots = [first.value.split('.')[0]]
            for root in roots:
                if root in MODEL_LIBRARIES:
                    self.add(
                        'model-load',
                        sub,
                        f'{root} is imported in node code: a model loads only through ai.common.models, which keeps '
                        'one copy per process and runs it on the model server when one is configured',
                    )

            # Step 4: from_pretrained on anything but an ai.common.models facade, as the binding visible at
            # the call names it: a facade imported by name, or one reached through the module
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == 'from_pretrained':
                chain = _dotted(sub.func.value)
                kind = visible(sub, chain.split('.')[0]) if chain else 'none'
                facade = kind in ('facade', 'facade-module') or (
                    kind == 'ai-package' and chain.startswith('ai.common.models.')
                )
                if not facade:
                    self.add(
                        'model-load',
                        sub,
                        'from_pretrained in node code loads a model directly: load it through an ai.common.models '
                        'facade',
                    )

    # -------------------------------------------------------------------------
    # other-node-import
    # -------------------------------------------------------------------------

    def other_node_import(self) -> None:
        """An import of another node's code: ``nodes.<other>``, or a relative import out of the node's package."""
        # Step 1: the node's own package, and how deep this file sits in it
        parts = self.rel.split('/')
        own, depth = parts[0], len(parts) - 1

        for sub in ast.walk(self.tree):
            # Step 2: an absolute import of a node other than this one (nodes.core is the nodes' shared library)
            names: List[str] = []
            if isinstance(sub, ast.Import):
                names = [alias.name for alias in sub.names]
            elif isinstance(sub, ast.ImportFrom) and not sub.level and sub.module == 'nodes':
                # `from nodes import <node>` names the node in what it imports
                names = [f'nodes.{alias.name}' for alias in sub.names]
            elif isinstance(sub, ast.ImportFrom) and not sub.level and sub.module:
                names = [sub.module]
            for name in names:
                segments = name.split('.')
                if segments[0] == 'nodes' and len(segments) > 1 and segments[1] not in (own, 'core'):
                    self.add(
                        'other-node-import',
                        sub,
                        f"{name} is another node's code: code two nodes share lives in nodes.core or ai.common",
                    )

            # Step 3: a relative import that climbs out of the node's package
            if isinstance(sub, ast.ImportFrom) and sub.level > depth:
                self.add(
                    'other-node-import',
                    sub,
                    "a relative import out of the node's package reaches another node's code: code two nodes "
                    'share lives in nodes.core or ai.common',
                )

    # -------------------------------------------------------------------------
    # instance-shared
    # -------------------------------------------------------------------------

    def instance_shared(self) -> None:
        """
        An instance class keeping itself, its pipe or a closure over either where another binding can reach it.

        One IGlobal serves every binding of a caller and one IEndpoint every caller, and a module global or a class
        attribute every binding in the process: an instance kept there is one another binding's code can read. So a
        method of an instance class may not store ``self``, ``self.instance`` (its pipe), a bound method of its own
        or a lambda or nested function that uses ``self``, by assignment, augmented assignment, ``setattr`` or a
        container's mutating method, into ``self.IGlobal``, ``self.IEndpoint``, ``type(self)`` / ``self.__class__``
        / the class by name, or a name the file binds at module level or imports (a registry in another file of the
        node, reached by its imported name). Passing ``self`` as a call's argument is not a store and passes.

        Not seen: a store made by a function the instance calls (``register(self)``, a helper of the node's own
        that keeps its argument), a holder reached through a local alias (``g = self.IGlobal; g.me = self``) or
        returned by a call, and a closure that reaches ``self`` through another name.
        """
        # Step 1: the names the file binds at module level or imports: each is shared by every binding
        module: Set[str] = set(file_imports(self.tree))
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                module.update(alias.asname or alias.name.split('.')[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                module.update(alias.asname or alias.name for alias in node.names if alias.name != '*')
        for stmt in self.tree.body:
            if isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                for target in stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]:
                    module.update(assigned_names(target))

        for cls in ast.walk(self.tree):
            if not (isinstance(cls, ast.ClassDef) and is_instance_class(cls)):
                continue
            methods = {m.name for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
            for method in cls.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self._instance_shared_in(cls, method, methods, module)

    def _instance_shared_in(self, cls: ast.ClassDef, method: ast.AST, methods: Set[str], module: Set[str]) -> None:
        """instance_shared for one method of an instance class."""

        def uses_self(node: ast.AST) -> bool:
            return any(isinstance(sub, ast.Name) and sub.id == 'self' for sub in ast.walk(node))

        # Step 1: what the method binds itself (a local of a module name's spelling is not the module's), what it
        # declares global, and its nested functions that use self. Only the method's own scope counts: a name a
        # nested function (or lambda, or class) binds is that scope's local, never the method's, so a nested
        # `BINDINGS = []` does not hide the method's own BINDINGS.append(self) on the shared registry
        def own_scope(node: ast.AST):
            # An explicit stack, never one frame per level: a method holding an expression nested past the
            # recursion limit (a long chained sum) is read like any other. Each entry says whether its node is
            # judged by the scope rule: a definition header's part is yielded as it stands and only its children
            # are judged, as for the method itself. A function's own scope starts at its body: its header
            # (decorators, default values) runs in the scope it is written in, which yields it as a header part
            body = getattr(node, 'body', None)
            start = body if isinstance(body, list) else [body] if isinstance(body, ast.AST) else []
            todo = [(child, True) for child in start]
            while todo:
                child, judged = todo.pop()
                yield child
                if judged and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    # Its header runs here: decorators, default values (a walrus in one binds here)
                    header = [*getattr(child, 'decorator_list', []), *child.args.defaults]
                    header += [d for d in child.args.kw_defaults if d is not None]
                    todo.extend((part, False) for part in header)
                elif judged and isinstance(child, ast.ClassDef):
                    parts = [*child.decorator_list, *child.bases, *(k.value for k in child.keywords)]
                    todo.extend((part, False) for part in parts)
                else:
                    todo.extend((sub, True) for sub in ast.iter_child_nodes(child))

        def bindings(scope: ast.AST) -> Tuple[List[ast.AST], Set[str], Set[str]]:
            """A function's own nodes, the names it declares global, and the names it binds itself."""
            nodes = list(own_scope(scope))
            declared = {name for sub in nodes if isinstance(sub, ast.Global) for name in sub.names}
            # A nonlocal name is the enclosing function's, so it is looked up there, never bound here
            outer = {name for sub in nodes if isinstance(sub, ast.Nonlocal) for name in sub.names}
            # Its declared parameters only: a lambda written in one of its default values has parameters of its own
            params = scope.args
            local = {
                a.arg for a in [*params.posonlyargs, *params.args, *params.kwonlyargs, params.vararg, params.kwarg] if a
            }
            # A comprehension's `for` target binds only inside the comprehension, never in the function around it
            in_comprehension = comprehension_targets(scope)
            for sub in nodes:
                if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store) and sub.id not in declared | outer:
                    if id(sub) not in in_comprehension:
                        local.add(sub.id)
                elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    local.add(sub.name)
            return nodes, declared, local

        mine, declared, local = bindings(method)
        closures = {
            sub.name for sub in mine if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and uses_self(sub)
        }

        # Each function (and lambda) under the method, with what it binds and the function it sits in, and for
        # every node the function whose own scope holds it. A store in a nested function is resolved with that
        # function's bindings first, then each enclosing one's, out to the method: its own `BINDINGS = []` makes
        # its BINDINGS.append(self) a local store, and its own `global BINDINGS` makes it the module's whatever
        # the method binds. A header (decorator, default) belongs to the function it is written in, which is
        # walked first, so the first owner recorded stands. A node in a nested class's body has no owner here
        # and is read with the method's bindings
        scopes: Dict[int, Tuple[Set[str], Set[str], Optional[ast.AST]]] = {}
        owner: Dict[int, ast.AST] = {}
        todo: List[Tuple[ast.AST, Optional[ast.AST]]] = [(method, None)]
        # Each scope is processed once: a definition listed by more than one walk is not read again
        queued: Set[int] = {id(method)}
        in_comprehension: Dict[int, Set[str]] = {}
        while todo:
            scope, enclosing = todo.pop()
            nodes, names_declared, names_local = (mine, declared, local) if scope is method else bindings(scope)
            scopes[id(scope)] = (names_declared, names_local, enclosing)
            for sub in nodes:
                owner.setdefault(id(sub), scope)
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and id(sub) not in queued:
                    queued.add(id(sub))
                    todo.append((sub, scope))
            # The names a comprehension's for clauses bind, for every node that comprehension runs in its own scope:
            # there a name of that spelling is the comprehension's, never the module's
            for node_id, names in comprehension_bound(scope).items():
                in_comprehension.setdefault(node_id, set()).update(names)

        def declared_at(node: ast.AST) -> Set[str]:
            """The names the function whose own scope holds ``node`` declares global."""
            return scopes[id(owner.get(id(node), method))][0]

        def module_name_at(name: str, node: ast.AST) -> bool:
            """Whether ``name`` read at ``node`` is the module's: no comprehension or function around it binds it."""
            if name in in_comprehension.get(id(node), ()):
                return False
            scope: Optional[ast.AST] = owner.get(id(node), method)
            while scope is not None:
                names_declared, names_local, scope_enclosing = scopes[id(scope)]
                if name in names_declared:
                    return True
                if name in names_local:
                    return False
                scope = scope_enclosing
            return True

        def holds_self(value: Optional[ast.AST]) -> Optional[str]:
            """What of the instance a stored value carries, or None."""
            if isinstance(value, ast.Name):
                if value.id == 'self':
                    return 'itself'
                return 'a closure over self' if value.id in closures else None
            if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id == 'self':
                if value.attr == 'instance':
                    return 'its pipe (self.instance)'
                return f'a bound method (self.{value.attr})' if value.attr in methods else None
            if isinstance(value, ast.Lambda):
                return 'a closure over self' if uses_self(value) else None
            if isinstance(value, ast.Starred):
                return holds_self(value.value)
            if isinstance(value, (ast.Tuple, ast.List, ast.Set)):
                return next((found for found in map(holds_self, value.elts) if found), None)
            if isinstance(value, ast.Dict):
                return next((found for found in map(holds_self, value.values) if found), None)
            if isinstance(value, ast.Call) and call_name(value) == 'partial':
                carried = [*value.args, *(k.value for k in value.keywords)]
                return next((found for found in map(holds_self, carried) if found), None)
            return None

        def shared(holder: ast.AST) -> Optional[str]:
            """The shared object an expression is, or reaches into, or None."""
            chain: List[str] = []
            root = holder
            while isinstance(root, (ast.Attribute, ast.Subscript)):
                if isinstance(root, ast.Attribute):
                    chain.append(root.attr)
                root = root.value
            chain.reverse()
            if isinstance(root, ast.Name):
                if root.id == 'self':
                    return f'self.{chain[0]}' if chain and chain[0] in ('IGlobal', 'IEndpoint', '__class__') else None
                if root.id == cls.name:
                    return f'the class {cls.name}'
                if root.id in module and module_name_at(root.id, root):
                    return f'the module name {root.id}'
            if isinstance(root, ast.Call) and call_name(root) == 'type' and root.args and uses_self(root.args[0]):
                return 'type(self)'
            return None

        def report(node: ast.AST, carried: str, where: str) -> None:
            self.add(
                'instance-shared',
                node,
                f'an instance keeps {carried} on {where}: another binding can reach it there; what belongs to '
                'one binding stays on the instance',
            )

        # Step 2: every store of an instance value into a shared holder
        for sub in ast.walk(method):
            if isinstance(sub, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                # Each target with the value it receives: an unpacking of a literal of the same length pairs them
                # (self.IGlobal.current, count = self, 0), so only the target that receives an instance value is it
                pairs = []
                for whole in sub.targets if isinstance(sub, ast.Assign) else [sub.target]:
                    unpacked = (
                        isinstance(whole, (ast.Tuple, ast.List))
                        and isinstance(sub.value, (ast.Tuple, ast.List))
                        and len(whole.elts) == len(sub.value.elts)
                        and not any(isinstance(part, ast.Starred) for part in (*whole.elts, *sub.value.elts))
                    )
                    pairs.extend(zip(whole.elts, sub.value.elts) if unpacked else [(whole, sub.value)])
                for target, value in pairs:
                    carried = holds_self(value)
                    if not carried:
                        continue
                    if isinstance(target, ast.Name):
                        where = f'the module global {target.id}' if target.id in declared_at(target) else None
                    elif isinstance(target, (ast.Attribute, ast.Subscript)):
                        where = shared(target.value)
                    else:
                        where = None
                    if where:
                        report(sub, carried, where)
            elif isinstance(sub, ast.Call):
                if isinstance(sub.func, ast.Name) and sub.func.id == 'setattr' and len(sub.args) >= 3:
                    holder, values = sub.args[0], [sub.args[2]]
                elif isinstance(sub.func, ast.Attribute) and sub.func.attr in STORERS:
                    holder, values = sub.func.value, [*sub.args, *(k.value for k in sub.keywords)]
                else:
                    continue
                where = shared(holder)
                carried = next((found for found in map(holds_self, values) if found), None)
                if where and carried:
                    report(sub, carried, where)

    # -------------------------------------------------------------------------
    # unsupported-construct
    # -------------------------------------------------------------------------

    def unsupported_construct(self) -> None:
        """A construct the rules do not follow, refused instead of modelled: a match, an except*, a definition in close."""
        # Step 1: a match or a try with except* anywhere: the rules that follow statements in order skip
        # both, so each is refused where it stands
        for sub in ast.walk(self.tree):
            instead = UNSUPPORTED_STATEMENTS.get(type(sub).__name__)
            if instead is not None:
                self.add('unsupported-construct', sub, f'the node lint does not follow {instead} here')

        # Step 2: a function, lambda or class defined in an instance class's close, or in a method close
        # calls through self.<m>(): close-unguarded never follows a call of one, so its releases go unseen
        for cls in ast.walk(self.tree):
            if not isinstance(cls, ast.ClassDef) or not is_instance_class(cls):
                continue
            methods = {m.name: m for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
            for method in method_closure(methods, 'close'):
                where = 'close' if method.name == 'close' else f'{method.name}, which close calls'
                for sub in own_nodes(method):
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                        self.add(
                            'unsupported-construct',
                            sub,
                            f'the node lint does not follow a function, lambda or class defined in {where}; '
                            'make it a method of the class',
                        )


# =============================================================================
# Entry points
# =============================================================================


def node_sources(node_dir: Path) -> Iterable[Path]:
    """Yield the node's Python sources (never caches)."""
    for path in sorted(node_dir.rglob('*.py')):
        if '__pycache__' not in path.parts:
            yield path


def lint_node(node_dir: Path, warnings: Optional[List[Finding]] = None) -> List[Finding]:
    """
    Lint every Python source of one node package.

    The findings of a rule that only warns (``WARN_RULES``) are not among those returned; a caller that
    passes ``warnings`` gets them appended there.
    """
    # Step 1: what the node's definitions declare: its param leaves and its providers
    node_dir = Path(node_dir)
    params = param_names(node_dir)
    providers = provider_names(node_dir)

    # Step 2: every source, parsed first so cross-file IGlobal config/credential attributes are visible
    findings: List[Finding] = []
    parsed: List[Tuple[Path, str, ast.Module]] = []
    for path in node_sources(node_dir):
        rel = path.relative_to(node_dir.parent).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        except SyntaxError as e:
            findings.append(Finding('syntax', rel, e.lineno or 0, f'cannot parse: {e.msg}'))
            continue
        except Exception as e:  # noqa: BLE001 - one file, not the run; see below
            # Not only SyntaxError: an undecodable byte, a file that went away between the listing
            # and the read, a parser that gives up on deeply nested source.
            findings.append(Finding('unreadable', rel, 0, f'lint could not read this file: {type(e).__name__}'))
            continue
        parsed.append((path, rel, tree))

    iglobal_methods: List[Tuple[str, List[Tuple[Optional[int], List[ast.AST], Set[str], Set[str]]]]] = []
    for _path, rel, tree in parsed:
        try:
            iglobal_methods.extend(_collect_iglobal_methods(tree))
        except Exception as e:  # noqa: BLE001 - one file must not take every other folder down
            findings.append(Finding('unreadable', rel, 0, f'lint could not read this file: {type(e).__name__}'))
    ig_cfg_attrs, ig_crd_attrs = _solve_iglobal_tainted_attrs(iglobal_methods)
    ig_memo: Set[str] = set()
    for _path, rel, tree in parsed:
        try:
            ig_memo |= iglobal_memo_methods((tree,))
        except Exception:  # noqa: BLE001 - one file must not take every other folder down
            # The same file's own lint (module_cache) meets the same failure and reports it, once
            continue
    for path, rel, tree in parsed:
        lint = FileLint(
            path,
            rel,
            tree,
            params,
            providers,
            iglobal_config_attrs=ig_cfg_attrs,
            iglobal_cred_attrs=ig_crd_attrs,
            iglobal_memo_methods=ig_memo,
        )
        try:
            findings.extend(lint.run())
            if warnings is not None:
                warnings.extend(sorted(lint.warnings, key=lambda f: (f.line, f.rule)))
        except Exception as e:  # noqa: BLE001 - one file must not take every other folder down
            # A rule that raises is this file's finding, and the run carries on. A lint that dies
            # on one file loses every other file's findings, which is the one failure a lint must
            # not have: a chain of several hundred elifs raises RecursionError out of a rule that
            # has nothing to do with it, and took the whole run with it.
            #
            # What the rules found BEFORE the failure is kept: those findings are as true as they
            # were, and dropping them would let one rule's accident hide the other rules' work on
            # the same file. Nothing is hidden either way -- the finding names the exception's
            # type, and a run with any finding exits non-zero, so a mistake in a rule still fails
            # a gate rather than going quiet.
            findings.extend(lint.findings)
            findings.append(Finding('unreadable', rel, 0, f'lint could not read this file: {type(e).__name__}'))
    return findings


def node_dirs(root: Path) -> List[Path]:
    """Every node package under ``root``: a directory carrying Python sources."""
    return sorted(p for p in Path(root).iterdir() if p.is_dir() and p.name != '__pycache__' and any(node_sources(p)))


def main() -> None:
    """Lint the named node directories (or ``--all <root>``); exit 1 on any finding."""
    args = sys.argv[1:]
    if not args or (args[0] == '--all' and len(args) != 2):
        print(__doc__)
        sys.exit(2)
    roots = args[1:] if args[0] == '--all' else args
    missing = [a for a in roots if not Path(a).is_dir()]
    if missing:
        print(f'not a directory: {", ".join(missing)}', file=sys.stderr)
        sys.exit(2)
    dirs = node_dirs(Path(args[1])) if args[0] == '--all' else [Path(a) for a in args]

    total = warned = 0
    for d in dirs:
        warnings: List[Finding] = []
        findings = lint_node(d, warnings)
        total += len(findings)
        warned += len(warnings)
        for f in findings:
            print(f)
        # A rule that only warns is shown and not counted: the run's exit says the rest
        for f in warnings:
            print(f'warning: {f}')
    print(f'\n{len(dirs)} node(s), {total} finding(s), {warned} warning(s)')
    sys.exit(1 if total else 0)


if __name__ == '__main__':
    main()
