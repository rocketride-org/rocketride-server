# Copyright 2026 Aparavi Software AG. MIT License.
"""Integration discovery tool: `list_integrations`.

Surfaces the credential catalog (`..credentials`) as a caller-facing
readiness report -- distinct from `list_components`, which only lists
components already usable. Bare calls give a compact per-integration
status row; a `name` argument gives full field detail plus setup
instructions (`credentials.setup_block`) so the agent can relay concrete
next steps to the caller instead of a bare "not configured".

A node that runs on a keyring connection (a `credentials` block) is listed
with its credential type and a readiness read from the caller's connections
of it: 'connected', 'available', 'unconfirmed' or 'unavailable here'. Its
setup names connections by id, name and level only.
"""

from typing import Any, Dict

from .. import credentials as credentials_mod
from ..errors import _bad
from ..tooling import ToolHints, ToolRegistry
from ._common import engine_call


async def _list_integrations(client, tasks, args: Dict[str, Any]) -> dict:
    services, err = await engine_call(client.get_services(definitions=True), 'list_integrations')
    if err:
        return err
    definitions = (services or {}).get('services') or {}
    catalog = credentials_mod.catalog_from_definitions(definitions)
    name = args.get('name')

    if name is not None:
        spec = catalog.get(name)
        if spec is None:
            return _bad(f'Unknown integration: {name}', 'call list_integrations for valid names')

        # A connection node is judged by the caller's connections of its
        # type, any other node by their variable names: read only what it needs
        env_keys = await credentials_mod.fetch_env_keys(client) if credentials_mod.needs_env_keys([spec]) else None
        kinds = credentials_mod.connection_kinds([spec])
        connections = await credentials_mod.fetch_connections(client, kinds) if kinds else None
        state = credentials_mod.evaluate(spec, env_keys, connections)
        result = {
            'ok': True,
            'name': spec.name,
            'title': spec.title,
            'fields': [
                {
                    'path': f.path,
                    'title': f.title,
                    'kind': f.kind,
                    'required': f.required,
                    'suggests': f.suggests,
                }
                for f in spec.fields
            ],
            'caller_variables': env_keys or [],
        }
        result.update(credentials_mod.describe_state(spec, state))
        return result

    # The catalog is built from this engine's own definitions, so every entry
    # already has a matching node here.
    specs = list(catalog.values())
    env_keys = await credentials_mod.fetch_env_keys(client) if credentials_mod.needs_env_keys(specs) else None
    kinds = credentials_mod.connection_kinds(specs)
    connections = await credentials_mod.fetch_connections(client, kinds) if kinds else None

    integrations = []
    for n in sorted(catalog):
        spec = catalog[n]
        state = credentials_mod.evaluate(spec, env_keys, connections)
        row = {
            'name': spec.name,
            'title': spec.title,
            'status': state['status'],
            'missing_count': len(state['missing']),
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
        'Entries include setup instructions you can relay to the user; unconfirmed entries '
        "list the caller's variable names so you can propose a binding and confirm with the "
        'user before using it. An entry with a `connection` runs on an Agent Connections '
        'connection of that type: its status says whether the user has one (connected, available, '
        'unconfirmed, or unavailable here), and its setup says where to add one and that it must be '
        'chosen for the node. Pass a name for full field detail.',
        {
            'type': 'object',
            'properties': {
                'name': {'type': 'string', 'description': 'Integration name for full field detail'},
            },
        },
        hints=ToolHints.reads(
            'Reports credential setup status by variable name and by connection id, name and level; '
            'values never transit MCP; nothing is stored.'
        ),
    )(_list_integrations)
