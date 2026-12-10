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


def rules(node: Path) -> list:
    """Return the rule ids the lint reports for a node, in order.

    Enough for a one-file fixture, where the rule is the whole claim. A fixture with several files
    should use :func:`findings` instead: a list of rule ids says nothing about WHICH file reported,
    so two mistakes that cancel out -- one file silent, another reporting twice -- read as a pass.
    """
    return [f.rule for f in LINT.lint_node(node)]


def findings(node: Path, lines: bool = True) -> list:
    """Return one string per finding, sorted, so a multi-file fixture is pinned to its files.

    A list of rule ids cannot say WHICH file reported, so two mistakes that cancel out -- one file
    silent, another reporting twice -- read as a pass. These say the file, which is the half that
    catches that, and the line, which says where.

    ``lines=False`` drops the line for a fixture whose point is which file reports rather than
    where in it: the file is what the rule is about, and a line is one more thing to keep correct
    when the fixture above it is edited.
    """
    return sorted(
        f'{Path(f.path).name}:{f.line} [{f.rule}]' if lines else f'{Path(f.path).name} [{f.rule}]'
        for f in LINT.lint_node(node)
    )


#: A memoised function for the fixtures that need one; a credential reaching it is a finding.
_MEMOISED = """
import functools


@functools.cache
def compiled(value):
    return value
"""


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
    assert rules(node) == ['http-client']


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
    assert rules(node) == ['http-client']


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
    assert rules(node) == []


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
    assert rules(node) == ['http-client']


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
    assert rules(node) == ['http-client']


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
    assert findings(node) == [
        'bare.py:7 [http-client]',
        'unset.py:7 [http-client]',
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
    assert findings(node) == [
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
    assert rules(node) == ['urllib-proxy', 'urllib-proxy']


def test_a_urllib_opener_with_no_proxies_is_what_a_node_sends_on(tmp_path):
    """``ProxyHandler({})`` says it outright: the address is the node's and its connection's."""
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
    assert rules(node) == []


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


def test_the_cli_refuses_what_it_cannot_lint(monkeypatch):
    monkeypatch.setattr(LINT.sys, 'argv', ['lint-node-code.py', '--all', 'no-such-root'])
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


# =============================================================================
# The catalog
# =============================================================================


#: Nodes that still key what they keep by the caller's identity, each with the
#: one finding its move to self.state removes (plan 12; the stateful-node PRs
#: after C.26). A node leaves this table in the PR that moves it: the test
#: below fails as soon as the finding is gone and the entry is not.
IDENTITY_PERSISTERS: dict = {}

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
        + BOUNDARY_PROBES.get(node.name, [])
        + STATE_KEY_UNPREFIXED.get(node.name, [])
        + SESSIONS_WITH_THEIR_OWN_POLICY.get(node.name, [])
    )
    assert [f'{f.path}: {f.rule}' for f in findings] == expected, '\n'.join(str(f) for f in findings)


# =============================================================================
# outbound-client: warns, never counted, until every node takes ai.common.utils.outbound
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


def test_a_clients_own_environment_and_roots_warn_and_are_not_counted(tmp_path):
    node = write_node(tmp_path, {'IGlobal.py': _OWN_CLIENT_SETTINGS})
    warnings = []
    # Not among the findings a caller counts
    assert 'outbound-client' not in rules(node)
    LINT.lint_node(node, warnings)
    assert sorted((f.rule, f.line, f.message.split(' in node code')[0]) for f in warnings) == [
        ('outbound-client', 13, 'certifi.where()'),
        ('outbound-client', 13, 'ssl.create_default_context()'),
        ('outbound-client', 13, 'trust_env='),
        ('outbound-client', 13, 'verify='),
    ]
    assert all('ai.common.utils.outbound' in f.message for f in warnings)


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


def test_the_outbound_helpers_own_keywords_and_a_verify_they_built_do_not_warn(tmp_path):
    node = write_node(tmp_path, {'IGlobal.py': _HELPER_OWN_KEYWORDS})
    warnings = []
    LINT.lint_node(node, warnings)
    assert [f for f in warnings if f.rule == 'outbound-client'] == []


def outbound_warnings(tmp_path, source):
    """The outbound-client warnings for one IGlobal.py, as the text before ' in node code', with their lines."""
    node = write_node(tmp_path, {'IGlobal.py': source})
    warnings = []
    LINT.lint_node(node, warnings)
    return [(f.message.split(' in node code')[0], f.line) for f in warnings if f.rule == 'outbound-client']


def test_a_helpers_verify_false_still_warns(tmp_path):
    # httpx_kwargs(verify=False) turns certificate checking off: the one helper keyword that is not the operator's trust
    source = _HELPER_OWN_KEYWORDS.replace('httpx_kwargs(verify=True)', 'httpx_kwargs(verify=False)')
    found = outbound_warnings(tmp_path, source)
    line = source.splitlines().index(next(x for x in source.splitlines() if 'verify=False' in x)) + 1
    assert found == [('verify=', line)]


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
