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
definition names the credential type, and the pipeline names the connection
in the node's config (``"connection": "<name>"``). A run looks the name up
for the type as the caller's own, then their home team's, then the
workspace's, and uses the first it finds. Each type has a standard name,
its label made a name (``keyring.standard_name``: ``OpenAI``). A node's
connection has a default name (``keyring.default_connection_name``): the
standard name, or for a node that takes exactly one of its type's credential
modes the standard name then that mode's title (``Google API key``). A node is
ready when the caller's lookup of that name finds an active connection of
its type in a credential mode the node takes (any of its type's for a node that
lists none, so a connection stating none of them, one saved before its type had
modes, makes no node ready). That is read from one unfiltered
`client.credentials.list`, whose ``used`` says which rows the caller's own
lookup of their name finds:

    connected         the default name finds an active connection of the type
    not active        it finds one that is disabled or needs signing in again:
                      a run naming it is refused there, never sent further
    available         it finds none
    unconfirmed       a read failed; a failure is never read as "none"
    unavailable here  this server does not serve the type (`credentials.types`)

A connection of the type under another name, or a row the caller's lookup
does not find (one they have overridden, or a team's they only administer),
makes no node ready: a pipeline may still name it, and this catalog cannot
see a pipeline. It is never 'configured' and never has a `wiring`. Its setup
block lists the connection the name finds by id, name, level and status
only. The reply goes to a third-party model, so no field value of a
connection ever rides in it.

A node with no `credentials` block but a setting flagged ``"secret": true``
takes its secret in that setting of its own config, written in the pipeline
and stored with it. Its status is always 'set on the node' (`SET_ON_NODE`),
never 'configured': whether a pipeline sets it is not something this catalog
can see. Its setup block names each secret setting by title and path, and
never a value. Should such a node gain a `credentials` block, it is listed
as a connection node instead, with no other change.
"""

import asyncio
import dataclasses
import logging
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional

from ai.common.node_summary import secret_fields
from ai.credentials.credential_types import MODE_FIELD
from ai.credentials.keyring import default_connection_name, name_key, standard_name

logger = logging.getLogger(__name__)

# The SDK sets no deadline of its own; a read the engine accepts but never answers would hang the call.
DEFAULT_TIMEOUT_SECONDS = 30

#: The readiness of a node that runs on a keyring connection (see the module docstring).
CONNECTED = 'connected'
NOT_ACTIVE = 'not active'
AVAILABLE = 'available'
UNCONFIRMED = 'unconfirmed'
UNAVAILABLE_HERE = 'unavailable here'

#: What a coding agent writes in a node's config to name its connection.
NAME_IT = '"connection": "<name>"'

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
CONNECTION_ROW_KEYS = ('id', 'name', 'level', 'status')

#: Whose a connection is, by its level, as a setup block names it.
_WHOSE = {'user': 'their own', 'team': "their team's", 'org': "the workspace's"}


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
    # The type's standard name: its label made a name (keyring.standard_name); None for a label that holds none.
    # The node's own default name may add a credential mode's title to it (`default_name`).
    connection_name: Optional[str] = None
    # The credential modes of its type the node takes (the block's ``credentialModes``); empty: every one.
    credential_modes: tuple = ()


def _standard_name(label: str) -> Optional[str]:
    """A type's standard name from its label, or None for a label that holds no name."""
    try:
        return standard_name(label)
    except ValueError:
        return None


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
    """Read a definition's `credentials` block: ``(type, label, scopes, modes)``, or ``(None, '', (), ())`` without one.

    The engine resolves the block into the type it names (its ``label``
    among the type's members) with the node's ``scopes`` and
    ``credentialModes`` as authored; a definition as authored has only
    ``type``, ``scopes`` and ``credentialModes``, so the label falls back to
    the type. A block with no string type is not a connection: the engine
    refuses one at load, and the catalog leaves it out rather than listing a
    node it cannot name a type for.
    """
    block = definition.get('credentials')
    if not isinstance(block, Mapping):
        return None, '', (), ()
    kind = block.get('type')
    if not isinstance(kind, str) or not kind:
        return None, '', (), ()
    label = block.get('label')
    scopes = block.get('scopes')
    modes = block.get('credentialModes')
    return (
        kind,
        label if isinstance(label, str) and label else kind,
        tuple(scopes) if isinstance(scopes, list) else (),
        tuple(mode for mode in modes if isinstance(mode, str)) if isinstance(modes, list) else (),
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
        connection, label, scopes, modes = _connection_of(summary)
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
            connection_name=None if connection is None else _standard_name(label),
            credential_modes=modes,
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
        connection, label, scopes, modes = _connection_of(definition)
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
            connection_name=None if connection is None else _standard_name(label),
            credential_modes=modes,
        )
    return out


@dataclass(frozen=True)
class Connections:
    """What the caller's keyring says about the credential types one call needs.

    Attributes:
        served: The types this server serves (``credentials.types``); None
            when that read failed, so no type can be called unavailable.
        found: Per served type the call needs, the connections of it the
            caller's own lookup of their names finds (``used`` in
            ``credentials.list``), one per name, each ``{id, name, level,
            status}`` only; None for every such type when the list could not
            be read.
        fields: Per served type, its fields as the engine resolved them (the
            ``types`` answer's ``fields``), where the answer gives them: what
            a credential mode's title is read from (`default_name`).
        modes: Per connection in ``found``, by its id, the credential mode it
            states (its plain field ``credentialMode``); None for one that
            states none. Never part of a reply: it only says whether a node
            takes that connection.
    """

    served: Optional[frozenset]
    found: Mapping[str, Optional[tuple]]
    fields: Mapping[str, Any] = dataclasses.field(default_factory=dict)
    modes: Mapping[str, Optional[str]] = dataclasses.field(default_factory=dict)


def _found_by_type(
    records: Any, kinds: Iterable[str], modes: Optional[Dict[str, Optional[str]]] = None
) -> Dict[str, tuple]:
    """The connections of one unfiltered ``credentials.list`` answer the caller's lookup finds, grouped by type.

    A row is kept when ``used`` is true: the caller's own lookup of its type
    and name finds it, whatever its status, so a row they have overridden or
    a team's they only administer is not. Only ``{id, name, level, status}``
    is copied, never the record: its fields, scopes and origin stay out of a
    reply that goes to a third-party model. The credential mode each kept
    row states is put in ``modes`` by its id, when given: whether a node takes
    the row is read from it, and it rides in no reply.

    Raises:
        TypeError: The answer is not a list, or a row in it is malformed (not
            an object, or without a string ``type``; a row of a type the call
            needs also without a string ``id`` and ``name`` or a boolean
            ``used``). Skipping such a row could drop the caller's only
            connection and read the rest as "none".
    """
    if not isinstance(records, list):
        raise TypeError(f'credentials.list answered {type(records).__name__}, not a list')
    grouped: Dict[str, List[dict]] = {kind: [] for kind in kinds}
    for record in records:
        if not isinstance(record, Mapping) or not isinstance(record.get('type'), str):
            raise TypeError('credentials.list answered a malformed row')
        if record['type'] not in grouped:
            continue
        if not isinstance(record.get('id'), str) or not isinstance(record.get('name'), str):
            raise TypeError('credentials.list answered a row without an id or a name')
        if not isinstance(record.get('used'), bool):
            raise TypeError('credentials.list answered a row without whether it is used')
        if record['used']:
            grouped[record['type']].append(
                {
                    'id': record['id'],
                    'name': record['name'],
                    'level': record.get('scope'),
                    'status': record.get('status'),
                }
            )
            if modes is not None:
                plain = record.get('fields')
                mode = plain.get(MODE_FIELD) if isinstance(plain, Mapping) else None
                modes[record['id']] = mode if isinstance(mode, str) else None
    return {kind: tuple(rows) for kind, rows in grouped.items()}


async def fetch_connections(client, kinds: Iterable[str]) -> Connections:
    """Read which of ``kinds`` this server serves and the connections of each the caller's lookup finds.

    One ``credentials.types`` read, then, when a type the call needs is
    served, one unfiltered ``credentials.list``: two round trips at most,
    whatever the number of types. Any failure is recorded as unknown (None),
    never as "none": a read error must not look like "nothing is set up".
    Each read has the deadline every tool's engine call has: the SDK sets
    none, and a request the engine accepts but never answers would hang the
    tool.

    ``client`` is the caller's Python SDK client.
    """
    try:
        types = await asyncio.wait_for(client.credentials.types(), timeout=DEFAULT_TIMEOUT_SECONDS)
        if not isinstance(types, list):
            # Anything but a list says nothing about what is served; reading
            # it as an empty list would call every type unavailable here
            raise TypeError(f'credentials.types answered {type(types).__name__}, not a list')
        if not all(isinstance(entry, Mapping) and isinstance(entry.get('type'), str) for entry in types):
            # A list with a malformed entry is not a complete answer, so it
            # cannot say a type is unserved
            raise TypeError('credentials.types answered a malformed entry')
        served = frozenset(entry['type'] for entry in types)
        # A type's resolved fields, where the answer gives them: a credential mode's title is read there
        forms = {entry['type']: entry['fields'] for entry in types if isinstance(entry.get('fields'), list)}
        if not served:
            # Only called for a catalog the engine built with connection
            # nodes in it, so a server serving no type at all contradicts the
            # engine: that is a broken read, not "unavailable here"
            raise ValueError('credentials.types served no type, though the engine defines connection nodes')
    except Exception as exc:  # noqa: BLE001 - any failure means "unknown", not "unserved"
        logger.warning('credentials.types failed; connection readiness degrades to unconfirmed: %s', exc)
        return Connections(served=None, found={})

    wanted = sorted({kind for kind in kinds if kind in served})
    if not wanted:
        return Connections(served=served, found={}, fields=forms)
    modes: Dict[str, Optional[str]] = {}
    try:
        records = await asyncio.wait_for(client.credentials.list(), timeout=DEFAULT_TIMEOUT_SECONDS)
        found: Dict[str, Optional[tuple]] = dict(_found_by_type(records, wanted, modes))
    except Exception as exc:  # noqa: BLE001 - any failure means "unknown", not "empty"
        logger.warning('credentials.list failed; connection readiness degrades to unconfirmed: %s', exc)
        found = {kind: None for kind in wanted}
        modes = {}
    return Connections(served=served, found=found, fields=forms, modes=modes)


def default_name(spec: Integration, connections: Optional[Connections] = None) -> Optional[str]:
    """
    The name a node's connection is looked up by unless its pipeline names another (``keyring.default_connection_name``).

    The type's standard name, or for a node that takes exactly one of its
    type's credential modes the standard name then that mode's title, read
    from the type's fields in the ``types`` answer.

    Args:
        spec: The node's catalog entry.
        connections: What the caller's read found; its ``fields`` hold each served type's form.

    Returns:
        The name; None for a node that takes no connection, a label that holds no name, or a node that takes one
        mode whose type's form was not read (its mode's title is not known).
    """
    if spec.connection is None:
        return None
    fields = None if connections is None else connections.fields.get(spec.connection)
    if len(spec.credential_modes) == 1 and fields is None:
        return None
    try:
        return default_connection_name(spec.connection_label or spec.connection, fields, spec.credential_modes)
    except ValueError:
        return None


def _type_modes(fields: Any) -> tuple:
    """
    A type's credential modes, read from its fields as the ``types`` answer gives them: its selector's branches.

    Args:
        fields: The type's resolved fields; None when the answer gave none.

    Returns:
        The modes in declaration order; none for a type with no selector, or fields that were not read.
    """
    for prop in fields or ():
        if isinstance(prop, Mapping) and MODE_FIELD in (prop.get('path'), prop.get('name')):
            branches = prop.get('enum')
            return tuple(str(mode) for mode in branches) if isinstance(branches, Mapping) else ()
    return ()


def _evaluate_connection(spec: Integration, connections: Optional[Connections]) -> dict:
    """The readiness of a node that runs on a keyring connection, by its default connection name."""
    rows: tuple = ()
    name = default_name(spec, connections)
    if connections is None or connections.served is None:
        status = UNCONFIRMED
    elif spec.connection not in connections.served:
        status = UNAVAILABLE_HERE
    elif connections.found.get(spec.connection) is None:
        status = UNCONFIRMED
    else:
        wanted = None if name is None else name_key(name)
        # The connection the name finds counts only in a credential mode the node takes, every mode of its type when
        # it lists none: a run refuses another, and one stating none of its type's (saved before the type had modes)
        taken = spec.credential_modes or _type_modes(connections.fields.get(spec.connection))
        rows = tuple(
            row
            for row in connections.found[spec.connection]
            if name_key(row['name']) == wanted and (not taken or connections.modes.get(row['id']) in taken)
        )
        if not rows:
            status = AVAILABLE
        else:
            status = CONNECTED if rows[0]['status'] == 'active' else NOT_ACTIVE
    return {'status': status, 'connectionName': name, 'connections': [dict(row) for row in rows]}


def evaluate(spec: Integration, connections: Optional[Connections] = None) -> dict:
    """The readiness of one catalog entry: ``{status}``, plus ``connectionName`` and ``connections`` for a connection node.

    A node with a `credentials` block is judged by ``connections`` alone (see
    the module docstring); None there, as when the caller never read them,
    is 'unconfirmed'. Any other node takes its secret in its own setting and
    is always `SET_ON_NODE`: no read of the caller's could say whether a
    pipeline sets it. No state carries a ``wiring``, ``missing`` or
    ``candidates``.
    """
    if spec.connection is not None:
        return _evaluate_connection(spec, connections)
    return {'status': SET_ON_NODE}


def connection_kinds(specs: Iterable[Integration]) -> List[str]:
    """The credential types the connection nodes among ``specs`` run on, each once."""
    return sorted({spec.connection for spec in specs if spec.connection is not None})


def _named(spec: Integration, state: Mapping[str, Any]) -> Optional[str]:
    """The node's default connection name as its `evaluate` state found it; read from the node alone for a state without one."""
    return state['connectionName'] if 'connectionName' in state else default_name(spec)


def _connection_setup_block(spec: Integration, state: dict) -> dict:
    """The setup block of a node that runs on a keyring connection.

    It says how a pipeline names the node's connection, how a run finds it,
    and the node's default connection name (`default_name`), and lists the
    connection that name finds for the caller by id, name, level and status
    only: no field value of a connection, and no secret.
    """
    label = spec.connection_label or spec.connection
    name = _named(spec, state)
    if state['status'] == UNAVAILABLE_HERE:
        how = (
            f'This server does not serve {label} connections (type {spec.connection}), '
            'so this node cannot run here. Use a RocketRide server that serves them.'
        )
    else:
        how = (
            f"Write {NAME_IT} in this node's config, naming a {label} connection. A run looks the name up as "
            "the user's own connection, then their home team's, then the workspace's, and uses the first it "
            'finds.'
        )
        if name is not None:
            how += (
                f' The standard name is "{name}": the user adds a {label} connection under it in '
                "RocketRide: Settings > Agent Connections (their own, or as an admin their team's or the "
                "workspace's)."
            )
        rows = state.get('connections') or ()
        if state['status'] == NOT_ACTIVE and rows:
            found = rows[0]
            how += (
                f' Their "{found["name"]}" connection ({_WHOSE.get(found["level"], "theirs")}) is '
                f'{"disabled" if found["status"] == "disabled" else "waiting for a new sign-in"}: a run naming '
                'it is refused until it is enabled again in Settings > Agent Connections.'
            )
        if spec.scopes:
            how += ' The connection must allow what this node needs (see scopes).'
    block = {
        'connectionType': spec.connection,
        'label': label,
        'connectionName': name,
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

    For a connection node, how a pipeline names its connection and the one
    its default connection name finds for the caller; for any other node, the
    secret settings to write in its config. It names no variable to set.
    """
    if spec.connection is not None:
        return _connection_setup_block(spec, state or {'status': UNCONFIRMED})
    return _secret_setup_block(spec)


def describe_state(spec: Integration, state: dict) -> dict:
    """Shape an `evaluate()` state into the caller-facing readiness block
    shared by every credential-aware tool result.

    A connection node's block is `status`, `connectionType` (the type),
    `connectionName` (its default connection name, `default_name`), `scopes`
    and `setup`, always: 'connected' says that name finds an active
    connection of the type, in a credential mode the node takes, for the
    caller, and `setup` says how a pipeline names a node's connection and
    which one that name finds. Any other node's block
    is `status` ('set on the node') and `setup`, naming its secret settings.

    No block carries `wiring`, `missing` or `candidates`: the catalog
    proposes no variable binding, so a block never holds ``${``.
    """
    if spec.connection is not None:
        return {
            'status': state['status'],
            'connectionType': spec.connection,
            'connectionName': _named(spec, state),
            'scopes': list(spec.scopes),
            'setup': setup_block(spec, state),
        }
    return {'status': state['status'], 'setup': setup_block(spec, state)}
