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

    connected         the caller has at least one usable connection of the
                      type that can serve their own runs: their own, their
                      home team's or the workspace's
    available         they have none
    unconfirmed       a read failed; a failure is never read as "none"
    unavailable here  this server does not serve the type (`credentials.types`)

A team the caller administers but does not belong to as their home team is
listed by `credentials.list` too, but a run resolves by the ladder (own,
home team, workspace), so its connections never serve the caller's runs and
are not counted. The home team comes from `credentials.context`.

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

    A credential's ``path`` is where the resolver reads it, and the resolver
    does not accept the dotted path as one flat key: it rejects it. So a
    flat ``cloud.apikey`` is not a value the node ever sees - it is an
    unknown key at the config root, and a node whose credential sits there
    does not start. The wiring handed to a caller is therefore already the
    nested tree; copying it into the component ``config`` puts every value
    where the resolver finds it. A top-level path is unchanged by this.

    This used to carry a second reason, now gone: the engine's encrypt walk
    descended the same path to lift the value into ``secureParameters``, so
    a flat key also escaped sealing and rode back out of ``rrext_validate``
    in plaintext. The engine no longer seals a pipeline's parameters at all,
    so there is nothing to escape - a secret a pipeline holds, it holds in
    the open, and a secret that should not be in a pipeline belongs in a
    connection. The nesting is still required, for the resolver's reason
    alone.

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
        usable: Per served type the call needs, the caller's usable
            connections of it that serve their own runs, each
            ``{id, name, level}`` only; None for every such type when the
            connections or the caller's context could not be read.
    """

    served: Optional[frozenset]
    usable: Mapping[str, Optional[tuple]]


def _home_team(context: Any) -> Optional[str]:
    """The caller's home team id from a ``credentials.context`` answer; None when they have none.

    Raises:
        TypeError: The answer does not say whether the caller has a home team:
            it is not an object, it has no ``homeTeam`` key (an empty reply
            arrives as ``{}``), or ``homeTeam`` is neither None nor an object
            with a non-empty string ``id``. Reading any of these as "none"
            would drop every home-team connection.
    """
    if not isinstance(context, Mapping):
        raise TypeError(f'credentials.context answered {type(context).__name__}, not an object')
    if 'homeTeam' not in context:
        raise TypeError('credentials.context answered no homeTeam')
    home = context['homeTeam']
    if home is None:
        return None
    if isinstance(home, Mapping) and isinstance(home.get('id'), str) and home['id']:
        return home['id']
    raise TypeError('credentials.context answered a homeTeam without an id')


def _usable_by_type(records: Any, kinds: Iterable[str], home_team: Optional[str]) -> Dict[str, tuple]:
    """The usable connections of one unfiltered ``credentials.list`` answer, grouped by type.

    Usable is active with no ``problem`` (a record the credential fetch will not serve
    as saved is still listed, but a node cannot run on it), and at a level
    that serves the caller's own runs: their own (``user``), the workspace's
    (``org``), or a team's only when that team is their home team. A team
    they administer without belonging to it as home team is listed too,
    but the ladder never resolves their runs to it. Only ``{id, name,
    level}`` is copied, never the record: its fields, scopes and origin
    stay out of a reply that goes to a third-party model.

    Raises:
        TypeError: The answer is not a list, or a row in it is malformed (not
            an object, or without a string ``type``; a row of a type the call
            needs also without a string ``id``). Skipping such a row could
            drop the caller's only connection and read the rest as "none".
    """
    if not isinstance(records, list):
        raise TypeError(f'credentials.list answered {type(records).__name__}, not a list')
    grouped: Dict[str, List[dict]] = {kind: [] for kind in kinds}
    for record in records:
        if not isinstance(record, Mapping) or not isinstance(record.get('type'), str):
            raise TypeError('credentials.list answered a malformed row')
        if record['type'] not in grouped:
            continue
        if not isinstance(record.get('id'), str):
            raise TypeError('credentials.list answered a row without an id')
        if record.get('status') != 'active' or record.get('problem'):
            continue
        level = record.get('scope')
        if level not in ('user', 'org') and not (level == 'team' and home_team and record.get('scopeId') == home_team):
            continue
        grouped[record['type']].append({'id': record.get('id'), 'name': record.get('name'), 'level': level})
    return {kind: tuple(rows) for kind, rows in grouped.items()}


async def fetch_connections(client, kinds: Iterable[str]) -> Connections:
    """Read which of ``kinds`` this server serves and the caller's usable connections of each.

    One ``credentials.types`` read, then, when a type the call needs is
    served, one unfiltered ``credentials.list`` and one ``credentials.context``
    (for the home team), concurrently: three round trips at most, whatever
    the number of types. Any failure is recorded as unknown (None), never as
    "none": a read error must not look like "nothing is set up". Each read
    has the deadline every tool's engine call has: the SDK sets none, and a
    request the engine accepts but never answers would hang the tool.
    """
    # Imported here: the tools package imports this module
    from .tools._common import DEFAULT_TIMEOUT_SECONDS

    try:
        types = await asyncio.wait_for(client.credential_types(), timeout=DEFAULT_TIMEOUT_SECONDS)
        if not isinstance(types, list):
            # Anything but a list says nothing about what is served; reading
            # it as an empty list would call every type unavailable here
            raise TypeError(f'credentials.types answered {type(types).__name__}, not a list')
        if not all(isinstance(entry, Mapping) and isinstance(entry.get('type'), str) for entry in types):
            # A list with a malformed entry is not a complete answer, so it
            # cannot say a type is unserved
            raise TypeError('credentials.types answered a malformed entry')
        served = frozenset(entry['type'] for entry in types)
        if not served:
            # Only called for a catalog the engine built with connection
            # nodes in it, so a server serving no type at all contradicts the
            # engine: that is a broken read, not "unavailable here"
            raise ValueError('credentials.types served no type, though the engine defines connection nodes')
    except Exception as exc:  # noqa: BLE001 - any failure means "unknown", not "unserved"
        logger.warning('credentials.types failed; connection readiness degrades to unconfirmed: %s', exc)
        return Connections(served=None, usable={})

    wanted = sorted({kind for kind in kinds if kind in served})
    if not wanted:
        return Connections(served=served, usable={})
    try:
        # Each read carries its own deadline: gather does not cancel a sibling
        # when one read fails, so a deadline around the gather would stop
        # bounding the read still waiting
        records, context = await asyncio.gather(
            asyncio.wait_for(client.credential_list(), timeout=DEFAULT_TIMEOUT_SECONDS),
            asyncio.wait_for(client.credential_context(), timeout=DEFAULT_TIMEOUT_SECONDS),
        )
        usable: Dict[str, Optional[tuple]] = dict(_usable_by_type(records, wanted, _home_team(context)))
    except Exception as exc:  # noqa: BLE001 - any failure means "unknown", not "empty"
        logger.warning('credentials.list or context failed; connection readiness degrades to unconfirmed: %s', exc)
        usable = {kind: None for kind in wanted}
    return Connections(served=served, usable=usable)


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
            "your home team's or the workspace's), then choose it for this node in each agent (pipeline) "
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
