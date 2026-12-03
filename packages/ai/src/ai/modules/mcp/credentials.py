# Copyright 2026 Aparavi Software AG. MIT License.
"""Credential catalog + per-caller readiness for the integrations surface.

The catalog is derived from the service definitions the engine already hands
us: a property carrying an "env" member declares which account variable
supplies it, and "secret" marks it as a credential rather than a plain
setting. There is no second source of truth to keep in sync — the node's own
services.json is the only place a credential is described.

Exact suggested-name match => configured. A boundary-aware token match (an
underscore-separated part of the env-var name starting with a node token) only
*surfaces* candidates for the agent to confirm — it never confers readiness.
An env-keys read failure yields 'unconfirmed' for everything, never
'available': a read error must not look like "nothing is set up".

A node converted to Agent Connections declares no `env` property: its
definition carries a `credentials` block naming the credential type, and its
key lives in a keyring connection that each level (the person, a team, the
workspace) chooses for the node per pipeline. Such a node is listed by that
block, and its readiness comes from the caller's connections of the type
(`client.credentials.list`), never from variables:

    connected         the caller sees at least one usable connection of the
                      type: their own, a team's or the workspace's
    available         they see none
    unconfirmed       a read failed; a failure is never read as "none"
    unavailable here  this server does not serve the type (`credentials.types`)

It is never 'configured' (which connection a node runs on is chosen per
pipeline, and checking that choice is not this catalog's job) and never has
a `wiring`: the `.pipe` names no connection. Its setup block lists usable
connections by id, name and level only. The reply goes to a third-party
model, so no field value of a connection ever rides in it.
"""

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional

logger = logging.getLogger(__name__)
_GENERIC_TOKENS = frozenset(
    {
        'store',
        'tool',
        'db',
        'graph',
        'llm',
        'embedding',
        'memory',
        'search',
        'rerank',
        'vision',
        'cloud',
        'api',
        'agent',
        'eval',
    }
)

SETUP_HOW = (
    'Set these variables in RocketRide: VS Code extension -> RocketRide: '
    'Settings -> Variables, or https://app.rocketride.ai/settings/variables. '
    'Then re-run list_integrations - the node becomes usable immediately.'
)

#: The readiness of a node that runs on a keyring connection (see the module docstring).
CONNECTED = 'connected'
AVAILABLE = 'available'
UNCONFIRMED = 'unconfirmed'
UNAVAILABLE_HERE = 'unavailable here'

#: Everything a setup block says about one connection. ``level`` is the SDK's
#: ``scope`` (``user``, ``team`` or ``org``). Nothing else of the record (its
#: fields, scopes, origin, owner) is copied: the reply goes to a third-party model.
CONNECTION_ROW_KEYS = ('id', 'name', 'level')


@dataclass(frozen=True)
class CredField:
    path: str
    title: str
    kind: str  # 'secret' | 'endpoint' | 'identifier' | 'text'
    required: bool
    suggests: str
    review: bool = False
    # False: described, never auto-wired or required by MCP readiness/setup. The node
    # reads the field elsewhere (for example inside list rows), so a top-level binding
    # would be ignored. Catalog parsing normalizes required to False for these fields.
    auto_wire: bool = True


@dataclass(frozen=True)
class Integration:
    name: str
    title: str
    docs: str
    fields: tuple
    # False: list the node without auto-wiring secrets (it runs with authType none).
    wire: bool = True
    # The credential type of the node's `credentials` block, or None for a node
    # that reads its credentials from variables. Set, it decides readiness.
    connection: Optional[str] = None
    # The block's scopes as authored: fixed names, {"field": ...} entries and
    # field maps; what a connection of the type must allow for this node.
    scopes: tuple = ()
    # The type's display name (the engine resolves it into the block); the type when absent.
    connection_label: str = ''


def _walk_properties(properties: Any, out: List[CredField], in_item: bool = False) -> None:
    """Collect every `env`-carrying property, however deeply it is nested.

    A credential is not always a plain top-level property: it can sit inside
    an enum branch (one auth mode needs a token, another does not), inside a
    group, or be the item of an array. Walking every shape means a node's
    credentials are found wherever the author put them, instead of only in
    the places a flat scan would look.

    ``in_item`` is set while walking an array's item: the node reads such a
    credential inside each row, never at the top level, so it is described
    (its variable name stays discoverable) but never auto-wired and never
    required by readiness or setup; a top-level binding would be ignored.
    """
    if not isinstance(properties, list):
        return
    for prop in properties:
        if not isinstance(prop, dict):
            continue

        env = prop.get('env')
        name = prop.get('name')
        path = prop.get('path')
        # The engine stamps every leaf with a string path and env name; a
        # leaf that does not is left out rather than allowed to break the
        # whole listing later (nest_wiring splits the path). Groups and
        # branches carry no env and are still walked below.
        well_typed = isinstance(env, str) and isinstance(name, str) and (path is None or isinstance(path, str))
        if env and name and well_typed:
            # The schema stamps every leaf with its resolved `path`
            # (`cloud.apikey` for a leaf inside the `cloud` branch); that is
            # where the resolver reads the value, so that is what a caller
            # wiring the credential must set. The bare name is only right for
            # a top-level leaf, so it is the fallback, not the rule.
            out.append(
                CredField(
                    path=path or name,
                    title=prop.get('title') or name,
                    kind='secret' if prop.get('secret') else 'text',
                    required=bool(prop.get('required', True)) and not in_item,
                    suggests=env,
                    auto_wire=not in_item,
                )
            )

        # An object-form enum keys its branches by value; each branch may
        # expose its own properties.
        branches = prop.get('enum')
        if isinstance(branches, dict):
            for branch in branches.values():
                if isinstance(branch, dict):
                    _walk_properties(branch.get('properties'), out, in_item)

        _walk_properties(prop.get('properties'), out, in_item)
        item = prop.get('item')
        if isinstance(item, dict):
            _walk_properties([item], out, True)


def _connection_of(definition: Mapping[str, Any]) -> tuple:
    """Read a definition's `credentials` block: ``(type, label, scopes)``, or ``(None, '', ())`` without one.

    The engine resolves the block into the type it names (its ``label``
    among the type's members) with the node's ``scopes`` as authored; a
    definition as authored has only ``type`` and ``scopes``, so the label
    falls back to the type. A block with no string type is not a
    connection: the engine refuses one at load, and the catalog leaves it
    out rather than listing a node it cannot name a type for.
    """
    block = definition.get('credentials')
    if not isinstance(block, Mapping):
        return None, '', ()
    kind = block.get('type')
    if not isinstance(kind, str) or not kind:
        return None, '', ()
    label = block.get('label')
    scopes = block.get('scopes')
    return (
        kind,
        label if isinstance(label, str) and label else kind,
        tuple(scopes) if isinstance(scopes, list) else (),
    )


def catalog_from_definitions(definitions: Any) -> Dict[str, Integration]:
    """Build the credential catalog from `getServices` definitions.

    Only nodes that actually declare a credential appear: an `env` property
    or a `credentials` block (a node that runs on a keyring connection). A
    node with neither needs no setup, so listing it as an "integration"
    would be noise.
    """
    out: Dict[str, Integration] = {}
    if not isinstance(definitions, dict):
        return out
    for name, definition in definitions.items():
        if not isinstance(definition, dict):
            continue
        fields: List[CredField] = []
        _walk_properties(definition.get('properties'), fields)
        connection, label, scopes = _connection_of(definition)
        if not fields and connection is None:
            continue
        out[name] = Integration(
            name=name,
            title=definition.get('title') or name,
            docs=definition.get('documentation') or '',
            fields=tuple(fields),
            connection=connection,
            scopes=scopes,
            connection_label=label,
        )
    return out


def nest_wiring(flat: Dict[str, str]) -> Dict[str, Any]:
    """Materialise ``{path: placeholder}`` into the nested config tree the path addresses.

    A credential's ``path`` is where the resolver reads it AND where the
    engine's encrypt walk (``findNested`` from the component ``config``
    root, by resolved path, into ``secureParameters``) looks for it.
    Neither walk accepts the dotted path as one flat key: the resolver
    rejects it, and the encrypt walk descends object by object, so a flat
    ``cloud.apikey`` would never be lifted and would ride back out of
    ``rrext_validate`` - and into the stored pipeline - with its expanded
    secret in plaintext. So the wiring handed to a caller is already the
    nested tree; copying it into the component ``config`` puts every value
    where both walks find it. A top-level path is unchanged by this.

    Raises:
        ValueError: Two paths claim the same key as both a leaf and a group.
    """
    out: Dict[str, Any] = {}
    for path, value in flat.items():
        parts = path.split('.')
        node = out
        for part in parts[:-1]:
            child = node.setdefault(part, {})
            if not isinstance(child, dict):
                raise ValueError(f'credential path {path!r} nests under a leaf')
            node = child
        if isinstance(node.get(parts[-1]), dict):
            raise ValueError(f'credential path {path!r} is also a group')
        node[parts[-1]] = value
    return out


def node_tokens(name: str) -> frozenset:
    parts = [p.upper() for p in name.split('_') if p not in _GENERIC_TOKENS and len(p) > 2]
    return frozenset(parts) if parts else frozenset({name.upper()})


@dataclass(frozen=True)
class Connections:
    """What the caller's keyring says about the credential types one call needs.

    Attributes:
        served: The types this server serves (``credentials.types``); None
            when that read failed, so no type can be called unavailable.
        usable: Per type read, the caller's usable connections of it, each
            ``{id, name, level}`` only; None for a type whose read failed.
            A type the server does not serve is never read.
    """

    served: Optional[frozenset]
    usable: Mapping[str, Optional[tuple]]


def _usable_rows(records: Any) -> tuple:
    """The usable connections of a ``credentials.list`` answer, each reduced to ``{id, name, level}``.

    Usable is active with no ``problem`` (a record the proxy will not serve
    as saved is still listed, but a node cannot run on it). Only the three
    keys are copied, never the record: its fields, scopes and origin stay
    out of a reply that goes to a third-party model.

    Raises:
        TypeError: The answer is not a list, so it says nothing either way.
    """
    if not isinstance(records, list):
        raise TypeError(f'credentials.list answered {type(records).__name__}, not a list')
    rows = []
    for record in records:
        if not isinstance(record, Mapping) or record.get('status') != 'active' or record.get('problem'):
            continue
        rows.append({'id': record.get('id'), 'name': record.get('name'), 'level': record.get('scope')})
    return tuple(rows)


async def _read_usable(client, kind: str) -> Optional[tuple]:
    """The caller's usable connections of ``kind``; None on any failure."""
    try:
        return _usable_rows(await client.credential_list(kind))
    except Exception as exc:  # noqa: BLE001 - any failure means "unknown", not "empty"
        logger.warning('credentials.list(%s) failed; its readiness degrades to unconfirmed: %s', kind, exc)
        return None


async def fetch_connections(client, kinds: Iterable[str]) -> Connections:
    """Read which of ``kinds`` this server serves and the caller's usable connections of each.

    One ``credentials.types`` read, then one ``credentials.list(type)`` per
    served type, concurrently. Any failure is recorded as unknown (None),
    never as "none": a read error must not look like "nothing is set up".
    """
    try:
        types = await client.credential_types()
        if not isinstance(types, list):
            # Anything but a list says nothing about what is served; reading
            # it as an empty list would call every type unavailable here
            raise TypeError(f'credentials.types answered {type(types).__name__}, not a list')
        served = frozenset(
            entry['type'] for entry in types if isinstance(entry, Mapping) and isinstance(entry.get('type'), str)
        )
    except Exception as exc:  # noqa: BLE001 - any failure means "unknown", not "unserved"
        logger.warning('credentials.types failed; connection readiness degrades to unconfirmed: %s', exc)
        return Connections(served=None, usable={})

    wanted = sorted({kind for kind in kinds if kind in served})
    answers = await asyncio.gather(*(_read_usable(client, kind) for kind in wanted))
    return Connections(served=served, usable=dict(zip(wanted, answers)))


def _evaluate_connection(spec: Integration, connections: Optional[Connections]) -> dict:
    """The readiness of a node that runs on a keyring connection: never 'configured', never a wiring."""
    rows: Optional[tuple] = None
    if connections is None or connections.served is None:
        status = UNCONFIRMED
    elif spec.connection not in connections.served:
        status = UNAVAILABLE_HERE
    else:
        rows = connections.usable.get(spec.connection)
        if rows is None:
            status = UNCONFIRMED
        else:
            status = CONNECTED if rows else AVAILABLE
    return {
        'status': status,
        'env_error': False,
        'missing': [],
        'candidates': [],
        'connections': [dict(row) for row in rows or ()],
    }


def evaluate(spec: Integration, env_keys: Optional[List[str]], connections: Optional[Connections] = None) -> dict:
    """The readiness of one catalog entry.

    A node with a `credentials` block is judged by ``connections`` alone (see
    the module docstring); None there, as when the caller never read them,
    is 'unconfirmed'. Any other node is judged by the caller's variable
    names, ``env_keys`` (None when that read failed).
    """
    if spec.connection is not None:
        return _evaluate_connection(spec, connections)
    if not spec.wire:
        # Optional-auth nodes must stay listed and must not emit a secret-only
        # wiring dict (that would recreate #2495: authToken with authType none).
        return {
            'status': 'configured',
            'env_error': False,
            'missing': [],
            'candidates': [],
            'wiring': None,
        }
    required = [f for f in spec.fields if f.required]
    if env_keys is None:
        return {
            'status': 'unconfirmed',
            'env_error': True,
            'missing': [f.suggests for f in required],
            'candidates': [],
            'wiring': None,
        }
    have = set(env_keys)
    missing = [f.suggests for f in required if f.suggests not in have]
    if not missing:
        flat = {
            f.path: '${' + f.suggests + '}' for f in spec.fields if f.auto_wire and (f.required or f.suggests in have)
        }
        try:
            wiring = nest_wiring(flat)
        except ValueError as exc:
            # A definition declaring a credential on both a group and its child
            # cannot be wired as one tree. Report the node unconfirmed instead of
            # failing the whole listing, so every other node stays discoverable.
            logger.warning('%s: credential paths collide, wiring withheld: %s', spec.name, exc)
            # candidates are VARIABLE names a caller may bind; a definition
            # defect is reported on its own key, never as a binding proposal
            return {
                'status': 'unconfirmed',
                'env_error': False,
                'missing': [],
                'candidates': [],
                'wiring': None,
                'definition_error': f'credential paths collide in the node definition: {exc}',
            }
        return {'status': 'configured', 'env_error': False, 'missing': [], 'candidates': [], 'wiring': wiring}
    tokens = node_tokens(spec.name)
    # Match on name *parts*, not raw substrings: a part must start with the
    # token, so GITHUB_TOKEN and GIT_PAT match tool_git's GIT while
    # DIGITALOCEAN_TOKEN does not. A wrong candidate is worse than none —
    # the model is told to propose a binding from these.
    candidates = sorted(
        k for k in have if any(p.startswith(t) for t in tokens for p in re.split(r'[^A-Z0-9]+', k.upper()))
    )
    status = 'unconfirmed' if candidates else 'available'
    return {'status': status, 'env_error': False, 'missing': missing, 'candidates': candidates, 'wiring': None}


async def fetch_env_keys(client) -> Optional[List[str]]:
    """The caller's merged variable *names* (never values); None on any failure."""
    try:
        keys = await client.get_environment_keys()
        return list(keys) if keys is not None else None
    except Exception as exc:  # noqa: BLE001 - any failure means "unknown", not "empty"
        logger.warning('get_environment_keys failed; readiness degrades to unconfirmed: %s', exc)
        return None


def connection_kinds(specs: Iterable[Integration]) -> List[str]:
    """The credential types the connection nodes among ``specs`` run on, each once."""
    return sorted({spec.connection for spec in specs if spec.connection is not None})


def needs_env_keys(specs: Iterable[Integration]) -> bool:
    """Whether any of ``specs`` is judged by the caller's variable names (a node with no `credentials` block)."""
    return any(spec.connection is None for spec in specs)


def _connection_setup_block(spec: Integration, state: dict) -> dict:
    """The setup block of a node that runs on a keyring connection.

    It says where to add a connection of the node's type and that it must be
    chosen for the node, and lists the caller's usable connections by id,
    name and level only: no field value of a connection, and no secret.
    """
    label = spec.connection_label or spec.connection
    if state['status'] == UNAVAILABLE_HERE:
        how = (
            f'This server does not serve {label} connections (type {spec.connection}), '
            'so this node cannot run here. Use a RocketRide server that serves them.'
        )
    else:
        how = (
            f'Add a new {label} connection in RocketRide: Settings > Agent Connections (your own, '
            "your team's or the workspace's), then choose it for this node in each agent (pipeline) "
            'that uses it. The pipeline names no connection and the node takes no key in its config.'
        )
        if spec.scopes:
            how += ' The connection must allow what this node needs (see scopes).'
    block = {
        'connection': spec.connection,
        'label': label,
        'how': how,
        'connections': [{key: row.get(key) for key in CONNECTION_ROW_KEYS} for row in state.get('connections') or ()],
        'docs': spec.docs,
    }
    if state['status'] == UNCONFIRMED:
        block['note'] = 'Your connections could not be read, so whether you already have one is unknown.'
    return block


def setup_block(spec: Integration, state: Optional[dict] = None) -> dict:
    """The setup instructions for ``spec``: the variables to set, or for a connection node, the connection to add."""
    if spec.connection is not None:
        return _connection_setup_block(spec, state or {'status': UNCONFIRMED})
    return {
        'variables': [f.suggests for f in spec.fields if f.required],
        'how': SETUP_HOW,
        'docs': spec.docs,
    }


def describe_state(spec: Integration, state: dict) -> dict:
    """Shape an `evaluate()` state into the caller-facing readiness block
    shared by every credential-aware tool result: `status`/`missing`/
    `candidates` plus exactly one of `wiring` (configured) or `setup`
    (not yet configured) -- never both, so a caller can branch on which key
    is present rather than parsing `status` themselves.

    A connection node's block is `status`, `connection` (the type), `scopes`
    and `setup`, always: even 'connected' still needs a connection chosen
    for the node in each pipeline. It never carries `wiring`.
    """
    if spec.connection is not None:
        return {
            'status': state['status'],
            'connection': spec.connection,
            'scopes': list(spec.scopes),
            'setup': setup_block(spec, state),
        }
    result = {
        'status': state['status'],
        'missing': state['missing'],
        'candidates': state['candidates'],
    }
    if state['status'] == 'configured':
        result['wiring'] = state['wiring']
    else:
        result['setup'] = setup_block(spec)
    if state.get('definition_error'):
        # The defect is in the node definition, not in the caller's variables;
        # say so beside the setup block so nobody chases variables they have set
        result['definition_error'] = state['definition_error']
    return result
