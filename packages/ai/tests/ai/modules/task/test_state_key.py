# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
The store nodes' ``stateKeyRule``: where it lives, its shape, and the stored pins it holds to.

The pins table (``testdata/contracts/state_key_pins.json``) was taken from the
server's code before the rule moved out of the services files' ``legacy``
section into its own member; each case must give the same store and the same
key now.
"""

import importlib.util
import json
from pathlib import Path

import pytest

from ai.credentials.keyring import AccountRef
from ai.modules.task import state_key
from ai.modules.task.task_credentials import _plain_field, fill_state_key

REPO = Path(__file__).resolve().parents[6]

#: The services files that carry a rule, each with its node type.
RULE_FILES = {
    'nodes/src/nodes/azure/services.json': 'rocketride.azure',
    'nodes/src/nodes/objstore/services.aws.json': 'rocketride.aws',
    'nodes/src/nodes/objstore/services.objstore.json': 'rocketride.objstore',
}

S3_RULE = {'key': '{parameters.url}/{=accessKeyId}', 'store': '{parameters.url}', 'storeWhenEmpty': ['.amazonaws.com']}
AZURE_RULE = {
    'requires': ['parameters.accountName'],
    'key': '{parameters.accountName}/{parameters.endpointSuffix|blob.core.windows.net}',
    'store': '{parameters.accountName}.{parameters.endpointSuffix|blob.core.windows.net}',
}


def _pin(rule, config):
    """The pin ``rule`` makes from a node's ``config``."""
    return state_key.make_state_key(rule, config)


def _strip_jsonc():
    """The node lint's own JSONC reader (services files carry // comments and trailing commas)."""
    spec = importlib.util.spec_from_file_location(
        '_lint_node_code_for_state_key', REPO / 'scripts' / 'lint-node-code.py'
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.strip_jsonc


def _services():
    """Every shipped services file, read with the lint's JSONC reader: ``(where, definition)``."""
    strip_jsonc = _strip_jsonc()
    for path in sorted((REPO / 'nodes' / 'src' / 'nodes').glob('*/services*.json')):
        yield path.relative_to(REPO).as_posix(), json.loads(strip_jsonc(path.read_text(encoding='utf-8')))


# =============================================================================
# Where the rule lives
# =============================================================================


def test_every_shipped_rule_is_well_formed_and_in_its_own_member():
    """The rule is a top-level member, never in a legacy section, and only the three store files carry one."""
    problems, carriers = [], []
    for where, service in _services():
        if not isinstance(service, dict):
            continue
        legacy = service.get('legacy')
        if isinstance(legacy, dict) and 'stateKey' in legacy:
            problems.append(f'{where}: legacy.stateKey: the rule is the top-level stateKeyRule')
        if state_key.STATE_KEY_RULE in service:
            carriers.append(where)
        problems.extend(_state_key_rule_problems(where, service))
    assert not problems, '\n'.join(problems)
    assert carriers == sorted(RULE_FILES)


@pytest.mark.parametrize('where', sorted(RULE_FILES))
def test_the_engine_loads_the_rule_as_the_files_own_member(where):
    """The engine's own reader keeps the top-level member as written, and the server reads it from there."""
    provider = RULE_FILES[where]
    written = json.loads(_strip_jsonc()((REPO / where).read_text(encoding='utf-8')))
    loaded = state_key.service_definition(provider)
    assert loaded is not None
    assert loaded[state_key.STATE_KEY_RULE] == written[state_key.STATE_KEY_RULE]
    assert 'stateKey' not in (loaded.get('legacy') or {})
    assert state_key.state_key_rule(provider) == written[state_key.STATE_KEY_RULE]


# =============================================================================
# The stored pins: the same store and key as before the move
# =============================================================================

_PINS = json.loads((REPO / 'testdata' / 'contracts' / 'state_key_pins.json').read_text(encoding='utf-8'))['cases']


def _connection(case):
    """The case's connection as the server holds it: its type, origin and plain fields."""
    connection = case['connection']
    return AccountRef(
        row_id='row-1',
        scope='user',
        provider=connection['type'],
        name='Store',
        origin=connection['origin'],
        fields=dict(connection['fields']),
        scopes={},
    )


def test_the_pins_table_names_every_shared_case_with_its_key():
    """One pin per case of state_key_cases.json, by name, giving that case's key, so neither table drifts."""
    cases = json.loads((REPO / 'testdata' / 'contracts' / 'state_key_cases.json').read_text(encoding='utf-8'))['cases']
    expected = {case['name']: case['stateKey'] for case in cases}
    assert {case['name']: case['stateKey'] for case in _PINS} == expected


@pytest.mark.parametrize('case', _PINS, ids=[case['name'] for case in _PINS])
def test_a_stored_pin_gives_the_store_and_key_it_gave_before(case):
    rule = state_key.state_key_rule(case['service'])
    assert rule is not None
    connection = _connection(case)
    assert state_key.pin_store(rule, case['pin']) == case['store']
    assert fill_state_key(case['pin'], connection, rule) == case['stateKey']
    # The same key with no store: its store comes from the key
    storeless = {'key': case['pin']['key']}
    assert state_key.pin_store(rule, storeless) == case['storeless']['store']
    assert fill_state_key(storeless, connection, rule) == case['storeless']['stateKey']
    # Store patterns of the author's own making: refused
    assert state_key.pin_store(rule, case['forged']['pin']) == case['forged']['store']
    assert fill_state_key(case['forged']['pin'], connection, rule) == case['forged']['stateKey']


# =============================================================================
# The rule's pieces
# =============================================================================


def _state_key_rule_problems(where: str, service: dict) -> list:
    """
    Every malformed ``stateKeyRule`` of one services file.

    A malformed rule makes no pin hold, which brings back the full rescan the
    rule exists to prevent, so CI names it: the known members only; a ``key``
    template; a ``store`` template; a ``storeWhenEmpty`` list of ``.suffix``
    patterns; ``requires`` a list of paths; and every ``{=field}`` a PLAIN
    field of the node's credential type, the only connection value the server
    ever folds into a key the engine sees.

    Args:
        where: The file, as the problems name it.
        service: The whole definition (its ``credentials`` block names the type).

    Returns:
        One line per problem.
    """
    if state_key.STATE_KEY_RULE not in service:
        return []
    rule = service[state_key.STATE_KEY_RULE]
    at = f'{where} {state_key.STATE_KEY_RULE}'
    if not isinstance(rule, dict):
        return [f'{at}: not an object']
    problems = []
    # The pin carries a caller-typed accessKeyId into the endpoint subkey, which is
    # harmless only because no node with a rule opens the shared key store
    # (kvsfile://data/keystore.json): the engine opens it for "sync" endpoints
    # alone (endpoint.cpp, PROTOCOL_CAPS::SYNC). A node with a rule that gains "sync"
    # would let one caller read or reset another's delta state: that needs its
    # own design first (prove the caller, then a namespaced key), never this rule
    if 'sync' in (service.get('capabilities') or []):
        problems.append(
            f'{at}: the node declares "sync", so its pinned key would name an entry of the key store '
            'every caller shares; a pin on a sync node needs its own design first (see '
            '_state_key_rule_problems in test_state_key.py)'
        )
    if set(rule) - state_key.STATE_KEY_RULE_MEMBERS:
        problems.append(f'{at}: unknown members {sorted(set(rule) - state_key.STATE_KEY_RULE_MEMBERS)}')
    for member in ('key', 'store'):
        if not isinstance(rule.get(member), str) or not rule[member]:
            problems.append(f'{at}: no {member} template')
    fallback = rule.get('storeWhenEmpty', [])
    if not isinstance(fallback, list) or not all(
        isinstance(entry, str) and entry.startswith('.') for entry in fallback
    ):
        problems.append(f'{at}: storeWhenEmpty is not a list of .suffix patterns')
    required = rule.get('requires', [])
    if not isinstance(required, list) or not all(isinstance(path, str) and path for path in required):
        problems.append(f'{at}: requires is not a list of paths')
    ctype = (service.get('credentials') or {}).get('type')
    for connection, name, _default in state_key.STATE_PLACEHOLDER.findall(rule.get('key') or ''):
        if not connection:
            continue
        if not isinstance(ctype, str) or not _plain_field(ctype, name):
            problems.append(f'{at}: {{={name}}} is no plain field of the {ctype!r} credential type')
    return problems


def test_a_trailing_dot_names_the_same_store():
    """A fully qualified host keeps its store: s3.us-east-1.amazonaws.com. is s3.us-east-1.amazonaws.com."""
    assert state_key.store_pattern('https://s3.us-east-1.amazonaws.com./') == 's3.us-east-1.amazonaws.com'
    assert state_key.store_pattern('minio.example.com.:9000') == 'minio.example.com:9000'
    assert state_key.store_pattern('.') == ''


def test_a_sync_node_has_no_state_key_rule_at_run_time(monkeypatch):
    """A deployed node outside the shipped files that declares sync gets no rule, so its pin fills nothing."""
    rule = {'key': '{parameters.url}/{=accessKeyId}', 'store': '{parameters.url}'}
    raw = {'capabilities': ['internal', 'network', 'sync'], 'stateKeyRule': rule}
    monkeypatch.setattr(state_key, 'service_definition', lambda provider: raw)
    assert state_key.state_key_rule('custom_store') is None
    raw['capabilities'] = ['internal', 'network']
    assert state_key.state_key_rule('custom_store') == rule


def test_a_pinned_node_that_declares_sync_is_refused():
    """A stateKey pin is safe only while no pinned node opens the shared key store ("sync"): CI says so."""
    rule = {'key': '{parameters.url}/{=accessKeyId}', 'store': '{parameters.url}'}
    service = {'capabilities': ['internal', 'network', 'sync'], 'credentials': {'type': 's3'}, 'stateKeyRule': rule}
    problems = _state_key_rule_problems('objstore/services.aws.json', service)
    assert any('declares "sync"' in problem for problem in problems), problems
    # Without sync, the same rule raises nothing of the kind
    service['capabilities'] = ['internal', 'network']
    problems = _state_key_rule_problems('objstore/services.aws.json', service)
    assert not any('sync' in problem for problem in problems), problems


def test_a_slash_suffixed_azure_pin_reads_back_as_the_values_it_was_made_from():
    # The old schema took any endpointSuffix: one ending in a slash puts a slash inside the key's second value too
    config = {'parameters': {'accountName': 'acme', 'endpointSuffix': 'blob.core.windows.net/'}}
    pin = _pin(AZURE_RULE, config)
    assert pin is not None and pin['key'] == 'acme/blob.core.windows.net/'
    assert state_key.pin_store(AZURE_RULE, pin) == pin['store']
    # A pin with no store has none to choose between the readings, and two of them make this key with
    # different stores (acme + blob.core.windows.net/, acme/blob.core.windows.net + an empty suffix): refused
    assert state_key.pin_store(AZURE_RULE, {'key': pin['key']}) is None
    # A slash-free suffix reads one way only, and the pin with no store takes its store
    plain = _pin(AZURE_RULE, {'parameters': {'accountName': 'acme', 'endpointSuffix': 'blob.core.windows.net'}})
    assert state_key.pin_store(AZURE_RULE, {'key': plain['key']}) == plain['store']


@pytest.mark.full
def test_a_crafted_pin_key_is_refused_quickly():
    import time

    started = time.perf_counter()
    for key in ('a' + '/' * 2000 + '{', 'a' + '/' * 2000 + 'x}', '/' * 2040, 'a/' * 5000):
        assert state_key.pin_store(AZURE_RULE, {'key': key, 'store': ['a.b']}) is None
        assert state_key.pin_store(S3_RULE, {'key': key, 'store': ['a.b']}) is None
    assert time.perf_counter() - started < 2.0


@pytest.mark.full
def test_a_rule_of_several_captures_over_a_key_that_reads_no_way_stops_quickly():
    """The search is bounded by steps, not only by readings: a key with many separators that never reads back."""
    import time

    rule = {'key': '{parameters.a}/{parameters.b}/{parameters.c}/{parameters.d}x', 'store': '{parameters.a}'}
    key = 'a/' * 1000
    assert len(key) <= state_key._PIN_KEY_MAX
    started = time.perf_counter()
    assert state_key.pin_store(rule, {'key': key, 'store': ['a']}) is None
    assert state_key.pin_store(rule, {'key': key}) is None
    assert time.perf_counter() - started < 2.0


def test_a_pin_key_longer_than_any_real_key_is_never_read():
    long_name = 'a' * (state_key._PIN_KEY_MAX + 1)
    pin = _pin(AZURE_RULE, {'parameters': {'accountName': long_name}})
    assert pin is not None
    assert state_key.pin_store(AZURE_RULE, pin) is None


@pytest.mark.parametrize('store', [None, ['minio.lan']], ids=['no store', 'a store'])
def test_a_pin_key_written_as_a_placeholder_is_refused(store):
    """Nothing fills a ``${...}``: a key holding one holds a brace, so it parses as no key, with a store or without."""
    pin = {'key': '${ROCKETRIDE_S3_URL}/{=accessKeyId}'}
    if store is not None:
        pin['store'] = store
    assert state_key.pin_store(S3_RULE, pin) is None


def test_a_one_capture_pin_longer_than_the_bound_still_reads_back():
    # CodeRabbit T13 on #3745: an S3 url's base path has no length limit, and its one capture reads in one place,
    # so the bound on a search between captures never drops the key the conversion made from it
    pin = _pin(S3_RULE, {'parameters': {'url': 'https://minio.example.com/' + 'p' * 2100}})
    assert pin is not None and len(pin['key']) > state_key._PIN_KEY_MAX
    assert state_key.pin_store(S3_RULE, pin) == ['minio.example.com/' + 'p' * 2100]


def test_a_key_only_pin_whose_readings_reach_the_cap_takes_no_store():
    # CodeRabbit T22 on #3745: the walk stops at _PIN_DECODINGS_MAX readings, and the 65th of this key names
    # another store; a key-only pin resolves only when every reading was read
    rule = {'key': '{parameters.prefix}/{parameters.endpoint}', 'store': '{parameters.endpoint}'}
    key = 'v/' + 'east.example/' * 64 + 'west.example'
    assert len(key) <= state_key._PIN_KEY_MAX
    assert state_key.pin_store(rule, {'key': key}) is None
    # Fewer readings than the cap, all of one store: taken
    assert state_key.pin_store(rule, {'key': 'v/east.example'}) == ['east.example']


def test_a_store_names_its_base_path_so_two_paths_on_one_host_are_two_stores():
    # CodeRabbit T24 on #3745: an S3 store off AWS may sit at a path; the pattern keeps it (trailing slashes and a
    # root path dropped, the host lower case), so /archive's pin never holds for /live
    assert state_key.store_pattern('https://MinIO.example:9000/archive/') == 'minio.example:9000/archive'
    assert state_key.store_pattern('https://minio.example:9000/') == 'minio.example:9000'
    assert state_key.store_pattern('https://s3.us-east-1.amazonaws.com') == 's3.us-east-1.amazonaws.com'
    archive = _pin(S3_RULE, {'parameters': {'url': 'https://minio.example:9000/archive'}})
    assert archive is not None and archive['store'] == ['minio.example:9000/archive']
    assert state_key.pin_store(S3_RULE, archive) == ['minio.example:9000/archive']
    assert not state_key.store_holds('minio.example:9000/live', 'minio.example:9000/archive')
    assert state_key.store_holds('minio.example:9000/archive', 'minio.example:9000/archive')


def test_a_saved_pin_with_a_trailing_dot_host_reads_back_as_the_same_store():
    # CodeRabbit T23 on #3745: a pin converted before store_pattern dropped a trailing dot saved the host with it;
    # it reads back as the host without, a port kept, and a .suffix entry is never widened
    for url, saved, now in (
        ('https://minio.example.com./', 'minio.example.com.', ['minio.example.com']),
        ('https://minio.example.com.:9000/', 'minio.example.com.:9000', ['minio.example.com:9000']),
    ):
        pin = _pin(S3_RULE, {'parameters': {'url': url}})
        assert pin is not None and pin['store'] == now
        assert state_key.pin_store(S3_RULE, {'key': pin['key'], 'store': [saved]}) == now
    aws = _pin(S3_RULE, {'parameters': {}})
    assert aws is not None and aws['store'] == ['.amazonaws.com']
    assert state_key.pin_store(S3_RULE, aws) == aws['store']
    assert state_key.pin_store(S3_RULE, {'key': aws['key'], 'store': ['.amazonaws.com.']}) is None


@pytest.mark.parametrize(
    ('address', 'pattern'),
    [
        ('https://S3.us-east-1.amazonaws.com/', 's3.us-east-1.amazonaws.com'),
        ('http://127.0.0.1:9000', '127.0.0.1:9000'),
        ('https://minio.lan:443', 'minio.lan'),
        # A base path is part of the store (CodeRabbit T24 on #3745): the relay sends every request under it
        ('http://minio.lan:80/bucket/', 'minio.lan/bucket'),
        ('minio.internal:9000', 'minio.internal:9000'),
        ('acct.blob.core.windows.net', 'acct.blob.core.windows.net'),
        ('', ''),
        ('http://', ''),
        ('http://host:notaport', ''),
        ('https://[broken', ''),
        ('[broken', ''),
    ],
)
def test_a_store_address_is_compared_by_its_host_and_an_explicit_port(address, pattern):
    assert state_key.store_pattern(address) == pattern


def test_the_pin_reads_the_old_values_as_written_and_leaves_the_connection_field_for_the_server():
    assert _pin(S3_RULE, {'parameters': {'url': 'https://minio.example.com/', 'accessKey': 'x'}}) == {
        'key': 'https://minio.example.com//{=accessKeyId}',
        'store': ['minio.example.com'],
    }
    # No url: the old node's default store, AWS
    assert _pin(S3_RULE, {'parameters': {'accessKey': 'x'}}) == {'key': '/{=accessKeyId}', 'store': ['.amazonaws.com']}
    # A default fills an absent value only; one written empty stays empty, as the old node read it
    assert _pin(AZURE_RULE, {'parameters': {'accountName': 'acct'}})['key'] == 'acct/blob.core.windows.net'
    assert _pin(AZURE_RULE, {'parameters': {'accountName': 'acct', 'endpointSuffix': 'x.cn'}})['key'] == 'acct/x.cn'


@pytest.mark.parametrize(
    ('rule', 'config'),
    [
        # A value holding a brace (a {=field} the server fills, or a ${...} placeholder) makes no key
        (S3_RULE, {'parameters': {'url': 'https://{=secretAccessKey}'}}),
        (S3_RULE, {'parameters': {'url': '${ROCKETRIDE_S3_URL}'}}),
        # A value that is no string
        (S3_RULE, {'parameters': {'url': 9000}}),
        # The old node refused to run without its account name, so it never ran
        (AZURE_RULE, {'parameters': {'accountKey': 'k'}}),
        (AZURE_RULE, {'parameters': {'accountName': ''}}),
        # Malformed rules
        ({**S3_RULE, 'extra': 1}, {'parameters': {}}),
        ({'key': '', 'store': ''}, {'parameters': {}}),
        ({'key': '/{=accessKeyId}', 'store': '{parameters.url}'}, {'parameters': {}}),
        ({**AZURE_RULE, 'requires': 'parameters.accountName'}, {'parameters': {'accountName': 'acct'}}),
        ('not a rule', {'parameters': {}}),
    ],
)
def test_no_pin_is_made_from_what_the_old_node_could_not_have_keyed_by(rule, config):
    assert _pin(rule, config) is None


def test_the_well_formed_check_names_a_bad_state_key_rule():
    service = {
        'credentials': {'type': 's3'},
        'stateKeyRule': {'key': '{=secretAccessKey}', 'storeWhenEmpty': ['amazonaws.com'], 'requires': 'p', 'other': 1},
    }
    problems = _state_key_rule_problems('x.json', service)
    assert any('unknown members' in problem for problem in problems)
    assert any('no store template' in problem for problem in problems)
    assert any('.suffix patterns' in problem for problem in problems)
    assert any('requires is not a list' in problem for problem in problems)
    assert any('{=secretAccessKey} is no plain field' in problem for problem in problems)
    assert _state_key_rule_problems('x.json', {'credentials': {'type': 's3'}, 'stateKeyRule': S3_RULE}) == []
