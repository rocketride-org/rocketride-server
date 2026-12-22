# Copyright 2026 Aparavi Software AG. MIT License.
"""Authoring / introspection tools: `list_components`, `describe_component`,
`validate_pipeline`, `describe_pipeline`.

Four of these are read-only; `validate_pipeline`'s single-component form runs
a provider probe (see its hints). None of them issues a task token or starts a
run. `describe_pipeline` has no backing
SDK method; it is synthesized client-side via a static parse of the pipeline
plus a best-effort `get_service` lookup per component provider.
"""

import time
from typing import Any, Dict

from .. import credentials as credentials_mod
from ..errors import _bad
from ..tooling import ToolHints, ToolRegistry
from ._common import engine_call
from ._common import load_pipeline

# One overall budget for describe_pipeline's per-provider lookups: without it a
# client-supplied pipeline with many distinct providers against a wedged engine
# holds the tool call open for providers x per-call timeout. Providers left
# unresolved when the budget elapses fall back to the pipeline's own metadata.
DESCRIBE_LOOKUP_BUDGET_SECONDS = 30

_PIPELINE_SCHEMA = {
    'type': 'object',
    'properties': {
        'pipeline': {'type': 'object', 'description': 'Inline pipeline definition'},
    },
    'required': ['pipeline'],
}


async def _list_components(client, tasks, args: Dict[str, Any]) -> dict:
    services, err = await engine_call(client.get_services(), 'list_components')
    if err:
        return err
    # The services list: each node's summary carries its credential needs, so
    # no node's full definition is read here
    summaries = (services or {}).get('services') or {}
    catalog = credentials_mod.catalog_from_summaries(summaries)
    # Only pay for the connection reads when a connection node is present: a
    # node with a credentials block is judged by the caller's connections of
    # its type. No account variable is read: no entry carries a wiring.
    specs = list(catalog.values())
    kinds = credentials_mod.connection_kinds(specs)
    connections = await credentials_mod.fetch_connections(client, kinds) if kinds else None

    components = []
    skipped = 0
    for name, summary in summaries.items():
        # One malformed (non-mapping) summary must not block discovery
        # for the whole catalog.
        if not isinstance(summary, dict):
            continue
        entry = {
            'name': name,
            'category': summary.get('classType'),
            'summary': summary.get('description'),
        }
        spec = catalog.get(name)
        if spec is not None and spec.connection is not None:
            state = credentials_mod.evaluate(spec, connections)
            if state['status'] != credentials_mod.CONNECTED:
                # Its type's standard name finds no active connection for the
                # caller (or none is known, or the type is not served here)
                skipped += 1
                continue
            # The pipeline names the node's connection in its config; this is the name that finds one now
            entry['connectionType'] = spec.connection
            entry['connectionName'] = spec.connection_name
        # A node that takes its secret in its own setting is listed like any
        # other: the secret is written in its config (describe_component's
        # schema and list_integrations name the setting), and no read of the
        # caller's could say whether a pipeline sets it
        components.append(entry)

    result = {'ok': True, 'components': components}
    if skipped:
        result['note'] = f'{skipped} integrations need setup - call list_integrations.'
    return result


async def _describe_component(client, tasks, args: Dict[str, Any]) -> dict:
    name = args.get('name')
    if not name:
        return _bad('name is required', 'pick a name from list_components')

    service, err = await engine_call(client.get_service(name), 'describe_component')
    if err:
        return err
    if service is None:
        return _bad(f'Unknown component: {name}', 'call list_components for valid names')

    # Merge order: spread the engine's own service definition first, then
    # layer MCP-added keys ('ok', 'credentials') on top. A node that runs on
    # a keyring connection carries the engine's resolved `credentials` block
    # (its type's label, fields and auth templates); this ordering
    # deliberately shadows it with the readiness block, which names the
    # type, its standard name and the scopes again -- consistent with how
    # 'ok' already shadows any same-named key.
    result = {**service, 'ok': True}
    spec = credentials_mod.catalog_from_definitions({name: service}).get(name)
    if spec is not None:
        kinds = credentials_mod.connection_kinds([spec])
        connections = await credentials_mod.fetch_connections(client, kinds) if kinds else None
        state = credentials_mod.evaluate(spec, connections)
        result['credentials'] = credentials_mod.describe_state(spec, state)
    return result


async def _validate_pipeline(client, tasks, args: Dict[str, Any]) -> dict:
    pipeline = load_pipeline(args)  # raises ValueError -> normalized by the dispatch layer
    # load_pipeline already unwrapped at most one {'pipeline': {...}} envelope;
    # wrap once for the engine (defaulting version to 1) so rrext_validate's
    # single unwrap hands the engine the exact same shape load_pipeline produced
    # and a doubly wrapped caller input is rejected instead of peeled twice.
    payload = {'pipeline': {**pipeline, 'version': pipeline.get('version', 1)}}
    validated, err = await engine_call(client.validate(payload), 'validate_pipeline')
    if err:
        return err
    result = validated or {}
    errors = result.get('errors') or []
    warnings = result.get('warnings') or []
    # One entry per node that needs a connection now, as the engine answers it: its name, status and reason
    credentials = result.get('credentials')
    entries = [dict(entry) for entry in credentials if isinstance(entry, dict)] if isinstance(credentials, list) else []
    return {'ok': not errors, 'errors': errors, 'warnings': warnings, 'credentials': entries}


async def _resolve_config(client, tasks, args: Dict[str, Any]) -> dict:
    provider = args.get('provider')
    if not provider:
        return _bad('provider is required', 'pick a provider from list_components')

    # Default only an absent config: `or {}` would coerce [] and skip this check.
    config = args.get('config')
    if config is None:
        config = {}
    if not isinstance(config, dict):
        return _bad('config must be an object', "pass the component's config block, or omit it for defaults")

    resolved, err = await engine_call(client.resolve_config(provider, config), 'resolve_config')
    if err:
        return err

    result = resolved or {}
    # A per-call parameter is not fixed by the config: the value shown is the
    # default a caller sees unless it passes its own. Say so rather than leaving
    # the author to read it as the node's setting.
    param_keys = result.get('paramKeys') or []
    out = {'ok': True, **result}
    if param_keys:
        out['hint'] = (
            f'{len(param_keys)} key(s) are per-call parameters: {", ".join(param_keys)}. '
            'The resolved value is the default a caller gets unless it passes its own.'
        )
    return out


async def _describe_pipeline(client, tasks, args: Dict[str, Any]) -> dict:
    pipeline = load_pipeline(args)  # raises ValueError -> normalized by the dispatch layer

    service_cache: Dict[str, Any] = {}
    components = []
    lookup_deadline = time.monotonic() + DESCRIBE_LOOKUP_BUDGET_SECONDS
    for comp in pipeline.get('components', []) or []:
        # Client-supplied pipeline: a non-mapping entry must not abort the
        # whole parse (same guard as _list_components).
        if not isinstance(comp, dict):
            continue
        provider = comp.get('provider')
        service = None
        if provider is not None:
            if provider not in service_cache:
                if time.monotonic() >= lookup_deadline:
                    service_cache[provider] = None  # budget spent; static parse continues
                else:
                    try:
                        resolved, _timeout_err = await engine_call(client.get_service(provider), 'describe_pipeline')
                        service_cache[provider] = resolved  # a timed-out lookup caches as None
                    except Exception:  # noqa: BLE001 - unknown/broken provider must not abort the parse
                        service_cache[provider] = None
            service = service_cache[provider]

        components.append(
            {
                'id': comp.get('id'),
                'provider': provider,
                'title': (service or {}).get('title', comp.get('title')),
                'classType': (service or {}).get('classType', comp.get('classType')),
                'inputs': comp.get('input', []),
            }
        )

    return {
        'ok': True,
        'source': pipeline.get('source'),
        'components': components,
    }


_VALIDATE_PIPELINE_DESCRIPTION = (
    "Validate a pipeline with the engine's validator, which also checks each component's provider, control "
    "entries and lanes against this engine's services. ok is false when errors is non-empty. "
    'credentials has one entry per node that needs a connection now: its type, the name it gives, and a status '
    '(bound: the name finds a connection that allows it; unbound or insufficient, with a reason; unchecked). '
    'A node names its connection in its config: write "connection": "<name>" there. '
    'A whole pipeline is checked statically; '
    "the single-component form {version, component} instead runs that provider's configuration probe, which "
    'may contact the configured provider or database.'
)


def register(registry: ToolRegistry) -> None:
    """Register the authoring/introspection tools against ``registry``."""
    registry.register(
        'list_components',
        'List RocketRide components ready to use now (zero-config, nodes that take their secret in their '
        "own settings, and connection nodes whose type's standard name, connectionName, finds an active "
        'connection for you). A connection node names its connection in its config: write '
        '"connection": "<name>" there, with connectionName or another connection of connectionType. '
        'Call describe_component for a config schema, list_integrations for integrations needing setup.',
        {'type': 'object', 'properties': {}},
        hints=ToolHints.reads(
            "Reads the engine catalog and the caller's keyring connections (types, list and context); "
            'writes nothing; bounded to this engine and account.'
        ),
        always_load=True,
    )(_list_components)

    registry.register(
        'describe_component',
        'Describe a single RocketRide component: full metadata, lanes, and config schema. A component with '
        'credentials runs on a connection of credentials.connectionType, which its config names: write '
        '"connection": "<name>" there (credentials.connectionName is the standard name).',
        {
            'type': 'object',
            'properties': {
                'name': {'type': 'string', 'description': 'Component name from list_components'},
            },
            'required': ['name'],
        },
        hints=ToolHints.reads('Reads one service definition and its credential readiness; writes nothing.'),
        always_load=True,
    )(_describe_component)

    registry.register(
        'resolve_config',
        'Show what a component config resolves to at load: the engine applies the schema defaults and '
        'flattens the selected branch, so the .pipe rarely says what the node receives. A config that '
        'does not fit the schema (unknown key, bad value) is an error naming the key. Also reports each '
        "key's stored path and which keys are per-call parameters.",
        {
            'type': 'object',
            'properties': {
                'provider': {'type': 'string', 'description': 'Component provider, e.g. rocketride.llm_openai'},
                'config': {'type': 'object', 'description': "The component's config block; omit for defaults"},
            },
            'required': ['provider'],
        },
        hints=ToolHints.reads('Computes the merged config the engine would load for a component; nothing is saved.'),
    )(_resolve_config)

    registry.register(
        'validate_pipeline',
        _VALIDATE_PIPELINE_DESCRIPTION,
        _PIPELINE_SCHEMA,
        hints=ToolHints(
            read_only=False,
            destructive=True,
            open_world=True,
            reason='Whole-pipeline validation is a static engine check, but the accepted single-component form '
            "{version, component} runs that provider's own configuration probe inside the engine: LLM nodes "
            'send a small completion request to the configured endpoint, a charge that cannot be undone, '
            'and store nodes connect to the configured database with the supplied credentials. Destinations '
            'are caller-configured, so the tool is open-world. No run is started and nothing is saved.',
        ),
        always_load=True,
    )(_validate_pipeline)

    registry.register(
        'describe_pipeline',
        'Statically describe a pipeline source and components (id, provider, title, classType, inputs).',
        _PIPELINE_SCHEMA,
        hints=ToolHints.reads(
            'Parses caller-supplied pipeline JSON with best-effort catalog lookups; nothing is saved or run.'
        ),
    )(_describe_pipeline)
