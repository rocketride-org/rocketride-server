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
Node configs hold no secrets (D20): a key belongs to the node's connection, never to its settings.

Node settings are moving off ``"secret": true`` (the encrypted block is no
longer supported): a key, token or password is an Agent Connection's field.
Two rules over every services file under ``nodes/src/nodes``, read from the
repository tree with the node lint's own JSONC reader (no engine):

1. No secret setting is read in a mode a node's connection serves. A
   ``credentials`` block with no ``when`` serves every mode, so none of its
   settings is secret. With a ``when``, only the modes it leaves out keep
   theirs: a secret in a selector branch the ``when`` does not list
   (tool_github's App key), or a ``when`` key itself, which selects that
   mode (tool_slack's webhook URL, tool_github's credential map). Any other
   is named in ``WHEN_EXCUSED`` with why the connection never serves it.
2. No new secret setting: ``ALLOWED`` lists each one the tree declares
   today, per services file and config path (so a listed folder gaining
   one, or a new services file with one, fails), and it only shrinks. Its
   folders are pinned a second time in a test of their own.
3. No setting is named like a key (``password``, ``botToken``, ``apiKeyId``,
   ``connection_string``) unless it is marked secret (rule 2's) or named in
   ``NAME_EXCUSED`` with what it holds instead. Rule 2 reads the flag; this
   one reads names, so a key kept in a setting whose ``"secret": true`` was
   taken off still fails, and it holds once the engine ignores the flag.

A node's settings are what its ``properties`` reach: a local
``propertyDefinitions`` entry, an inline property, or a shared definition
(``core/services.common*.json``: a file with no ``protocol``) the node names by a bare string or a ``{"base": ...}``
specifier, through groups, selector branches and array items. A shared
secret is the referencing node's. A local definition the node never reaches
still counts (it is declared), unless only the node's own credential type
uses it: a connection field is not a setting.

Definitions resolve as the engine's load resolves them (services.cpp,
``lookupField`` and ``expandProperty``): a local definition is merged over a
shared one of the same name, each ``base`` layer is merged over the one it
names, and the merge is the engine's recursive object merge. Each setting is
identified by the config path the engine registers its secret under.

What these rules do not see. They read each setting's ``"secret"`` flag
and its name, never a value or a default: a key written into a default, a
test profile or a stored pipeline passes them. Rule 3's vocabulary
(``CREDENTIAL_WORDS``, ``CREDENTIAL_PAIRS``) has no ``serviceKey``,
``sshKey``, ``url``, ``uri``, ``webhookUrl`` or ``*HeaderValue``, so a key
kept under such a name and not marked secret passes all three: today
``google.serviceKey`` (``core/services.common.google.json``, a service
account key file) does. A URL that carries a login
(``https://user:pass@host``) is judged by no rule here. And a connection's
own fields (what a node's ``credentials`` block lists, for its own
credential type) are exempt from all three: they are the connection's, not
settings. These limits are stated, not closed: the rules are not grown here.
"""

import importlib.util
import json
import re
from pathlib import Path
from typing import Collection

import pytest

#: The repository root (this file is packages/ai/tests/ai/modules/task/).
REPO = Path(__file__).resolve().parents[6]

#: Where the node folders are.
NODES = REPO / 'nodes' / 'src' / 'nodes'

#: Every secret setting the tree declares today, one ``"<folder>/<services file>: <config path>"`` entry a line,
#: sorted. Per setting, not per folder: a listed folder that gains a secret setting, or a new services file
#: with one, fails as a new folder does. A setting is its config path, as the engine registers a secret (one
#: definition reached at two paths is two settings; a field every branch of a selector lists is hoisted to one
#: path); a local definition the node never reaches has none, so it is ``"(unreached) <definition>"``. This
#: list only shrinks: an entry whose setting stops being secret (its key moves to the connection) leaves it,
#: and none ever joins it. Its folders are pinned a second time, in
#: test_the_allow_list_names_exactly_these_folders, so a new name is a visible edit in two places.
ALLOWED = (
    'aparavi_aql/services.json: password',
    'db_clickhouse/services.json: password',
    'discord/services.json: parameters.botToken',
    'graph_arango/services.json: token.token',
    'graph_arango/services.json: userpass.password',
    'graph_falkordb/services.json: password',
    'graph_falkordb/services.json: url.url',
    'graph_neo4j/services.json: token.token',
    'graph_neo4j/services.json: userpass.password',
    'llm_bedrock/services.json: accessKey',
    'llm_bedrock/services.json: secretKey',
    'memory_persistent/services.json: redis.redis_password',
    'msservices/services.sharepoint.json: parameters.clientSecret',
    'store_atlas/services.json: host',
    'store_elasticsearch/services.opensearch.json: basic.password',
    'store_pinecone/services.json: apikey',
    'store_weaviate/services.json: cloud.apikey',
    'telegram/services.json: parameters.botToken',
    'text_output/services.json: parameters.password',
    'tool_daytona/services.json: apikey',
    'tool_git/services.json: ssh.sshKey',
    'tool_git/services.json: ssh.sshPassphrase',
    'tool_git/services.json: token.token',
    'tool_github/services.json: (unreached) github.credentialValue',
    'tool_github/services.json: app.privateKey',
    'tool_github/services.json: credentialMap',
    'tool_github/services.json: pat.token',
    'tool_guild/services.json: apiKeyId',
    'tool_guild/services.json: apiKeySecret',
    'tool_http_request/services.json: api_key.authHeaderValue',
    'tool_http_request/services.json: basic.authPassword',
    'tool_http_request/services.json: bearer.authToken',
    'tool_laserdata_memory/services.json: cloud.connection_string',
    'tool_laserdata_memory/services.json: local.connection_string',
    'tool_masky/services.json: apikey',
    'tool_mcp_client/services.butterbase.json: bearer',
    'tool_mcp_client/services.json: sse.bearer',
    'tool_mcp_client/services.json: streamable-http.bearer',
    'tool_mem0/services.json: api_key',
    'tool_n8n/services.json: apiKey',
    'tool_n8n/services.json: basic.webhookPassword',
    'tool_n8n/services.json: bearer.webhookToken',
    'tool_n8n/services.json: header.webhookHeaderValue',
    'tool_n8n/services.json: jwt.webhookToken',
    'tool_oura/services.json: token',
    'tool_pipedrive/services.json: apiToken',
    'tool_redis/services.json: password',
    'tool_slack/services.json: webhookUrl',
    'tool_tenki/services.json: apikey',
)

#: Secret settings a service with a ``credentials.when`` keeps although they sit in a mode its "when" selects,
#: each with why the connection never serves the call that reads it (rule 1).
WHEN_EXCUSED = {
    'nodes/src/nodes/tool_github/services.json: pat.token': (
        'the PAT read beside a credential map only, for the repositories no row names; the when holds only with '
        'no map (credentialMap: [null]), so the connection never serves a call that reads it'
    ),
    'nodes/src/nodes/tool_github/services.json: (unreached) github.credentialValue': (
        "a credential map row's own credential, read only when the map has rows, which the when (credentialMap: "
        '[null]) leaves out'
    ),
    'nodes/src/nodes/msservices/services.sharepoint.json: parameters.clientSecret': (
        "the node's own client secret, read only in its settings mode: the when holds for authMode "
        '"connection", and in that mode the endpoint fetches the connection and overwrites the client id and '
        'the secret before any sign-in, so a stored value is never read there. It is not inside a selector '
        'branch, which is what the rule looks for, because moving it under one would change the config path '
        'of every pipeline that already stores it'
    ),
    'nodes/src/nodes/discord/services.json: parameters.botToken': (
        'the bot token of the settings mode; with Sign in with a connection (authMode: [connection]) the endpoint '
        'reads it only to refuse a token set beside the connection at the start, so the connection never serves a '
        'call that uses it (authMode is a root setting, the token sits in the parameters group a "when" cannot name)'
    ),
    'nodes/src/nodes/telegram/services.json: parameters.botToken': (
        'the bot token of the settings mode; with Sign in with a connection (authMode: [connection]) the endpoint '
        'reads it only to refuse a token set beside the connection at the start, so the connection never serves a '
        'call that uses it (authMode is a root setting, the token sits in the bot group a "when" cannot name)'
    ),
    'nodes/src/nodes/tool_mcp_client/services.json: sse.bearer': (
        'the bearer token of the settings mode; with Sign in with a connection (authMode: [connection]) the global '
        'reads it only to refuse a token set beside the connection at the start, so the connection never serves a '
        'call that uses it (authMode is a root setting, the token sits in the transport branch a "when" cannot name)'
    ),
    'nodes/src/nodes/tool_mcp_client/services.json: streamable-http.bearer': (
        'the bearer token of the settings mode; with Sign in with a connection (authMode: [connection]) the global '
        'reads it only to refuse a token set beside the connection at the start, so the connection never serves a '
        'call that uses it (authMode is a root setting, the token sits in the transport branch a "when" cannot name)'
    ),
    'nodes/src/nodes/tool_n8n/services.json: apiKey': (
        'the API key of the settings mode; with Sign in with a connection (authMode: [connection]) the global '
        'reads it only to refuse a key set beside the connection at the start, so the connection never serves a '
        'call that uses it'
    ),
    'nodes/src/nodes/tool_n8n/services.json: basic.webhookPassword': (
        'the webhook password of the settings mode; with Sign in with a connection (authMode: [connection]) the '
        'global reads it only to refuse one set beside the connection at the start, so the connection never '
        'serves a call that uses it (authMode is a root setting, the password sits in the webhook auth basic '
        'branch a "when" cannot name)'
    ),
    'nodes/src/nodes/tool_n8n/services.json: bearer.webhookToken': (
        'the webhook token of the settings mode; with Sign in with a connection (authMode: [connection]) the '
        'global reads it only to refuse one set beside the connection at the start, so the connection never '
        'serves a call that uses it (authMode is a root setting, the token sits in the webhook auth bearer branch'
        ' a "when" cannot name)'
    ),
    'nodes/src/nodes/tool_n8n/services.json: header.webhookHeaderValue': (
        'the webhook header value of the settings mode; with Sign in with a connection (authMode: [connection]) '
        'the global reads it only to refuse one set beside the connection at the start, so the connection never '
        'serves a call that uses it (authMode is a root setting, the value sits in the webhook auth header branch'
        ' a "when" cannot name)'
    ),
    'nodes/src/nodes/tool_n8n/services.json: jwt.webhookToken': (
        'the webhook token of the settings mode; with Sign in with a connection (authMode: [connection]) the '
        'global reads it only to refuse one set beside the connection at the start, so the connection never '
        'serves a call that uses it (authMode is a root setting, the token sits in the webhook auth jwt branch a '
        '"when" cannot name)'
    ),
    'nodes/src/nodes/graph_falkordb/services.json: password': (
        'the password of the host and port and URL profiles; the connection profile (profile: [connection]) lists'
        ' it only so the field keeps its stored place at the root, every profile naming it, and the node never '
        "reads it there: the connection's login is used, so the connection never serves a call that reads it"
    ),
    'nodes/src/nodes/db_clickhouse/services.json: password': (
        'the password of the settings mode; with Sign in with a connection (authMode: [connection]) the global '
        'reads it only to refuse a password set beside the connection at the start, so the connection never '
        'serves a call that uses it'
    ),
    'nodes/src/nodes/tool_redis/services.json: password': (
        'the password of the settings mode; with Sign in with a connection (authMode: [connection]) the global '
        'reads it only to refuse a password set beside the connection at the start, so the connection never '
        'serves a call that uses it'
    ),
}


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
    one leaves out (``"secret": true``) is inherited, and one it sets (``"secret": false``) wins. The label
    names the definition, and the file of a shared one. An unknown name gives ``(None, name)``: the engine's
    load refuses it.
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
    ``{"base": other, ...}`` (llm_bedrock's keys over ``aws.*``, pinecone's over ``vector.apikey``): the chain
    is followed to its end, each layer merged over the one it names. A chain that names a definition twice,
    or an unknown one, gives ``(None, label)``: the engine's load refuses it. A field with no ``name`` takes
    the name it was reached by.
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


def _is_secret(field: dict, _name: str) -> bool:
    """The leaves :func:`_walk` collects by default: those marked ``"secret": true``."""
    return field.get('secret') is True


def _walk(
    specifiers, local: dict, shared: dict, found: list, used: set, prefix=(), branches=(), depth=0, keep=_is_secret
) -> None:
    """
    Collect the leaves ``specifiers`` reach that ``keep`` takes into ``found``, and every name they use into ``used``.

    ``keep(field, short name)`` takes a leaf: by default a secret one. Each is ``(path, label, branches)``:
    the config path the engine registers it by (``prefix`` joined with its short name), its definition's
    label, and the ``(selector path, branch)`` pairs it sits under, outermost first.
    """
    if depth > 32 or not isinstance(specifiers, list):
        return
    for specifier in specifiers:
        _walk_one(specifier, local, shared, found, used, prefix, branches, depth, keep)


def _walk_one(
    specifier, local: dict, shared: dict, found: list, used: set, prefix, branches, depth, keep=_is_secret
) -> None:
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
    # The engine registers a secret by its path; one with no path is never registered
    if path and keep(field, name):
        found.append((path, label, branches))
    if isinstance(field.get('properties'), list):
        _walk(field['properties'], local, shared, found, used, (*prefix, name or ''), branches, depth + 1, keep)
    if isinstance(field.get('enum'), dict):
        listed = [
            branch['properties'] if isinstance(branch, dict) and isinstance(branch.get('properties'), list) else []
            for branch in field['enum'].values()
        ]
        hoisted = [spec for spec in listed[0] if all(spec in other for other in listed[1:])] if listed else []
        for value, specifiers in zip(field['enum'], listed):
            within = (*branches, (path or name, value))
            for spec in specifiers:
                at = prefix if spec in hoisted else (*prefix, value)
                _walk_one(spec, local, shared, found, used, at, within, depth + 1, keep)
    if 'item' in field:
        _walk_one(field['item'], local, shared, found, used, (f'{path or ""}[]',), branches, depth + 1, keep)


#: What an unreached local definition is keyed by: it has no config path (the engine never expands it).
UNREACHED = '(unreached) '


def secrets_in_context(service: dict, shared: dict) -> list:
    """
    Every secret setting one service declares, with where it sits.

    Args:
        service: A services file's object.
        shared: ``name -> (definition, file)``, the shared definitions.

    Returns:
        ``(key, label, branches)`` for each ``"secret": true`` setting its ``properties`` reach, keyed by its
        config path (once per selector branch it sits in), and for each secret local definition it does not
        reach (no path: keyed ``"(unreached) <name>"``, no branches) unless only its own credential type uses
        it. The label names the definition (a shared one with its file), for the messages.
    """
    local = service.get('propertyDefinitions') or {}
    found, used = [], set()
    _walk(service.get('properties'), local, shared, found, used)
    credentials = service.get('credentials')
    connection_found, connection_used = [], set()
    if isinstance(credentials, dict):
        # A credential type the node declares: its fields are the connection's, not settings (and so are the
        # definitions they name as their base)
        _walk(credentials.get('properties'), local, shared, connection_found, connection_used)
        connection_used = _with_bases(connection_used, local, shared)
    for name in local:
        if name in used or name in connection_used:
            continue
        field, label = _resolve(name, local, shared)
        if isinstance(field, dict) and field.get('secret') is True:
            found.append((f'{UNREACHED}{name}', label, ()))
    return found


def secret_labels(service: dict, shared: dict) -> dict:
    """
    The secret settings one service declares: each one's key, with its definition's label.

    Args:
        service: A services file's object.
        shared: ``name -> (definition, file)``, the shared definitions.

    Returns:
        ``key -> label`` (:func:`secrets_in_context`); a hoisted setting, listed once per branch, is one key.
    """
    return {key: label for key, label, _branches in secrets_in_context(service, shared)}


def secret_settings(service: dict, shared: dict) -> list:
    """
    The secret settings one service declares, sorted.

    Args:
        service: A services file's object.
        shared: ``name -> (definition, file)``, the shared definitions.

    Returns:
        The keys (config paths) of its ``"secret": true`` settings (:func:`secrets_in_context`).
    """
    return sorted(secret_labels(service, shared))


def _named(keys, labels: dict) -> list:
    """``keys`` as a message names them: each with its definition's label, ``"<key> (<label>)"``."""
    return [f'{key} ({labels[key]})' for key in sorted(keys)]


def _covered(when: dict, path, branches: tuple) -> bool:
    """
    Whether a secret is read in a mode the connection serves: one its ``when`` can hold in.

    A secret that is itself a ``when`` key selects the other mode (tool_slack's webhook URL, tool_github's
    credential map), and one in a selector branch the ``when`` does not list is read in a mode with no
    connection (tool_github's App key, tool_microsoft_365's user sign-in): neither is covered. Any other is.
    A ``when`` names root settings, so only the setting whose whole path is the key is exempt (not a
    ``backup.hook`` beside a root ``hook``), and a branch is matched by its selector's path.
    """
    if path in when:
        return False
    for selector, value in branches:
        listed = when.get(selector)
        if isinstance(listed, list) and value not in listed:
            return False
    return True


def rule_one_problems(services: dict, shared: dict, excused: Collection[str] = ()) -> list:
    """
    Every service that declares a secret setting read in a mode its connection serves.

    With no ``when`` the connection serves every mode, so no secret is allowed. With one, the secrets it
    covers (:func:`_covered`) are refused, unless ``excused`` names one, with its reason.

    A secret is a setting whose ``"secret"`` flag is true: an unflagged key, and any value or default, is not
    read here (rule 3 reads names; nothing reads values).

    Args:
        services: ``where -> (folder, service)``, as :func:`_load_tree` returns it.
        shared: The shared definitions.
        excused: ``"<where>: <label>"`` entries a service with a ``when`` may keep (:data:`WHEN_EXCUSED`).

    Returns:
        One line per offending services file, naming its secret settings.
    """
    problems = []
    for where, (_folder, service) in sorted(services.items()):
        credentials = service.get('credentials')
        if not isinstance(credentials, dict):
            continue
        when = credentials.get('when')
        found = secrets_in_context(service, shared)
        labels = {key: label for key, label, _branches in found}
        if not isinstance(when, dict):
            if labels:
                problems.append(
                    f'{where}: its credentials block has no "when", so its connection holds every key, yet it '
                    f'declares secret settings {_named(labels, labels)}: remove them (the node reads them from '
                    'the connection)'
                )
            continue
        covered = {
            key for key, _label, branches in found if _covered(when, key, branches) and f'{where}: {key}' not in excused
        }
        if covered:
            problems.append(
                f'{where}: its connection serves the modes its "when" selects, yet the secret settings '
                f'{_named(covered, labels)} are read there: remove them, or keep them only in a mode the "when" '
                'leaves out'
            )
    return problems


def secret_entries(services: dict, shared: dict) -> dict:
    """Every secret setting of the tree, one ``"<folder>/<services file>: <key>"`` entry each, with its label."""
    return {
        f'{folder}/{Path(where).name}: {key}': label
        for where, (folder, service) in services.items()
        for key, label in secret_labels(service, shared).items()
    }


def allow_list_problems(services: dict, shared: dict, allowed: Collection[str]) -> list:
    """
    Every secret setting that breaks the allow list: one it does not list, or one it lists that is gone.

    Per setting, not per folder: a listed folder that gains a secret, or a new services file of one that
    declares any, fails as a new folder does.

    It counts the ``"secret"`` flag, never a value or a default, and never a connection's own fields.

    Args:
        services: ``where -> (folder, service)``.
        shared: The shared definitions.
        allowed: The ``"<folder>/<services file>: <key>"`` entries allowed (:data:`ALLOWED`).

    Returns:
        One line per entry, a new one naming its definition's label.
    """
    declared = secret_entries(services, shared)
    problems = [
        f'{entry} ({declared[entry]}) is a secret setting: a node takes its keys from an Agent Connection '
        '(a "credentials" block), never from a "secret": true setting'
        for entry in sorted(set(declared) - set(allowed))
    ]
    problems += [
        f'{entry} is no longer a secret setting: remove it from ALLOWED in {Path(__file__).name}'
        for entry in sorted(set(allowed) - set(declared))
    ]
    return problems


#: Words of a setting's name that say it holds a key. "token" is singular on purpose: an LLM's
#: ``maxTokens`` counts tokens and holds none.
CREDENTIAL_WORDS = frozenset({'password', 'passwd', 'passphrase', 'secret', 'token', 'bearer', 'apikey', 'credential'})

#: Adjacent word pairs that say the same (``accessKey``, ``connection_string``).
CREDENTIAL_PAIRS = frozenset(
    {('api', 'key'), ('access', 'key'), ('private', 'key'), ('connection', 'string'), ('client', 'secret')}
)

#: Settings named like a key that hold none, each with what it holds instead (rule 3). Only shrinks.
NAME_EXCUSED = {
    'tool_github/services.json: (unreached) github.credentialRepository': (
        "a credential map row's repository pattern (owner/repo, owner/* or *), never a key: the row's key is "
        'github.credentialValue, marked secret'
    ),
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
    """A leaf named like a key that is not marked secret (a secret one is rule 2's)."""
    return field.get('secret') is not True and credential_named(name)


def named_entries(services: dict, shared: dict) -> dict:
    """
    Every setting named like a key and not marked secret, one ``"<folder>/<file>: <path>"`` entry each, with its label.

    As rule 2 counts them (:func:`secrets_in_context`): what the ``properties`` reach, by config path, and each
    local definition they do not reach (keyed ``"(unreached) <name>"``: it is declared), unless only the node's
    own credential type uses it (a connection field is not a setting).
    """
    entries = {}
    for where, (folder, service) in services.items():
        local = service.get('propertyDefinitions') or {}
        found, used = [], set()
        _walk(service.get('properties'), local, shared, found, used, keep=_named_not_secret)
        connection_used: set = set()
        credentials = service.get('credentials')
        if isinstance(credentials, dict):
            _walk(credentials.get('properties'), local, shared, [], connection_used, keep=_named_not_secret)
            connection_used = _with_bases(connection_used, local, shared)
        for path, label, _branches in found:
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
    Rule 3: every setting named like a key that is not excused, and every excuse that names none.

    Rule 2 pins the settings marked secret; this one closes the door beside it, a key kept in a setting whose
    ``"secret": true`` was simply taken off. It reads names, not the flag, so it still holds once the engine
    ignores the flag.

    It reads names only, never a value or a default, and only the names :func:`credential_named` knows: a key
    under another name (``google.serviceKey``, ``sshKey``, a URL or a header value) passes it. A connection's
    own fields are not settings, so it never reads them.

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


# ============================================================================
# The tree as it stands
# ============================================================================


def test_the_tree_has_services_and_shared_definitions():
    """The walk reads the real tree: a tree it cannot see would pass every rule vacuously."""
    services, shared = _load_tree(REPO)
    assert len(services) > 100
    assert any(file.startswith('nodes/src/nodes/core/services.common.') for _definition, file in shared.values())


def test_a_service_whose_connection_takes_every_key_declares_no_secret_setting():
    """
    Rule 1: no secret setting is read in a mode the node's connection serves.

    With no "when" that is every mode. With one, only the secrets in a mode its "when" leaves out (or a "when"
    key itself, which selects that mode) stay, and each other one is named in WHEN_EXCUSED with its reason.
    """
    services, shared = _load_tree(REPO)
    assert rule_one_problems(services, shared, WHEN_EXCUSED) == []


def test_every_when_excuse_names_a_secret_its_when_would_refuse():
    """An excuse that no longer excuses anything (the secret went, or left the mode) is removed."""
    services, shared = _load_tree(REPO)
    for entry in WHEN_EXCUSED:
        where, key = entry.split(': ', 1)
        assert where in services, entry
        refused = rule_one_problems({where: services[where]}, shared)
        assert refused and f"'{key} (" in refused[0], entry


def test_no_secret_setting_outside_the_allow_list_and_the_list_only_shrinks():
    """Rule 2, per setting: none joins the list (a new folder, file or setting), and one that stopped leaves it."""
    services, shared = _load_tree(REPO)
    assert allow_list_problems(services, shared, ALLOWED) == []


def test_the_allow_list_is_sorted_and_names_real_files():
    """The list is kept one entry per line in order, and each names a services file of a node folder."""
    assert list(ALLOWED) == sorted(set(ALLOWED))
    files = {entry.split(': ', 1)[0] for entry in ALLOWED}
    assert [file for file in sorted(files) if not (NODES / file).is_file()] == []


def test_the_allow_list_names_exactly_these_folders():
    """
    The folders ALLOWED names, pinned a second time: a name added there must be added here too, in plain sight.

    Only removals are ever right: a folder leaves both lists when its last secret setting goes.
    """
    assert {entry.split('/', 1)[0] for entry in ALLOWED} == {
        'aparavi_aql',
        'db_clickhouse',
        'discord',
        'graph_arango',
        'graph_falkordb',
        'graph_neo4j',
        'llm_bedrock',
        'memory_persistent',
        'msservices',
        'store_atlas',
        'store_elasticsearch',
        'store_pinecone',
        'store_weaviate',
        'telegram',
        'text_output',
        'tool_daytona',
        'tool_git',
        'tool_github',
        'tool_guild',
        'tool_http_request',
        'tool_laserdata_memory',
        'tool_masky',
        'tool_mcp_client',
        'tool_mem0',
        'tool_n8n',
        'tool_oura',
        'tool_pipedrive',
        'tool_redis',
        'tool_slack',
        'tool_tenki',
    }


def test_no_setting_is_named_like_a_key_unless_excused_and_the_excuses_only_shrink():
    """
    Rule 3: no setting named like a key that is not marked secret, beyond NAME_EXCUSED.

    It reads names, not the flag: a key left in a setting whose "secret": true was taken off still fails.
    """
    services, shared = _load_tree(REPO)
    assert name_problems(services, shared, NAME_EXCUSED) == []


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


# ============================================================================
# The checks catch a violation (in-memory fixtures)
# ============================================================================

#: A shared definition file's entries, as :func:`_load_tree` returns them.
DEMO_FILE = 'nodes/src/nodes/core/services.common.demo.json'
SHARED = {
    'demo.apikey': ({'type': 'string', 'title': 'API key', 'secret': True}, DEMO_FILE),
    'demo.host': ({'type': 'string', 'title': 'Host'}, DEMO_FILE),
}


def _service(**members):
    """A minimal services object with ``members`` beside its protocol."""
    return {'protocol': 'demo://', **members}


def test_rule_one_catches_a_local_secret_beside_a_connection_and_lets_a_when_keep_it():
    """A secret local setting on a node with a whole connection is named; with a "when" it is allowed."""
    local = {'demo.token': {'type': 'string', 'secret': True}}
    caught = {
        'nodes/src/nodes/demo/services.json': (
            'demo',
            _service(propertyDefinitions=local, properties=['demo.token'], credentials={'type': 'demo'}),
        )
    }
    assert rule_one_problems(caught, SHARED) == [
        'nodes/src/nodes/demo/services.json: its credentials block has no "when", so its connection holds every '
        "key, yet it declares secret settings ['token (demo.token)']: remove them (the node reads them from the "
        'connection)'
    ]


#: A node with a key mode and a connection mode, its connection declared for the connection mode only.
_MODED = {
    'name': 'mode',
    'type': 'string',
    'enum': {
        'key': {'properties': [{'name': 'apikey', 'type': 'string', 'secret': True}]},
        'connection': {'properties': [{'name': 'region', 'type': 'string'}]},
    },
}


def _moded(*extra, when=None):
    """``{where: (folder, service)}`` for one moded node, with ``extra`` properties and its ``when``."""
    credentials = {'type': 'demo', 'when': when or {'mode': ['connection']}}
    return {
        'nodes/src/nodes/demo/services.json': ('demo', _service(properties=[_MODED, *extra], credentials=credentials))
    }


def test_rule_one_lets_a_when_keep_only_the_secrets_in_the_modes_it_leaves_out():
    """A "when" does not switch rule 1 off: a secret read in a mode the connection serves is still refused."""
    # The key mode's key: in a branch the when does not list, so read with no connection
    assert rule_one_problems(_moded(), SHARED) == []
    # A when key that is itself secret selects the other mode (tool_slack's webhook URL)
    hook = {'name': 'hook', 'type': 'string', 'secret': True}
    assert rule_one_problems(_moded(hook, when={'mode': ['connection'], 'hook': [None]}), SHARED) == []
    # A root secret is read in every mode, the connection's included
    token = {'name': 'token', 'type': 'string', 'secret': True}
    assert rule_one_problems(_moded(token), SHARED) == [
        'nodes/src/nodes/demo/services.json: its connection serves the modes its "when" selects, yet the secret '
        'settings [\'token (inline)\'] are read there: remove them, or keep them only in a mode the "when" leaves out'
    ]
    # So is one in the branch the when lists
    served = {**_MODED, 'enum': {**_MODED['enum'], 'connection': {'properties': [token]}}}
    services = {
        'nodes/src/nodes/demo/services.json': (
            'demo',
            _service(properties=[served], credentials={'type': 'demo', 'when': {'mode': ['connection']}}),
        ),
    }
    assert len(rule_one_problems(services, SHARED)) == 1
    # Unless it is excused by name, with its reason
    assert rule_one_problems(_moded(token), SHARED, {'nodes/src/nodes/demo/services.json: token'}) == []


def test_rule_one_catches_a_shared_secret_the_node_references_in_a_branch_and_an_inline_one():
    """A shared definition named by ``base`` inside a selector branch, and an inline secret, are the node's."""
    service = _service(
        properties=[
            'demo.host',
            {
                'name': 'mode',
                'type': 'string',
                'enum': {
                    'cloud': {'properties': [{'base': 'demo.apikey', 'title': 'Key'}]},
                    'local': {'properties': [{'name': 'password', 'type': 'string', 'secret': True}]},
                },
            },
        ],
        credentials={'type': 'demo'},
    )
    assert secret_labels(service, SHARED) == {'cloud.apikey': f'demo.apikey in {DEMO_FILE}', 'local.password': 'inline'}
    assert len(rule_one_problems({'x/services.json': ('x', service)}, SHARED)) == 1
    # A local definition built on a shared secret (llm_bedrock's keys over aws.*) inherits the flag
    based = _service(
        propertyDefinitions={'mine.key': {'base': 'demo.apikey', 'required': True}},
        properties=['mine.key'],
        credentials={'type': 'demo'},
    )
    assert secret_labels(based, SHARED) == {'key': 'mine.key'}
    assert len(rule_one_problems({'x/services.json': ('x', based)}, SHARED)) == 1
    # An override that clears the flag clears the secret
    cleared = _service(properties=[{'base': 'demo.apikey', 'secret': False}], credentials={'type': 'demo'})
    assert rule_one_problems({'x/services.json': ('x', cleared)}, SHARED) == []


def test_a_shared_secret_no_node_references_is_no_nodes():
    """A shared definition is attributed only to the nodes that name it."""
    service = _service(properties=['demo.host'])
    assert secret_settings(service, SHARED) == []


def test_a_connection_field_of_the_nodes_own_credential_type_is_not_a_setting():
    """A local secret used only by the node's own credential type is the connection's field."""
    service = _service(
        propertyDefinitions={'demo.key': {'type': 'string', 'secret': True}},
        properties=[],
        credentials={'type': 'demo_own', 'properties': ['demo.key'], 'scopes': []},
    )
    assert secret_settings(service, SHARED) == []


def test_a_local_definition_of_a_shared_name_keeps_what_it_does_not_override():
    """As lookupField: the local definition merges over the shared one, so an omitted flag is inherited."""
    retitled = _service(propertyDefinitions={'demo.apikey': {'title': 'Key'}}, properties=['demo.apikey'])
    assert secret_labels(retitled, SHARED) == {'apikey': 'demo.apikey'}
    # An explicit local "secret": false still wins
    cleared = _service(propertyDefinitions={'demo.apikey': {'secret': False}}, properties=['demo.apikey'])
    assert secret_settings(cleared, SHARED) == []


def test_an_override_merges_into_an_inherited_object_member_by_member():
    """The engine's merge is recursive: retitling an inherited branch keeps the branch's secret properties."""
    selector = {
        'name': 'mode',
        'type': 'string',
        'enum': {
            'cloud': {'title': 'Cloud', 'properties': ['demo.apikey']},
            'local': {'title': 'Local', 'properties': ['demo.host']},
        },
    }
    shared = {**SHARED, 'demo.mode': (selector, DEMO_FILE)}
    service = _service(properties=[{'base': 'demo.mode', 'enum': {'cloud': {'title': 'Hosted'}}}])
    assert secret_settings(service, shared) == ['cloud.apikey']
    # A scalar override still replaces: the flag cleared on the reference clears the secret
    flagged = _service(properties=[{'base': 'demo.apikey', 'secret': False}])
    assert secret_settings(flagged, shared) == []


def test_a_setting_is_its_config_path_so_one_definition_at_two_paths_is_two_and_a_hoisted_one_is_one():
    """The engine registers a secret by path: two groups naming one definition give two; a hoisted field one."""
    twice = _service(
        properties=[
            {'name': 'parameters', 'properties': ['demo.apikey']},
            {'name': 'backup', 'properties': ['demo.apikey']},
        ]
    )
    assert secret_settings(twice, SHARED) == ['backup.apikey', 'parameters.apikey']
    # Listed (equal) in every branch: hoisted to the selector's level, one path
    hoisted = _service(
        properties=[
            {
                'name': 'mode',
                'type': 'string',
                'enum': {'a': {'properties': ['demo.apikey']}, 'b': {'properties': ['demo.apikey', 'demo.host']}},
            }
        ]
    )
    assert secret_settings(hoisted, SHARED) == ['apikey']
    # In one branch only: under that branch's name
    branched = _service(
        properties=[{'name': 'mode', 'type': 'string', 'enum': {'a': {'properties': ['demo.apikey']}, 'b': {}}}]
    )
    assert secret_settings(branched, SHARED) == ['a.apikey']


def test_only_the_root_setting_a_when_names_is_exempt():
    """A when names root settings: a root ``hook`` it lists selects the other mode, a ``backup.hook`` does not."""
    hook = {'name': 'hook', 'type': 'string', 'secret': True}
    backup = {'name': 'backup', 'properties': [hook]}
    when = {'mode': ['connection'], 'hook': [None]}
    assert rule_one_problems(_moded(hook, when=when), SHARED) == []
    assert rule_one_problems(_moded(hook, backup, when=when), SHARED) == [
        'nodes/src/nodes/demo/services.json: its connection serves the modes its "when" selects, yet the secret '
        'settings [\'backup.hook (inline)\'] are read there: remove them, or keep them only in a mode the "when" '
        'leaves out'
    ]


def test_rule_two_catches_a_new_setting_in_a_new_folder_a_listed_folder_and_a_new_file_and_one_that_stopped():
    """Per setting: an entry off the list fails wherever it is; a listed entry no longer declared fails too."""
    services = {
        'nodes/src/nodes/fresh/services.json': ('fresh', _service(properties=['demo.apikey'])),
        'nodes/src/nodes/listed/services.json': (
            'listed',
            _service(properties=['demo.apikey', {'name': 'extra', 'type': 'string', 'secret': True}]),
        ),
        'nodes/src/nodes/listed/services.more.json': ('listed', _service(properties=['demo.apikey'])),
        'nodes/src/nodes/clean/services.json': ('clean', _service(properties=['demo.host'])),
    }
    allowed = {'listed/services.json: apikey', 'clean/services.json: host'}
    assert allow_list_problems(services, SHARED, allowed) == [
        f'fresh/services.json: apikey (demo.apikey in {DEMO_FILE}) is a secret setting: a node takes its keys from '
        'an Agent Connection (a "credentials" block), never from a "secret": true setting',
        'listed/services.json: extra (inline) is a secret setting: a node takes its keys from an Agent Connection '
        '(a "credentials" block), never from a "secret": true setting',
        f'listed/services.more.json: apikey (demo.apikey in {DEMO_FILE}) is a secret setting: a node takes its keys '
        'from an Agent Connection (a "credentials" block), never from a "secret": true setting',
        f'clean/services.json: host is no longer a secret setting: remove it from ALLOWED in {Path(__file__).name}',
    ]
    every = secret_entries(services, SHARED)
    assert allow_list_problems(services, SHARED, every) == []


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


def test_rule_three_catches_a_key_whose_secret_flag_was_taken_off_and_a_stale_excuse():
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
    # The flagged one is rule 2's; excused, the other two pass
    assert (
        name_problems(services, SHARED, {'plain/services.json: password', 'nested/services.json: auth.apiToken'}) == []
    )


def test_rule_three_counts_a_local_definition_no_property_reaches_unless_only_the_connection_uses_it():
    """A declared local definition named like a key counts though no property reaches it, as rule 2 counts one."""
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
