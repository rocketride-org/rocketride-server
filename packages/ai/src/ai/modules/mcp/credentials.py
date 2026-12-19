# Copyright 2026 Aparavi Software AG. MIT License.
"""Credential catalog + per-caller readiness for the integrations surface.

The catalog is derived from what the engine already hands us about its nodes:
the services list, whose summary of each node carries its `credentials` block
and its secret settings (`catalog_from_summaries`), or one node's full
definition (`catalog_from_definitions`). There is no second source of truth to
keep in sync: the node's own services.json is the only place a credential is
described. A node is listed when it declares a credential in one of two ways;
a node that declares neither needs no setup and is not listed.

The catalog deals in no account variable. It reads none of the caller's
variable names, proposes no ``${NAME}`` placeholder for a node's config (there
is no ``wiring``), and no reply of it holds ``${``: a node's secret is its
connection, and nothing fills a ``${...}``. A property's ``env`` member, where a
definition still has one, is not read.

A node with a `credentials` block runs on a keyring connection: its
definition names the credential type, and its key lives in a keyring
connection the ladder gives the caller's run: the one of their own they
chose for the node, else their own default of the type, else their home
team's, else the workspace's. Such a node is listed by that block, and its
readiness comes from the caller's connections of the type
(`client.credentials.list`):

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

It is never 'configured' (which connection a node runs on is the ladder's
per use, and checking it is not this catalog's job) and never has
a `wiring`: the `.pipe` names no connection. Its setup block lists usable
connections by id, name and level only. The reply goes to a third-party
model, so no field value of a connection ever rides in it.

A node with no `credentials` block but a setting flagged ``"secret": true``
takes its secret in that setting of its own config, written in the pipeline
and stored with it. Its status is always 'set on the node' (`SET_ON_NODE`),
never 'configured': whether a pipeline sets it is not something this catalog
can see. Its setup block names each secret setting by title and path, and
never a value. Should such a node gain a `credentials` block, it is listed
as a connection node instead, with no other change.
"""

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional

from ai.common.node_summary import secret_fields

logger = logging.getLogger(__name__)

#: The readiness of a node that runs on a keyring connection (see the module docstring).
CONNECTED = 'connected'
AVAILABLE = 'available'
UNCONFIRMED = 'unconfirmed'
UNAVAILABLE_HERE = 'unavailable here'

#: The readiness of a node with no `credentials` block that takes its secret
#: in a setting of its own config (see the module docstring).
SET_ON_NODE = 'set on the node'

#: What the setup block of a `SET_ON_NODE` node tells the caller. It names no
#: variable and no placeholder: the secret is written in the node's setting.
SECRET_SETUP_HOW = (
    "This node takes its secret in its own setting: write it in the node's config, at each path "
    'listed under settings, in every agent (pipeline) that uses the node. It is stored with the '
    'pipeline. A setting with required false is needed only in some cases, such as inside each row '
    "of a list. Whether a pipeline sets it is not checked here: the catalog cannot see a pipeline's "
    'settings.'
)

#: Everything a setup block says about one connection. ``level`` is the SDK's
#: ``scope`` (``user``, ``team`` or ``org``). Nothing else of the record (its
#: fields, scopes, origin, owner) is copied: the reply goes to a third-party model.
CONNECTION_ROW_KEYS = ('id', 'name', 'level')


@dataclass(frozen=True)
class CredField:
    """One setting of a node flagged ``"secret": true``, described by where it is written, never by a value.

    Attributes:
        path: Where the setting sits in the node's config: the schema's
            resolved ``path`` (``cloud.apikey`` for a leaf of the ``cloud``
            branch), else its bare name.
        title: The setting's title; its name when it has none.
        required: Whether the node needs it. Always False for a setting of
            an array's item, which the node reads inside each row.
    """

    path: str
    title: str
    required: bool


@dataclass(frozen=True)
class Integration:
    name: str
    title: str
    docs: str
    # The node's secret settings (`CredField`); empty for a connection node,
    # whose key is its connection's.
    fields: tuple
    # The credential type of the node's `credentials` block, or None for a node
    # that takes its secret in its own setting. Set, it decides readiness.
    connection: Optional[str] = None
    # The block's scopes as authored: fixed names, {"field": ...} entries and
    # field maps; what a connection of the type must allow for this node.
    scopes: tuple = ()
    # The type's display name (the engine resolves it into the block); the type when absent.
    connection_label: str = ''


def _walk_properties(properties: Any, out: List[CredField], in_item: bool = False) -> None:
    """Collect every property flagged ``"secret": true``, however deeply it is nested.

    A secret is not always a plain top-level property: it can sit inside
    an enum branch (one auth mode needs a token, another does not), inside a
    group, or be the item of an array. The walk is the one the server makes
    for a node's summary (``ai.common.node_summary.secret_fields``), so the
    list a summary carries and the list read from a full definition are the
    same. A property's ``env`` member is not read.

    ``in_item`` is set when ``properties`` is an array's item: the node reads
    such a secret inside each row, never at the top level, so it is described
    but never required by setup.
    """
    for field in secret_fields(properties):
        out.append(CredField(path=field['path'], title=field['title'], required=field['required'] and not in_item))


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


def _secrets_of(summary: Mapping[str, Any]) -> List[CredField]:
    """Read a summary's ``secrets``: one `CredField` per ``{path, title, required}`` entry.

    The server lists them for a node with no `credentials` block, from the
    same walk `_walk_properties` makes of a full definition. An entry that is
    not an object or has no string ``path`` is left out, as the walk leaves
    out a leaf it cannot name a path for; a member that is not a list holds
    none.
    """
    secrets = summary.get('secrets')
    if not isinstance(secrets, list):
        return []
    fields: List[CredField] = []
    for entry in secrets:
        if not isinstance(entry, Mapping):
            continue
        path = entry.get('path')
        if not isinstance(path, str) or not path:
            continue
        title = entry.get('title')
        fields.append(
            CredField(
                path=path,
                title=title if isinstance(title, str) and title else path,
                required=bool(entry.get('required', True)),
            )
        )
    return fields


def catalog_from_summaries(services: Any) -> Dict[str, Integration]:
    """Build the credential catalog from the services list (`get_services()`), one summary per node.

    The same catalog `catalog_from_definitions` builds from full
    definitions, read from the members the list carries for it: a summary's
    `credentials` block (a node that runs on a keyring connection), or else
    its ``secrets`` (the settings of its own config flagged ``"secret":
    true``). A node with neither is not listed, and neither is a summary
    that is not an object.

    Args:
        services: The list's ``services`` map: node name to its summary.

    Returns:
        The catalog entries by node name.
    """
    out: Dict[str, Integration] = {}
    if not isinstance(services, dict):
        return out
    for name, summary in services.items():
        if not isinstance(summary, dict):
            continue
        connection, label, scopes = _connection_of(summary)
        fields: List[CredField] = []
        if connection is None:
            fields = _secrets_of(summary)
            if not fields:
                continue
        out[name] = Integration(
            name=name,
            title=summary.get('title') or name,
            docs=summary.get('documentation') or '',
            fields=tuple(fields),
            connection=connection,
            scopes=scopes,
            connection_label=label,
        )
    return out


def catalog_from_definitions(definitions: Any) -> Dict[str, Integration]:
    """Build the credential catalog from full service definitions (`get_service()` each).

    Only nodes that actually declare a credential appear: a `credentials`
    block (a node that runs on a keyring connection), or else a setting
    flagged ``"secret": true`` (a node that takes its secret in its own
    config). A node with neither needs no setup, so listing it as an
    "integration" would be noise. A connection node's secret settings are
    not collected: its block decides how it is listed, so a node that gains
    a block moves to the connection shape with no other change.
    """
    out: Dict[str, Integration] = {}
    if not isinstance(definitions, dict):
        return out
    for name, definition in definitions.items():
        if not isinstance(definition, dict):
            continue
        fields: List[CredField] = []
        connection, label, scopes = _connection_of(definition)
        if connection is None:
            _walk_properties(definition.get('properties'), fields)
            if not fields:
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
    return {'status': status, 'connections': [dict(row) for row in rows or ()]}


def evaluate(spec: Integration, connections: Optional[Connections] = None) -> dict:
    """The readiness of one catalog entry: ``{status}``, plus ``connections`` for a connection node.

    A node with a `credentials` block is judged by ``connections`` alone (see
    the module docstring); None there, as when the caller never read them,
    is 'unconfirmed'. Any other node takes its secret in its own setting and
    is always `SET_ON_NODE`: no read of the caller's could say whether a
    pipeline sets it. This no longer takes the caller's variable names, and
    no state carries a ``wiring``, ``missing`` or ``candidates``.
    """
    if spec.connection is not None:
        return _evaluate_connection(spec, connections)
    return {'status': SET_ON_NODE}


def connection_kinds(specs: Iterable[Integration]) -> List[str]:
    """The credential types the connection nodes among ``specs`` run on, each once."""
    return sorted({spec.connection for spec in specs if spec.connection is not None})


def _connection_setup_block(spec: Integration, state: dict) -> dict:
    """The setup block of a node that runs on a keyring connection.

    It says where to add a connection of the node's type and which one a run
    uses, and lists the caller's usable connections by id, name and level
    only: no field value of a connection, and no secret.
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
            "your home team's or the workspace's). A run uses your own default connection of the type, else "
            "your home team's, else the workspace's; to use another of your own for this node, choose it for "
            "the node's use in Settings > Agent Connections. The pipeline names no connection and the node "
            'takes no key in its config.'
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


def _secret_setup_block(spec: Integration) -> dict:
    """The setup block of a node that takes its secret in its own setting.

    It names each secret setting by title and path, says whether the node
    needs it, and says the secret is written in the node's setting and stored
    with the pipeline. It holds no value, no variable name and no placeholder.
    """
    return {
        'settings': [{'title': f.title, 'path': f.path, 'required': f.required} for f in spec.fields],
        'how': SECRET_SETUP_HOW,
        'docs': spec.docs,
    }


def setup_block(spec: Integration, state: Optional[dict] = None) -> dict:
    """The setup instructions for ``spec``.

    For a connection node, the connection to add (and the caller's usable
    ones); for any other node, the secret settings to write in its config.
    This no longer names variables to set: the ``variables`` key is gone.
    """
    if spec.connection is not None:
        return _connection_setup_block(spec, state or {'status': UNCONFIRMED})
    return _secret_setup_block(spec)


def describe_state(spec: Integration, state: dict) -> dict:
    """Shape an `evaluate()` state into the caller-facing readiness block
    shared by every credential-aware tool result.

    A connection node's block is `status`, `connection` (the type), `scopes`
    and `setup`, always: 'connected' says a connection of the type serves
    the caller's runs, and `setup` says which one a run uses and how to
    choose another of their own. Any other node's block is `status`
    ('set on the node') and `setup`, naming its secret settings.

    No block carries `wiring`, `missing` or `candidates` any more: the
    catalog proposes no variable binding, so a block never holds ``${``.
    """
    if spec.connection is not None:
        return {
            'status': state['status'],
            'connection': spec.connection,
            'scopes': list(spec.scopes),
            'setup': setup_block(spec, state),
        }
    return {'status': state['status'], 'setup': setup_block(spec, state)}
