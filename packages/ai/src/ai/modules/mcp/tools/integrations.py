# Copyright 2026 Aparavi Software AG. MIT License.
"""Integration discovery tool: `list_integrations`.

Surfaces the credential catalog (`..credentials`) as a caller-facing
readiness report -- distinct from `list_components`, which only lists
components already usable. Bare calls give a compact per-integration
status row, read from the services list alone; a `name` argument gives full
field detail plus setup instructions (`credentials.setup_block`), read from
that one node's full definition, so the agent can relay concrete next steps
to the caller instead of a bare "not configured".

A node that runs on a keyring connection (a `credentials` block) is listed
with its credential type and a readiness read from the caller's connections
of it: 'connected', 'available', 'unconfirmed' or 'unavailable here'. Its
setup names connections by id, name and level only.

A node with no block but a setting flagged secret is listed 'set on the
node': its secret is written in that setting and stored with the pipeline.
Its setup names each secret setting by title and path, never a value.

The tool reads no account variable: a reply carries no `wiring`, no
`missing`/`missing_count`, no `candidates` and no `caller_variables`, and a
field no `kind` or `suggests`. Nothing in a reply holds a `${NAME}`
placeholder.
"""

from typing import Any, Dict

from .. import credentials as credentials_mod
from ..errors import _bad
from ..tooling import ToolHints, ToolRegistry
from ._common import engine_call


async def _list_integrations(client, tasks, args: Dict[str, Any]) -> dict:
    name = args.get('name')

    if name is not None:
        if not isinstance(name, str) or not name:
            return _bad(f'Unknown integration: {name}', 'call list_integrations for valid names')
        # The detail reads that one node's full definition: its secret
        # settings come from the resolved properties
        service, err = await engine_call(client.get_service(name), 'list_integrations')
        if err:
            return err
        spec = credentials_mod.catalog_from_definitions({name: service}).get(name)
        if spec is None:
            return _bad(f'Unknown integration: {name}', 'call list_integrations for valid names')

        # Only a connection node needs a read: the caller's connections of
        # its type. A node that takes its secret in its own setting needs none
        kinds = credentials_mod.connection_kinds([spec])
        connections = await credentials_mod.fetch_connections(client, kinds) if kinds else None
        state = credentials_mod.evaluate(spec, connections)
        result = {
            'ok': True,
            'name': spec.name,
            'title': spec.title,
            'fields': [{'path': f.path, 'title': f.title, 'required': f.required} for f in spec.fields],
        }
        result.update(credentials_mod.describe_state(spec, state))
        return result

    # The services list: each node's summary carries its credential needs, so
    # the catalog is built from it alone, and every entry already has a
    # matching node here.
    services, err = await engine_call(client.get_services(), 'list_integrations')
    if err:
        return err
    catalog = credentials_mod.catalog_from_summaries((services or {}).get('services') or {})
    specs = list(catalog.values())
    kinds = credentials_mod.connection_kinds(specs)
    connections = await credentials_mod.fetch_connections(client, kinds) if kinds else None

    integrations = []
    for n in sorted(catalog):
        spec = catalog[n]
        state = credentials_mod.evaluate(spec, connections)
        row = {
            'name': spec.name,
            'title': spec.title,
            'status': state['status'],
        }
        if spec.connection is not None:
            # The credential type the node runs on, so a row says what to add
            row['connection'] = spec.connection
        integrations.append(row)

    return {
        'ok': True,
        'integrations': integrations,
        'note': 'Call list_integrations with a name for full field detail and setup instructions.',
    }


def register(registry: ToolRegistry) -> None:
    """Register the integration-discovery tool against ``registry``."""
    registry.register(
        'list_integrations',
        'List credentialed integrations and their setup status. '
        'Entries include setup instructions you can relay to the user. An entry with a `connection` '
        'runs on an Agent Connections connection of that type: its status says whether the user has '
        'one (connected, available, unconfirmed, or unavailable here), and its setup says where to '
        'add one and that it must be chosen for the node. An entry with status "set on the node" '
        "takes its secret in its own setting: it is written in the node's config and stored with the "
        'pipeline, and its setup names each such setting by title and path. Pass a name for full '
        'field detail.',
        {
            'type': 'object',
            'properties': {
                'name': {'type': 'string', 'description': 'Integration name for full field detail'},
            },
        },
        hints=ToolHints.reads(
            'Reports credential setup status by connection id, name and level and by secret setting '
            'title and path; values never transit MCP; nothing is stored.'
        ),
    )(_list_integrations)
