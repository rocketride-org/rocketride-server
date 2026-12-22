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
Node configs hold no secrets: a key belongs to the node's connection, never to its settings.

Three checks:

1. The loader refuses a secret setting. ``rocketlib.config.resolveConfig`` refuses a service whose own settings
   (its ``properties``, through groups, selector branches and array items) declare a field marked
   ``"secret": true``: such a service's node is refused, naming the service and the setting. A connection's own
   fields (the ``properties`` of its ``credentials`` block) are not settings and are never refused. The rule is
   tested here on synthetic resolved schemas, and every shipped service is resolved under it.
2. No setting is named like a key (``password``, ``botToken``, ``apiKeyId``, ``connection_string``) unless it is
   marked secret (the loader's) or named in ``NAME_EXCUSED`` with what it holds instead. The loader reads the
   flag; this check reads names, so a key kept in a setting whose ``"secret": true`` was taken off still fails.
   It reads the services files from the repository tree with the node lint's own JSONC reader (no engine).
3. No field of a node's connection form is also one of its own settings, or a key of its test configs.

What these checks do not see. They read each setting's ``"secret"`` flag and its name, never a value or a
default: a key written into a default, a test profile or a stored pipeline passes them. Check 2's vocabulary
(``CREDENTIAL_WORDS``, ``CREDENTIAL_PAIRS``) has no ``serviceKey``, ``sshKey``, ``url``, ``uri``,
``webhookUrl`` or ``*HeaderValue``, so a key kept under such a name and not marked secret passes all three, and
a URL that carries a login (``https://user:pass@host``) is judged by none of them.
"""

import copy
import importlib.util
import json
import re
from pathlib import Path
from typing import Collection

import pytest
from rocketlib.config import ConfigError, ConfigView, resolveConfig

#: The repository root (this file is packages/ai/tests/ai/modules/task/).
REPO = Path(__file__).resolve().parents[6]

#: Where the node folders are.
NODES = REPO / 'nodes' / 'src' / 'nodes'

#: What the loader's refusal of a secret setting says, in every refusal.
REFUSAL = "a secret belongs in the node's connection"


# ============================================================================
# 1. The loader refuses a secret setting
# ============================================================================


def _leaf(name: str, path: str, **members):
    """One resolved leaf, as the engine emits it: its short name and its dotted path."""
    return {'name': name, 'path': path, 'type': 'string', **members}


def _schema(*properties, credentials=None):
    """A resolved schema of a service titled ``Demo``: its type constant, ``properties`` and an optional connection."""
    schema = {
        'title': 'Demo',
        'protocol': 'demo://',
        'properties': [{'name': 'type', 'path': 'type', 'type': 'constant', 'default': 'demo'}, *properties],
        'params': [],
    }
    if credentials is not None:
        schema['credentials'] = credentials
    return schema


#: A connection whose one field is a secret ``apikey``, as the engine resolves a credentials block.
CONNECTION = {
    'type': 'demo',
    'label': 'Demo',
    'properties': [_leaf('host', 'host'), _leaf('apikey', 'apikey', secret=True)],
}


def _refusal(schema):
    """The loader's refusal of ``schema`` with nothing stored, or None when it resolves."""
    try:
        resolveConfig(schema, {})
    except ConfigError as error:
        return str(error)
    return None


#: A secret setting at each depth the loader walks, with the config path it is named by.
SECRET_SETTINGS = [
    (_leaf('token', 'token', secret=True), 'token'),
    ({'name': 'auth', 'properties': [_leaf('token', 'auth.token', secret=True)]}, 'auth.token'),
    (
        {
            'name': 'mode',
            'path': 'mode',
            'type': 'string',
            'default': 'none',
            'enum': {
                'none': {'properties': []},
                'key': {'properties': [_leaf('token', 'key.token', secret=True)]},
            },
        },
        'key.token',
    ),
    (
        {
            'name': 'headers',
            'path': 'headers',
            'type': 'array',
            'default': [],
            'item': {
                'name': 'header',
                'type': 'object',
                'properties': [_leaf('name', 'headers[].name'), _leaf('value', 'headers[].value', secret=True)],
            },
        },
        'headers[].value',
    ),
    # An array's "items" (the JSON Schema spelling) is passed through as written, its flags included
    (
        {
            'name': 'pairs',
            'path': 'pairs',
            'type': 'array',
            'default': [],
            'items': {'type': 'object', 'properties': [{'name': 'password', 'type': 'string', 'secret': True}]},
        },
        'pairs[].password',
    ),
]


@pytest.mark.parametrize(
    ('declared', 'path'),
    SECRET_SETTINGS,
    ids=['at the root', 'in a group', 'in a selector branch', 'in an array item', 'in an array items'],
)
def test_a_secret_setting_is_refused_naming_the_service_and_the_setting(declared, path):
    """A setting marked secret, at any depth, refuses the service: a secret belongs in the node's connection."""
    for schema in (_schema(declared), _schema(declared, credentials=copy.deepcopy(CONNECTION))):
        refused = _refusal(schema)
        assert refused is not None, f'a secret setting at {path} loaded'
        assert 'Demo' in refused and f'"{path}"' in refused and REFUSAL in refused, refused


def test_a_secret_in_a_branch_that_is_not_selected_is_refused_too():
    """The rule reads what the service declares, not what a config selects: the unselected branch's secret counts."""
    declared, _path = SECRET_SETTINGS[2]
    try:
        resolveConfig(_schema(declared), {'mode': 'none'})
        refused = None
    except ConfigError as error:
        refused = str(error)
    assert refused is not None and REFUSAL in refused, refused


def test_a_setting_named_as_a_connection_field_is_still_refused():
    """A setting is never the connection's field, whatever its name: the pipeline would store its value."""
    refused = _refusal(_schema(_leaf('apikey', 'apikey', secret=True), credentials=copy.deepcopy(CONNECTION)))
    assert refused is not None and '"apikey"' in refused and REFUSAL in refused, refused


def test_a_secret_field_of_the_connection_is_accepted():
    """The connection's own fields hold the secret: the service loads, and its view serves none of them."""
    view = resolveConfig(_schema(_leaf('region', 'region'), credentials=copy.deepcopy(CONNECTION)), {'region': 'eu'})
    assert isinstance(view, ConfigView) and view.region == 'eu' and 'apikey' not in view


def test_a_service_with_no_connection_and_no_secret_is_accepted():
    """No connection, no secret: nothing to refuse, and a setting whose flag is false is no secret."""
    view = resolveConfig(_schema(_leaf('region', 'region'), _leaf('label', 'label', secret=False)), {'region': 'eu'})
    assert isinstance(view, ConfigView) and view.region == 'eu'


def test_every_shipped_service_loads_under_the_rule():
    """
    Every service the engine serves resolves without the secret-setting refusal.

    Each schema is resolved with nothing stored: the refusal is raised whatever the config, so a refused service
    is named here (and is a finding, not something to excuse).
    """
    from rocketlib import IJson, getServiceDefinitions

    from ai.common.node_config import node_schema

    listed = IJson.toDict(getServiceDefinitions([], True))
    services = listed.get('services', listed)
    checked, refused = 0, []
    for provider in sorted(services):
        schema = node_schema(provider)
        if schema is None:
            continue
        checked += 1
        try:
            resolveConfig(schema, {}, provider=provider)
        except ConfigError as error:
            if REFUSAL in str(error):
                refused.append(str(error))
    assert refused == []
    assert checked > 100


# ============================================================================
# 2. No setting is named like a key
# ============================================================================


def _strip_jsonc():
    """The node lint's own JSONC reader (services files carry // comments and trailing commas)."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_secrets', REPO / 'scripts' / 'lint-node-code.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.strip_jsonc


def _load_tree(root: Path):
    """
    Read every services file under ``root``'s nodes.

    Args:
        root: A repository root (``nodes/src/nodes/*/services*.json`` under it).

    Returns:
        ``(services, shared)``: ``services`` maps each service file's path
        (relative to ``root``) to ``(node folder, service)``; ``shared`` maps
        each shared definition's name to ``(definition, its file)``, from the
        definition files (those with no ``protocol``).
    """
    strip_jsonc = _strip_jsonc()
    services, shared = {}, {}
    for path in sorted((root / 'nodes' / 'src' / 'nodes').glob('*/services*.json')):
        doc = json.loads(strip_jsonc(path.read_text(encoding='utf-8')))
        where = path.relative_to(root).as_posix()
        if not isinstance(doc, dict):
            continue
        if 'protocol' in doc:
            services[where] = (path.parent.name, doc)
            continue
        for name, definition in (doc.get('propertyDefinitions') or {}).items():
            shared[name] = (definition, where)
    return services, shared


def _merge(target, overrides):
    """
    The engine's JSON merge (``Value::merge``, jsonCpp_Ext.ipp): ``overrides`` over ``target``, as a new value.

    An object merges member by member, recursively, so an override of one member of a nested object (an
    inherited selector branch's ``title``) keeps that object's other members (the branch's ``properties``).
    Anything else (text, a boolean such as ``"secret": false``, a list, null) replaces what it lands on.
    """
    if not isinstance(overrides, dict):
        return overrides
    merged = dict(target) if isinstance(target, dict) else {}
    for key, value in overrides.items():
        merged[key] = _merge(merged.get(key), value)
    return merged


def _with_bases(names: set, local: dict, shared: dict) -> set:
    """
    ``names`` and every definition their ``base`` chains name, as the engine's lookup follows them.

    A definition the credential type reaches only as another one's base (``held.alias`` with
    ``"base": "held.apiToken"``) is used by that type, not an unreached setting. A cycle stops.
    """
    seen = set(names)
    pending = list(names)
    while pending:
        definition, _ = _lookup(pending.pop(), local, shared)
        base = definition.get('base') if isinstance(definition, dict) else None
        if isinstance(base, str) and base not in seen:
            seen.add(base)
            pending.append(base)
    return seen


def _lookup(name: str, local: dict, shared: dict):
    """
    One definition by name as the engine's ``lookupField`` finds it: ``(definition, label)``.

    A local definition of a name a shared one also has is merged over the shared one, so a member the local
    one leaves out is inherited, and one it sets wins. The label names the definition, and the file of a shared
    one. An unknown name gives ``(None, name)``: the engine's load refuses it.
    """
    if name in local and name in shared:
        return _merge(shared[name][0], local[name]), name
    if name in local:
        return local[name], name
    if name in shared:
        definition, file = shared[name]
        return definition, f'{name} in {file}'
    return None, name


def _resolve(specifier, local: dict, shared: dict):
    """
    One property specifier as the engine's ``expandProperty`` resolves it: ``(field, label)``.

    A bare string names a definition; a ``{"base": name, ...}`` merges its other members over that
    definition; any other object is inline (labelled ``inline``). A definition may itself be
    ``{"base": other, ...}``: the chain is followed to its end, each layer merged over the one it names. A chain
    that names a definition twice, or an unknown one, gives ``(None, label)``: the engine's load refuses it. A
    field with no ``name`` takes the name it was reached by.
    """
    if isinstance(specifier, str):
        original = specifier
        field, label = _lookup(original, local, shared)
    elif isinstance(specifier, dict) and isinstance(specifier.get('base'), str):
        original = specifier['base']
        field, label = _lookup(original, local, shared)
        if field is not None:
            field = _merge(field, {k: v for k, v in specifier.items() if k != 'base'})
    elif isinstance(specifier, dict):
        return specifier, 'inline'
    else:
        return None, repr(specifier)
    followed = [original]
    while isinstance(field, dict) and isinstance(field.get('base'), str):
        alias = field['base']
        if alias in followed:
            return None, label
        followed.append(alias)
        base, _ = _lookup(alias, local, shared)
        if base is None:
            return None, label
        field = _merge(base, {k: v for k, v in field.items() if k != 'base'})
    if isinstance(field, dict) and 'name' not in field:
        field = {**field, 'name': original}
    return field, label


def _walk(specifiers, local: dict, shared: dict, found: list, used: set, keep, prefix=(), depth=0) -> None:
    """
    Collect the leaves ``specifiers`` reach that ``keep`` takes into ``found``, and every name they use into ``used``.

    ``keep(field, short name)`` takes a leaf. Each is ``(path, label)``: the config path the engine gives it
    (``prefix`` joined with its short name) and its definition's label.
    """
    if depth > 32 or not isinstance(specifiers, list):
        return
    for specifier in specifiers:
        _walk_one(specifier, local, shared, found, used, keep, prefix, depth)


def _walk_one(specifier, local: dict, shared: dict, found: list, used: set, keep, prefix, depth) -> None:
    """
    One specifier of :func:`_walk`: itself, then its group, its selector branches and its array item.

    Paths as the engine builds them (services.cpp, ``expandProperty`` and ``expandChildren``): a leaf's path is
    its level's prefix joined with its short name; a group has none and adds its name to its children's
    prefix; a selector branch adds the branch name, except for a specifier every branch lists (JSON-equal),
    which is hoisted to the selector's own level and so has one path; an array's item is under ``<path>[]``.
    """
    if isinstance(specifier, str):
        used.add(specifier)
    elif isinstance(specifier, dict) and isinstance(specifier.get('base'), str):
        used.add(specifier['base'])
    field, label = _resolve(specifier, local, shared)
    if not isinstance(field, dict):
        return
    name = field.get('name')
    name = name.split('.')[-1] if isinstance(name, str) else None
    group = isinstance(field.get('properties'), list) and 'enum' not in field
    path = '.'.join((*prefix, name)) if name is not None and not group else None
    if path and keep(field, name):
        found.append((path, label))
    if isinstance(field.get('properties'), list):
        _walk(field['properties'], local, shared, found, used, keep, (*prefix, name or ''), depth + 1)
    if isinstance(field.get('enum'), dict):
        listed = [
            branch['properties'] if isinstance(branch, dict) and isinstance(branch.get('properties'), list) else []
            for branch in field['enum'].values()
        ]
        hoisted = [spec for spec in listed[0] if all(spec in other for other in listed[1:])] if listed else []
        for value, specifiers in zip(field['enum'], listed):
            for spec in specifiers:
                at = prefix if spec in hoisted else (*prefix, value)
                _walk_one(spec, local, shared, found, used, keep, at, depth + 1)
    if 'item' in field:
        _walk_one(field['item'], local, shared, found, used, keep, (f'{path or ""}[]',), depth + 1)


#: What an unreached local definition is keyed by: it has no config path (the engine never expands it).
UNREACHED = '(unreached) '

#: Words of a setting's name that say it holds a key. "token" is singular on purpose: an LLM's
#: ``maxTokens`` counts tokens and holds none.
CREDENTIAL_WORDS = frozenset({'password', 'passwd', 'passphrase', 'secret', 'token', 'bearer', 'apikey', 'credential'})

#: Adjacent word pairs that say the same (``accessKey``, ``connection_string``).
CREDENTIAL_PAIRS = frozenset(
    {('api', 'key'), ('access', 'key'), ('private', 'key'), ('connection', 'string'), ('client', 'secret')}
)

#: Settings named like a key that hold none, each with what it holds instead. Only shrinks.
NAME_EXCUSED = {
    'tool_tenki/services.json: git_auth_secret': (
        "the NAME of a Luxor secret (a placeholder's name), never its value: the node refuses a value that "
        'looks like an issued token (IGlobal.py, _git_auth_settings), and Luxor adds the value outside the VM'
    ),
    'tool_tenki/services.json: secret_policies': (
        'the names of Luxor request policies to attach, never a key: the policies and their secrets live in Luxor'
    ),
}


def credential_named(name: str) -> bool:
    """
    Whether a setting's short name says it holds a key: a word of :data:`CREDENTIAL_WORDS` or a pair of
    :data:`CREDENTIAL_PAIRS`, the name split into camelCase and snake_case words (``botToken``,
    ``apiKeyId``, ``connection_string``; not ``maxTokens`` or ``tokenizer``).

    Only those words: ``serviceKey``, ``sshKey``, ``url``, ``uri``, ``webhookUrl`` and a ``*HeaderValue`` name
    read as no key here, whatever they hold.
    """
    words = [word.lower() for word in re.findall(r'[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])', name)]
    return any(word in CREDENTIAL_WORDS for word in words) or any(
        pair in CREDENTIAL_PAIRS for pair in zip(words, words[1:])
    )


def _named_not_secret(field: dict, name: str) -> bool:
    """A leaf named like a key that is not marked secret (a secret one is the loader's to refuse)."""
    return field.get('secret') is not True and credential_named(name)


def named_entries(services: dict, shared: dict) -> dict:
    """
    Every setting named like a key and not marked secret, one ``"<folder>/<file>: <path>"`` entry each, with its label.

    What the ``properties`` reach, by config path, and each local definition they do not reach (keyed
    ``"(unreached) <name>"``: it is declared), unless only the node's own credential type uses it (a connection
    field is not a setting).
    """
    entries = {}
    for where, (folder, service) in services.items():
        local = service.get('propertyDefinitions') or {}
        found, used = [], set()
        _walk(service.get('properties'), local, shared, found, used, _named_not_secret)
        connection_used: set = set()
        credentials = service.get('credentials')
        if isinstance(credentials, dict):
            _walk(credentials.get('properties'), local, shared, [], connection_used, _named_not_secret)
            connection_used = _with_bases(connection_used, local, shared)
        for path, label in found:
            entries[f'{folder}/{Path(where).name}: {path}'] = label
        for name in local:
            if name in used or name in connection_used:
                continue
            field, label = _resolve(name, local, shared)
            # The setting's short name is its resolved name (an explicit "name" wins over the key), as the
            # walker reads it for a reached setting
            short = field.get('name') if isinstance(field, dict) else None
            if isinstance(short, str) and _named_not_secret(field, short.split('.')[-1]):
                entries[f'{folder}/{Path(where).name}: {UNREACHED}{name}'] = label
    return entries


def name_problems(services: dict, shared: dict, excused: Collection[str]) -> list:
    """
    Every setting named like a key that is not excused, and every excuse that names none.

    The loader refuses a setting marked secret; this check closes the door beside it, a key kept in a setting
    whose ``"secret": true`` was simply taken off. It reads names, not the flag.

    It reads names only, never a value or a default, and only the names :func:`credential_named` knows: a key
    under another name (``sshKey``, a URL or a header value) passes it. A connection's own fields are not
    settings, so it never reads them.

    Args:
        services: ``where -> (folder, service)``.
        shared: The shared definitions.
        excused: The ``"<folder>/<services file>: <path>"`` entries excused (:data:`NAME_EXCUSED`).

    Returns:
        One line per entry.
    """
    declared = named_entries(services, shared)
    problems = [
        f'{entry} ({declared[entry]}) is named like a key: a node takes its keys from an Agent Connection '
        '(a "credentials" block), never from a setting of its own; if it holds no key, excuse it in NAME_EXCUSED '
        'with what it holds'
        for entry in sorted(set(declared) - set(excused))
    ]
    problems += [
        f'{entry} is no longer a setting named like a key: remove it from NAME_EXCUSED in {Path(__file__).name}'
        for entry in sorted(set(excused) - set(declared))
    ]
    return problems


def test_the_tree_has_services_and_shared_definitions():
    """The walk reads the real tree: a tree it cannot see would pass every check vacuously."""
    services, shared = _load_tree(REPO)
    assert len(services) > 100
    assert any(file.startswith('nodes/src/nodes/core/services.common.') for _definition, file in shared.values())


def test_no_setting_is_named_like_a_key_unless_excused_and_the_excuses_only_shrink():
    """
    No setting named like a key that is not marked secret, beyond NAME_EXCUSED.

    It reads names, not the flag: a key left in a setting whose "secret": true was taken off still fails.
    """
    services, shared = _load_tree(REPO)
    assert name_problems(services, shared, NAME_EXCUSED) == []


#: A shared definition file's entries, as :func:`_load_tree` returns them.
DEMO_FILE = 'nodes/src/nodes/core/services.common.demo.json'
SHARED = {
    'demo.apikey': ({'type': 'string', 'title': 'API key', 'secret': True}, DEMO_FILE),
    'demo.host': ({'type': 'string', 'title': 'Host'}, DEMO_FILE),
}


def _service(**members):
    """A minimal services object with ``members`` beside its protocol."""
    return {'protocol': 'demo://', **members}


def test_a_name_reads_as_a_key_by_its_words_not_its_letters():
    """Words split from camelCase and snake_case: a key word, or a key pair; never a count of LLM tokens."""
    for name in (
        'password',
        'botToken',
        'apiKeyId',
        'api_key',
        'accessKey',
        'secretKey',
        'connection_string',
        'clientSecret',
        'bearer',
    ):
        assert credential_named(name), name
    for name in ('maxTokens', 'numberOfTokens', 'tokenizer', 'keyField', 'apiVersion', 'host', 'username'):
        assert not credential_named(name), name


def test_a_key_whose_secret_flag_was_taken_off_and_a_stale_excuse_are_named():
    """A setting named like a key without the flag fails wherever it sits; an excuse that names nothing fails too."""
    services = {
        'nodes/src/nodes/plain/services.json': (
            'plain',
            _service(properties=['demo.host', {'name': 'password', 'type': 'string'}]),
        ),
        'nodes/src/nodes/nested/services.json': (
            'nested',
            _service(
                properties=[{'name': 'auth', 'type': 'object', 'properties': [{'name': 'apiToken', 'type': 'string'}]}]
            ),
        ),
        'nodes/src/nodes/flagged/services.json': ('flagged', _service(properties=['demo.apikey'])),
    }
    assert name_problems(services, SHARED, {'gone/services.json: secret_name'}) == [
        'nested/services.json: auth.apiToken (inline) is named like a key: a node takes its keys from an Agent '
        'Connection (a "credentials" block), never from a setting of its own; if it holds no key, excuse it in '
        'NAME_EXCUSED with what it holds',
        'plain/services.json: password (inline) is named like a key: a node takes its keys from an Agent '
        'Connection (a "credentials" block), never from a setting of its own; if it holds no key, excuse it in '
        'NAME_EXCUSED with what it holds',
        f'gone/services.json: secret_name is no longer a setting named like a key: remove it from NAME_EXCUSED in '
        f'{Path(__file__).name}',
    ]
    # The flagged one is the loader's; excused, the other two pass
    assert (
        name_problems(services, SHARED, {'plain/services.json: password', 'nested/services.json: auth.apiToken'}) == []
    )


def test_a_local_definition_no_property_reaches_counts_unless_only_the_connection_uses_it():
    """A declared local definition named like a key counts though no property reaches it."""
    services = {
        'nodes/src/nodes/stray/services.json': (
            'stray',
            _service(propertyDefinitions={'stray.apiToken': {'type': 'string'}}, properties=['demo.host']),
        ),
        'nodes/src/nodes/held/services.json': (
            'held',
            _service(
                propertyDefinitions={'held.apiToken': {'type': 'string'}},
                properties=['demo.host'],
                credentials={'type': 'held', 'properties': ['held.apiToken']},
            ),
        ),
    }
    assert named_entries(services, SHARED) == {'stray/services.json: (unreached) stray.apiToken': 'stray.apiToken'}


def test_a_definition_the_connection_reaches_only_as_a_base_is_the_connections():
    """credentials.properties names held.alias, whose base is held.apiToken: neither is an unreached setting."""
    services = {
        'nodes/src/nodes/held/services.json': (
            'held',
            _service(
                propertyDefinitions={
                    'held.alias': {'base': 'held.apiToken', 'title': 'Key'},
                    'held.apiToken': {'type': 'string'},
                    'held.unrelatedToken': {'type': 'string'},
                },
                properties=['demo.host'],
                credentials={'type': 'held', 'properties': ['held.alias']},
            ),
        ),
    }
    # The unrelated definition is still reported; the base the connection reaches is not
    assert named_entries(services, SHARED) == {
        'held/services.json: (unreached) held.unrelatedToken': 'held.unrelatedToken'
    }


def test_an_unreached_definition_is_judged_by_its_explicit_name():
    """The engine takes an explicit "name" as the short name: demo.value named apiToken reads as a key."""
    services = {
        'nodes/src/nodes/odd/services.json': (
            'odd',
            _service(
                propertyDefinitions={'odd.value': {'name': 'apiToken', 'type': 'string'}}, properties=['demo.host']
            ),
        ),
    }
    assert named_entries(services, SHARED) == {'odd/services.json: (unreached) odd.value': 'odd.value'}


# ============================================================================
# 3. No field of a connection form is also a setting
# ============================================================================


def _config_paths(properties) -> set:
    """Every field path a node's config panel names: its "properties" list, through groups and selector branches."""
    found = set()
    for entry in properties or ():
        if isinstance(entry, str):
            found.add(entry)
        elif isinstance(entry, dict):
            if isinstance(entry.get('base'), str):
                found.add(entry['base'])
            found |= _config_paths(entry.get('properties'))
            branches = entry.get('enum')
            if isinstance(branches, dict):
                for branch in branches.values():
                    if isinstance(branch, dict):
                        found |= _config_paths(branch.get('properties'))
    return found


def form_clashes(services: dict) -> list:
    """
    Each connection field a node also puts in its own settings, where a pipe would save it.

    A node's connection form is the paths its ``credentials.properties`` lists. A form field is the
    connection's: it is never also in the node's config panel ("properties", groups and selector branches
    included), and its field name is never a key of a test or fulltest block's "config", the pipe config a
    test runs with. The legacy profiles are exempt: they describe old pipes, whose fields the conversion
    moves into a connection.

    One key is the node's own and not a clash: on a node whose connection is asked for only under a "when" (a
    sign-in mode), a test config's key naming one of the node's own settings in its panel is that setting, of the
    mode that asks for no connection (Redis's port, for its disposable fixture server).

    Args:
        services: As :func:`_load_tree` returns them.

    Returns:
        One line per clash, naming the file, the field and where it also appears.
    """
    problems = []
    for where, (_folder, service) in sorted(services.items()):
        block = service.get('credentials')
        if not isinstance(block, dict):
            continue
        form = {entry if isinstance(entry, str) else entry.get('base') for entry in block.get('properties') or ()}
        form.discard(None)
        local = service.get('propertyDefinitions') or {}
        panel = _config_paths(service.get('properties'))
        for path in sorted(form & panel):
            problems.append(f'{where}: {path} is in its connection form and in its own settings')
        names = {(local.get(path) or {}).get('name') or path.rsplit('.', 1)[-1]: path for path in form}
        # The node's own settings, by the name a test config sets them by, when the connection has a mode of its own
        own = (
            {(local.get(path) or {}).get('name') or path.rsplit('.', 1)[-1] for path in panel}
            if block.get('when')
            else set()
        )
        for section in ('test', 'fulltest'):
            block = service.get(section)
            config = block.get('config') if isinstance(block, dict) else None
            if isinstance(config, dict):
                for key in sorted(set(config) & set(names) - own):
                    problems.append(
                        f'{where}: {names[key]} is in its connection form, and its {section} config sets {key}'
                    )
    return problems


def test_no_node_puts_a_field_of_its_connection_form_in_its_own_settings():
    """
    A connection's field is the connection's: no node also puts it in its own settings, so no key lands in a pipe.

    The form is what a node's credentials block lists; the same field in its config panel, or set by name in
    a test's config, would put the connection's value (a key among them) into the pipe's config.
    """
    services, _shared = _load_tree(REPO)
    assert form_clashes(services) == []


def test_a_form_field_in_the_nodes_own_settings_or_a_test_profile_is_named():
    """The form lists demo.apikey: the same path in the config panel, or apikey in a test config, is a clash."""
    local = {'demo.apikey': {'type': 'string', 'secret': True}, 'demo.host': {'type': 'string'}}
    form = {'type': 'demo', 'properties': ['demo.host', 'demo.apikey']}
    caught = {
        'nodes/src/nodes/demo/services.json': (
            'demo',
            _service(
                propertyDefinitions=local,
                properties=[{'name': 'auth', 'properties': ['demo.apikey']}],
                credentials=form,
                test={'profiles': ['default'], 'config': {'apikey': '${ROCKETRIDE_APIKEY}'}},
                legacy={'profiles': {'default': {'apikey': ''}}},
            ),
        )
    }
    assert form_clashes(caught) == [
        'nodes/src/nodes/demo/services.json: demo.apikey is in its connection form and in its own settings',
        'nodes/src/nodes/demo/services.json: demo.apikey is in its connection form, and its test config sets apikey',
    ]
    # The form alone, with the legacy profile naming the old field, is clean
    clean = {'nodes/src/nodes/demo/services.json': ('demo', _service(propertyDefinitions=local, credentials=form))}
    assert form_clashes(clean) == []


@pytest.mark.parametrize('when', [{'authMode': ['connection']}, None], ids=['sign-in-mode', 'always'])
def test_a_test_config_key_of_the_nodes_own_setting_is_its_own_only_beside_a_sign_in_mode(when):
    """Redis's shape: its own port in its panel, a connection form with a port asked for only under a "when".

    The test config's port is the node's own setting, of the mode that asks for no connection, so it is not a
    clash. With no "when" the connection is always asked for, and the same key is one.
    """
    local = {
        'demo.authMode': {'type': 'string'},
        'demo.port': {'type': 'integer'},
        'demo_connection.port': {'type': 'integer'},
        'demo_connection.apikey': {'type': 'string', 'secret': True},
    }
    form = {'type': 'demo', 'properties': ['demo_connection.port', 'demo_connection.apikey']}
    if when:
        form['when'] = when
    services = {
        'nodes/src/nodes/demo/services.json': (
            'demo',
            _service(
                propertyDefinitions=local,
                properties=['demo.authMode', 'demo.port'],
                credentials=form,
                test={'profiles': ['default'], 'config': {'port': 6381, 'apikey': 'x'}},
            ),
        )
    }
    clashes = form_clashes(services)
    # apikey is the connection's alone: always a clash
    apikey = 'nodes/src/nodes/demo/services.json: demo_connection.apikey is in its connection form, and its test config sets apikey'
    port = 'nodes/src/nodes/demo/services.json: demo_connection.port is in its connection form, and its test config sets port'
    assert clashes == ([apikey] if when else [apikey, port])
