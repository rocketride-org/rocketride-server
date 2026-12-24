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
The node-code lint (plan 4.3): red on each rule's fixture, green on every catalog node.

Each fixture is a minimal node package written to ``tmp_path``; the lint parses
it and never imports it.
"""

import importlib.util
import ast
import json
import sys
import textwrap
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / 'scripts' / 'lint-node-code.py'
SPEC = importlib.util.spec_from_file_location('lint_node_code', SCRIPT)
LINT = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(LINT)

NODES_ROOT = Path(__file__).parents[1] / 'nodes' / 'src' / 'nodes'


# =============================================================================
# Helpers
# =============================================================================


def write_node(tmp_path: Path, sources: dict, services: dict | None = None) -> Path:
    """Write a fixture node package: ``{file name: source}`` plus a services.json."""
    node = tmp_path / 'fixture_node'
    node.mkdir()
    (node / '__init__.py').write_text('', encoding='utf-8')
    for name, source in sources.items():
        (node / name).write_text(textwrap.dedent(source), encoding='utf-8')
    (node / 'services.json').write_text(
        json.dumps(services or {'title': 'Fixture', 'protocol': 'fixture://', 'properties': []}), encoding='utf-8'
    )
    return node


#: For an http-client test whose fixture writes ``trust_env=False`` by hand: http-client must still read that
#: form, and outbound-client, which refuses it in node code, is pinned by its own tests.
OUTBOUND_CLIENT = ('outbound-client',)


def rules(node: Path, leaving_out: tuple = ()) -> list:
    """Return the rule ids the lint reports for a node, in order, without the rules in ``leaving_out``.

    Enough for a one-file fixture, where the rule is the whole claim. A fixture with several files
    should use :func:`findings` instead: a list of rule ids says nothing about WHICH file reported,
    so two mistakes that cancel out -- one file silent, another reporting twice -- read as a pass.
    """
    return [f.rule for f in LINT.lint_node(node) if f.rule not in leaving_out]


def findings(node: Path, lines: bool = True, leaving_out: tuple = ()) -> list:
    """Return one string per finding, sorted, so a multi-file fixture is pinned to its files.

    A list of rule ids cannot say WHICH file reported, so two mistakes that cancel out -- one file
    silent, another reporting twice -- read as a pass. These say the file, which is the half that
    catches that, and the line, which says where.

    ``lines=False`` drops the line for a fixture whose point is which file reports rather than
    where in it: the file is what the rule is about, and a line is one more thing to keep correct
    when the fixture above it is edited. The rules in ``leaving_out`` are not returned.
    """
    return sorted(
        f'{Path(f.path).name}:{f.line} [{f.rule}]' if lines else f'{Path(f.path).name} [{f.rule}]'
        for f in LINT.lint_node(node)
        if f.rule not in leaving_out
    )


#: A memoised function for the fixtures that need one; a credential reaching it is a finding.
_MEMOISED = """
import functools


@functools.cache
def compiled(value):
    return value
"""


def test_a_file_the_reader_refuses_is_one_finding_and_the_others_keep_theirs(tmp_path):
    """A byte no decoder accepts is this file's finding, and the other files keep their own.

    The second file holds a real finding on purpose: a node where nothing else reports would not
    show that the others are still read, which is the half of this that matters.
    """
    node = write_node(
        tmp_path,
        {
            'fine.py': "def ok(creds):\n    return creds.fields['pat']\n",
            'holds_one.py': _MEMOISED + "\n\ndef label(creds):\n    return compiled(creds.fields['pat'])\n",
        },
    )
    (node / 'broken.py').write_bytes(b"x = '\xff\xfe not valid utf-8'\n")
    assert sorted(f'{Path(f.path).name}: {f.rule}' for f in LINT.lint_node(node)) == [
        'broken.py: unreadable',
        'holds_one.py: module-cache',
    ]


def test_a_rule_that_gives_up_does_not_take_the_run_with_it(tmp_path):
    """A file the interpreter cannot walk is named, and nothing else loses its findings.

    A chain of several hundred ``elif``s raises ``RecursionError`` out of a rule that has nothing
    to do with it. That ended the whole run, so one file's accident read as every other file being
    clean -- here the credential in ``other.py`` would have gone unreported. The file that cannot
    be read is named as a finding of its own, the run carries on, and that file keeps what the
    rules which ran before the failure had already found: it holds a credential either way, and a
    rule giving up is not a reason to stop saying so.
    """
    chain = ['def label(creds, n):', "    key = creds.fields['pat']", '    answer = compiled(key)']
    chain += ['    if n == 0:', '        pass']
    chain += [line for i in range(1, 900) for line in (f'    elif n == {i}:', '        pass')]
    chain += ['    return answer']
    node = write_node(
        tmp_path,
        {
            'deep.py': _MEMOISED + '\n' + '\n'.join(chain) + '\n',
            'other.py': _MEMOISED + "\n\ndef other(creds):\n    key = creds.fields['pat']\n    return compiled(key)\n",
        },
    )
    # deep.py twice: the credential it really does hold, and the note that it could not be finished
    assert sorted(f'{Path(f.path).name}: {f.rule}' for f in LINT.lint_node(node)) == [
        'deep.py: module-cache',
        'deep.py: unreadable',
        'other.py: module-cache',
    ]


# =============================================================================
# The plan's two named fixtures
# =============================================================================


def test_a_host_keyed_module_cache_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from rocketlib import IGlobalBase

                _CLIENTS = {}

                class IGlobal(IGlobalBase):
                    def beginGlobal(self):
                        host = self.config.host
                        if host not in _CLIENTS:
                            _CLIENTS[host] = object()
                        self.client = _CLIENTS[host]

                    def endGlobal(self):
                        self.client = None
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_glb_read_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from rocketlib import IGlobalBase

                class IGlobal(IGlobalBase):
                    def beginGlobal(self):
                        self.provider = self.glb.logicalType
            """
        },
    )
    assert rules(node) == ['glb-pipetype']


# =============================================================================
# One fixture per remaining rule
# =============================================================================


def test_a_pipetype_read_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def describe(self):
                        return self.instance.pipeType['id']
            """
        },
    )
    assert rules(node) == ['glb-pipetype']


def test_a_global_rebound_from_config_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                _CLIENT = None

                class IGlobal:
                    def beginGlobal(self):
                        global _CLIENT
                        _CLIENT = make_client(self.config.host)
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_an_lru_cache_keyed_from_config_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from functools import lru_cache

                @lru_cache(maxsize=8)
                def _client(host):
                    return object()

                class IGlobal:
                    def beginGlobal(self):
                        cfg = self.config
                        self.handle = _client(cfg.host)

                    def endGlobal(self):
                        self.handle = None
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_bag_write_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'chat.py': """
                class Chat:
                    def __init__(self, bag):
                        bag['chat'] = self
            """
        },
    )
    assert rules(node) == ['bag-write']


def test_a_bag_delete_and_update_are_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def endGlobal(self):
                        del self.IEndpoint.endpoint.bag['x']
                        self.IEndpoint.endpoint.bag.update(y=1)
            """
        },
    )
    assert rules(node) == ['bag-write', 'bag-write']


def test_a_class_level_mutable_on_iinstance_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    rows = []
                    seen: dict = {}
                    name: str = ''
            """
        },
    )
    assert rules(node) == ['class-mutable', 'class-mutable']


def test_print_and_logging_are_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'helper.py': """
                import logging

                def report(x):
                    print(x)
            """
        },
    )
    assert rules(node) == ['print-logging', 'print-logging']


def test_a_schemas_own_fields_are_not_a_credential(tmp_path):
    """A tuple of column names read off a schema is nobody's secret, and the lint says nothing."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import functools

                SCHEMA = type('S', (), {'fields': ('id', 'name')})

                @functools.lru_cache(maxsize=8)
                def compiled(fields):
                    return fields

                def columns():
                    return compiled(SCHEMA.fields)
            """
        },
    )
    assert rules(node) == []


def test_a_memoised_function_keyed_by_a_credential_is_refused(tmp_path):
    """A cache in module scope keyed by the caller's own secret: shared by every control, and kept."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import functools

                @functools.lru_cache(maxsize=32)
                def compiled(secrets):
                    return secrets

                def redact(creds):
                    return compiled(frozenset(creds.fields['apikey']))
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_memoised_function_keyed_by_a_token_a_name_holds_is_refused(tmp_path):
    """The taint follows the name a node keeps a credential under, as the config rule's does."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import functools

                @functools.cache
                def signer(token):
                    return token

                def sign(creds):
                    material = creds.fields['pat']
                    return signer(material)
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_per_caller_store_for_the_same_patterns_is_not_refused(tmp_path):
    """The fix the rule asks for: the store belongs to one control and goes when it ends."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                class Redactor:
                    def __init__(self):
                        self._patterns = {}

                    def pattern(self, secrets):
                        found = self._patterns.get(secrets)
                        if found is None:
                            found = self._patterns[secrets] = frozenset(secrets)
                        return found

                def redact(creds, redactor):
                    return redactor.pattern(frozenset(creds.fields['apikey']))
            """
        },
    )
    assert rules(node) == []


def test_an_httpx_client_without_trust_env_is_refused(tmp_path):
    """Left to itself an httpx client follows HTTP_PROXY and takes its roots from SSL_CERT_FILE."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key):
                    return httpx.Client(headers={'authorization': key}, cookies=no_cookies())
            """
        },
    )
    assert rules(node) == ['http-client']


def test_an_httpx_client_without_a_refusing_cookie_store_is_refused(tmp_path):
    """A client one caller shares would send a cookie the provider set with every later request."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                def build(key):
                    return httpx.Client(trust_env=False, headers={'authorization': key})
            """
        },
    )
    assert rules(node, leaving_out=OUTBOUND_CLIENT) == ['http-client']


def test_an_empty_cookie_dictionary_is_not_a_store_that_refuses(tmp_path):
    """``cookies={}`` builds httpx's own store, which keeps everything a provider sets."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                def build():
                    return httpx.Client(trust_env=False, cookies={})
            """
        },
    )
    assert rules(node, leaving_out=OUTBOUND_CLIENT) == ['http-client']


def test_every_kind_of_client_a_node_builds_is_read(tmp_path):
    """httpx, httpx2 and the SDKs' wrappers: each takes both arguments, so each is checked."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx
                import httpx2
                from openai import DefaultAsyncHttpxClient, DefaultHttpxClient

                def build():
                    return (
                        httpx.AsyncClient(),
                        httpx2.Client(),
                        DefaultHttpxClient(),
                        DefaultAsyncHttpxClient(),
                    )
            """
        },
    )
    # Two findings each: no trust_env and no cookie store
    assert rules(node) == ['http-client'] * 8


def test_a_client_that_is_not_an_http_client_is_left_alone(tmp_path):
    """A ``Client`` from a provider's SDK is a different thing and takes neither argument."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                from google.cloud import storage

                def build(credentials):
                    return storage.Client(project='p', credentials=credentials)
            """
        },
    )
    assert rules(node) == []


def test_a_client_built_with_both_is_not_reported(tmp_path):
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build():
                    return httpx.Client(trust_env=False, cookies=no_cookies(), timeout=30)
            """
        },
    )
    assert rules(node, leaving_out=OUTBOUND_CLIENT) == []


def test_a_requests_call_with_no_session_is_refused(tmp_path):
    """``requests.request`` builds a session for the one call and throws it away.

    That session reads the environment and takes the default cookie policy, and there is nowhere
    to set either rule on it, so the call itself is the finding. Every spelling counts, including
    the verb helpers and a verb imported by name.
    """
    node = write_node(
        tmp_path,
        {
            'direct.py': """
                import requests

                def send(token):
                    return requests.request('GET', 'https://api.example/v1', headers={'authorization': token})
            """,
            'verb.py': """
                import requests

                def fetch():
                    return requests.get('https://api.example/v1')
            """,
            'imported.py': """
                from requests import post

                def send(body):
                    return post('https://api.example/v1', json=body)
            """,
        },
    )
    assert findings(node) == [
        'direct.py:5 [http-client]',
        'imported.py:5 [http-client]',
        'verb.py:5 [http-client]',
    ]


def test_a_call_on_the_nodes_own_object_is_not_a_sessionless_request(tmp_path):
    """``self.get(...)`` and a local ``get`` of the node's own are not the library's."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import requests

                from ai.common.utils import no_cookie_session

                def get(url):
                    return url

                class Client:
                    def __init__(self):
                        self.session = no_cookie_session()

                    def request(self, path):
                        return self.session.request('GET', path)

                    def fetch(self, path):
                        return get(path), self.request(path)
            """
        },
    )
    assert rules(node) == []


def test_the_lower_case_session_factory_is_a_session_too(tmp_path):
    """``requests.session()`` returns the same class ``requests.Session()`` does.

    A rule that read only the capital would be answered by six characters, so both spellings are
    read -- the attribute on the module, and the name imported from it.
    """
    node = write_node(
        tmp_path,
        {
            'factory.py': """
                import requests

                def build():
                    return requests.session()
            """,
            'imported.py': """
                from requests import session

                def build():
                    return session()
            """,
        },
    )
    assert findings(node) == [
        'factory.py:5 [http-client]',
        'imported.py:5 [http-client]',
    ]


def test_a_name_of_the_nodes_own_is_not_the_librarys(tmp_path):
    """A parameter, a ``def`` or an assignment shadows an import, and the shadow is what runs.

    ``from requests import get`` beside ``def fetch(get, url)`` means the caller's callback, not a
    network call. Reporting it would fail valid code and make the rule something to work around.
    """
    node = write_node(
        tmp_path,
        {
            'parameter.py': """
                from requests import get

                def fetch(get, url):
                    return get(url)
            """,
            'definition.py': """
                from requests import get

                def get(url):
                    return url

                def fetch(url):
                    return get(url)
            """,
            'assignment.py': """
                from requests import post

                def fetch(url):
                    post = str
                    return post(url)
            """,
            'loop_target.py': """
                from requests import get

                def fetch(handlers, url):
                    for get in handlers:
                        return get(url)
            """,
            'with_target.py': """
                from requests import get

                def fetch(opened, url):
                    with opened as get:
                        return get(url)
            """,
            'class_name.py': """
                from requests import get

                class get:
                    pass

                def fetch(url):
                    return get()
            """,
        },
    )
    assert findings(node) == []


def test_an_import_guard_does_not_silence_the_module(tmp_path):
    """``except ImportError: requests = None`` is a guard, not a statement about the library.

    Bindings are read last-wins in source order and a handler's body comes last, so that one line
    used to say "this file's ``requests`` is not the library" and every call in the file went
    unreported. What makes it a fallback rather than a shadow is WHERE it is written -- inside a
    handler that catches a missing import -- and not the name it binds: the module's own name
    shadows like any other elsewhere in the file. The same applies to a name rebound from its own
    value: ``session = session()`` calls the imported one first.
    """
    node = write_node(
        tmp_path,
        {
            'guarded.py': """
                try:
                    import requests
                except ImportError:
                    requests = None

                def send():
                    return requests.get('https://api.example/v1')

                def build():
                    return requests.Session()
            """,
            'rebound.py': """
                from requests import session

                session = session()
            """,
        },
    )
    # the verb, the session constructor, and the rebound factory call
    assert findings(node) == [
        'guarded.py:11 [http-client]',
        'guarded.py:8 [http-client]',
        'rebound.py:4 [http-client]',
    ]


def test_a_class_named_after_what_it_extends_is_still_a_subclass(tmp_path):
    """``class Session(Session)`` extends the imported one, and binding the word first hid that.

    The class's own name was bound before its bases were resolved, so the base lookup found the
    class being defined rather than the import it was named after, and the constructor below went
    unreported. The bases are resolved first now.
    """
    node = write_node(
        tmp_path,
        {
            'client.py': """
                from requests import Session

                class Session(Session):
                    pass

                def build():
                    return Session()
            """
        },
    )
    assert rules(node) == ['http-client']


def test_a_binding_does_not_shadow_the_name_its_own_value_reads(tmp_path):
    """``Client = Client()`` calls the imported one and then rebinds the word to the result.

    A binding shadows an import for the lines after it, but not for its own right-hand side --
    which is where the call is. A class body holding ``Client = Client()`` builds the library's
    client, and so does ``session = session()`` at module level.
    """
    node = write_node(
        tmp_path,
        {
            'in_a_class.py': """
                from httpx import Client

                class Provider:
                    Client = Client()
            """,
            'at_module_level.py': """
                from requests import session

                session = session()
            """,
        },
    )
    # the httpx client's two rules, and the requests session once
    assert findings(node) == [
        'at_module_level.py:4 [http-client]',
        'in_a_class.py:5 [http-client]',
        'in_a_class.py:5 [http-client]',
    ]


def test_an_import_guards_fallback_is_not_a_shadow(tmp_path):
    """``except ImportError: get = None`` says what to do without the library, not what ``get`` is.

    The handler's binding precedes every use below it in source order, so no amount of reading the
    statements in order helps: what tells it apart from a real shadow is that it stands in an
    import guard's handler. Every spelling of the guard counts -- the module, a verb, a session,
    and httpx's client.
    """
    node = write_node(
        tmp_path,
        {
            'verb.py': """
                try:
                    from requests import get
                except ImportError:
                    get = None

                def send(url):
                    return get(url)
            """,
            'session.py': """
                try:
                    from requests import Session
                except ImportError:
                    Session = None

                def build():
                    return Session()
            """,
            'client.py': """
                try:
                    from httpx import Client
                except ImportError:
                    Client = None

                def build():
                    return Client()
            """,
            'module.py': """
                try:
                    import httpx
                except ImportError:
                    httpx = None

                def build():
                    return httpx.Client()
            """,
        },
    )
    # the two requests cases once each; each httpx client twice, for trust_env and the cookie store.
    # Line 8 in every file, not 7: write_node dedents the source but keeps the newline that follows
    # the opening quotes, so line 1 is blank and the call sits one below where it reads here.
    assert findings(node) == [
        'client.py:8 [http-client]',
        'client.py:8 [http-client]',
        'module.py:8 [http-client]',
        'module.py:8 [http-client]',
        'session.py:8 [http-client]',
        'verb.py:8 [http-client]',
    ]


# A REGRESSION GUARD, not a case this change turned: the lint before it reports the same thing
# here. Measured rather than assumed -- this file's cases were run against both the previous lint
# and this one, and these came out the same on each. They are kept so that a later narrowing of
# the guard or the submodule rules shows up as a case that stopped reporting.
def test_a_handler_that_catches_everything_is_an_import_guard_too(tmp_path):
    """``except Exception``, ``except BaseException`` and a bare ``except:`` guard an import.

    Reading only ``ImportError`` and ``ModuleNotFoundError`` made the other spellings ordinary
    rebindings, so the ``= None`` fallback under one of them took the module's meaning away and
    every call in the file went unreported. That is silence where the rule had been reporting,
    which is a worse failure than the false positive the guard reading was introduced to fix: a
    rule that stops reporting looks exactly like a rule with nothing to say.

    A handler that catches everything catches a missing import, so each of these is a guard.
    """
    node = write_node(
        tmp_path,
        {
            'broad.py': """
                try:
                    import requests
                except Exception:
                    requests = None

                def send(url):
                    return requests.get(url)
            """,
            'base.py': """
                try:
                    import requests
                except BaseException:
                    requests = None

                def send(url):
                    return requests.get(url)
            """,
            'bare.py': """
                try:
                    import requests
                except:  # noqa: E722 - the shape under test
                    requests = None

                def send(url):
                    return requests.get(url)
            """,
            'notfound.py': """
                try:
                    import requests
                except ModuleNotFoundError:
                    requests = None

                def send(url):
                    return requests.get(url)
            """,
        },
    )
    # Line 8 in each: write_node dedents but keeps the newline after the opening quotes, so the
    # blank it leaves is line 1 and the call sits one below where it reads above.
    assert findings(node) == [
        'bare.py:8 [http-client]',
        'base.py:8 [http-client]',
        'broad.py:8 [http-client]',
        'notfound.py:8 [http-client]',
    ]


def test_a_guards_fallback_import_does_not_retag_the_name_either(tmp_path):
    """A stand-in imported, or a class defined, in the handler is a fallback like ``= None``.

    The shadow branch read the guard, but the import and class branches did not, so
    ``except ImportError: import shim as requests`` retagged the name as something else and
    silenced the file just as the ``= None`` fallback used to. One reading, applied wherever a
    name is bound: inside a guard's handler, a binding does not take the library's meaning away.
    """
    node = write_node(
        tmp_path,
        {
            'shim_module.py': """
                try:
                    import requests
                except ImportError:
                    import shim as requests

                def send(url):
                    return requests.get(url)
            """,
            'shim_verb.py': """
                try:
                    from requests import get
                except ImportError:
                    from shim import get

                def send(url):
                    return get(url)
            """,
            'shim_class.py': """
                try:
                    from requests import Session
                except ImportError:

                    class Session:
                        pass

                def build():
                    return Session()
            """,
        },
    )
    assert findings(node) == [
        'shim_class.py:10 [http-client]',
        'shim_module.py:8 [http-client]',
        'shim_verb.py:8 [http-client]',
    ]


def test_assigning_none_to_the_librarys_name_is_a_fallback_under_any_handler(tmp_path):
    """``requests = None`` keeps the library's name whatever handler holds it.

    Reading the handler's TYPE is what told a guard from a shadow, and it cannot cover the
    spellings nobody listed: ``except OSError``, or an ``except`` naming a tuple constant whose
    members are only known at run time. Under those the fallback took the tag away and every call
    below went unreported -- the silent failure the handler list was introduced to stop, reached by
    another door.

    Assigning ``None`` is the shape every fallback uses, and it is never a meaningful shadow: if
    the import really failed, the call below fails on ``None`` at run time, so a finding on the
    call is the right answer in both branches. That makes the rule about the VALUE, which needs no
    list of handler types to be complete.
    """
    node = write_node(
        tmp_path,
        {
            'other_handler.py': """
                try:
                    import requests
                except OSError:
                    requests = None

                def send(url):
                    return requests.get(url)
            """,
            'tuple_constant.py': """
                _ERRORS = (ImportError, OSError)

                try:
                    import requests
                except _ERRORS:
                    requests = None

                def send(url):
                    return requests.get(url)
            """,
        },
    )
    assert findings(node) == [
        'other_handler.py:8 [http-client]',
        'tuple_constant.py:10 [http-client]',
    ]


def test_a_none_fallback_is_told_from_a_type_checking_guard_by_what_binds_the_name(tmp_path):
    """The boundary of the rule above, which two files write identically and mean opposite things.

    ``requests = None`` under an ``except`` is a FALLBACK: the import beside it normally succeeds,
    so the name holds the library and the call below really does reach out. The same line under a
    ``TYPE_CHECKING`` guard's ``else`` is the WHOLE truth: that branch is the only one that ever
    runs, the name is None on every run, a call through it raises AttributeError, and no request is
    made and no credential goes anywhere. Keying on the value alone cannot tell them apart, and the
    first version of this rule reported both -- which broke
    ``test_a_type_checking_guard_leaves_the_name_none_at_run_time``, a fixture pinned with the note
    that if it ever starts reporting, that is a change of mind and not a bug fix.

    The last two files are where the subtraction that decides this could go wrong: a name imported
    under the guard AND bound at run time is bound at run time, so its None IS a fallback and the
    call is reported. Without this case, narrowing the rule to "never report a name the guard
    mentions" would pass every other test here while going silent on a real call.

    Every one of them uses a handler that is NOT an import guard, on purpose. Under
    ``except ImportError:`` the binding is a fallback already and leaves by the guard branch, which
    is *earlier* than the rule these files are here to pin -- so written that way they would pass
    whether the rule existed or not, which is how a test comes to prove nothing. The run-time
    binder in the last file is ``importlib``, because the two rules this change adds have to agree
    about what counts as bound.
    """
    node = write_node(
        tmp_path,
        {
            'type_only.py': """
                from typing import TYPE_CHECKING

                if TYPE_CHECKING:
                    import requests
                else:
                    requests = None

                def send(url):
                    return requests.get(url)
            """,
            'guarded.py': """
                try:
                    import requests
                except OSError:
                    requests = None

                def send(url):
                    return requests.get(url)
            """,
            'both.py': """
                from typing import TYPE_CHECKING

                if TYPE_CHECKING:
                    import requests

                try:
                    import requests
                except OSError:
                    requests = None

                def send(url):
                    return requests.get(url)
            """,
            'both_importlib.py': """
                import importlib
                from typing import TYPE_CHECKING

                if TYPE_CHECKING:
                    import requests

                try:
                    requests = importlib.import_module('requests')
                except OSError:
                    requests = None

                def send(url):
                    return requests.get(url)
            """,
        },
    )
    assert findings(node) == [
        'both.py:13 [http-client]',
        'both_importlib.py:14 [http-client]',
        'guarded.py:8 [http-client]',
    ]


def test_only_importlibs_own_import_module_tags_a_name(tmp_path):
    """A node's own helper called ``import_module`` is not importlib's, and tags nothing.

    The rule matched any callee SPELLED ``import_module``, so a node with a helper of that name --
    reading a mapping of tables, say -- had the result tagged as the requests module, and an
    ordinary ``.get('ok')`` on a dictionary was reported as an HTTP call. A lint that reports
    working code gets switched off, which costs more than the rule earns.

    Both halves are here: the helper must stay silent, and the real call must still be tagged, or
    "resolve the callee" could be satisfied by resolving nothing.
    """
    node = write_node(
        tmp_path,
        {
            'own_helper.py': """
                def import_module(name):
                    return {'requests': {}}[name]

                def read():
                    table = import_module('requests')
                    return table.get('ok')
            """,
            'from_import.py': """
                from importlib import import_module

                def send(url):
                    requests = import_module('requests')
                    return requests.get(url)
            """,
            'aliased.py': """
                import importlib as il

                def send(url):
                    requests = il.import_module('requests')
                    return requests.get(url)
            """,
        },
    )
    assert findings(node) == [
        'aliased.py:6 [http-client]',
        'from_import.py:6 [http-client]',
    ]


def test_a_name_bound_from_importlib_carries_what_it_imported(tmp_path):
    """``requests = importlib.import_module('requests')`` is the library under its own name.

    It was silent: the binding looked like any other local and shadowed the import. The argument
    is right there to be read when it is a constant, so this is tightened rather than written down
    as a known gap. With a variable argument it stays silent, because nothing in the file says
    which module arrives -- a guess either way would be a rule that reports what it cannot know.
    """
    node = write_node(
        tmp_path,
        {
            'by_name.py': """
                import importlib

                def send(url):
                    requests = importlib.import_module('requests')
                    return requests.get(url)
            """,
            'by_variable.py': """
                import importlib

                def send(url, which):
                    mod = importlib.import_module(which)
                    return mod.get(url)
            """,
        },
    )
    assert findings(node) == ['by_name.py:6 [http-client]']


def test_the_two_submodule_rule_is_about_requests_and_not_httpx(tmp_path):
    """``httpx._client.Client()`` is httpx's client; ``requests.codes.get('ok')`` is a lookup.

    The receiver chain was held to ``requests``'s two API submodules whatever it was rooted at,
    which took away a finding the rule used to make: httpx's client is reached through private
    submodules that no fixed list can enumerate. The restriction belongs to ``requests``, whose
    API is ``api`` and ``sessions`` and nothing else.
    """
    node = write_node(
        tmp_path,
        {
            'private.py': """
                import httpx

                def build():
                    return httpx._client.Client()
            """,
            'table.py': """
                import requests

                def ok():
                    return requests.codes.get('ok')
            """,
        },
    )
    # httpx's client twice, for trust_env and the cookie store; the status table not at all
    assert findings(node) == [
        'private.py:5 [http-client]',
        'private.py:5 [http-client]',
    ]


# A REGRESSION GUARD, not a case this change turned: the lint before it reports the same thing
# here. Measured rather than assumed -- this file's cases were run against both the previous lint
# and this one, and these came out the same on each. They are kept so that a later narrowing of
# the guard or the submodule rules shows up as a case that stopped reporting.
def test_the_other_requests_submodules_carry_no_api(tmp_path):
    """``adapters``, ``utils`` and ``exceptions`` hold other things, so a name off one is not a call.

    ``requests.api`` holds the verbs and ``requests.sessions`` holds the session; the rest of the
    package is adapters, helpers and exception classes. Imported by name, none of them carries the
    API, so nothing read off them is a request.
    """
    node = write_node(
        tmp_path,
        {
            'adapters.py': """
                from requests import adapters

                def build():
                    return adapters.HTTPAdapter()
            """,
            'helpers.py': """
                from requests import utils

                def peek(url):
                    return utils.urlparse(url)
            """,
            'errors.py': """
                from requests import exceptions

                def kind(exc):
                    return isinstance(exc, exceptions.Timeout)
            """,
        },
    )
    assert findings(node) == []


# A REGRESSION GUARD, not a case this change turned: the lint before it reports the same thing
# here. Measured rather than assumed -- this file's cases were run against both the previous lint
# and this one, and these came out the same on each. They are kept so that a later narrowing of
# the guard or the submodule rules shows up as a case that stopped reporting.
def test_a_tuple_of_handler_types_a_submodule_alias_and_another_librarys_guard(tmp_path):
    """Three more spellings: a handler that names several errors, ``import x.y as z``, and yaml.

    A guard may catch more than one error at once, and the handler's type is then a tuple rather
    than a name -- read by walking it, so where ``ImportError`` sits in the expression does not
    matter. ``import requests.api as rapi`` binds the API under a name of the caller's choosing,
    and the alias carries it. And a guard around a library these rules say nothing about must
    simply pass: no finding, and no failure reading it.
    """
    node = write_node(
        tmp_path,
        {
            'tuple_handler.py': """
                try:
                    import requests
                except (ImportError, AttributeError):
                    requests = None

                def send(url):
                    return requests.get(url)
            """,
            'alias_submodule.py': """
                import requests.api as rapi

                def send(url):
                    return rapi.get(url)
            """,
            'other_library_guard.py': """
                try:
                    import yaml
                except ImportError:
                    yaml = None

                def read(text):
                    return yaml.safe_load(text)
            """,
        },
    )
    assert findings(node) == [
        'alias_submodule.py:5 [http-client]',
        'tuple_handler.py:8 [http-client]',
    ]


def test_a_local_shadow_does_not_reach_a_call_in_another_scope(tmp_path):
    """One function's own ``requests`` is its own; it does not make the file's other calls silent.

    A binding is read where it is written. A local that happens to be named after the library
    shadows it inside that function and nowhere else, so a call in a sibling function is still the
    library's -- the shape that matters because a rule written per FILE rather than per scope would
    let one local silence everything around it.
    """
    node = write_node(
        tmp_path,
        {
            'scoped.py': """
                import requests

                def ours(make, url):
                    requests = make()
                    return requests.get(url)

                def theirs(url):
                    return requests.get(url)
            """,
        },
    )
    # line 6 is the local's call and is not reported; line 9, in the other function, is
    assert findings(node) == ['scoped.py:9 [http-client]']


def test_a_type_checking_guard_leaves_the_name_none_at_run_time(tmp_path):
    """``if TYPE_CHECKING: import requests / else: requests = None`` reports nothing, by design.

    The ``else`` branch is what runs, so the name really is ``None`` when the code executes and a
    call through it cannot reach the library -- it raises ``AttributeError`` instead. There is no
    credential going anywhere, which is what these rules are about, so silence is the right answer
    rather than a gap. Pinned as a fixture so the reason is on the record: if this ever starts
    reporting, it is a change of mind and not a bug fix.
    """
    node = write_node(
        tmp_path,
        {
            'typing_guard.py': """
                from typing import TYPE_CHECKING

                if TYPE_CHECKING:
                    import requests
                else:
                    requests = None

                def send(url):
                    return requests.get(url)
            """,
        },
    )
    assert findings(node) == []


def test_the_module_name_is_still_shadowed_by_a_real_binding(tmp_path):
    """A parameter or a loop target named after the library is the node's own, and is not reported.

    This is the other half of the guard rule: the first version made the module's name survive
    ANY later binding, which turned these two into findings. The guard is read for what it is
    now, so these are shadows again.
    """
    node = write_node(
        tmp_path,
        {
            'parameter.py': """
                import requests

                def fetch(requests, url):
                    return requests.get(url)
            """,
            'loop_target.py': """
                import requests

                def fetch(things, url):
                    for requests in things:
                        return requests.get(url)
            """,
            'local_mapping.py': """
                import requests

                def fetch(key):
                    requests = {}
                    return requests.get(key)
            """,
            'local_session.py': """
                import requests

                def send(control, url):
                    requests = control.session
                    return requests.get(url)
            """,
        },
    )
    assert findings(node) == []


# A REGRESSION GUARD, not a case this change turned: the lint before it reports the same thing
# here. Measured rather than assumed -- this file's cases were run against both the previous lint
# and this one, and these came out the same on each. They are kept so that a later narrowing of
# the guard or the submodule rules shows up as a case that stopped reporting.
def test_an_import_inside_a_function_is_read_there(tmp_path):
    """A deferred import binds for that function, which is where the call is."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                def send(url):
                    import requests

                    return requests.get(url)
            """
        },
    )
    # line 5, not 4: the blank line write_node keeps after the opening quotes is line 1
    assert findings(node) == ['client.py:5 [http-client]']


# A REGRESSION GUARD, not a case this change turned: the lint before it reports the same thing
# here. Measured rather than assumed -- this file's cases were run against both the previous lint
# and this one, and these came out the same on each. They are kept so that a later narrowing of
# the guard or the submodule rules shows up as a case that stopped reporting.
def test_a_class_defined_inside_a_function_is_still_a_subclass(tmp_path):
    """The enclosing scope's import reaches a class defined in a function body."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import requests

                def build():
                    class Ours(requests.Session):
                        pass

                    return Ours()
            """
        },
    )
    assert findings(node) == ['client.py:8 [http-client]']


def test_the_submodules_that_are_not_the_api_are_left_alone(tmp_path):
    """``adapters``, ``models``, ``codes`` hold other things, and a name read off one is not a call.

    ``requests.codes.get('ok')`` is a lookup in a table of status names, and
    ``requests.Session.request`` is a method read off a class. Only the submodules that carry the
    API itself make a receiver the library's.
    """
    node = write_node(
        tmp_path,
        {
            'other_submodules.py': """
                import requests

                def build():
                    return requests.adapters.HTTPAdapter(), requests.models.Response()

                def look_up():
                    return requests.codes.get('ok')

                def unbound(session, url):
                    return requests.Session.request(session, 'GET', url)
            """
        },
    )
    assert findings(node) == []


def test_the_librarys_submodules_carry_its_api_too(tmp_path):
    """``requests.api.get`` and ``requests.sessions.Session`` are the library's, by another road.

    The receiver has to be the module's API: a chain of names rooted at it. Requiring a bare name
    dropped these; reading only the left-most name made a dictionary lookup a network call.
    """
    node = write_node(
        tmp_path,
        {
            'api.py': """
                import requests

                def send():
                    return requests.api.get('https://api.example/v1')
            """,
            'sessions.py': """
                import requests

                def build():
                    return requests.sessions.Session()
            """,
            'factory.py': """
                import requests

                def build():
                    return requests.sessions.session()
            """,
            'not_the_api.py': """
                import requests

                def peek():
                    return requests.__dict__.get('Session')

                def send():
                    return requests.Session().get('https://api.example/v1')
            """,
        },
    )
    # By file and line, not by a list of rule ids: four ids would also match one file reporting
    # twice and another not at all, which is the shape a multi-file fixture is most likely to hide
    assert findings(node) == [
        'api.py:5 [http-client]',
        'factory.py:5 [http-client]',
        'not_the_api.py:8 [http-client]',
        'sessions.py:5 [http-client]',
    ]


def test_a_submodule_imported_by_name_carries_the_api_as_well(tmp_path):
    """``from requests import sessions`` puts the API under that name, so its calls are the library's."""
    node = write_node(
        tmp_path,
        {
            'by_session.py': """
                from requests import sessions

                def build():
                    return sessions.Session()
            """,
            'by_verb.py': """
                from requests import api

                def send(url):
                    return api.get(url)
            """,
        },
    )
    assert findings(node) == ['by_session.py:5 [http-client]', 'by_verb.py:5 [http-client]']


def test_only_the_module_itself_carries_the_librarys_verbs(tmp_path):
    """The receiver has to BE ``requests``, not merely a chain that starts with it.

    ``requests.__dict__.get('Session')`` is a dictionary lookup, and
    ``requests.Session().get(...)`` is a method on a session the node did build -- which is the
    right thing to do, and already answered by the finding on the constructor. Reading the
    left-most name instead of the receiver made both of them network calls.
    """
    node = write_node(
        tmp_path,
        {
            'lookup.py': """
                import requests

                def peek():
                    return requests.__dict__.get('Session')
            """,
            'method.py': """
                import requests

                def send():
                    return requests.Session().get('https://api.example/v1')
            """,
        },
    )
    # Only the session constructor in method.py; the lookup is not a call to the library at all
    assert findings(node) == [
        'method.py:5 [http-client]',
    ]


def test_a_subclass_of_a_requests_session_is_still_a_session(tmp_path):
    """A node's own subclass builds a session, so it takes the session rule like any other."""
    node = write_node(
        tmp_path,
        {
            'named.py': """
                from requests import Session

                class Ours(Session):
                    pass

                def build():
                    return Ours()
            """,
            'dotted.py': """
                import requests

                class Theirs(requests.Session):
                    pass

                def build():
                    return Theirs()
            """,
        },
    )
    assert findings(node) == [
        'dotted.py:8 [http-client]',
        'named.py:8 [http-client]',
    ]


def test_a_client_inside_a_try_is_reported_once(tmp_path):
    """One client is one finding, wherever it stands.

    The walker reads each statement and then read that statement's whole subtree, while the helper
    that hands it statements already yields the ones inside an ``if``, ``try``, ``with`` or ``for``.
    So a client built inside any of those was reported twice. It did not show when the rule landed
    in #3951 because every client in the catalog then stood at a function's top level -- it showed
    on the first node whose client does not, which is the node this change is about.
    """
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                def build():
                    try:
                        return httpx.Client()
                    except Exception:
                        return None
            """
        },
    )
    # trust_env and the cookie store, once each
    assert rules(node) == ['http-client', 'http-client']


def test_a_client_built_in_a_definitions_own_header_is_read(tmp_path):
    """A decorator, a default, an annotation or a base runs where the definition stands.

    Two cases with two causes. A definition at a function's top level was never read: the walker
    recursed straight into the body. One inside an ``if`` or ``try`` was read only by accident of
    the wide walk that also caused the double report -- so narrowing that walk takes the accident
    away, and the header is read deliberately instead.
    """
    node = write_node(
        tmp_path,
        {
            'top_level.py': """
                import httpx

                @deco(httpx.Client())
                def inner():
                    pass
            """,
            'inside_an_if.py': """
                import httpx

                def build(h):
                    if h:
                        @deco(httpx.Client())
                        def inner():
                            pass

                        return inner
            """,
        },
    )
    # trust_env and the cookie store, once each, for each of the two clients
    assert findings(node) == [
        'inside_an_if.py:6 [http-client]',
        'inside_an_if.py:6 [http-client]',
        'top_level.py:4 [http-client]',
        'top_level.py:4 [http-client]',
    ]


def test_a_client_built_in_an_except_clause_is_read(tmp_path):
    """A handler's type belongs to the handler, so nothing else reaches it.

    Narrowing each statement to its own expressions, which is what stops the double report, leaves
    ``except errors.get(httpx.Client()):`` unvisited unless the handler is read as well: the type
    is not an expression of the ``Try``, and it is not in the handler's body either.
    """
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                def build(errors):
                    try:
                        pass
                    except errors.get(httpx.Client()):
                        pass
            """
        },
    )
    assert rules(node) == ['http-client', 'http-client']


def test_a_requests_session_built_directly_is_refused(tmp_path):
    """``requests`` keeps a cookie through a redirect in a store of its own; the helper does not."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import requests

                def build():
                    session = requests.Session()
                    session.trust_env = False
                    return session
            """
        },
    )
    assert rules(node, leaving_out=OUTBOUND_CLIENT) == ['http-client']


def test_a_redirect_following_client_with_a_credential_header_of_its_own_is_refused(tmp_path):
    """Authorization is dropped off-origin by httpx itself and nothing else is: the rest is the node's."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key):
                    return httpx.Client(
                        trust_env=False,
                        cookies=no_cookies(),
                        follow_redirects=True,
                        headers={'x-api-key': key},
                    )
            """
        },
    )
    assert rules(node, leaving_out=OUTBOUND_CLIENT) == ['http-client']


def test_a_redirect_following_client_that_takes_its_headers_off_is_not_reported(tmp_path):
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key, strip):
                    return httpx.Client(
                        trust_env=False,
                        cookies=no_cookies(),
                        follow_redirects=True,
                        headers={'x-api-key': key},
                        event_hooks={'request': [strip]},
                    )
            """
        },
    )
    assert rules(node, leaving_out=OUTBOUND_CLIENT) == []


def test_two_classes_of_the_same_name_in_one_file_are_told_apart(tmp_path):
    """``Client`` means whichever ``Client`` is bound where the call is written, not either one.

    A file that imports httpx's ``Client`` in one function and the storage SDK's in another binds
    the same word to two classes. Reading the file's imports as one set makes the SDK's client
    answer for httpx's rules, which it does not take, and the node cannot satisfy the lint at all.
    """
    node = write_node(
        tmp_path,
        {
            'client.py': """
                def over_http(key):
                    from httpx import Client

                    from ai.common.utils import no_cookies

                    return Client(trust_env=False, cookies=no_cookies())

                def over_the_sdk(project):
                    from google.cloud.storage import Client

                    return Client(project=project)
            """
        },
    )
    assert rules(node, leaving_out=OUTBOUND_CLIENT) == []


def test_a_session_of_another_library_is_not_a_requests_session(tmp_path):
    """``Session`` bound to boto3's is boto3's, in a file that uses ``requests`` as well."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import requests

                from ai.common.utils import no_cookie_session

                def http():
                    return no_cookie_session()

                def aws():
                    from boto3 import Session

                    return Session(region_name='eu-central-1')
            """
        },
    )
    assert rules(node) == []


def test_a_client_behind_an_alias_is_read_through_it(tmp_path):
    """An alias is a name for the same class: both forms of it take the same two rules.

    ``from httpx import Client as HC`` and ``import httpx as h`` both build the client this rule
    exists for, and a rule that matches the spelling rather than what it is bound to is satisfied
    by renaming the import.
    """
    node = write_node(
        tmp_path,
        {
            'named.py': """
                from httpx import AsyncClient as HC

                def build():
                    return HC()
            """,
            'module.py': """
                import httpx as h

                def build():
                    return h.Client()
            """,
        },
    )
    assert findings(node) == [
        'module.py:5 [http-client]',
        'module.py:5 [http-client]',
        'named.py:5 [http-client]',
        'named.py:5 [http-client]',
    ]


def test_a_cookie_store_that_keeps_everything_is_not_a_store_that_refuses(tmp_path):
    """A jar built with no policy keeps what it is given: naming the class is not the promise.

    ``CookieJar()`` takes the library's default policy, whose ``allowed_domains`` is unset, which
    admits every domain. Only the refusing policy -- or the shared helper that holds it -- answers
    the rule, so the jar must be read for its policy and not for its name.
    """
    node = write_node(
        tmp_path,
        {
            'bare.py': """
                import httpx

                from http.cookiejar import CookieJar

                def build():
                    return httpx.Client(trust_env=False, cookies=CookieJar())
            """,
            'unset.py': """
                import httpx

                from http.cookiejar import CookieJar, DefaultCookiePolicy

                def build():
                    return httpx.Client(trust_env=False, cookies=CookieJar(policy=DefaultCookiePolicy()))
            """,
            'spelled_out.py': """
                import httpx

                from http.cookiejar import CookieJar, DefaultCookiePolicy

                def build():
                    return httpx.Client(
                        trust_env=False,
                        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
                    )
            """,
        },
    )
    assert findings(node, leaving_out=OUTBOUND_CLIENT) == [
        'bare.py:7 [http-client]',
        'unset.py:7 [http-client]',
    ]


def test_a_hook_configuration_with_no_request_hook_is_not_protection(tmp_path):
    """What takes a credential header off a redirect is a request hook, so an empty map is none.

    ``event_hooks={}`` and a map holding only response hooks configure nothing that runs before a
    request leaves, so neither answers the rule; the argument being present is not the point.
    """
    node = write_node(
        tmp_path,
        {
            'empty.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key):
                    return httpx.Client(
                        trust_env=False,
                        cookies=no_cookies(),
                        follow_redirects=True,
                        headers={'x-api-key': key},
                        event_hooks={},
                    )
            """,
            'response_only.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key, log):
                    return httpx.Client(
                        trust_env=False,
                        cookies=no_cookies(),
                        follow_redirects=True,
                        headers={'x-api-key': key},
                        event_hooks={'response': [log]},
                    )
            """,
        },
    )
    assert findings(node, leaving_out=OUTBOUND_CLIENT) == [
        'empty.py:7 [http-client]',
        'response_only.py:7 [http-client]',
    ]


def test_the_headers_read_for_a_credential_are_the_names_and_not_the_values(tmp_path):
    """``Authorization`` is the one header httpx takes off itself, whatever its value is called.

    Reading the whole headers expression makes the name of the variable holding the token decide
    the finding, so a node could clear the rule by renaming a local -- and a node that really does
    carry a credential header of its own could hide it by naming the value something dull.
    """
    node = write_node(
        tmp_path,
        {
            'authorization.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(token):
                    return httpx.Client(
                        trust_env=False,
                        cookies=no_cookies(),
                        follow_redirects=True,
                        headers={'Authorization': token},
                    )
            """,
            'its_own.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(dull):
                    return httpx.Client(
                        trust_env=False,
                        cookies=no_cookies(),
                        follow_redirects=True,
                        headers={'X-Api-Key': dull},
                    )
            """,
        },
    )
    assert findings(node, leaving_out=OUTBOUND_CLIENT) == [
        'its_own.py:7 [http-client]',
    ]


def test_a_headers_mapping_built_a_line_above_the_call_is_the_same_mapping(tmp_path):
    """Two lines or one is a matter of taste, so the rule reads both the same way.

    Most of these are written as a name assigned just above the call, and a rule that read only
    the inline form would report the shorter half of identical code. A name bound once to a
    literal is read through; one assigned twice is dropped rather than guessed at, since this
    walker is not flow-sensitive and a finding on a guess is worse than a miss.
    """
    node = write_node(
        tmp_path,
        {
            'assigned.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key):
                    headers = {'x-api-key': key}
                    return httpx.Client(
                        trust_env=False, cookies=no_cookies(), follow_redirects=True, headers=headers
                    )
            """,
            'filled_in.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key):
                    headers = {}
                    headers['X-Api-Key'] = key
                    return httpx.Client(
                        trust_env=False, cookies=no_cookies(), follow_redirects=True, headers=headers
                    )
            """,
            'authorization_only.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(token):
                    headers = {'Authorization': token}
                    return httpx.Client(
                        trust_env=False, cookies=no_cookies(), follow_redirects=True, headers=headers
                    )
            """,
            'not_following.py': """
                import httpx

                from ai.common.utils import no_cookies

                def build(key):
                    headers = {'x-api-key': key}
                    return httpx.Client(trust_env=False, cookies=no_cookies(), headers=headers)
            """,
        },
    )
    assert findings(node, leaving_out=OUTBOUND_CLIENT) == [
        'assigned.py:8 [http-client]',
        'filled_in.py:9 [http-client]',
    ]


def test_a_urllib_opener_that_follows_the_environments_proxy_is_refused(tmp_path):
    """The default handlers read HTTP_PROXY and HTTPS_PROXY; a node's requests carry a credential."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import urllib.request

                def opener():
                    return urllib.request.build_opener(urllib.request.HTTPRedirectHandler)

                def fetch(url):
                    return urllib.request.urlopen(url)
            """
        },
    )
    # outbound-client refuses both too (a node sends on the helper's opener): its own tests read that
    assert rules(node, leaving_out=OUTBOUND_CLIENT) == ['urllib-proxy', 'urllib-proxy']


def test_a_urllib_opener_with_no_proxies_keeps_the_environment_out(tmp_path):
    """``ProxyHandler({})`` says it outright: nothing from the environment picks the address.

    That is all urllib-proxy asks, and what the shared library's own opener does. In node code outbound-client
    still refuses the opener, which takes none of the operator's proxy and CA either: a node sends on the helper's.
    """
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import urllib.request

                def opener():
                    return urllib.request.build_opener(
                        urllib.request.ProxyHandler({}), urllib.request.HTTPRedirectHandler
                    )
            """
        },
    )
    assert rules(node, leaving_out=OUTBOUND_CLIENT) == []
    assert rules(node) == ['outbound-client', 'outbound-client']


def test_a_proxy_handler_holding_proxies_is_not_an_empty_one(tmp_path):
    """A handler built from something is not the same as one built from nothing."""
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import os
                import urllib.request

                def opener():
                    return urllib.request.build_opener(urllib.request.ProxyHandler({'https': os.environ['P']}))
            """
        },
    )
    assert rules(node, leaving_out=OUTBOUND_CLIENT) == ['urllib-proxy']


def test_a_begin_global_resource_end_global_drops_nothing_of_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def beginGlobal(self):
                        self.pool = ConnectionPool(self.config.dsn)
                        self.session = self._open_session()
                        self.url = self.config.url.rstrip('/')

                    def _open_session(self):
                        return object()

                    def endGlobal(self):
                        self._close()

                    def _close(self):
                        self.session = None
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [f.rule for f in findings] == ['global-unclosed']
    assert 'self.pool' in findings[0].message


def test_a_begin_global_without_end_global_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def beginGlobal(self):
                        self.client = connect_client(self.config.host)
            """
        },
    )
    assert rules(node) == ['global-unclosed']


def test_a_param_read_through_config_in_begin_global_is_refused(tmp_path):
    services = {
        'title': 'Fixture',
        'protocol': 'fixture://',
        'propertyDefinitions': {'fixture.maxEdge': {'type': 'integer', 'default': 640, 'param': True}},
        'properties': ['fixture.maxEdge', {'name': 'model', 'type': 'string'}],
    }
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def beginGlobal(self):
                        cfg = self.config
                        self.model = cfg.model
                        self.edge = self.config.maxEdge
                        self.other = cfg.get('maxEdge')
            """
        },
        services,
    )
    assert rules(node) == ['param-in-global', 'param-in-global']


def test_caller_writes_are_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    caller = None

                    def run(self):
                        self.caller = 'x'
                        self._caller = 'y'
            """
        },
    )
    assert rules(node) == ['caller-write', 'caller-write', 'caller-write']


def test_a_caller_identity_reaching_what_a_node_keeps_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def keys(self, session):
                        owner = self.caller.userId
                        self.store.put(f'{owner}:{session}', 1)
                        self.cache[self.caller.orgId] = session
                        self.last = owner
                        return getattr(self.caller, 'teamId')

                    def raw(self):
                        return (getattr(self, '_caller', None) or {}).get('userId')
            """
        },
    )
    assert rules(node) == ['identity-persist'] * 5


def test_only_the_nodes_own_doors_are_exempt(tmp_path):
    # A client that happens to have a .files attribute is somebody else's storage
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def run(self):
                        self.client.files.write('out.txt', self.caller.userId)
                        self.files.write('out.txt', self.caller.userId)
            """
        },
    )
    assert rules(node) == ['identity-persist']


def test_identity_taint_follows_statement_order(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import debug


                class IInstance:
                    def cleared(self):
                        owner = self.caller.userId
                        debug(owner)
                        owner = 'shared'
                        self.store.put(owner, 1)

                    def still_tainted(self):
                        owner = 'shared'
                        owner = self.caller.userId
                        self.store.put(owner, 2)

                    def in_a_branch(self, flag):
                        owner = 'shared'
                        if flag:
                            owner = self.caller.userId
                        self.store.put(owner, 3)
            """
        },
    )
    lines = (node / 'IInstance.py').read_text(encoding='utf-8').splitlines()
    found = [(f.rule, lines[f.line - 1].strip()) for f in LINT.lint_node(node)]
    assert found == [('identity-persist', 'self.store.put(owner, 2)'), ('identity-persist', 'self.store.put(owner, 3)')]


def test_identity_taint_through_a_loop_reaches_a_fixed_point_and_handlers_see_the_try_body(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def rotate(self):
                        a = b = c = 'shared'
                        for _ in range(4):
                            self.store.put(a, 1)
                            a = b
                            b = c
                            c = self.caller.userId

                    def handled(self, risky):
                        owner = 'shared'
                        try:
                            owner = self.caller.userId
                            risky()
                            owner = 'shared'
                        except ValueError:
                            self.store.put(owner, 2)
                            owner = 'shared'
                        self.store.put(owner, 3)
            """
        },
    )
    lines = (node / 'IInstance.py').read_text(encoding='utf-8').splitlines()
    found = [(f.rule, lines[f.line - 1].strip()) for f in LINT.lint_node(node)]
    # The fourth pass writes the identity, and the handler can see it; both
    # paths out of the try are clean again, so the last write is not reported
    assert found == [
        ('identity-persist', 'self.store.put(a, 1)'),
        ('identity-persist', 'self.store.put(owner, 2)'),
    ]


def test_identity_taint_breaks_skip_the_loop_else_and_finally_sees_handler_states(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def broke(self, items):
                        for _ in items:
                            owner = self.caller.userId
                            break
                        else:
                            owner = 'shared'
                        self.store.put(owner, 1)

                    def exhausted(self, items):
                        owner = self.caller.userId
                        for _ in items:
                            pass
                        else:
                            owner = 'shared'
                        self.store.put(owner, 2)

                    def handled(self, risky):
                        owner = 'shared'
                        try:
                            risky()
                        except ValueError:
                            owner = self.caller.userId
                            risky()
                            owner = 'shared'
                        finally:
                            self.store.put(owner, 3)
                        self.store.put(owner, 4)
            """
        },
    )
    lines = (node / 'IInstance.py').read_text(encoding='utf-8').splitlines()
    found = [(f.rule, lines[f.line - 1].strip()) for f in LINT.lint_node(node)]
    # The break leaves with the identity past the else; an exhausted loop runs
    # its else; the finally can run partway through the handler, the code
    # after the try only after the handler completed
    assert found == [
        ('identity-persist', 'self.store.put(owner, 1)'),
        ('identity-persist', 'self.store.put(owner, 3)'),
    ]


def test_logging_and_the_doors_are_not_identity_sinks(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import debug


                class IInstance:
                    def run(self, value):
                        who = self.caller.userId
                        debug(f'call from {who}')
                        self.debug(str(who))
                        if who == 'admin':
                            self.state.put('fixture.last', value)
                        with self.state.lock('fixture.series'):
                            self.files.write('out.txt', who.encode())
                        level = self.caller.traceLevel
                        return level
            """
        },
    )
    assert LINT.lint_node(node) == []


def test_gc_inspect_stack_and_sys_modules_are_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                import gc
                import inspect
                import sys

                def peek():
                    frames = inspect.stack()
                    other = sys.modules.get('nodes.other')
                    return frames, other, gc
            """
        },
    )
    assert rules(node) == ['introspection', 'introspection', 'introspection']


# =============================================================================
# Edges of each rule (review of PR #3392)
# =============================================================================


def test_jsonc_trailing_commas_go_but_commas_inside_strings_stay(tmp_path):
    node = write_node(tmp_path, {'IGlobal.py': 'X = 1\n'})
    (node / 'services.json').write_text(
        '{\n'
        '  // a comment\n'
        '  "propertyDefinitions": {"fixture.edge,}": {"type": "integer", "param": true,},},\n'
        '  "properties": ["fixture.edge,}",],\n'
        '}\n',
        encoding='utf-8',
    )
    assert LINT.param_names(node) == {'edge,}'}


def test_config_taint_crosses_a_branch_assignment(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from functools import lru_cache

                @lru_cache(maxsize=8)
                def _client(address):
                    return object()

                class IGlobal:
                    def beginGlobal(self):
                        host = 'localhost'
                        if self.enabled:
                            host = self.config.host
                        address = host
                        self.handle = _client(address)

                    def endGlobal(self):
                        self.handle = None
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_resource_built_twice_is_reported_at_its_earliest_line(tmp_path):
    source = """
        class IGlobal:
            def _first(self):
                self.client = connect_client(1)

            def _second(self):
                self.client = connect_client(2)

            def beginGlobal(self):
                self._second()
                self._first()
    """
    node = write_node(tmp_path, {'IGlobal.py': source})
    findings = LINT.lint_node(node)
    lines = (node / 'IGlobal.py').read_text(encoding='utf-8').splitlines()
    first = next(i for i, line in enumerate(lines, 1) if 'connect_client(1)' in line)
    assert [(f.rule, f.line) for f in findings] == [('global-unclosed', first)]


def test_a_chained_module_cache_write_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                _CLIENTS = {}

                def remember(host, client):
                    local = {}
                    _CLIENTS[host] = local[host] = client
                    return local
            """
        },
    )
    assert rules(node) == ['module-cache']


@pytest.mark.parametrize(
    'source',
    [
        "_CACHE = {'a': {}}\ndef f(k, v):\n    _CACHE['a'][k] = v\n",
        '_SEEN = []\ndef f(x):\n    global _SEEN\n    _SEEN += [x]\n',
        '_STORE = {}\ndef f(k, v):\n    global _STORE\n    _STORE |= {k: v}\n',
        '_STORE = {}\ndef f(k, v):\n    s = _STORE\n    s[k] = v\n',
        "_SEEN = []\ndef f(x):\n    getattr(_SEEN, 'append')(x)\n",
        '_SHARED = {}\nclass C:\n    tally = _SHARED\n    def f(self, k, v):\n        self.tally[k] = v\n',
    ],
)
def test_indirect_module_container_writes_are_refused(tmp_path, source):
    node = write_node(tmp_path, {'IInstance.py': source})
    assert rules(node) == ['module-cache']


def test_scalar_augassign_from_readonly_module_dict_is_allowed(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                _PREFIXES = {'a': 'hello'}
                _BOUNDS = [0, 100]
                _DEFAULTS = ['a', 'b', 'c']

                def greet(key, extra):
                    s = _PREFIXES[key]
                    s += ' world'
                    lo, hi = _BOUNDS
                    lo += 1
                    first, *rest = _DEFAULTS
                    rest.append(extra)
                    return s, lo, hi, first, rest
            """
        },
    )
    assert rules(node) == []


@pytest.mark.parametrize(
    'source',
    [
        "QA_G = ''\ndef f(self):\n    global QA_G\n    QA_G += self.IGlobal.config.tag\n",
        "def f(self):\n    globals()['QA_G'] = self.IGlobal.config.tag\n",
        "import sys\ndef f(self):\n    setattr(sys.modules[__name__], 'QA_G', self.IGlobal.config.tag)\n",
        "import sys\ndef f(self):\n    sys.modules[__name__].__dict__['QA_G'] = self.IGlobal.config.tag\n",
        "import sys\ndef f(self):\n    vars(sys.modules[__name__])['QA_G'] = self.IGlobal.config.tag\n",
        'def f(self):\n    globals().update(QA_G=self.IGlobal.config.tag)\n',
    ],
)
def test_indirect_module_global_rebind_from_config_is_refused(tmp_path, source):
    node = write_node(tmp_path, {'IInstance.py': source})
    assert rules(node) == ['module-cache']


@pytest.mark.parametrize(
    'files',
    [
        {
            'IInstance.py': (
                'from functools import lru_cache as memo\n'
                '@memo(maxsize=None)\n'
                'def _session(n):\n    return {}\n'
                'def f(self):\n    return _session(self.IGlobal.config.tag)\n'
            )
        },
        {
            'IInstance.py': (
                'import functools\n'
                'def _raw(n):\n    return {}\n'
                '_session = functools.lru_cache(maxsize=None)(_raw)\n'
                'def f(self):\n    return _session(self.IGlobal.config.tag)\n'
            )
        },
        {
            'IGlobal.py': (
                'class IGlobal(IGlobalBase):\n'
                '    def beginGlobal(self):\n        self.url = self.config.url\n'
                '    def endGlobal(self):\n        self.url = None\n'
            ),
            'IInstance.py': (
                'import functools\n'
                '@functools.lru_cache(maxsize=None)\n'
                'def _session(n):\n    return {}\n'
                'def f(self):\n    return _session(self.IGlobal.url)\n'
            ),
        },
    ],
)
def test_aliased_wrapped_or_iglobal_attr_memoised_config_is_refused(tmp_path, files):
    node = write_node(tmp_path, files)
    if 'IInstance.py' in files:
        assert findings(node, lines=False) == ['IInstance.py [module-cache]']
    else:
        assert rules(node) == ['module-cache']


def test_unrelated_cache_method_and_non_config_iglobal_attr_are_allowed(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': (
                'class IGlobal(IGlobalBase):\n'
                '    def beginGlobal(self):\n'
                "        self.label = 'const'\n"
                '    def endGlobal(self):\n'
                '        self.label = None\n'
            ),
            'IInstance.py': (
                'import functools\n'
                '@functools.lru_cache(maxsize=None)\n'
                'def _helper(label):\n'
                '    return label\n'
                'class IInstance(IInstanceBase):\n'
                '    def writeText(self, text):\n'
                "        client = self.store.cache('default')\n"
                '        self.api.client(self.IGlobal.config.url)\n'
                '        return _helper(self.IGlobal.label)\n'
            ),
        },
    )
    assert rules(node) == []


def test_list_slice_copy_is_allowed_while_slice_assign_and_index_mutation_are_refused(tmp_path):
    allowed = write_node(
        tmp_path,
        {
            'IInstance.py': (
                '_ROWS = []\n'
                'def f(row):\n'
                '    _ROWS[:].append(row)\n'
                '    copy = _ROWS[:]\n'
                '    copy.append(row)\n'
                '    return copy\n'
            )
        },
    )
    assert rules(allowed) == []

    for idx, bad_source in enumerate(
        (
            '_ROWS = []\ndef f(row):\n    _ROWS[:] = [row]\n',
            '_ROWS = [[]]\ndef f(row):\n    _ROWS[0].append(row)\n',
            '_ROWS = [[]]\ndef f(row):\n    _ROWS[:][0].append(row)\n',
        )
    ):
        sub = tmp_path / f'bad_{idx}'
        sub.mkdir()
        bad = write_node(sub, {'IInstance.py': bad_source})
        assert rules(bad) == ['module-cache']


def test_shadowed_namespace_builtins_are_allowed(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': (
                'import sys\n'
                'def f(self, globals, vars, setattr):\n'
                "    globals()['tag'] = self.config.tag\n"
                "    vars(sys.modules[__name__])['tag'] = self.config.tag\n"
                "    setattr(sys.modules[__name__], 'tag', self.config.tag)\n"
                'def g(self, sys):\n'
                '    sys.modules[__name__].tag = self.config.tag\n'
                "    setattr(sys.modules[__name__], 'tag', self.config.tag)\n"
                "    vars(sys.modules[__name__])['tag'] = self.config.tag\n"
                "    sys.modules[__name__].__dict__['tag'] = self.config.tag\n"
            )
        },
    )
    assert rules(node) == []

    real_sys_dir = tmp_path / 'real_sys'
    real_sys_dir.mkdir()
    real_sys = write_node(
        real_sys_dir,
        {'IInstance.py': ('import sys as s\ndef f(self):\n    s.modules[__name__].tag = self.config.tag\n')},
    )
    assert rules(real_sys) == ['module-cache']


def test_nested_global_rebind_propagates_captured_config_taint_without_shadowed_params(tmp_path):
    captured_dir = tmp_path / 'captured'
    captured_dir.mkdir()
    bad = write_node(
        captured_dir,
        {
            'IInstance.py': (
                "TAG = ''\n"
                'def outer(self):\n'
                '    value = self.config.tag\n'
                '    def inner():\n'
                '        global TAG\n'
                '        label = value.strip()\n'
                '        TAG = label\n'
                '    inner()\n'
            )
        },
    )
    assert rules(bad) == ['module-cache']

    shadowed_dir = tmp_path / 'shadowed'
    shadowed_dir.mkdir()
    shadowed = write_node(
        shadowed_dir,
        {
            'IInstance.py': (
                "TAG = ''\n"
                'def outer(self):\n'
                '    value = self.config.tag\n'
                '    def inner(value):\n'
                '        global TAG\n'
                '        label = value.strip()\n'
                '        TAG = label\n'
                "    inner('const')\n"
            )
        },
    )
    assert rules(shadowed) == []


def test_chained_iglobal_attr_and_aliased_memoised_function_are_refused(tmp_path):
    chained_dir = tmp_path / 'chained'
    chained_dir.mkdir()
    chained = write_node(
        chained_dir,
        {
            'IGlobal.py': (
                'class IGlobal(IGlobalBase):\n'
                '    def beginGlobal(self):\n'
                '        self.raw = self.config.url\n'
                "        self.url = self.raw.rstrip('/')\n"
                '    def endGlobal(self):\n'
                '        self.raw = self.url = None\n'
            ),
            'IInstance.py': (
                'import functools\n'
                '@functools.cache\n'
                'def build(u):\n'
                '    return u\n'
                'get = build\n'
                'def f(self):\n'
                '    return get(self.IGlobal.url)\n'
            ),
        },
    )
    assert findings(chained) == ['IInstance.py:7 [module-cache]']

    shadowed_dir = tmp_path / 'shadowed_alias'
    shadowed_dir.mkdir()
    shadowed_alias = write_node(
        shadowed_dir,
        {
            'IInstance.py': (
                'import functools\n'
                '@functools.cache\n'
                'def build(u):\n'
                '    return u\n'
                'def f(self, build):\n'
                '    get = build\n'
                '    return get(self.config.tag)\n'
            )
        },
    )
    assert rules(shadowed_alias) == []

    sibling_dir = tmp_path / 'sibling_alias'
    sibling_dir.mkdir()
    sibling_alias = write_node(
        sibling_dir,
        {
            'IInstance.py': (
                'import functools\n'
                '@functools.cache\n'
                'def build(u):\n'
                '    return u\n'
                'def f(self):\n'
                '    get = build\n'
                '    return get("const")\n'
                'def run(self, get):\n'
                '    return get(self.config.tag)\n'
            )
        },
    )
    assert rules(sibling_alias) == []

    nested_alias_dir = tmp_path / 'nested_alias'
    nested_alias_dir.mkdir()
    nested_alias = write_node(
        nested_alias_dir,
        {
            'IInstance.py': (
                'import functools\n'
                '@functools.cache\n'
                'def build(u):\n'
                '    return u\n'
                'def a(self):\n'
                '    get = build\n'
                '    return get("const")\n'
                'def b(self):\n'
                '    def inner():\n'
                '        return fetch(self.config.tag)\n'
                '    fetch = get\n'
                '    get = build\n'
                '    return inner()\n'
            )
        },
    )
    assert rules(nested_alias) == ['module-cache']

    helper_self_dir = tmp_path / 'helper_self'
    helper_self_dir.mkdir()
    helper_self = write_node(
        helper_self_dir,
        {
            'IGlobal.py': (
                'class IGlobal(IGlobalBase):\n'
                '    def beginGlobal(self):\n'
                '        self.raw = self.config.url\n'
                "        self.label = 'fixed'\n"
                '        def copy(self):\n'
                '            self.label = self.raw\n'
                '        def capture():\n'
                '            self.captured = self.raw\n'
                '        capture()\n'
                '    def endGlobal(self):\n'
                '        self.raw = self.label = self.captured = None\n'
            ),
            'IInstance.py': (
                'import functools\n'
                '@functools.cache\n'
                'def build(v):\n'
                '    return v\n'
                'def ok(self):\n'
                '    return build(self.IGlobal.label)\n'
                'def bad(self):\n'
                '    return build(self.IGlobal.captured)\n'
            ),
        },
    )
    assert findings(helper_self) == ['IInstance.py:8 [module-cache]']


def test_qualified_staticmethod_does_not_taint_iglobal_receiver(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': (
                'import builtins\n'
                'import builtins as b\n'
                'class IGlobal(IGlobalBase):\n'
                '    def beginGlobal(self):\n'
                "        self.label = 'fixed'\n"
                "        self.tag = 'fixed'\n"
                '    @builtins.staticmethod\n'
                '    def populate(worker):\n'
                '        worker.label = worker.config.tag\n'
                '    @b.staticmethod\n'
                '    def populate_alias(worker):\n'
                '        worker.tag = worker.config.tag\n'
            ),
            'IInstance.py': (
                'import functools\n'
                '@functools.cache\n'
                'def build(v):\n'
                '    return v\n'
                'def ok(self):\n'
                '    return build(self.IGlobal.label), build(self.IGlobal.tag)\n'
            ),
        },
    )
    assert rules(node) == []


def test_deep_receiver_walk_is_iterative_and_prepass_errors_stay_contained(tmp_path, monkeypatch):
    deep_src = 'class IGlobal(IGlobalBase):\n    def beginGlobal(self):\n        f = ' + ('lambda: ' * 1100) + '0\n'
    assert LINT.iglobal_tainted_attrs([LINT.ast.parse(deep_src)]) == (set(), set())

    deep_dir = tmp_path / 'deep'
    deep_dir.mkdir()
    deep_node = write_node(
        deep_dir,
        {
            'IGlobal.py': deep_src,
            'IInstance.py': '_CACHE = {}\ndef f(k, v):\n    _CACHE[k] = v\n',
        },
    )
    deep_rules = rules(deep_node)
    assert 'module-cache' in deep_rules

    isolated_dir = tmp_path / 'isolated'
    isolated_dir.mkdir()
    isolated_node = write_node(
        isolated_dir,
        {
            'IGlobal.py': 'class IGlobal(IGlobalBase):\n    def beginGlobal(self):\n        pass\n',
            'IInstance.py': '_CACHE = {}\ndef f(k, v):\n    _CACHE[k] = v\n',
        },
    )
    real_collect = LINT._collect_iglobal_methods

    def fail_first(tree):
        for n in tree.body:
            if isinstance(n, LINT.ast.ClassDef) and n.name == 'IGlobal':
                raise RuntimeError('boom')
        return real_collect(tree)

    monkeypatch.setattr(LINT, '_collect_iglobal_methods', fail_first)
    got = rules(isolated_node)
    assert 'unreadable' in got
    assert 'module-cache' in got


def test_nested_locals_stay_out_of_enclosing_iglobal_taint_seed(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': (
                'class IGlobal(IGlobalBase):\n'
                '    def beginGlobal(self):\n'
                "        label = 'fixed'\n"
                '        self.label = label\n'
                "        other = 'fixed'\n"
                '        self.other = other\n'
                '        raw = self.config.url\n'
                '        def helper(self):\n'
                '            label = self.config.tag\n'
                '            return label\n'
                '        def inner():\n'
                '            other = self.config.tag\n'
                '            self.captured = raw\n'
                '            return other\n'
                '        inner()\n'
                '    def endGlobal(self):\n'
                '        self.label = self.other = self.captured = None\n'
            ),
            'IInstance.py': (
                'import functools\n'
                '@functools.cache\n'
                'def build(v):\n'
                '    return v\n'
                'def ok(self):\n'
                '    return build(self.IGlobal.label), build(self.IGlobal.other)\n'
                'def bad(self):\n'
                '    return build(self.IGlobal.captured)\n'
            ),
        },
    )
    assert findings(node) == ['IInstance.py:8 [module-cache]']


@pytest.mark.parametrize(
    'source',
    [
        'def f(self):\n    import sys as s\n    s.modules[__name__].tag = self.config.tag\n',
        "def f(self):\n    import sys as s\n    setattr(s.modules[__name__], 'tag', self.config.tag)\n",
        "def f(self):\n    import sys as s\n    vars(s.modules[__name__])['tag'] = self.config.tag\n",
        "def f(self):\n    import sys as s\n    s.modules[__name__].__dict__['tag'] = self.config.tag\n",
        'def f(self):\n    from sys import modules as m\n    m[__name__].tag = self.config.tag\n',
    ],
)
def test_function_local_sys_import_is_recognized(tmp_path, source):
    node = write_node(tmp_path, {'IInstance.py': source})
    assert rules(node) == ['module-cache']


def test_global_declaration_resolves_memoized_module_helper(tmp_path):
    with_global_dir = tmp_path / 'with_global'
    with_global_dir.mkdir()
    with_global = write_node(
        with_global_dir,
        {
            'IInstance.py': (
                'import functools\n'
                '@functools.cache\n'
                'def build(v):\n'
                '    return v\n'
                'def outer(self, build):\n'
                '    def inner():\n'
                '        global build\n'
                '        return build(self.config.tag)\n'
                '    return inner()\n'
            )
        },
    )
    assert rules(with_global) == ['module-cache']

    without_global_dir = tmp_path / 'without_global'
    without_global_dir.mkdir()
    without_global = write_node(
        without_global_dir,
        {
            'IInstance.py': (
                'import functools\n'
                '@functools.cache\n'
                'def build(v):\n'
                '    return v\n'
                'def outer(self, build):\n'
                '    def inner():\n'
                '        return build(self.config.tag)\n'
                '    return inner()\n'
            )
        },
    )
    assert rules(without_global) == []


def test_class_body_memo_alias_and_iglobal_attr_memo_call_are_detected(tmp_path):
    class_alias_dir = tmp_path / 'class_alias'
    class_alias_dir.mkdir()
    class_alias = write_node(
        class_alias_dir,
        {
            'IInstance.py': (
                'import functools\n'
                'class Helper:\n'
                '    @functools.cache\n'
                '    def build(self, key):\n'
                '        return key\n'
                '    get = build\n'
                '    def run(self):\n'
                '        return self.get(self.config.tag)\n'
            )
        },
    )
    assert rules(class_alias) == ['module-cache']

    iglobal_call_dir = tmp_path / 'iglobal_call'
    iglobal_call_dir.mkdir()
    iglobal_call = write_node(
        iglobal_call_dir,
        {
            'IInstance.py': (
                'import functools\n'
                'class IGlobal(IGlobalBase):\n'
                '    @functools.cache\n'
                '    def build(self, key):\n'
                '        return key\n'
                'class IInstance:\n'
                '    def ok(self, other):\n'
                '        return other.build(self.config.tag)\n'
                '    def bad(self):\n'
                '        return self.IGlobal.build(self.config.tag)\n'
                '    def other_iglobal(self, other):\n'
                '        return other.IGlobal.build(self.config.tag)\n'
            )
        },
    )
    # Only the node's own IGlobal (self.IGlobal) is the cached class: another object's IGlobal is not
    assert findings(iglobal_call) == ['IInstance.py:10 [module-cache]']


def test_a_cached_iglobal_method_defined_in_another_file_is_detected(tmp_path):
    # The usual layout: IGlobal in IGlobal.py, the call in IInstance.py, which has no memo of its own
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': (
                'from functools import lru_cache\n'
                'class IGlobal(IGlobalBase):\n'
                '    @lru_cache(maxsize=None)\n'
                '    def build(self, key):\n'
                '        return key\n'
                '    def plain(self, key):\n'
                '        return key\n'
            ),
            'IInstance.py': (
                'class IInstance:\n'
                '    def bad(self):\n'
                '        return self.IGlobal.build(self.config.tag)\n'
                '    def not_cached(self):\n'
                '        return self.IGlobal.plain(self.config.tag)\n'
                '    def other_iglobal(self, other):\n'
                '        return other.IGlobal.build(self.config.tag)\n'
                '    def constant(self):\n'
                "        return self.IGlobal.build('fixed')\n"
            ),
        },
    )
    assert findings(node) == ['IInstance.py:3 [module-cache]']


def test_non_self_receiver_is_tracked_for_cached_arguments(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': (
                'import functools\n'
                '@functools.cache\n'
                'def build(v):\n'
                '    return v\n'
                'class IGlobal(IGlobalBase):\n'
                '    def beginGlobal(this):\n'
                '        this.url = this.config.url\n'
                '        this.secret = this.get_credential()\n'
                '    def use_direct(this):\n'
                '        return build(this.url)\n'
                '    def use_alias(this):\n'
                '        tok = this.secret\n'
                '        def inner():\n'
                '            return build(tok)\n'
                '        return inner()\n'
                '    def shadowed_inner(this):\n'
                '        def inner(this):\n'
                '            return build(this.url)\n'
                '        return inner\n'
                '    def endGlobal(this):\n'
                '        this.url = this.secret = None\n'
            )
        },
    )
    assert findings(node) == ['IGlobal.py:10 [module-cache]', 'IGlobal.py:14 [module-cache]']


def test_class_alias_overwrite_and_shared_list_augassign(tmp_path):
    rebound_dir = tmp_path / 'rebound'
    rebound_dir.mkdir()
    rebound = write_node(
        rebound_dir,
        {
            'IInstance.py': (
                '_SHARED = {}\n'
                'class C:\n'
                '    tally = _SHARED\n'
                '    tally = {}\n'
                '    def f(self, k, v):\n'
                '        self.tally[k] = v\n'
            )
        },
    )
    assert rules(rebound) == []

    list_dir = tmp_path / 'list_aug'
    list_dir.mkdir()
    list_aug = write_node(
        list_dir,
        {'IInstance.py': ("_STORE = {'items': []}\ndef f():\n    items = _STORE['items']\n    items += [1]\n")},
    )
    assert rules(list_aug) == ['module-cache']


def test_each_module_cache_check_runs_on_its_own():
    """The three module-cache checks are separate steps: each reads its own tables and reports only its own finding."""
    tree = ast.parse(
        textwrap.dedent(
            """
            import functools

            _SHARED = {}

            class Holder:
                tally = _SHARED

            @functools.lru_cache
            def build(url):
                return url

            def write(config):
                global _URL
                _URL = config['url']
                build(config['url'])

            class IInstance:
                def run(self):
                    self.tally['x'] = 1

            def remember(key):
                _SHARED[key] = 1
            """
        )
    )

    writes = LINT._ContainerWrites(tree)
    assert set(writes.containers) == {'_SHARED'}
    assert writes.class_aliases == {('Holder', 'tally'): ('_SHARED', True)}
    # IInstance.tally is not Holder's: only the write in remember() reaches the container
    assert [(node.lineno, name) for node, name in writes.findings()] == [(23, '_SHARED')]

    module_env = LINT._module_env(tree)
    assert [name for _, name in LINT._global_rebinds(tree, module_env, set(), module_env)] == ['_URL']

    memo = LINT._MemoCalls(tree, frozenset(), set(), set())
    assert [message.split('"')[1] for _, message in memo.findings()] == ['build']


def test_a_function_alias_rebound_in_straight_line_code_no_longer_reaches_the_container(tmp_path):
    # One container a function each, so one function's finding does not hide another's
    node = write_node(
        tmp_path,
        {
            'IInstance.py': (
                '_A = {}\n'
                '_B = {}\n'
                '_C = {}\n'
                '_D = {}\n'
                'def rebound(k):\n'
                '    tmp = _A\n'
                '    tmp = {}\n'
                '    tmp[k] = 1\n'
                '    if k:\n'
                '        tmp.update(x=1)\n'
                'def rebound_in_a_branch(k):\n'
                '    tmp = _B\n'
                '    if k:\n'
                '        tmp = {}\n'
                '    tmp[k] = 1\n'
                'def realiased_after(k):\n'
                '    tmp = _C\n'
                '    tmp = {}\n'
                '    for _ in range(2):\n'
                '        tmp[k] = 1\n'
                '        tmp = _C\n'
                'def written_before(k):\n'
                '    tmp = _D\n'
                '    tmp[k] = 1\n'
                '    tmp = {}\n'
            )
        },
    )
    assert findings(node) == [
        'IInstance.py:15 [module-cache]',
        'IInstance.py:20 [module-cache]',
        'IInstance.py:24 [module-cache]',
    ]


def test_a_function_alias_rebound_to_a_value_that_may_be_the_container_still_reaches_it(tmp_path):
    # Only a new object cuts the alias: a conditional or an unknown call can hand the container back
    node = write_node(
        tmp_path,
        {
            'IInstance.py': (
                '_A = {}\n'
                '_B = {}\n'
                '_C = {}\n'
                'def conditional(flag):\n'
                '    tmp = _A\n'
                '    tmp = _A if flag else {}\n'
                "    tmp['x'] = 1\n"
                'def from_a_call(get):\n'
                '    tmp = _B\n'
                '    tmp = get()\n'
                "    tmp['x'] = 1\n"
                'def a_fresh_copy():\n'
                '    tmp = _C\n'
                '    tmp = dict()\n'
                "    tmp['x'] = 1\n"
            )
        },
    )
    assert sorted(findings(node)) == [
        'IInstance.py:11 [module-cache]',
        'IInstance.py:7 [module-cache]',
    ]


def test_a_function_alias_rebound_through_a_module_level_shadow_of_a_constructor_still_reaches_it(tmp_path):
    # ``dict`` / ``list`` rebound at module scope (a def, or ``global`` plus an assignment) is no longer the
    # builtin: it can hand the container back, so the alias stays
    node = write_node(
        tmp_path,
        {
            'IInstance.py': (
                '_SHARED = {}\n'
                '_OTHER = []\n'
                'def dict():\n'
                '    return _SHARED\n'
                'def write():\n'
                '    tmp = _SHARED\n'
                '    tmp = dict()\n'
                "    tmp['x'] = 1\n"
                'def install():\n'
                '    global list\n'
                '    list = lambda: _OTHER\n'
                'def append():\n'
                '    tmp = _OTHER\n'
                '    tmp = list()\n'
                '    tmp.append(1)\n'
            )
        },
    )
    assert sorted(findings(node)) == [
        'IInstance.py:15 [module-cache]',
        'IInstance.py:8 [module-cache]',
    ]


def test_a_parameter_or_local_named_like_a_module_container_is_not_the_module(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                _CLIENTS = {}

                def remember(_CLIENTS, key):
                    _CLIENTS[key] = 1

                def outer():
                    _CLIENTS = {}

                    def inner(key):
                        _CLIENTS[key] = 1

                    return inner
            """
        },
    )
    assert rules(node) == []


def test_an_annotated_bag_write_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'chat.py': """
                class Chat:
                    def __init__(self, bag):
                        bag['chat']: object = self
            """
        },
    )
    assert rules(node) == ['bag-write']


def test_unpacked_class_level_mutables_are_refused_one_by_one(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    rows, seen, name = [], {}, ''
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [f.rule for f in findings] == ['class-mutable', 'class-mutable']
    assert {f.message.split(' ')[0] for f in findings} == {'IInstance.rows', 'IInstance.seen'}


def test_an_annotated_resource_end_global_never_drops_is_refused(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    client: object

                    def beginGlobal(self):
                        self.client: Client = Client(self.config.host)
            """
        },
    )
    assert rules(node) == ['global-unclosed']


def test_cleanup_in_an_uncalled_nested_function_does_not_count(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def beginGlobal(self):
                        self.client = Client(self.config.host)

                    def endGlobal(self):
                        def later():
                            self.client.close()

                        return later
            """
        },
    )
    assert rules(node) == ['global-unclosed']


def test_a_config_alias_ends_at_its_reassignment(tmp_path):
    services = {
        'title': 'Fixture',
        'protocol': 'fixture://',
        'properties': [{'name': 'maxEdge', 'type': 'integer', 'param': True}],
    }
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def beginGlobal(self):
                        cfg = self.config
                        self.a = cfg.maxEdge
                        cfg = {'maxEdge': 640}
                        self.b = cfg.get('maxEdge')
            """
        },
        services,
    )
    findings = LINT.lint_node(node)
    assert [f.rule for f in findings] == ['param-in-global']
    assert 'self.a' in (node / 'IGlobal.py').read_text(encoding='utf-8').splitlines()[findings[0].line - 1]


def test_caller_writes_are_found_inside_unpacking_and_annotations_are_not_writes(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    caller: object

                    def run(self, values):
                        self.caller: object
                        self.caller, self.name = values
            """
        },
    )
    assert rules(node) == ['caller-write']


def test_sys_modules_of_the_module_itself_is_allowed(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                import sys

                def me():
                    return sys.modules[__name__], sys.modules.get(__name__)
            """
        },
    )
    assert rules(node) == []


def test_a_glb_write_is_not_a_read_but_an_augmented_one_is(tmp_path):
    node = write_node(
        tmp_path,
        {
            'helper.py': """
                def stamp(payload, value):
                    payload.glb = value
                    del payload.pipeType
                    payload.glb += 1
            """
        },
    )
    assert rules(node) == ['glb-pipetype']


def test_an_explicit_global_overrides_an_enclosing_binding(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                _CLIENTS = {}

                def outer():
                    _CLIENTS = {}

                    def inner(key, client):
                        global _CLIENTS
                        _CLIENTS[key] = client

                    return _CLIENTS, inner
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_cleanup_in_a_local_function_end_global_calls_counts(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def beginGlobal(self):
                        self.client = Client(self.config.host)

                    def endGlobal(self):
                        def close_client():
                            self.client.close()
                            self.client = None

                        close_client()
            """
        },
    )
    assert rules(node) == []


def test_a_config_alias_on_either_branch_survives_the_join(tmp_path):
    services = {
        'title': 'Fixture',
        'protocol': 'fixture://',
        'properties': [{'name': 'maxEdge', 'type': 'integer', 'param': True}],
    }
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal:
                    def beginGlobal(self):
                        if self.enabled:
                            cfg = self.config
                        else:
                            cfg = {}
                        self.edge = cfg.get('maxEdge')
                        cfg = {}
                        self.other = cfg.get('maxEdge')
            """
        },
        services,
    )
    findings = LINT.lint_node(node)
    assert [f.rule for f in findings] == ['param-in-global']
    assert 'self.edge' in (node / 'IGlobal.py').read_text(encoding='utf-8').splitlines()[findings[0].line - 1]


_MAX_EDGE_PARAM = {
    'title': 'Fixture',
    'protocol': 'fixture://',
    'properties': [{'name': 'maxEdge', 'type': 'integer', 'param': True}],
}


def _param_reads(tmp_path, body):
    """Lint a beginGlobal body against a schema whose maxEdge is a param; return the flagged source lines."""
    source = 'class IGlobal:\n    def beginGlobal(self):\n' + ''.join(f'        {line}\n' for line in body)
    node = write_node(tmp_path, {'IGlobal.py': source}, _MAX_EDGE_PARAM)
    lines = (node / 'IGlobal.py').read_text(encoding='utf-8').splitlines()
    return [(f.rule, lines[f.line - 1].strip()) for f in LINT.lint_node(node)]


def test_a_while_condition_sees_the_alias_its_body_carries_back(tmp_path):
    assert _param_reads(
        tmp_path,
        ['cfg = {}', "while cfg.get('maxEdge', 0) == 0:", '    cfg = self.config'],
    ) == [('param-in-global', "while cfg.get('maxEdge', 0) == 0:")]


def test_a_while_condition_on_a_local_dict_stays_clean(tmp_path):
    assert (
        _param_reads(
            tmp_path,
            ['cfg = {}', "while cfg.get('maxEdge', 0) == 0:", "    cfg = {'maxEdge': 1}"],
        )
        == []
    )


def test_an_exception_handler_sees_an_alias_from_inside_the_try(tmp_path):
    assert _param_reads(
        tmp_path,
        [
            'cfg = {}',
            'try:',
            '    cfg = self.config',
            '    self.prepare()',
            '    cfg = {}',
            'except RuntimeError:',
            "    self.edge = cfg.get('maxEdge')",
            "self.after = cfg.get('maxEdge')",
        ],
    ) == [('param-in-global', "self.edge = cfg.get('maxEdge')"), ('param-in-global', "self.after = cfg.get('maxEdge')")]


def test_an_exception_leaving_through_finally_carries_the_state_finally_left(tmp_path):
    # The inner finally rebinds cfg before the exception reaches the outer handler: no alias there
    assert (
        _param_reads(
            tmp_path,
            [
                'cfg = {}',
                'try:',
                '    try:',
                '        cfg = self.config',
                '        self.prepare()',
                '    finally:',
                '        cfg = {}',
                'except RuntimeError:',
                "    self.edge = cfg.get('maxEdge')",
            ],
        )
        == []
    )


def test_an_exception_leaving_through_a_finally_that_keeps_the_alias_still_carries_it(tmp_path):
    assert _param_reads(
        tmp_path,
        [
            'cfg = {}',
            'try:',
            '    try:',
            '        cfg = self.config',
            '        self.prepare()',
            '    finally:',
            '        self.cleanup()',
            'except RuntimeError:',
            "    self.edge = cfg.get('maxEdge')",
        ],
    ) == [('param-in-global', "self.edge = cfg.get('maxEdge')")]


def test_the_successful_path_still_applies_the_final_rebinding(tmp_path):
    assert (
        _param_reads(
            tmp_path,
            [
                'try:',
                '    cfg = self.config',
                '    cfg = {}',
                'except RuntimeError:',
                '    raise',
                'else:',
                "    self.edge = cfg.get('maxEdge')",
            ],
        )
        == []
    )


def test_a_finally_block_sees_an_alias_an_exception_leaves(tmp_path):
    assert _param_reads(
        tmp_path,
        [
            'cfg = {}',
            'try:',
            '    cfg = self.config',
            '    if self.enabled:',
            '        raise RuntimeError()',
            '    cfg = {}',
            'finally:',
            "    self.edge = cfg.get('maxEdge')",
        ],
    ) == [('param-in-global', "self.edge = cfg.get('maxEdge')")]


def test_an_exceptional_state_creates_no_finding_after_the_try(tmp_path):
    # Leaving by exception never reaches the next statement: only the normal exit (cfg = {}) flows on
    assert (
        _param_reads(
            tmp_path,
            [
                'cfg = {}',
                'try:',
                '    cfg = self.config',
                '    if self.enabled:',
                '        raise RuntimeError()',
                '    cfg = {}',
                'finally:',
                '    self.done = True',
                "self.after = cfg.get('maxEdge')",
            ],
        )
        == []
    )


def test_an_annotated_alias_is_an_alias_and_a_bare_annotation_is_not(tmp_path):
    assert _param_reads(
        tmp_path,
        [
            'cfg: object = self.config',
            "self.edge = cfg.get('maxEdge')",
            "other = {'maxEdge': 1}",
            'other: object',
            "self.other = other.get('maxEdge')",
        ],
    ) == [('param-in-global', "self.edge = cfg.get('maxEdge')")]


def test_a_handler_type_is_read_with_the_alias_in_effect(tmp_path):
    """An except clause's type runs where it stands: a param read through an alias in it is refused."""
    assert _param_reads(
        tmp_path,
        [
            'cfg = self.config',
            'try:',
            '    self.prepare()',
            "except cfg.get('maxEdge', OSError):",
            '    pass',
        ],
    ) == [('param-in-global', "except cfg.get('maxEdge', OSError):")]


@pytest.mark.parametrize('argv', [['--all'], ['no-such-node-dir'], ['--all', 'no-such-root']])
def test_the_cli_refuses_what_it_cannot_lint(monkeypatch, argv):
    monkeypatch.setattr(LINT.sys, 'argv', ['lint-node-code.py', *argv])
    with pytest.raises(SystemExit) as stopped:
        LINT.main()
    assert stopped.value.code == 2


# =============================================================================
# The flush hook: named flush, releasing nothing; close releases without raising
# =============================================================================


def _flagged(node: Path, name: str = 'IInstance.py') -> list:
    """Return ``(rule, source line)`` for each finding in one file of a fixture node."""
    lines = (node / name).read_text(encoding='utf-8').splitlines()
    return [(f.rule, lines[f.line - 1].strip()) for f in LINT.lint_node(node)]


def test_a_closing_hook_on_an_instance_class_is_refused(tmp_path):
    """The flush hook under its older name is refused on a node's instance class, by name or by base."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                class Shared(IInstanceBase):
                    def closing(self):
                        pass

                class IInstance(Shared):
                    def closing(self):
                        pass

                class Helper:
                    def closing(self):
                        pass
            """
        },
    )
    # Both instance classes (one only by its base) are refused, each by name; a class of another kind is not a node hook
    assert [(f.rule, f.message.split(':')[0]) for f in LINT.lint_node(node)] == [
        ('closing-hook', 'Shared.closing'),
        ('closing-hook', 'IInstance.closing'),
    ]


def test_a_release_inside_flush_is_refused(tmp_path):
    """Every kind of release the rule names is refused inside flush, one finding each."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                import os
                import shutil
                from shutil import rmtree

                class IInstance:
                    def flush(self):
                        self.handle.close()
                        self.client.disconnect()
                        self.worker.stop()
                        self.proc.kill()
                        self.lock.release()
                        self.path.unlink()
                        self.scratch.cleanup()
                        os.remove(self.tmp)
                        shutil.rmtree(self.folder)
                        rmtree(self.folder)
                        del self.client
            """
        },
    )
    assert [rule for rule, _ in _flagged(node)] == ['flush-release'] * 11


def test_a_release_in_a_method_flush_calls_is_refused(tmp_path):
    """A release in a method flush reaches through self.<m>() is refused; one flush never calls is not."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def flush(self):
                        self._emit()
                        self._discard()

                    def _emit(self):
                        self.instance.writeText(self.text)

                    def _discard(self):
                        self.tmp_file.close()

                    def _unreached(self):
                        self.other.close()
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [(f.rule, f.message.split(':')[0]) for f in findings] == [
        ('flush-release', '.close() in _discard, which flush calls')
    ]


def test_a_release_in_flush_with_a_reason_on_its_line_is_allowed(tmp_path):
    """The flush-release-ok marker exempts its own line only."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def flush(self):
                        probe = open(self.path, 'rb')
                        self.instance.writeText(probe.read())
                        probe.close()  # flush-release-ok: a file this flush opened and read, never held
                        self.handle.close()
            """
        },
    )
    assert _flagged(node) == [('flush-release', 'self.handle.close()')]


def test_the_flush_release_marker_counts_only_in_a_comment_with_a_reason(tmp_path):
    """The marker exempts a release only from its line's comment, and only with a reason after it."""
    # Refused: a marker with no reason, and one inside a string; exempt: a marker later in a comment
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def flush(self):
                        self.handle.close()  # flush-release-ok:
                        self.proc.kill('# flush-release-ok: a string, not a comment')
                        self.lock.release()  # noqa: E501  # flush-release-ok: a lock this flush took itself
            """
        },
    )
    assert _flagged(node) == [
        ('flush-release', 'self.handle.close()  # flush-release-ok:'),
        ('flush-release', "self.proc.kill('# flush-release-ok: a string, not a comment')"),
    ]


def test_releases_in_close_and_container_writes_in_flush_are_clean(tmp_path):
    """Guarded releases in close pass, and a list's remove or a set's discard in flush is no release."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                import os

                class IInstance:
                    def flush(self):
                        pending, self.pending = self.pending, []
                        pending.remove(None)
                        self.seen.discard('x')
                        self.instance.writeAnswers(pending)

                    def close(self):
                        try:
                            self.handle.close()
                        except OSError as e:
                            warning(f'could not close: {e}')
                        try:
                            os.remove(self.tmp)
                        except OSError as e:
                            warning(f'could not delete: {e}')
                        del self.handle
            """
        },
    )
    assert LINT.lint_node(node) == []


def test_an_unguarded_release_in_close_is_refused(tmp_path):
    """A release close runs outside try/except is refused, in close or in a method it calls."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        self.handle.close()
                        if self.proc:
                            self._stop()
                        try:
                            self._drop()
                        except OSError as e:
                            warning(str(e))
                            self.tmp.unlink()
                        finally:
                            self.lock.release()

                    def _stop(self):
                        self.proc.kill()

                    def _drop(self):
                        self.folder.cleanup()
            """
        },
    )
    # The guarded try body (and _drop, which only it calls) is fine; its handler and finally are not guarded
    assert _flagged(node) == [
        ('close-unguarded', 'self.handle.close()'),
        ('close-unguarded', 'self.tmp.unlink()'),
        ('close-unguarded', 'self.lock.release()'),
        ('close-unguarded', 'self.proc.kill()'),
    ]


def test_a_definition_in_close_is_refused_and_not_followed(tmp_path):
    """A function, lambda or class defined in close, or in a method close calls, is refused; close-unguarded does not look inside it."""
    # unused's default releases as close defines it, drop and the lambda release when called: each is
    # refused where it is defined and none of their releases is followed. flush may define a local function
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        def drop():
                            self.handle.close()

                        def unused(result=self.cache.close()):
                            pass

                        later = lambda: self.other.close()
                        drop()
                        later()
                        self._sweep()

                    def _sweep(self):
                        class Sweeper:
                            pass

                    def flush(self):
                        def emit():
                            self.instance.writeText('x')

                        emit()
            """
        },
    )
    assert _flagged(node) == [
        ('unsupported-construct', 'def drop():'),
        ('unsupported-construct', 'def unused(result=self.cache.close()):'),
        ('unsupported-construct', 'later = lambda: self.other.close()'),
        ('unsupported-construct', 'class Sweeper:'),
    ]


def test_a_try_whose_handlers_let_a_release_fail_guards_nothing(tmp_path):
    """A handler naming only exceptions no release raises, or one that raises, leaves its try body unguarded."""
    # Two refused (ValueError lets OSError through; a re-raise lets everything through) and two
    # guarded (a tuple with OSError in it; a library's own error, which no static check can rule out)
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except ValueError:
                            pass
                        try:
                            self.proc.kill()
                        except OSError:
                            raise
                        try:
                            self.tmp.unlink()
                        except (KeyError, OSError) as e:
                            warning(str(e))
                        try:
                            self.client.close()
                        except client_errors.ClientError:
                            pass
            """
        },
    )
    assert _flagged(node) == [('close-unguarded', 'self.handle.close()'), ('close-unguarded', 'self.proc.kill()')]


def test_a_raising_handler_ahead_of_a_containing_one_leaves_its_try_body_unguarded(tmp_path):
    """The first handler a release's failure may enter decides; a handler it never enters does not."""
    # Refused: an OSError enters the re-raising handler before the one that would contain it.
    # Guarded: a ValueError handler never receives a release's failure, so the next handler decides
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except OSError:
                            raise
                        except Exception:
                            pass
                        try:
                            self.proc.kill()
                        except ValueError:
                            raise
                        except Exception as e:
                            warning(str(e))
            """
        },
    )
    assert _flagged(node) == [('close-unguarded', 'self.handle.close()')]


def test_a_qualified_exception_spelled_like_a_builtin_guards_nothing(tmp_path):
    """A library's own ValueError cannot be told from the built-in, so a try whose handlers reach one guards nothing."""
    # Refused: a qualified handler reached first, re-raising or not. Guarded: a handler ahead of it
    # decides, so it is never reached
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except client_errors.ValueError:
                            raise
                        except Exception:
                            pass
                        try:
                            self.proc.kill()
                        except client_errors.KeyError:
                            pass
                        try:
                            self.tmp.unlink()
                        except Exception:
                            pass
                        except client_errors.ValueError:
                            raise
            """
        },
    )
    assert _flagged(node) == [('close-unguarded', 'self.handle.close()'), ('close-unguarded', 'self.proc.kill()')]


def test_a_handler_that_names_a_failure_type_guards_whatever_else_it_names(tmp_path):
    """R97: a handler naming OSError decides, and one that may be a library's ValueError and raises nothing passes on."""
    # Guarded both: OSError makes the first handler a guard however client_errors.ValueError resolves; in the
    # second try the qualified handler contains the failure or passes it to the handler catching Exception
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except (OSError, client_errors.ValueError):
                            pass
                        try:
                            self.proc.kill()
                        except client_errors.ValueError:
                            pass
                        except Exception:
                            pass
            """
        },
    )
    assert _flagged(node) == []


def test_an_imported_name_spelled_like_a_builtin_may_be_a_librarys_own_exception(tmp_path):
    """R97: ``from client_errors import ValueError`` re-raised lets a release's failure out, as the qualified name does."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from client_errors import ValueError

                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except ValueError:
                            raise
                        except Exception:
                            pass
            """
        },
    )
    assert _flagged(node) == [('close-unguarded', 'self.handle.close()')]


def test_a_name_imported_from_builtins_is_still_the_builtin(tmp_path):
    """CodeRabbit on #3606: ``from builtins import ValueError`` names the built-in, so the handler after it guards."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from builtins import ValueError

                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except ValueError:
                            raise
                        except Exception:
                            pass
            """
        },
    )
    assert _flagged(node) == []


def test_an_import_in_another_function_does_not_bind_a_handlers_name(tmp_path):
    """CodeRabbit on #3606: ``from client_errors import ValueError`` in a helper leaves close's ValueError the built-in."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                def helper():
                    from client_errors import ValueError
                    return ValueError

                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except ValueError:
                            raise
                        except Exception:
                            pass
            """
        },
    )
    assert _flagged(node) == []


def test_a_match_statement_is_refused_and_not_followed(tmp_path):
    """A match anywhere in node code is one finding of its own, and the rules that follow statements do not look inside it."""
    # The param read through cfg in beginGlobal's case and the release in close's case are not followed
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IGlobal:
                    def beginGlobal(self):
                        cfg = self.config
                        match self.mode:
                            case 'fast':
                                self.edge = cfg.get('maxEdge')

                class IInstance:
                    def close(self):
                        match self.mode:
                            case _:
                                self.handle.close()

                    def describe(self):
                        match self.mode:
                            case _:
                                return 'mode'
            """
        },
        _MAX_EDGE_PARAM,
    )
    lines = (node / 'IInstance.py').read_text(encoding='utf-8').splitlines()
    matches = [number for number, line in enumerate(lines, start=1) if line.strip() == 'match self.mode:']
    findings = LINT.lint_node(node)
    assert [(f.rule, f.line) for f in findings] == [('unsupported-construct', number) for number in matches]
    assert all('use if/elif' in f.message for f in findings)


@pytest.mark.skipif(sys.version_info < (3, 11), reason='except* needs Python 3.11')
def test_a_try_with_except_star_is_refused_and_not_followed(tmp_path):
    """A try with except* is one finding of its own; close-unguarded does not look inside it."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        try:
                            self.handle.close()
                        except* OSError:
                            pass
            """
        },
    )
    findings = LINT.lint_node(node)
    assert _flagged(node) == [('unsupported-construct', 'try:')]
    assert 'use except' in findings[0].message


def test_a_release_in_a_handler_type_is_refused(tmp_path):
    """A handler's type is evaluated outside its try's guard: a release in a method it calls is refused."""
    # The try body stays guarded: a type computed at run time may catch anything, and the handler raises nothing
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def close(self):
                        try:
                            self.tmp.unlink()
                        except self._failures() as e:
                            warning(str(e))

                    def _failures(self):
                        self.lock.release()
                        return OSError
            """
        },
    )
    assert _flagged(node) == [('close-unguarded', 'self.lock.release()')]


# =============================================================================
# state-key
# =============================================================================


def test_a_state_key_without_the_nodes_provider_is_refused(tmp_path):
    # The fixture's provider is "fixture" (its protocol, fixture://)
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                _KEY = 'sessions'

                class IInstance(IInstanceBase):
                    def writeText(self, text):
                        self.state.put('window', [text])
                        self.state.get(_KEY)
                        with self.state.lock(f'series:{text}'):
                            pass
                        self.state.at('@team').incr('count')
                        self.state.delete(key='fixturex.y')
                        self.state.get('other' + text)
            """
        },
    )
    assert rules(node) == ['state-key'] * 6


def test_a_key_named_by_the_provider_passes_and_a_run_time_key_is_not_checked(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                _KEY = 'fixture.sessions'

                class IInstance(IInstanceBase):
                    def writeText(self, text):
                        key = text.upper()
                        self.state.put('fixture.window', [text])
                        self.state.get(_KEY)
                        with self.state.at('@org').lock(f'fixture.series:{text}'):
                            pass
                        self.state.incr(f'{text}.count')
                        self.state.get(key)
                        self.state.get('fix' + text)
                        self.store.state.get('window')
                        self.files.read('window')
            """
        },
    )
    assert LINT.lint_node(node) == []


def test_a_local_name_is_not_the_module_constant_it_shadows(tmp_path):
    """A parameter or local named like a module constant is its own run-time value; the constant is still checked."""
    # One module constant, KEY, read through a parameter, a local, a nested function's
    # enclosing binding, and once as the module's own (the one finding)
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                KEY = 'legacy'

                class IInstance(IInstanceBase):
                    def run(self, KEY):
                        self.state.get(KEY)

                    def rebound(self, text):
                        KEY = 'fixture.' + text
                        self.state.put(KEY, 1)

                    def nested(self, KEY):
                        def inner():
                            return self.state.get(KEY)
                        return inner()

                    def module_constant(self):
                        self.state.get(KEY)
            """
        },
    )
    # The one finding is the read inside module_constant, on the line after its def
    lines = (node / 'IInstance.py').read_text(encoding='utf-8').splitlines()
    module_read = lines.index('    def module_constant(self):') + 2
    findings = LINT.lint_node(node)
    assert [(f.rule, f.line) for f in findings] == [('state-key', module_read)]
    assert 'legacy' in str(findings[0])


def test_a_comprehension_target_does_not_rebind_the_module_constant(tmp_path):
    """A comprehension's target binds only inside it: the module constant of that name is still checked outside it."""
    # A module-level and a function-level comprehension both name their target KEY; the read after
    # them is the module's 'legacy' (the one finding)
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                KEY = 'legacy'
                LABELS = [KEY for KEY in ('label',)]

                class IInstance(IInstanceBase):
                    def run(self):
                        names = [KEY.upper() for KEY in LABELS]
                        self.state.get(KEY)
            """
        },
    )
    findings = LINT.lint_node(node)
    assert _flagged(node) == [('state-key', 'self.state.get(KEY)')]
    assert '"legacy"' in findings[0].message


def test_a_comprehension_target_read_inside_it_is_its_own_value(tmp_path):
    """R97: inside the comprehension KEY is its loop variable, known only at run time, never the module's 'legacy'."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                KEY = 'legacy'

                class IInstance(IInstanceBase):
                    def run(self):
                        return [self.state.get(KEY) for KEY in ('fixture.a', 'fixture.b')]
            """
        },
    )
    assert _flagged(node) == []


def test_a_subscript_comprehension_target_still_writes_the_module_container(tmp_path):
    """CodeRabbit on #3606: ``for _CLIENTS[0] in ...`` reads the module's _CLIENTS and writes into it."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from rocketlib import IGlobalBase

                _CLIENTS = [0]

                class IGlobal(IGlobalBase):
                    def beginGlobal(self):
                        self.sizes = [_CLIENTS.append(1) for _CLIENTS[0] in (2, 3)]

                    def endGlobal(self):
                        self.sizes = None
            """
        },
    )
    assert rules(node) == ['module-cache']


def test_a_comprehension_target_expression_runs_in_the_comprehension(tmp_path):
    """CodeRabbit on #3606: a later target's ``_CLIENTS.setdefault`` is the comprehension's own dict, not the module's."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from rocketlib import IGlobalBase

                _CLIENTS = []

                class IGlobal(IGlobalBase):
                    def beginGlobal(self):
                        self.seen = [
                            _CLIENTS
                            for _CLIENTS in ({},)
                            for _CLIENTS[_CLIENTS.setdefault('seen', 0)] in (2,)
                        ]

                    def endGlobal(self):
                        self.seen = None
            """
        },
    )
    assert rules(node) == []


def test_a_comprehension_target_spelled_like_a_module_container_is_not_the_container(tmp_path):
    """R97: a write to a comprehension's own loop variable is no write to the module's container of that name."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from rocketlib import IGlobalBase

                _CLIENTS = []

                class IGlobal(IGlobalBase):
                    def beginGlobal(self):
                        self.sizes = [_CLIENTS.append(1) for _CLIENTS in ([], [])]

                    def endGlobal(self):
                        self.sizes = None
            """
        },
    )
    assert rules(node) == []


def test_a_module_constant_rebound_at_run_time_is_not_checked_at_its_old_literal(tmp_path):
    """A module name bound to a literal, then to anything else, is a run-time key; the last literal binding wins."""
    # Three names rebound to run-time values (a call, an unpacking, an augmented assignment) pass;
    # one rebound to another literal is checked at that literal (the one finding)
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                KEY = 'legacy'
                KEY = make_key()
                OTHER = 'legacy'
                OTHER, SPARE = make_pair()
                COUNT = 'legacy'
                COUNT += suffix()
                LAST = 'fixture.first'
                LAST = 'stale'

                class IInstance(IInstanceBase):
                    def run(self):
                        self.state.get(KEY)
                        self.state.get(OTHER)
                        self.state.get(COUNT)
                        self.state.get(LAST)
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [f.rule for f in findings] == ['state-key'] and '"stale"' in findings[0].message


def test_a_bare_module_annotation_keeps_the_constant_it_annotates(tmp_path):
    """An annotation without a value assigns nothing, so its name keeps its literal; one with a value rebinds it."""
    # KEY keeps 'legacy' through its bare annotation (the one finding); OTHER is rebound at run time
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                KEY = 'legacy'
                KEY: str
                OTHER = 'legacy'
                OTHER: str = make_key()

                class IInstance(IInstanceBase):
                    def run(self):
                        self.state.get(KEY)
                        self.state.get(OTHER)
            """
        },
    )
    assert _flagged(node) == [('state-key', 'self.state.get(KEY)')]


def test_a_key_known_whole_from_its_pieces_is_checked_whole(tmp_path):
    """A concatenation or an f-string of known pieces, in a call or in a module constant, is checked as the whole key it spells."""
    # Refused: fixturex.y spelled three ways. Passing: fixture.y spelled the same ways, and two keys
    # whose known start, fixture, a run-time piece can still complete with the dot
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                _BASE = 'fixture'
                _WRONG = _BASE + 'x.y'
                _RIGHT = f'{_BASE}.y'

                class IInstance(IInstanceBase):
                    def writeText(self, text):
                        self.state.get('fix' + 'turex.y')
                        self.state.get(f'{_BASE}x.y')
                        self.state.get(_WRONG)
                        self.state.get('fix' + 'ture.y')
                        self.state.get(f'{_BASE}.y')
                        self.state.get(_RIGHT)
                        self.state.get('fix' + 'ture' + text)
                        self.state.get(f'{_BASE}{text}')
            """
        },
    )
    assert _flagged(node) == [
        ('state-key', "self.state.get('fix' + 'turex.y')"),
        ('state-key', "self.state.get(f'{_BASE}x.y')"),
        ('state-key', 'self.state.get(_WRONG)'),
    ]


def test_an_empty_key_known_whole_is_refused(tmp_path):
    """The empty key names no provider, so it is refused; a key that only starts empty is built at run time."""
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                from rocketlib import IInstanceBase

                class IInstance(IInstanceBase):
                    def writeText(self, text):
                        self.state.get('')
                        self.state.put('' + text, 1)
                        self.state.incr(f'{text}')
            """
        },
    )
    assert _flagged(node) == [('state-key', "self.state.get('')")]


def test_each_provider_a_package_declares_may_name_its_keys(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance:
                    def writeText(self, text):
                        self.state.put('fixture.a', 1)
                        self.state.put('second.b', 2)
                        self.state.put('third.c', 3)
            """
        },
    )
    (node / 'services.second.json').write_text(
        json.dumps({'title': 'Second', 'protocol': 'second://', 'properties': []}), encoding='utf-8'
    )
    findings = LINT.lint_node(node)
    assert [f.rule for f in findings] == ['state-key']
    assert '"third.c"' in findings[0].message and 'fixture. or second.' in findings[0].message


# =============================================================================
# What the lint accepts
# =============================================================================


def test_a_conforming_node_is_clean(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                import threading

                from rocketlib import IGlobalBase, debug

                from ai.common.models import Detector

                _MODES = {'fast': 1, 'slow': 2}
                _LOCK = threading.Lock()

                class IGlobal(IGlobalBase):
                    provider: str = ''

                    def beginGlobal(self):
                        self.provider = self.config.node.provider
                        self.mode = _MODES[self.config.mode]
                        self.client = Client(self.config.host)
                        self.model = Detector(backend=self.config.model)
                        debug('ready')

                    def endGlobal(self):
                        self.client.close()
                        self.client = None
                        self.model = None
            """,
            'IInstance.py': """
                from rocketlib import IInstanceBase

                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        self.rows = []

                    def writeText(self, text):
                        self.rows.append(text[: self.settings.maxEdge])
            """,
        },
    )
    assert LINT.lint_node(node) == []


# =============================================================================
# model-load and other-node-import (R27)
# =============================================================================


def test_a_model_library_imported_in_node_code_is_refused(tmp_path):
    """Every way of importing one: a statement, a from-import, importlib and __import__, at module scope or in a function."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                import importlib
                import torch
                from transformers import AutoModel

                def build():
                    import mediapipe.tasks
                    kokoro = importlib.import_module('kokoro')
                    return __import__('easyocr'), kokoro
            """
        },
    )
    assert rules(node) == ['model-load'] * 5


def test_from_pretrained_is_refused_except_on_an_ai_common_models_facade(tmp_path):
    """A facade's from_pretrained (CLIPModel) is the model library's door; anything else's loads the model here."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from ai.common.models import CLIPModel
                from some_library import Model

                def build(name, loader):
                    clip = CLIPModel.from_pretrained(name, output_spec=[])
                    other = Model.from_pretrained(name)
                    nested = loader.models.Encoder.from_pretrained(name)
                    return clip, other, nested
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [(f.rule, f.line) for f in findings] == [('model-load', 7), ('model-load', 8)]


def test_a_tensor_free_library_and_a_facade_are_not_model_loads(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                import numpy
                from ai.common.models import Detector, Kokoro

                def build():
                    return Detector(backend='rtdetr'), Kokoro('a'), numpy.zeros(1)
            """
        },
    )
    assert rules(node) == []


def test_another_nodes_code_is_refused_and_nodes_core_and_the_own_package_are_not(tmp_path):
    """embedding_video once imported embedding_image's class; shared code lives in nodes.core or ai.common."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                import nodes.other_node.helpers
                from nodes.embedding_image.embedding import Embedding
                from nodes.core.gcp_auth import get_gcp_credentials
                from nodes.fixture_node.mode import is_local
                from .mode import LOCAL
                from ..embedding_image import embedding
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [(f.rule, f.line) for f in findings] == [
        ('other-node-import', 2),
        ('other-node-import', 3),
        ('other-node-import', 7),
    ]


def test_an_alias_of_import_module_imports_by_name_too(tmp_path):
    """CodeRabbit on #3628: `from importlib import import_module as load_module` loads a model as import_module does."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from importlib import import_module as load_module

                def build():
                    return load_module('kokoro')
            """
        },
    )
    assert rules(node) == ['model-load']


def test_a_facade_exempts_only_the_calls_that_see_its_binding(tmp_path):
    """CodeRabbit on #3628: a facade imported in one function does not exempt the module's own binding of that name."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from some_library import Model

                def first():
                    from ai.common.models import CLIPModel as Model
                    return Model.from_pretrained('a')

                def second():
                    return Model.from_pretrained('b')
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [(f.rule, f.line) for f in findings] == [('model-load', 9)]


def test_a_facade_reached_through_the_models_module_is_not_a_model_load(tmp_path):
    """CodeRabbit on #3628: `models.CLIPModel.from_pretrained` through `import ai.common.models as models` is a facade's."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                import ai.common.models as models
                import ai.common.models
                from ai.common import models as common_models

                def build(name):
                    a = models.CLIPModel.from_pretrained(name)
                    b = ai.common.models.CLIPModel.from_pretrained(name)
                    c = common_models.ViTModel.from_pretrained(name)
                    d = ai.other.Model.from_pretrained(name)
                    return a, b, c, d
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [(f.rule, f.line) for f in findings] == [('model-load', 10)]


def test_a_node_imported_by_name_from_nodes_is_another_nodes_code(tmp_path):
    """CodeRabbit on #3628: `from nodes import embedding_image` names the node in what it imports."""
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from nodes import embedding_image
                from nodes import core, fixture_node
            """
        },
    )
    findings = LINT.lint_node(node)
    assert [(f.rule, f.line) for f in findings] == [('other-node-import', 2)]


# =============================================================================
# The catalog
# =============================================================================


#: Nodes that still key what they keep by the caller's identity, each with the
#: one finding its move to self.state removes (plan 12; the stateful-node PRs
#: after C.26). A node leaves this table in the PR that moves it: the test
#: below fails as soon as the finding is gone and the entry is not.
IDENTITY_PERSISTERS: dict = {}

#: Nodes whose VENDOR keeps memory per person and is sent the caller's user id
#: as that person's scope, each with its findings. The vendor's store is not
#: the server's, so self.state / self.files cannot key it: xTrace Memory
#: stores and recalls each caller's memory under their own user id by design
#: (it replaced a configured User id that pooled every caller under one user).
#: The node reads the id once, in IInstance._call_options, where both findings
#: sit (passed to SimpleNamespace, stored on ._call); an identity read anywhere
#: else in the node is a finding the entry does not list, and fails the test.
VENDOR_USER_SCOPES = {
    'tool_xtrace_memory': ['tool_xtrace_memory/IInstance.py: identity-persist'] * 2,
}

#: Test-only nodes that break a rule ON PURPOSE, each with the findings it
#: exists to make: the doors probe writes into its own caller, and forges the
#: caller of a sub-pipe it opens, so the rung test can show the runtime refuses
#: (or only mislabels) what this lint refuses at build time. An entry never
#: shrinks by a fix; it changes only when the probe's attempts do.
BOUNDARY_PROBES = {
    'test_doors': ['test_doors/IInstance.py: caller-write', 'test_doors/IInstance.py: caller-write'],
}

#: Nodes whose state keys do not yet start with their provider, each with the
#: findings renaming its keys removes (one pool of keys per scope: a key is
#: named <provider>.<key>). A node leaves this table in the change that
#: renames its keys: the test below fails as soon as a finding is gone and its
#: entry is not.
STATE_KEY_UNPREFIXED: dict = {}


#: Nodes whose ``requests`` session carries its own copy of the refusing cookie policy instead of
#: being built by ``ai.common.utils.no_cookie_session``. Each keeps no cookie between calls, and
#: each still keeps one through a redirect, which the helper's session does not: ``requests``
#: prepares every request with a store of its own under the default policy. A node leaves this
#: table in the change that moves it to the helper, and the test below fails as soon as a finding
#: is gone and its entry is not.
#:
#: All seven left it together, which is what empty means here: every ``requests.Session`` a node
#: BUILDS is the helper's now, so a new entry would be a new node taking the old shape. It says
#: nothing about the session ``requests`` builds for itself when a node calls ``requests.request``
#: or ``requests.get`` with no session at all -- that one takes the environment and the default
#: cookie policy, and the rule does not read it yet.
SESSIONS_WITH_THEIR_OWN_POLICY: dict = {}


#: The shared library, which every node imports and which the node-folder run does not look at.
COMMON_ROOT = Path(__file__).parents[1] / 'packages' / 'ai' / 'src' / 'ai' / 'common'

#: The HTTP sessions the shared helpers build on purpose, because building them IS what they are
#: for: a node calls these instead of building its own. Each is the subclass that carries the rule
#: -- no_env_http's refuses every cookie store it makes, pinned_http's pins the addresses it may
#: reach -- so the rule reporting them is the rule working, not a defect to fix.
#:
#: One row per allowed finding, keyed by the file, the function it is written in and the rule.
#: Allowing a FILE instead was the mistake: it skipped every finding in these two, so a new bare
#: call added to either would have been waved through by a table that was meant to name two
#: deliberate ones. The symbol rather than the line so that editing a helper above it does not
#: fail the test, while a call added anywhere else in the file does.
COMMON_CLIENT_FINDINGS = {
    ('common/utils/no_env_http.py', 'no_cookie_session', 'http-client'): (
        'the helper whose session every node is told to use'
    ),
    ('common/utils/pinned_http.py', 'pinned_session', 'http-client'): (
        'the helper that pins a session to validated addresses'
    ),
}


def enclosing_symbol(tree: ast.AST, line: int) -> str:
    """The innermost function or class ``line`` sits in, by name, or ``'<module>'``.

    What a finding is ABOUT survives an edit elsewhere in the file, which a line number does not.
    """
    best = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.lineno <= line <= (node.end_lineno or node.lineno):
                if best is None or node.lineno > best.lineno:
                    best = node
    return best.name if best is not None else '<module>'


def test_the_shared_library_follows_the_client_rules_too():
    """The two client rules run over ``ai/common``, which is where the last bare call hid.

    The node-folder run reads node packages, so a bare ``requests.post`` in a shared helper every
    node calls was invisible to it -- which is exactly how ``http_retry``'s two survived. These
    rules are about where a credential goes, and the shared library sends credentials, so it is
    held to them as well.

    Only the client rules run here: ``ai/common`` is not a node package, so the rules about an
    IGlobal's lifetime or a node's own state have nothing to say about it and would report noise.
    """
    found: dict = {}
    for path in sorted(COMMON_ROOT.rglob('*.py')):
        if '__pycache__' in path.parts:
            continue
        rel = path.relative_to(COMMON_ROOT.parent).as_posix()
        tree = ast.parse(path.read_text(encoding='utf-8'))
        lint = LINT.FileLint(path, rel, tree, set(), set())
        lint.http_client()
        lint.urllib_proxy()
        for finding in lint.findings:
            key = (rel, enclosing_symbol(tree, finding.line), finding.rule)
            found.setdefault(key, []).append(f'{rel}:{finding.line} [{finding.rule}] {finding.message}')

    unexpected = sorted(row for key in found if key not in COMMON_CLIENT_FINDINGS for row in found[key])
    assert unexpected == [], 'the shared library sends credentials too:\n' + '\n'.join(unexpected)

    # The other direction, so the table cannot rot into a list of things that no longer happen: an
    # allowance that stops firing is an allowance nobody is reading, and the next real finding in
    # that helper would be waved through by it.
    stale = sorted(key for key in COMMON_CLIENT_FINDINGS if key not in found)
    assert stale == [], 'these allowances no longer match anything and should go:\n' + '\n'.join(map(str, stale))


@pytest.mark.parametrize('node', LINT.node_dirs(NODES_ROOT), ids=lambda p: p.name)
def test_every_catalog_node_is_clean(node):
    findings = LINT.lint_node(node)
    expected = (
        IDENTITY_PERSISTERS.get(node.name, [])
        + VENDOR_USER_SCOPES.get(node.name, [])
        + BOUNDARY_PROBES.get(node.name, [])
        + STATE_KEY_UNPREFIXED.get(node.name, [])
        + SESSIONS_WITH_THEIR_OWN_POLICY.get(node.name, [])
    )
    assert [f'{f.path}: {f.rule}' for f in findings] == expected, '\n'.join(str(f) for f in findings)


# =============================================================================
# outbound-client: a finding, counted in the run's exit, outside the named exceptions
# =============================================================================

_OWN_CLIENT_SETTINGS = """
import ssl

import certifi
import httpx

from ai.common.utils import no_cookies


class IGlobal:
    def beginGlobal(self):
        self.client = httpx.Client(
            trust_env=False, verify=ssl.create_default_context(cafile=certifi.where()), cookies=no_cookies()
        )

    def endGlobal(self):
        self.client.close()
"""


def test_a_clients_own_environment_and_roots_are_findings(tmp_path):
    node = write_node(tmp_path, {'IGlobal.py': _OWN_CLIENT_SETTINGS})
    warnings = []
    found = LINT.lint_node(node, warnings)
    # Among the findings a caller counts, and none left among the warnings
    assert warnings == []
    assert sorted((f.rule, f.line, f.message.split(' in node code')[0]) for f in found) == [
        ('outbound-client', 13, 'certifi.where()'),
        ('outbound-client', 13, 'ssl.create_default_context()'),
        ('outbound-client', 13, 'trust_env='),
        ('outbound-client', 13, 'verify='),
    ]
    assert all('ai.common.utils.outbound' in f.message for f in found)


def test_a_run_with_an_outbound_client_finding_fails(tmp_path, monkeypatch, capsys):
    node = write_node(tmp_path, {'IGlobal.py': _OWN_CLIENT_SETTINGS})
    monkeypatch.setattr(LINT.sys, 'argv', ['lint-node-code.py', str(node)])
    with pytest.raises(SystemExit) as ended:
        LINT.main()
    out = capsys.readouterr().out
    assert ended.value.code == 1
    assert 'warning: ' not in out and out.count('[outbound-client]') == 4
    assert '4 finding(s), 0 warning(s)' in out


_HELPER_OWN_KEYWORDS = """
import httpx

from ai.common.utils import no_cookies


class IGlobal:
    def beginGlobal(self):
        from ai.common.utils import outbound
        from ai.common.utils.outbound import httpx_kwargs, ssl_context

        # The helper's own keyword, and a client's verify built by the helper (both forms of the import)
        self.sync = httpx.Client(**httpx_kwargs(verify=True), cookies=no_cookies())
        self.pinned = httpx.Client(**httpx_kwargs(), verify=ssl_context(extra_pem=self.ca), cookies=no_cookies())
        self.other = httpx.Client(**httpx_kwargs(), verify=outbound.ssl_context(system_store=True), cookies=no_cookies())
        trust = ssl_context(extra_pem=self.ca)
        self.named = httpx.Client(**httpx_kwargs(), verify=trust, cookies=no_cookies())

    def endGlobal(self):
        self.sync.close()
        self.pinned.close()
        self.other.close()
        self.named.close()
"""


def test_the_outbound_helpers_own_keywords_and_a_verify_they_built_are_not_findings(tmp_path):
    node = write_node(tmp_path, {'IGlobal.py': _HELPER_OWN_KEYWORDS})
    assert [f for f in LINT.lint_node(node) if f.rule == 'outbound-client'] == []


def test_a_verify_from_a_nodes_own_function_named_like_the_helper_is_still_a_finding(tmp_path):
    # Only ai.common.utils.outbound's ssl_context carries the operator's roots; a local one of that name does not
    source = _HELPER_OWN_KEYWORDS.replace(
        'from ai.common.utils.outbound import httpx_kwargs, ssl_context\n',
        """from ai.common.utils.outbound import httpx_kwargs\n
        def ssl_context(**_):
            import ssl

            return ssl.SSLContext()
""",
    )
    node = write_node(tmp_path, {'IGlobal.py': source})
    messages = [f.message.split(' in node code')[0] for f in LINT.lint_node(node) if f.rule == 'outbound-client']
    assert 'verify=' in messages and 'ssl.SSLContext()' in messages


def test_a_verify_name_bound_from_anything_but_the_helper_is_still_a_finding(tmp_path):
    source = _HELPER_OWN_KEYWORDS.replace(
        '        trust = ssl_context(extra_pem=self.ca)\n',
        """        trust = ssl_context(extra_pem=self.ca)
        if self.loose:
            trust = False
""",
    )
    node = write_node(tmp_path, {'IGlobal.py': source})
    assert [f.message.split(' in node code')[0] for f in LINT.lint_node(node) if f.rule == 'outbound-client'] == [
        'verify='
    ]


def outbound_findings(tmp_path, source):
    """The outbound-client findings for one IGlobal.py, as the text before ' in node code', with their lines."""
    node = write_node(tmp_path, {'IGlobal.py': source})
    return [(f.message.split(' in node code')[0], f.line) for f in LINT.lint_node(node) if f.rule == 'outbound-client']


def test_a_helpers_verify_false_is_still_a_finding(tmp_path):
    # httpx_kwargs(verify=False) turns certificate checking off: the one helper keyword that is not the operator's trust
    source = _HELPER_OWN_KEYWORDS.replace('httpx_kwargs(verify=True)', 'httpx_kwargs(verify=False)')
    found = outbound_findings(tmp_path, source)
    line = source.splitlines().index(next(x for x in source.splitlines() if 'verify=False' in x)) + 1
    assert found == [('verify=', line)]


def test_a_verify_parameter_is_not_trusted_from_a_helper_bound_elsewhere_in_the_file(tmp_path):
    # The same name bound from ssl_context in beginGlobal does not vouch for a parameter of another function
    source = (
        _HELPER_OWN_KEYWORDS
        + """

def build(trust):
    return httpx.Client(**httpx_kwargs(), verify=trust, cookies=no_cookies())
"""
    )
    source = source.replace('import httpx\n', 'import httpx\n\nfrom ai.common.utils.outbound import httpx_kwargs\n', 1)
    found = outbound_findings(tmp_path, source)
    line = (
        source.splitlines().index('    return httpx.Client(**httpx_kwargs(), verify=trust, cookies=no_cookies())') + 1
    )
    assert found == [('verify=', line)]


def test_a_verify_name_bound_a_second_way_in_the_same_function_is_still_a_finding(tmp_path):
    # Every binding in the function counts: a for target, a with target and a walrus each bind the name too
    seconds = (
        'for trust in self.choices:\n            pass',
        'with self.open() as trust:\n            pass',
        'if (trust := self.loose):\n            pass',
    )
    for index, second in enumerate(seconds):
        source = _HELPER_OWN_KEYWORDS.replace(
            '        trust = ssl_context(extra_pem=self.ca)\n',
            f'        trust = ssl_context(extra_pem=self.ca)\n        {second}\n',
        )
        case = tmp_path / f'case{index}'
        case.mkdir()
        assert [m for m, _ in outbound_findings(case, source)] == ['verify='], second


_MODULE_HELPERS = """
import httpx

from ai.common.utils import no_cookies
from ai.common.utils.outbound import httpx_kwargs, ssl_context, with_operator_roots
"""


def found_lines(tmp_path, body):
    """The outbound-client findings' lines for _MODULE_HELPERS plus ``body``, and the line of each marked ``# here``."""
    source = _MODULE_HELPERS + body
    marked = [number for number, text in enumerate(source.splitlines(), 1) if '# here' in text]
    return [line for _, line in outbound_findings(tmp_path, source)], marked


def test_a_parameter_named_like_a_helper_is_not_the_helper(tmp_path):
    # The import is shadowed in build: ssl_context there is whatever the caller passed, False included
    found, marked = found_lines(
        tmp_path,
        """

def build(ssl_context):
    return httpx.Client(**httpx_kwargs(), verify=ssl_context(), cookies=no_cookies())  # here
""",
    )
    assert found == marked


def test_a_default_reads_the_name_in_the_scope_that_runs_it(tmp_path):
    # The default runs at definition time, against the module's trust (False), not build's own
    found, marked = found_lines(
        tmp_path,
        """
trust = False


def build(client=httpx.Client(**httpx_kwargs(), verify=trust, cookies=no_cookies())):  # here
    trust = ssl_context()
    return client, trust
""",
    )
    assert found == marked


def test_a_nested_definitions_header_binds_in_the_enclosing_scope(tmp_path):
    # The walrus in marker's default runs in build and rebinds trust there to False
    found, marked = found_lines(
        tmp_path,
        """

def build():
    trust = ssl_context()

    def marker(x=(trust := False)):
        return x

    return httpx.Client(**httpx_kwargs(), verify=trust, cookies=no_cookies()), marker  # here
""",
    )
    assert found == marked


def test_a_deep_expression_beside_the_client_is_read_without_running_out_of_stack(tmp_path):
    # A long sum in the same function is walked without one stack frame per level: the finding, no unreadable one
    total = ' + '.join(['1'] * 1200)
    source = (
        _MODULE_HELPERS
        + f"""

def build(trust):
    size = {total}
    return httpx.Client(**httpx_kwargs(), verify=trust, cookies=no_cookies()), size
"""
    )
    node = write_node(tmp_path, {'IGlobal.py': source})
    findings = LINT.lint_node(node)
    assert [f.rule for f in findings if f.rule == 'unreadable'] == []
    assert [f.message.split(' in node code')[0] for f in findings if f.rule == 'outbound-client'] == ['verify=']


def test_false_given_through_a_helper_is_still_a_finding(tmp_path):
    # with_operator_roots(False) answers False: certificate checking off, directly or through a name
    found, marked = found_lines(
        tmp_path,
        """

def build():
    direct = httpx.Client(**httpx_kwargs(), verify=with_operator_roots(False), cookies=no_cookies())  # here
    trust = with_operator_roots(verify=False)  # here (the helper's own verify=False)
    named = httpx.Client(**httpx_kwargs(), verify=trust, cookies=no_cookies())  # here
    return direct, named
""",
    )
    assert found == marked


def named_node(tmp_path, name, sources):
    """A fixture node package under its own folder name (write_node always names it fixture_node)."""
    node = tmp_path / name
    node.mkdir(parents=True)
    (node / '__init__.py').write_text('', encoding='utf-8')
    for file_name, source in sources.items():
        (node / file_name).write_text(textwrap.dedent(source), encoding='utf-8')
    (node / 'services.json').write_text(
        json.dumps({'title': 'Fixture', 'protocol': 'fixture://', 'properties': []}), encoding='utf-8'
    )
    return node


def outbound_found(node):
    """The outbound-client findings for one node, as (file, line, text before ' in node code')."""
    return [
        (f.path.split('/')[-1], f.line, f.message.split(' in node code')[0])
        for f in LINT.lint_node(node)
        if f.rule == 'outbound-client'
    ]


_ARANGO_VALIDATOR = """
def open_database(client, config, *, verify=False):
    if config.get('token'):
        return client.db(config['database'], user_token=config['token'], verify=verify)
    return client.db(config['database'], username=config['user'], password=config['password'], verify=False)
"""

_ARANGO_GLOBAL = """
import requests

from .IValidator import open_database


class IGlobal:
    def beginGlobal(self):
        # python-arango's verify= pings and authenticates now
        self.db = open_database(self.client, self.config, verify=True)
        self.raw = self.client.db('other', user_token=self.token, verify=False)
        # Not python-arango's db(): still a finding
        self.page = requests.get(self.url, verify=False)

    def endGlobal(self):
        self.db = open_database(self.client, self.config, verify=True)
"""


def test_python_arangos_db_verify_is_a_named_exception_at_its_two_sites_only(tmp_path):
    # graph_arango's open_database (IValidator.py) hands its own verify parameter to client.db, and beginGlobal
    # (IGlobal.py) calls open_database with it: both are python-arango's ping, not certificate checking
    sources = {'IValidator.py': _ARANGO_VALIDATOR, 'IGlobal.py': _ARANGO_GLOBAL}
    found = outbound_found(named_node(tmp_path / 'a', 'graph_arango', sources))
    # Still found: client.db called on another receiver in beginGlobal, a requests call, and open_database
    # called from another function. Both of open_database's own client.db calls are the ping, whatever the value
    assert sorted(found) == [
        ('IGlobal.py', 11, 'verify='),
        ('IGlobal.py', 13, 'verify='),
        ('IGlobal.py', 16, 'verify='),
    ]
    # The same code in any other node is not excepted
    other = outbound_found(named_node(tmp_path / 'b', 'graph_neo4j', sources))
    assert sorted(line for _, line, _ in other) == [4, 5, 10, 11, 13, 16]


_GOOGLE = """
import certifi


def _ca_certs():
    try:
        import certifi

        return certifi.where()
    except ImportError:
        return ''


def _other_roots():
    return certifi.where()
"""


def test_google_workspaces_certifi_roots_are_a_named_exception_in_that_function_only(tmp_path):
    # tool_google_workspace's _ca_certs in google_client.py: Google's own public hosts, certifi's roots
    found = outbound_found(named_node(tmp_path / 'a', 'tool_google_workspace', {'google_client.py': _GOOGLE}))
    assert found == [('google_client.py', 15, 'certifi.where()')]
    # Another file of the same node, and the same file in another node, are not excepted
    other_file = outbound_found(named_node(tmp_path / 'b', 'tool_google_workspace', {'client.py': _GOOGLE}))
    assert [line for _, line, _ in other_file] == [9, 15]
    other_node = outbound_found(named_node(tmp_path / 'c', 'tool_n8n', {'google_client.py': _GOOGLE}))
    assert [line for _, line, _ in other_node] == [9, 15]


_GOOGLE_HEADERS = """
import certifi


def _ca_certs(roots=certifi.where()):
    def inner(fallback=certifi.where()):
        return fallback

    return certifi.where()
"""


def test_the_google_exception_holds_where_the_call_runs_not_where_it_is_written(tmp_path):
    # A default of _ca_certs runs at module scope: it is a finding. A default of a function nested in _ca_certs runs in
    # _ca_certs's body, as does the return: both are excepted
    found = outbound_found(named_node(tmp_path, 'tool_google_workspace', {'google_client.py': _GOOGLE_HEADERS}))
    assert found == [('google_client.py', 5, 'certifi.where()')]


_N8N = """
import requests


def call(http, url, *, verify_tls=True):
    return http.request('GET', url, verify=verify_tls)


def preflight(http, url, *, verify_tls=True):
    http.get(url, verify=verify_tls)


def other(http, url, *, verify_tls=True):
    return http.get(url, verify=verify_tls)
"""


def test_the_n8n_connections_verify_tls_field_is_a_named_exception_in_its_two_request_calls_only(tmp_path):
    # In tool_n8n/n8n_client.py, call's request and preflight's get carry the n8n connection's Verify TLS field
    found = outbound_found(named_node(tmp_path / 'a', 'tool_n8n', {'n8n_client.py': _N8N}))
    assert found == [('n8n_client.py', 14, 'verify=')]
    # Another file of the node, or another node, still finds all three
    other_file = outbound_found(named_node(tmp_path / 'b', 'tool_n8n', {'IInstance.py': _N8N}))
    assert [line for _, line, _ in other_file] == [6, 10, 14]
    other_node = outbound_found(named_node(tmp_path / 'c', 'tool_zapier', {'n8n_client.py': _N8N}))
    assert [line for _, line, _ in other_node] == [6, 10, 14]


_GUILD = """
def call(http, url, *, verify_tls=True):
    return http.request('GET', url, verify=verify_tls)


def start_session(http, url, *, verify_tls=True):
    return http.request('POST', url, verify=verify_tls)
"""


def test_the_guild_connections_verify_tls_field_is_a_named_exception_in_its_call_helper_only(tmp_path):
    # In tool_guild/guild_client.py only call's request carries the Guild connection's Verify TLS field to requests
    found = outbound_found(named_node(tmp_path / 'a', 'tool_guild', {'guild_client.py': _GUILD}))
    assert found == [('guild_client.py', 7, 'verify=')]
    other_node = outbound_found(named_node(tmp_path / 'b', 'tool_n8n', {'guild_client.py': _GUILD}))
    assert [line for _, line, _ in other_node] == [3, 7]


_WEAVIATE = """
from weaviate.config import AdditionalConfig


def _additional_config():
    return AdditionalConfig(trust_env=False)


def _other_config():
    return AdditionalConfig(trust_env=False)
"""


def test_weaviates_additional_config_trust_env_is_a_named_exception_in_that_function_only(tmp_path):
    found = outbound_found(named_node(tmp_path / 'a', 'store_weaviate', {'weaviate.py': _WEAVIATE}))
    assert found == [('weaviate.py', 10, 'trust_env=')]
    other_node = outbound_found(named_node(tmp_path / 'b', 'store_milvus', {'weaviate.py': _WEAVIATE}))
    assert [line for _, line, _ in other_node] == [6, 10]


def test_a_client_given_the_outbound_helpers_settings_reads_no_environment(tmp_path):
    """httpx_kwargs() always carries trust_env=False: a client built with it passes http-client and outbound-client."""
    source = """
import httpx

from ai.common.utils import no_cookies
from ai.common.utils.outbound import httpx_kwargs


class IGlobal:
    def beginGlobal(self):
        self.client = httpx.Client(**httpx_kwargs(), cookies=no_cookies())
        self.other = httpx.AsyncClient(**httpx_kwargs(system_store=True), cookies=no_cookies())

    def endGlobal(self):
        self.client.close()
        self.other = None
"""
    node = write_node(tmp_path, {'IGlobal.py': source})
    warnings = []
    assert LINT.lint_node(node, warnings) == [] and warnings == []


def test_a_client_given_some_other_mapping_still_needs_trust_env_false(tmp_path):
    source = """
import httpx

from ai.common.utils import no_cookies


class IGlobal:
    def beginGlobal(self):
        self.client = httpx.Client(**self.settings(), cookies=no_cookies())

    def endGlobal(self):
        self.client.close()
"""
    node = write_node(tmp_path, {'IGlobal.py': source})
    assert rules(node) == ['http-client']


def test_a_nodes_own_function_named_like_the_helper_does_not_satisfy_http_client(tmp_path):
    """Only ai.common.utils.outbound's httpx_kwargs carries trust_env=False; a local function of that name is not it."""
    source = """
import httpx

from ai.common.utils import no_cookies


def httpx_kwargs():
    return {}


class IGlobal:
    def beginGlobal(self):
        self.client = httpx.Client(**httpx_kwargs(), cookies=no_cookies())

    def endGlobal(self):
        self.client.close()
"""
    node = write_node(tmp_path, {'IGlobal.py': source})
    assert rules(node) == ['http-client']


def test_a_clients_verify_or_trust_env_set_as_an_attribute_is_a_finding(tmp_path):
    source = """
import requests


class IGlobal:
    def beginGlobal(self):
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.verify = '/etc/ssl/corp.pem'

    def endGlobal(self):
        self.session.close()
"""
    node = write_node(tmp_path, {'IGlobal.py': source})
    # The session built directly is also an http-client finding, which its own tests pin
    found = [f for f in LINT.lint_node(node) if f.rule == 'outbound-client']
    assert sorted((f.rule, f.message.split(' in node code')[0]) for f in found) == [
        ('outbound-client', '.trust_env ='),
        ('outbound-client', '.verify ='),
    ]


def _lines(found):
    """The lines of outbound_found's sites, sorted."""
    return sorted(line for _, line, _ in found)


def test_a_root_call_is_read_through_the_files_imports(tmp_path):
    # An alias, a from-import and the unverified context are the same calls under other spellings
    source = """
import ssl as s
from ssl import create_default_context
from certifi import where as roots
import ssl


def build():
    a = s.create_default_context()
    b = create_default_context(cafile=roots())
    c = ssl._create_unverified_context()
    return a, b, c
"""
    found = outbound_found(named_node(tmp_path, 'fixture_node', {'IGlobal.py': source}))
    assert [(line, text) for _, line, text in sorted(found, key=lambda f: (f[1], f[2]))] == [
        (9, 's.create_default_context()'),
        (10, 'create_default_context()'),
        (10, 'roots()'),
        (11, 'ssl._create_unverified_context()'),
    ]


def test_a_contexts_own_switches_are_findings(tmp_path):
    # Turning checking off on a context the helper built is the same as building one without it
    source = """
import ssl

from ai.common.utils.outbound import ssl_context


def build():
    context = ssl_context()
    context.verify_mode = ssl.CERT_NONE
    context.check_hostname = False
    return context
"""
    found = outbound_found(named_node(tmp_path, 'fixture_node', {'IGlobal.py': source}))
    assert [text for _, _, text in sorted(found, key=lambda f: f[1])] == ['.verify_mode =', '.check_hostname =']


_MYSQL = """
import ssl

from ai.common.utils.outbound import ssl_context


class IGlobal:
    def _tls_context(self, fields, verify_cert, verify_host):
        context = ssl_context(system_store=True)
        context.check_hostname = verify_host
        context.verify_mode = ssl.CERT_REQUIRED if verify_cert else ssl.CERT_NONE
        return context

    def _other(self):
        context = ssl_context()
        context.check_hostname = False
        return context
"""


def test_db_mysqls_tls_mode_is_a_named_exception_in_its_tls_context_only(tmp_path):
    # The connection's sslmode, libpq's meanings, sets both switches in _tls_context
    found = outbound_found(named_node(tmp_path / 'a', 'db_mysql', {'IGlobal.py': _MYSQL}))
    assert found == [('IGlobal.py', 16, '.check_hostname =')]
    other_node = outbound_found(named_node(tmp_path / 'b', 'db_postgres', {'IGlobal.py': _MYSQL}))
    assert _lines(other_node) == [10, 11, 16]


def test_other_libraries_spellings_of_the_switch_are_findings(tmp_path):
    source = """
import aiohttp
import urllib3
from elasticsearch import Elasticsearch

from ai.common.utils.outbound import ssl_context


async def fetch(session, url):
    async with session.get(url, ssl=False) as resp:
        return await resp.read()


async def fetch_old(session, url):
    async with session.get(url, verify_ssl=False) as resp:
        return await resp.read()


async def fetch_with_context(session, url):
    async with session.get(url, ssl=ssl_context()) as resp:
        return await resp.read()


def search(hosts):
    return Elasticsearch(hosts, verify_certs=False)


def pool():
    return urllib3.PoolManager(cert_reqs='CERT_NONE')


def checked(hosts):
    return Elasticsearch(hosts, verify_certs=True), urllib3.PoolManager(cert_reqs='CERT_REQUIRED')


def from_config(hosts, config):
    return Elasticsearch(hosts, verify_certs=config['verify'])
"""
    found = outbound_found(named_node(tmp_path, 'fixture_node', {'IGlobal.py': source}))
    # ssl= given a context, and verify_certs/cert_reqs given a literal that keeps checking on, are not findings;
    # each keyword turning checking off is, and so is a value the rule cannot read
    assert [(line, text) for _, line, text in sorted(found, key=lambda f: f[1])] == [
        (10, 'ssl='),
        (15, 'verify_ssl='),
        (25, 'verify_certs='),
        (29, 'cert_reqs='),
        (37, 'verify_certs='),
    ]


def test_a_star_import_from_ssl_or_certifi_is_a_finding(tmp_path):
    source = """
from ssl import *
from certifi import *


def build():
    return create_default_context(cafile=where())
"""
    found = outbound_found(named_node(tmp_path, 'fixture_node', {'IGlobal.py': source}))
    assert [(line, text) for _, line, text in sorted(found, key=lambda f: f[1])] == [
        (2, 'from ssl import *'),
        (3, 'from certifi import *'),
    ]


def test_a_setting_carried_in_a_dict_is_a_finding(tmp_path):
    # A dict literal's key or a subscript written with a client setting is the same setting as the keyword
    source = """
import httpx


def build(url):
    one = httpx.Client(**{'verify': False})
    kwargs = {'trust_env': False}
    kwargs['verify'] = '/etc/ssl/corp.pem'
    options = {}
    options['ssl'] = False
    return one, httpx.Client(**kwargs), options
"""
    found = outbound_found(named_node(tmp_path, 'fixture_node', {'IGlobal.py': source}))
    assert [(line, text) for _, line, text in sorted(found, key=lambda f: f[1])] == [
        (6, "'verify':"),
        (7, "'trust_env':"),
        (8, "['verify'] ="),
        (10, "['ssl'] ="),
    ]


_N8N_WEBHOOK = """
VERIFY = False


def trigger_webhook(http, url, *, verify_tls=True):
    kwargs = {'timeout': 10, 'verify': verify_tls}
    return http.request('POST', url, **kwargs)


def trigger_loose(http, url, *, verify_tls=True):
    kwargs = {'timeout': 10, 'verify': False}
    return http.request('POST', url, **kwargs)


def call(http, url, *, verify_tls=True):
    return http.request('GET', url, verify=VERIFY)


def preflight(http, url, *, verify_tls=True):
    verify_tls = False
    http.get(url, verify=verify_tls)


def preflight_other(http, url, *, verify_tls=True):
    return requests_like.get(url, verify=verify_tls)
"""


def test_the_verify_tls_exceptions_hold_for_the_nodes_own_parameter_and_receiver_only(tmp_path):
    # trigger_webhook's dict carries the connection's Verify TLS field, as its verify_tls parameter: excepted. A
    # literal, a module constant bound to False, the parameter bound again, or another receiver are still findings
    found = outbound_found(named_node(tmp_path / 'a', 'tool_n8n', {'n8n_client.py': _N8N_WEBHOOK}))
    assert _lines(found) == [11, 16, 21, 25]


def test_an_aiohttp_session_whose_file_never_spreads_the_helper_is_a_finding(tmp_path):
    # The telegram shape before its fix: a session, and requests that take neither the proxy nor the CA
    before = """
import aiohttp


class IEndpoint:
    async def start(self):
        self.session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())

    async def send(self, url):
        async with self.session.post(url, json={'text': 'hi'}) as resp:
            return await resp.json()
"""
    found = outbound_found(named_node(tmp_path / 'before', 'telegram', {'IEndpoint.py': before}))
    assert found == [('IEndpoint.py', 7, 'aiohttp.ClientSession()')]
    assert 'aiohttp_kwargs' in outbound_messages(named_node(tmp_path / 'm', 'telegram', {'IEndpoint.py': before}))[0]

    # After: the helper's answer kept when the session opens and spread into each request
    after = before.replace(
        '        self.session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())\n',
        '        self.session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())\n'
        '        self.outbound = aiohttp_kwargs(system_store=True)\n',
    ).replace("json={'text': 'hi'})", "json={'text': 'hi'}, **self.outbound)")
    after = 'from ai.common.utils.outbound import aiohttp_kwargs\n' + after
    assert outbound_found(named_node(tmp_path / 'after', 'telegram', {'IEndpoint.py': after})) == []


@pytest.mark.parametrize(
    'body',
    [
        # Per request
        'session = aiohttp.ClientSession()\n    return session.get(url, **aiohttp_kwargs())',
        # Per request, through the module
        'session = aiohttp.ClientSession()\n    return session.get(url, **outbound.aiohttp_kwargs())',
    ],
)
def test_an_aiohttp_session_given_the_helpers_kwargs_passes(tmp_path, body):
    source = f"""
import aiohttp

from ai.common.utils import outbound
from ai.common.utils.outbound import aiohttp_kwargs


def open_session(url):
    {body}
"""
    assert outbound_found(named_node(tmp_path, 'fixture_node', {'client.py': source})) == []


def test_a_pinned_parameter_whose_default_is_false_does_not_meet_its_exception(tmp_path):
    # The pin reads the signature too: a default of False turns checking off for every caller that passes nothing.
    # A caller passing False is the user's setting arriving, which is what the exception is for
    source = """
def call(http, url, *, verify_tls=False):
    return http.request('GET', url, verify=verify_tls)


def preflight(http, url, verify_tls=True):
    http.get(url, verify=verify_tls)
"""
    found = outbound_found(named_node(tmp_path, 'tool_n8n', {'n8n_client.py': source}))
    assert _lines(found) == [3]


def test_each_aiohttp_session_is_judged_by_its_own_requests(tmp_path):
    # Two sessions in one file: the one whose every request spreads the kwargs passes, the other does not, and a
    # session whose first request spreads them but whose second does not is refused too
    source = """
import aiohttp

from ai.common.utils.outbound import aiohttp_kwargs


class Client:
    async def start(self):
        self.good = aiohttp.ClientSession()
        self.bad = aiohttp.ClientSession()
        self.half = aiohttp.ClientSession()

    async def fetch(self, url):
        a = await self.good.get(url, **aiohttp_kwargs())
        b = await self.good.post(url, **aiohttp_kwargs())
        c = await self.bad.get(url)
        d = await self.half.get(url, **aiohttp_kwargs())
        e = await self.half.post(url)
        return a, b, c, d, e
"""
    found = outbound_found(named_node(tmp_path, 'fixture_node', {'client.py': source}))
    assert _lines(found) == [10, 11]


def test_the_real_guild_client_meets_its_named_exception(tmp_path):
    # The exception is settled against the node's own file, not a fixture written to match it: guild_client.py's
    # call hands the node's verify_tls parameter to requests, and nothing else in the folder is a finding
    real = Path(__file__).parents[1] / 'nodes' / 'src' / 'nodes' / 'tool_guild'
    found = [entry for entry in outbound_found(real)]
    assert found == []


def test_an_aiohttp_session_under_an_alias_is_still_seen(tmp_path):
    source = """
import aiohttp as ah


def open_session():
    return ah.ClientSession()
"""
    found = outbound_found(named_node(tmp_path, 'fixture_node', {'client.py': source}))
    assert found == [('client.py', 6, 'ah.ClientSession()')]


def test_the_message_names_the_helpers_and_the_exceptions_table(tmp_path):
    source = """
def build(http, url):
    return http.get(url, verify=False)
"""
    (message,) = outbound_messages(named_node(tmp_path, 'fixture_node', {'client.py': source}))
    for name in ('aiohttp_kwargs', 'roots_pem', 'with_operator_roots', 'OUTBOUND_EXCEPTIONS', 'Named exceptions'):
        assert name in message, name


def outbound_messages(node):
    """The outbound-client messages for one node, in line order."""
    warnings = []
    found = LINT.lint_node(node, warnings)
    return [f.message for f in sorted([*found, *warnings], key=lambda f: f.line) if f.rule == 'outbound-client']


# -----------------------------------------------------------------------------
# outbound-client: urllib sends on the helper's opener
# -----------------------------------------------------------------------------

#: The Microsoft 365 client's shape before it took the helper: a module opener with no proxy from anywhere
_GRAPH_OPENER = """
import urllib.request


class _AuthStrippingRedirectHandler(urllib.request.HTTPRedirectHandler):
    pass


_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _AuthStrippingRedirectHandler)


def _urlopen(req, timeout=30):
    return _opener.open(req, timeout=timeout)
"""

#: The image orientation download's shape before it took the helper: an opener per call, with no proxy either
_MODEL_FETCH = """
import urllib.request


def _fetch(url, target):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=30) as response:
        return response.read()
"""


def test_an_opener_built_with_no_proxies_takes_none_of_the_operators_either(tmp_path):
    # An empty ProxyHandler keeps the environment out, and the operator's proxy and CA out with it
    graph = outbound_found(named_node(tmp_path / 'graph', 'tool_microsoft_365', {'graph_client.py': _GRAPH_OPENER}))
    model = outbound_found(named_node(tmp_path / 'model', 'image_orient', {'detect.py': _MODEL_FETCH}))
    assert graph == [
        ('graph_client.py', 9, 'urllib.request.build_opener()'),
        ('graph_client.py', 9, 'urllib.request.ProxyHandler()'),
    ]
    assert model == [
        ('detect.py', 6, 'urllib.request.build_opener()'),
        ('detect.py', 6, 'urllib.request.ProxyHandler()'),
    ]


def test_every_spelling_of_a_urllib_opener_is_a_finding(tmp_path):
    # Read through the file's imports, as the root calls are
    source = """
import urllib.request
import urllib.request as ur
from urllib import request
from urllib.request import HTTPSHandler, build_opener as make


def send(url, context):
    urllib.request.urlopen(url)
    ur.install_opener(ur.OpenerDirector())
    request.urlopen(url)
    return make(HTTPSHandler(context=context))
"""
    found = outbound_found(named_node(tmp_path, 'fixture_node', {'client.py': source}))
    assert sorted((line, text) for _, line, text in found) == [
        (9, 'urllib.request.urlopen()'),
        (10, 'ur.OpenerDirector()'),
        (10, 'ur.install_opener()'),
        (11, 'request.urlopen()'),
        (12, 'HTTPSHandler()'),
        (12, 'make()'),
    ]


def test_a_star_import_from_urllib_request_is_a_finding(tmp_path):
    source = """
from urllib.request import *


def send(url):
    return urlopen(url)
"""
    found = outbound_found(named_node(tmp_path, 'fixture_node', {'client.py': source}))
    assert [(line, text) for _, line, text in found] == [(2, 'from urllib.request import *')]


def test_the_helpers_opener_passes_with_a_handler_of_the_nodes_own(tmp_path):
    # The Microsoft 365 client's redirect handler goes to the helper; a function that answers the helper's opener
    # (the Google client's broker opener) is clean too, and a request built by hand is not an opener
    source = """
import urllib.request

from ai.common.utils.outbound import urllib_opener


class _AuthStrippingRedirectHandler(urllib.request.HTTPRedirectHandler):
    pass


def _urlopen(req, timeout=30):
    return urllib_opener(_AuthStrippingRedirectHandler).open(req, timeout=timeout)


def _broker_opener():
    return urllib_opener()


def fetch(url):
    with urllib_opener().open(urllib.request.Request(url), timeout=30) as response:
        return response.read()
"""
    assert outbound_found(named_node(tmp_path, 'fixture_node', {'client.py': source})) == []


def test_a_urllib_finding_says_to_send_on_the_helpers_opener(tmp_path):
    source = """
import urllib.request


def send(url):
    return urllib.request.urlopen(url)
"""
    (message,) = outbound_messages(named_node(tmp_path, 'fixture_node', {'client.py': source}))
    assert 'urllib_opener' in message and "operator's outbound proxy and CA bundle" in message


# -----------------------------------------------------------------------------
# instance-shared: an instance keeps nothing of itself where another binding reaches
# -----------------------------------------------------------------------------


def _instance_shared(node):
    """The instance-shared findings for one node, as 'file:line'."""
    return [f'{Path(f.path).name}:{f.line}' for f in LINT.lint_node(node) if f.rule == 'instance-shared']


def test_an_instance_stored_on_a_holder_another_binding_reaches_is_refused(tmp_path):
    # One spelling per line: each holder, each way of storing, and each thing that carries the instance
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                import functools

                BINDINGS = {}


                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        self.IGlobal.current = self
                        self.IEndpoint.pipes[self.key] = self.instance
                        self.IGlobal.waiting.append(self)
                        setattr(self.IGlobal, 'last', self)
                        BINDINGS[self.key] = self
                        IInstance.latest = self
                        type(self).latest = self
                        self.__class__.latest = self
                        self.IGlobal.handlers += [self.on_event]
                        self.IEndpoint.callbacks.setdefault(self.key, lambda event: self.on_event(event))
                        self.IGlobal.work.put(functools.partial(self.on_event, 1))

                    def on_event(self, event):
                        global LATEST
                        LATEST = self

                        def answer():
                            return self.key

                        self.IGlobal.answer = answer
            """
        },
    )
    assert _instance_shared(node) == [
        f'IInstance.py:{line}' for line in (9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 23, 28)
    ]


def test_a_registry_in_another_file_of_the_node_is_reached_by_its_imported_name(tmp_path):
    # Seen: the registry by its imported name. Not seen (the guide says so): a helper of the node's own that keeps
    # its argument, since passing self to a call is not a store
    node = write_node(
        tmp_path,
        {
            'registry.py': """
                INSTANCES = []
                BY_KEY = {}


                def register(instance):
                    INSTANCES.append(instance)
            """,
            'IInstance.py': """
                from . import registry
                from .registry import BY_KEY, INSTANCES, register


                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        INSTANCES.append(self)
                        registry.BY_KEY[self.key] = self
                        BY_KEY.update({self.key: self})
                        register(self)
            """,
        },
    )
    assert _instance_shared(node) == ['IInstance.py:8', 'IInstance.py:9', 'IInstance.py:10']


def test_what_an_instance_keeps_on_itself_or_hands_to_a_call_passes(tmp_path):
    # Its own attributes, its own objects on the IGlobal, self passed as an argument (the shapes nodes use today),
    # a local of a module name's spelling, and taking itself back out of a shared holder
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                ENTRIES = []


                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        self.me = self
                        self.IGlobal.count += 1
                        self.IGlobal.results.append(self.result)
                        descriptor = self.IGlobal.agent.describe(self)
                        metadata = DocMetadata(self)
                        session = _RecoveringSession(self)
                        ENTRIES = []
                        ENTRIES.append(self)
                        self.IGlobal.waiting.remove(self)
                        return descriptor, metadata, session
            """
        },
    )
    assert _instance_shared(node) == []


def test_only_an_instance_class_is_read(tmp_path):
    # An IGlobal keeping itself on its endpoint is the IGlobal's own business, not a binding's instance
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                class IGlobal(IGlobalBase):
                    def beginGlobal(self):
                        self.IEndpoint.globals.append(self)
            """
        },
    )
    assert _instance_shared(node) == []


def test_the_message_says_what_was_kept_and_where(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        self.IEndpoint.pipe = self.instance
            """
        },
    )
    (finding,) = [f for f in LINT.lint_node(node) if f.rule == 'instance-shared']
    assert 'its pipe (self.instance)' in finding.message and 'self.IEndpoint' in finding.message


def test_an_aiohttp_session_handed_the_helpers_kwargs_when_it_is_built_is_refused(tmp_path):
    # aiohttp's ClientSession takes no ssl keyword: handed aiohttp_kwargs(), it raises once the operator names a CA.
    # Nor does that spread count as the file spreading the kwargs for another session
    source = """
import aiohttp

from ai.common.utils.outbound import aiohttp_kwargs


def open_session():
    return aiohttp.ClientSession(**aiohttp_kwargs())


def other():
    return aiohttp.ClientSession()
"""
    messages = outbound_messages(named_node(tmp_path, 'fixture_node', {'client.py': source}))
    assert len(messages) == 2
    assert any('takes no ssl keyword' in message and 'on each request' in message for message in messages)


def test_cert_required_under_an_imported_alias_keeps_checking_on(tmp_path):
    source = """
from ssl import CERT_REQUIRED as REQUIRED

import urllib3


def pool():
    return urllib3.PoolManager(cert_reqs=REQUIRED)
"""
    assert outbound_found(named_node(tmp_path, 'fixture_node', {'client.py': source})) == []
    # Any other name still turns it off, as far as the rule can tell
    off = source.replace('CERT_REQUIRED as REQUIRED', 'CERT_NONE as REQUIRED')
    assert len(outbound_found(named_node(tmp_path / 'off', 'fixture_node', {'client.py': off}))) == 1


def test_an_annotation_alone_writes_no_tls_attribute(tmp_path):
    source = """
import ssl


class Client:
    def __init__(self, context: ssl.SSLContext):
        self.verify_mode: int
        self.context = context
"""
    assert outbound_found(named_node(tmp_path, 'fixture_node', {'client.py': source})) == []
    # An annotated assignment writes it, and is refused as a plain one is
    written = source.replace('self.verify_mode: int\n', 'self.verify_mode: int = ssl.CERT_NONE\n')
    assert len(outbound_found(named_node(tmp_path / 'written', 'fixture_node', {'client.py': written}))) == 1


def test_an_unpacked_store_is_judged_target_by_target(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        self.IGlobal.current, count = self, 0
                        self.IGlobal.count, local = 0, self
            """
        },
    )
    # The instance goes to the shared holder on the first line only; the second keeps it in a local
    assert _instance_shared(node) == ['IInstance.py:4']


def test_a_saved_mapping_counts_only_while_every_binding_is_the_helpers_answer(tmp_path):
    # Failing first: a name bound once to aiohttp_kwargs() counted as the helper's answer though the file rebound it
    # to something else (here an empty mapping), so the session's request was taken as taking the operator's proxy
    rebound = """
import aiohttp

from ai.common.utils.outbound import aiohttp_kwargs


class Client:
    def start(self):
        self._outbound = aiohttp_kwargs()
        self.session = aiohttp.ClientSession()

    def reset(self):
        self._outbound = {}

    async def fetch(self, url):
        return await self.session.get(url, **self._outbound)
"""
    found = outbound_found(named_node(tmp_path, 'fixture_node', {'client.py': rebound}))
    assert _lines(found) == [10]


def test_a_saved_mapping_bound_only_from_the_helper_still_passes(tmp_path):
    # Bound twice, both times the helper's answer: still the helper's answer
    source = """
import aiohttp

from ai.common.utils.outbound import aiohttp_kwargs


class Client:
    def start(self):
        self._outbound = aiohttp_kwargs()
        self.session = aiohttp.ClientSession()

    def renew(self):
        self._outbound = aiohttp_kwargs()

    async def fetch(self, url):
        return await self.session.get(url, **self._outbound)
"""
    assert outbound_found(named_node(tmp_path, 'fixture_node', {'client.py': source})) == []


@pytest.mark.parametrize(
    'rebinding',
    [
        'outbound |= {}',
        'outbound, other = {}, {}',
        'for outbound in ({},):\n        pass',
        'with open(__file__) as outbound:\n        pass',
    ],
    ids=['augmented', 'unpacked', 'loop', 'with'],
)
def test_any_other_binding_of_a_saved_mapping_takes_it_off_the_helpers_answer(tmp_path, rebinding):
    source = f"""
import aiohttp

from ai.common.utils.outbound import aiohttp_kwargs

outbound = aiohttp_kwargs()


def other():
    {rebinding}


async def fetch(url):
    async with aiohttp.ClientSession() as session:
        return await session.get(url, **outbound)
"""
    assert outbound_found(named_node(tmp_path, 'fixture_node', {'client.py': source})) != []


def test_a_name_a_nested_function_binds_is_not_the_methods_local(tmp_path):
    # Failing first: an uncalled nested function's `BINDINGS = []` marked BINDINGS local to the whole method, so the
    # method's own BINDINGS.append(self) on the imported shared registry passed unseen
    node = write_node(
        tmp_path,
        {
            'registry.py': """
                BINDINGS = []
            """,
            'IInstance.py': """
                from .registry import BINDINGS


                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        def never_called():
                            BINDINGS = []
                            return BINDINGS

                        BINDINGS.append(self)
            """,
        },
    )
    assert _instance_shared(node) == ['IInstance.py:11']


def test_a_local_the_method_defines_itself_still_shadows_the_module_name(tmp_path):
    # The exemption stands when the method's own scope binds the name: its BINDINGS is its own list
    node = write_node(
        tmp_path,
        {
            'registry.py': """
                BINDINGS = []
            """,
            'IInstance.py': """
                from .registry import BINDINGS


                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        BINDINGS = []
                        BINDINGS.append(self)
                        return BINDINGS
            """,
        },
    )
    assert _instance_shared(node) == []


def test_a_deep_expression_in_an_instance_method_is_read_without_running_out_of_stack(tmp_path):
    # Failing first: the method's own-scope walk took one stack frame per level, so a 1200-term sum in beginInstance
    # raised RecursionError and the file was reported unreadable instead of being checked
    total = ' + '.join(['1'] * 1200)
    source = '\n'.join(
        [
            'class IInstance(IInstanceBase):',
            '    def beginInstance(self):',
            f'        size = {total}',
            '        self.IGlobal.current = self',
            '        return size',
            '',
        ]
    )
    node = write_node(tmp_path, {'IInstance.py': source})
    assert [f.rule for f in LINT.lint_node(node) if f.rule == 'unreadable'] == []
    assert _instance_shared(node) == ['IInstance.py:4']


def test_a_store_in_a_nested_function_reads_that_functions_own_local(tmp_path):
    # Failing first: a store in a nested function was resolved with the method's bindings, so the nested function's
    # own `BINDINGS = []` did not count and its append to its own list was reported as one to the shared registry
    node = write_node(
        tmp_path,
        {
            'registry.py': """
                BINDINGS = []
            """,
            'IInstance.py': """
                from .registry import BINDINGS


                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        def keep():
                            BINDINGS = []
                            BINDINGS.append(self)
                            return BINDINGS

                        return keep()
            """,
        },
    )
    assert _instance_shared(node) == []


def test_a_nested_functions_global_store_is_refused_under_an_outer_local(tmp_path):
    # Failing first: the method's own BINDINGS = [] made the name local for every store in the method, hiding a
    # nested function's `global BINDINGS` append to the shared registry
    node = write_node(
        tmp_path,
        {
            'registry.py': """
                BINDINGS = []
            """,
            'IInstance.py': """
                from .registry import BINDINGS


                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        BINDINGS = []

                        def publish():
                            global BINDINGS
                            BINDINGS.append(self)

                        publish()
                        return BINDINGS
            """,
        },
    )
    assert _instance_shared(node) == ['IInstance.py:11']


def test_a_nested_functions_global_assignment_of_the_instance_is_refused(tmp_path):
    # Failing first: the module-global target check read the method's own global declarations only, so a nested
    # function's `global CURRENT` then `CURRENT = self` passed
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                CURRENT = None


                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        def publish():
                            global CURRENT
                            CURRENT = self

                        publish()
            """,
        },
    )
    assert _instance_shared(node) == ['IInstance.py:9']


def test_a_walrus_in_a_nested_functions_default_binds_in_the_enclosing_scope_not_the_function(tmp_path):
    # Failing first: a nested function's own scope was read from its whole node, header included, so the walrus in
    # its default made BINDINGS its local and hid its append to the module's registry (the method declares it global)
    node = write_node(
        tmp_path,
        {
            'IInstance.py': """
                BINDINGS = []


                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        global BINDINGS

                        def publish(value=(BINDINGS := [])):
                            BINDINGS.append(self)

                        publish()
            """,
        },
    )
    assert _instance_shared(node) == ['IInstance.py:10']


@pytest.mark.full
def test_a_chain_of_lambda_defaults_is_read_once_per_scope(tmp_path):
    # Failing first: a lambda in a default was listed by every enclosing walk and processed again for each, so a chain
    # of lambda defaults cost twice as much per level; each scope is now processed once, and the rule still runs
    import time

    chain = '0'
    for _ in range(21):
        chain = f'(lambda value={chain}: value)'
    source = '\n'.join(
        [
            'class IInstance(IInstanceBase):',
            '    def beginInstance(self):',
            f'        chain = {chain}',
            '        self.IGlobal.current = self',
            '        return chain',
            '',
        ]
    )
    node = write_node(tmp_path, {'IInstance.py': source})
    started = time.monotonic()
    found = _instance_shared(node)
    assert time.monotonic() - started < 5
    assert found == ['IInstance.py:4']


def test_a_comprehension_target_of_a_module_names_spelling_is_not_the_methods_local(tmp_path):
    # Failing first: a comprehension's for target was counted as a local of the method around it, so reusing the
    # registry's name as that target hid the method's own append to the shared registry
    node = write_node(
        tmp_path,
        {
            'registry.py': """
                BINDINGS = []
            """,
            'IInstance.py': """
                from .registry import BINDINGS


                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        names = [BINDINGS for BINDINGS in ('a',)]
                        BINDINGS.append(self)
                        return names
            """,
        },
    )
    assert _instance_shared(node) == ['IInstance.py:8']


def test_an_append_inside_a_comprehension_to_its_own_target_is_not_the_module_registrys(tmp_path):
    # Failing first: the comprehension's target was left out of the method's locals (so an append outside it is
    # refused, above), but a receiver inside the comprehension was then resolved to the module name, so an append to
    # the comprehension's own list was reported as one to the shared registry
    node = write_node(
        tmp_path,
        {
            'registry.py': """
                BINDINGS = []
            """,
            'IInstance.py': """
                from .registry import BINDINGS


                class IInstance(IInstanceBase):
                    def beginInstance(self):
                        return [BINDINGS.append(self) for BINDINGS in ([],)]
            """,
        },
    )
    assert _instance_shared(node) == []


# ==== The connection trust helpers are outbound helpers like the rest ====================================


@pytest.mark.parametrize(
    'body',
    [
        # The helper's answer carries ssl and proxy, which aiohttp takes per request: spread on each call
        'session = aiohttp.ClientSession()\n    return session.get(url, **connection_aiohttp_kwargs(ca, base="system", pinned=True))',
        'session = aiohttp.ClientSession()\n    return session.get(url, **outbound.connection_aiohttp_kwargs(ca))',
    ],
)
def test_an_aiohttp_session_given_the_connection_helpers_kwargs_passes(tmp_path, body):
    source = f"""
import aiohttp

from ai.common.utils import outbound
from ai.common.utils.outbound import connection_aiohttp_kwargs


def open_session(url, ca):
    {body}
"""
    assert outbound_found(named_node(tmp_path, 'fixture_node', {'client.py': source})) == []


def test_an_aiohttp_session_built_with_the_connection_helpers_kwargs_is_refused(tmp_path):
    # ClientSession takes no ssl keyword, so a session built with the connection helper's answer raises once a CA is
    # named, as one built with aiohttp_kwargs() does
    source = """
import aiohttp

from ai.common.utils.outbound import connection_aiohttp_kwargs


def open_session(ca):
    return aiohttp.ClientSession(**connection_aiohttp_kwargs(ca, base="system", pinned=True))
"""
    messages = outbound_messages(named_node(tmp_path, 'fixture_node', {'client.py': source}))
    assert any('takes no ssl keyword' in message for message in messages)


def test_an_httpx_client_given_the_connection_helpers_kwargs_reads_no_environment(tmp_path):
    # The connection helper answers trust_env=False as httpx_kwargs does, under either import spelling
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                import httpx

                from ai.common.utils import no_cookies, outbound
                from ai.common.utils.outbound import connection_httpx_kwargs


                class IGlobal:
                    def beginGlobal(self):
                        self.one = httpx.Client(**connection_httpx_kwargs(self.ca, base='certifi'), cookies=no_cookies())
                        self.two = httpx.Client(**outbound.connection_httpx_kwargs(self.ca, pinned=True), cookies=no_cookies())

                    def endGlobal(self):
                        self.one.close()
                        self.two.close()
            """
        },
    )
    assert rules(node) == []


def test_a_parameter_spelled_as_the_connection_helper_is_not_the_helper(tmp_path):
    # Failing first: with the helper imported, a parameter of its spelling was taken for it, so a client built
    # from the parameter's answer was let through without trust_env=False
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                from ai.common.utils import no_cookies
                from ai.common.utils.outbound import connection_httpx_kwargs


                def open_client(connection_httpx_kwargs=lambda: {}):
                    return httpx.Client(**connection_httpx_kwargs(), cookies=no_cookies())
            """
        },
    )
    assert rules(node) == ['http-client']


def test_the_outbound_module_imported_inside_a_function_gives_its_helpers(tmp_path):
    # Failing first: a local `from ai.common.utils import outbound` was taken for another import of that name, so a
    # client built with outbound.connection_httpx_kwargs inside that function was refused as reading the environment
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                from ai.common.utils import no_cookies


                def open_client(ca):
                    from ai.common.utils import outbound

                    return httpx.Client(**outbound.connection_httpx_kwargs(ca), cookies=no_cookies())
            """
        },
    )
    assert rules(node) == []


@pytest.mark.parametrize(
    'call',
    [
        'httpx.Client(**ai.common.utils.outbound.httpx_kwargs(), cookies=no_cookies())',
        'aiohttp.ClientSession().get(url, **ai.common.utils.outbound.aiohttp_kwargs())',
    ],
    ids=['httpx', 'aiohttp'],
)
def test_an_unaliased_package_import_beside_the_outbound_one_is_the_same_package(tmp_path, call):
    # Failing first: `import ai.common.utils` binds the same package `ai` as `import ai.common.utils.outbound`, but
    # was read as another binding of `ai`, so the outbound helper's call through it was refused
    node = write_node(
        tmp_path,
        {
            'client.py': f"""
                import aiohttp
                import httpx

                from ai.common.utils import no_cookies


                def open_client(url):
                    import ai.common.utils.outbound
                    import ai.common.utils

                    return {call}
            """
        },
    )
    assert rules(node) == []


def test_a_dotted_import_that_rebinds_the_outbound_alias_is_not_the_outbound_module(tmp_path):
    # Failing first: with the module imported as `outbound`, a function's `import outbound.other` binds `outbound` to
    # another package, but every unaliased dotted import was skipped, so its httpx_kwargs passed for the helper
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                import ai.common.utils.outbound as outbound
                from ai.common.utils import no_cookies


                def open_client():
                    import outbound.other

                    return httpx.Client(**outbound.httpx_kwargs(), cookies=no_cookies())
            """
        },
    )
    assert rules(node) == ['http-client']


def test_an_aliased_import_spelled_as_the_package_is_not_the_outbound_one(tmp_path):
    # Still refused: `import json as ai` makes `ai` another module in that function, whatever the file imports
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                import ai.common.utils.outbound
                from ai.common.utils import no_cookies


                def open_client():
                    import json as ai

                    return httpx.Client(**ai.common.utils.outbound.httpx_kwargs(), cookies=no_cookies())
            """
        },
    )
    assert rules(node) == ['http-client']


def test_a_parameter_spelled_as_the_aiohttp_connection_helper_is_not_the_helper(tmp_path):
    # Failing first: with the aiohttp helper imported, a parameter of its spelling was taken for it, so a request
    # spreading the parameter's answer let its session through as taking the operator's proxy and CA
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import aiohttp

                from ai.common.utils.outbound import connection_aiohttp_kwargs


                def open_session(url, connection_aiohttp_kwargs=lambda: {}):
                    session = aiohttp.ClientSession()
                    return session.get(url, **connection_aiohttp_kwargs())
            """
        },
    )
    assert rules(node) == ['outbound-client']


def test_the_connection_helper_imported_inside_a_function_is_the_helper(tmp_path):
    # A local import of the helper binds the helper itself, so the client built with it reads no environment
    node = write_node(
        tmp_path,
        {
            'client.py': """
                import httpx

                from ai.common.utils import no_cookies


                def open_client(ca):
                    from ai.common.utils.outbound import connection_httpx_kwargs

                    return httpx.Client(**connection_httpx_kwargs(ca), cookies=no_cookies())
            """
        },
    )
    assert rules(node) == []


@pytest.mark.parametrize(
    'rebound, found',
    [('self._outbound = {}', [10]), ('self._outbound = connection_aiohttp_kwargs(self.ca)', [])],
    ids=['rebound', 'only-the-helper'],
)
def test_a_saved_mapping_from_the_connection_helper_counts_only_while_every_binding_is_a_helpers_answer(
    tmp_path, rebound, found
):
    # The rule holds for every helper in AIOHTTP_HELPERS: a mapping saved from the connection helper and rebound to
    # anything else is refused; saved only from a helper, it passes
    source = f"""
import aiohttp

from ai.common.utils.outbound import connection_aiohttp_kwargs


class Client:
    def start(self):
        self._outbound = connection_aiohttp_kwargs(self.ca)
        self.session = aiohttp.ClientSession()

    def reset(self):
        {rebound}

    async def fetch(self, url):
        return await self.session.get(url, **self._outbound)
"""
    assert _lines(outbound_found(named_node(tmp_path, 'fixture_node', {'client.py': source}))) == found


@pytest.mark.parametrize(
    'body',
    [
        'from cachetools import TTLCache\n_C = TTLCache(64, 300)\nclass IGlobal:\n    def beginGlobal(self):\n        _C[self.config.url] = object()\n',
        'import cachetools\n_C = cachetools.LRUCache(64)\nclass IGlobal:\n    def beginGlobal(self):\n        _C[self.config.url] = object()\n',
        'import threading\n_L = threading.local()\nclass IGlobal:\n    def beginGlobal(self):\n        _L.url = self.config.url\n',
        'from types import SimpleNamespace\n_S = SimpleNamespace(url=None)\nclass IGlobal:\n    def beginGlobal(self):\n        _S.url = self.config.url\n',
        'class Registry:\n    by_url = {}\nclass IGlobal:\n    def beginGlobal(self):\n        Registry.by_url[self.config.url] = object()\n',
    ],
    ids=['ttlcache', 'lrucache', 'threading-local', 'simplenamespace', 'helper-class-container'],
)
def test_non_builtin_module_caches_and_helper_class_containers_are_refused(tmp_path, body):
    node = write_node(tmp_path, {'IGlobal.py': body})
    assert rules(node) == ['module-cache']


@pytest.mark.parametrize(
    'body',
    [
        # a per-call deadline parked on the thread and restored afterwards (tool_mcp_client)
        'import threading\n_D = threading.local()\ndef call(deadline):\n'
        '    prev = getattr(_D, "active", None)\n    _D.active = deadline\n    try:\n        pass\n'
        '    finally:\n        _D.active = prev\n',
        'from threading import local\n_D = local()\ndef call(n):\n    setattr(_D, "depth", n)\n    del _D.depth\n',
        'import contextvars\n_V = contextvars.ContextVar("v", default=None)\nclass IGlobal:\n'
        '    def beginGlobal(self):\n        _V.set(self.config.url)\n',
    ],
    ids=['threading-local-transient', 'threading-local-setattr-del', 'contextvar'],
)
def test_module_level_thread_local_and_contextvar_transients_are_not_module_caches(tmp_path, body):
    node = write_node(tmp_path, {'IGlobal.py': body})
    assert rules(node) == []


@pytest.mark.parametrize(
    'body',
    [
        'from threading import local\n_L = local()\nclass IGlobal:\n    def beginGlobal(self):\n'
        '        url = self.config.url\n        setattr(_L, "url", url)\n',
        # a plain module-level object is shared by every thread, not just every control
        'class _Holder:\n    pass\n_H = _Holder()\ndef call(deadline):\n    _H.active = deadline\n',
        '_SEEN = {}\ndef call(key):\n    _SEEN[key] = True\n',
    ],
    ids=['threading-local-config-setattr', 'shared-holder', 'shared-dict'],
)
def test_thread_local_config_and_shared_containers_are_still_module_caches(tmp_path, body):
    node = write_node(tmp_path, {'IGlobal.py': body})
    assert rules(node) == ['module-cache']


def test_class_mutable_catches_cachetools_and_aliased_containers(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': (
                'from cachetools import TTLCache\n'
                'from collections import OrderedDict as OD\n'
                'class IGlobal:\n'
                '    clients = TTLCache(64, 300)\n'
                '    ordered = OD()\n'
            )
        },
    )
    assert rules(node) == ['class-mutable', 'class-mutable']


def test_module_level_event_clear_is_not_flagged_as_module_cache(tmp_path):
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': (
                'import threading\n'
                '_STOP = threading.Event()\n'
                'class IGlobal:\n'
                '    def beginGlobal(self):\n'
                '        _STOP.clear()\n'
            )
        },
    )
    assert rules(node) == []


def test_nonlocal_assignment_and_loop_in_iglobal_propagate_taint_without_crashing(tmp_path):
    # Regression for #4993835867 / #4993835872: assigned_names() returns a generator, so nonlocal taint
    # propagation raised TypeError on assignment and skipped for-loop targets
    node = write_node(
        tmp_path,
        {
            'IGlobal.py': """
                from rocketlib import IGlobalBase


                class IGlobal(IGlobalBase):
                    def beginGlobal(self):
                        assigned_cfg = ''
                        looped_cfg = ''
                        assigned_crd = ''
                        looped_crd = ''

                        def populate():
                            nonlocal assigned_cfg, looped_cfg, assigned_crd, looped_crd
                            assigned_cfg = self.glb.connConfig['tag']
                            for looped_cfg in self.glb.connConfig['tags']:
                                pass
                            assigned_crd = self.creds.fields['pat']
                            for looped_crd in self.creds.fields['pats']:
                                pass

                        populate()
                        self.assigned_cfg = assigned_cfg
                        self.looped_cfg = looped_cfg
                        self.assigned_crd = assigned_crd
                        self.looped_crd = looped_crd
            """
        },
    )
    # Must not raise TypeError during full node lint
    LINT.lint_node(node)
    tree = ast.parse((node / 'IGlobal.py').read_text(encoding='utf-8'))
    config_attrs, cred_attrs = LINT.iglobal_tainted_attrs([tree])
    assert {'assigned_cfg', 'looped_cfg'} <= config_attrs
    assert {'assigned_crd', 'looped_crd'} <= cred_attrs


def test_nested_subscript_walks_full_key_chain_for_mutable_check(tmp_path):
    # Regression for #4993835876: _STORE['a']['items'] points to a str, not the top-level 'items' list
    node = write_node(
        tmp_path,
        {
            'helper.py': """
                _STORE = {'a': {'items': ''}, 'items': []}


                def read_str():
                    s = _STORE['a']['items']
                    s += 'x'
                    return s


                def mutate_list():
                    xs = _STORE['items']
                    xs += ['x']
                    return xs
            """
        },
    )
    found = [f for f in LINT.lint_node(node) if f.rule == 'module-cache']
    assert len(found) == 1
    assert found[0].line > 10
