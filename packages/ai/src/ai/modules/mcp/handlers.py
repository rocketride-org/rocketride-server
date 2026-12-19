# Copyright 2026 Aparavi Software AG. MIT License.
"""Assemble the low-level MCP Server: registry-based tool dispatch + resources.

Tools are no longer a dynamic per-pipeline surface. A single `ToolRegistry` is
built once per server and populated by `tools.register_all`; `list_tools`
returns its contents and `call_tool` dispatches to its handlers. There is no
prompt surface -- "knowledge lives in Skills," not MCP prompts.
"""

import json
import logging
from pathlib import Path
from typing import Callable, Optional, Tuple

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.shared.exceptions import MCPError

from .cache_policy import (
    CACHE_SCOPE,
    PIPELINES_READ_TTL_MS,
    RESOURCES_LIST_TTL_MS,
    STATUS_READ_TTL_MS,
    TOOLS_TTL_MS,
    UI_READ_TTL_MS,
)
from .engine import EngineClient
from .errors import HardError, normalize_error
from .registry import TaskRegistry
from .tooling import ToolRegistry
from . import apps as apps_mod
from . import resources as resources_mod
from . import tools as tools_pkg

logger = logging.getLogger(__name__)


def _engine_version() -> str:
    """Return the engine version, the same value `GET /version` reports.

    `ai` is not published as an installable distribution -- it ships as source
    copied into `dist/server/ai` by the builder -- so `importlib.metadata`
    cannot supply a version. The engine knows its own, via `rocketlib.getVersion()`.
    Resolved per server build (not at import) and falls back to `0.0.0` when the
    engine library is unavailable, e.g. in plain test environments.
    """
    try:
        from rocketlib import getVersion

        # The binding always returns a dict with `version`, `hash` and `stamp`.
        return str(getVersion().get('version') or '0.0.0')
    except Exception:
        logger.debug('engine version unavailable; reporting 0.0.0', exc_info=True)
        return '0.0.0'


SERVER_INSTRUCTIONS = (
    'RocketRide pipelines: build, validate, run and observe data and AI pipelines, manage team deployments '
    "and cron schedules, and read the caller's file store and run logs. Search these tools when the user "
    'mentions RocketRide, a .pipe file or pipeline definition, pipeline components or nodes, task addresses, '
    'deployments or schedules, or run traces and logs.\n\n'
    'Core sequence: list_components (what is ready to use now), then describe_component (config schema), '
    'then validate_pipeline, then run_pipeline, which returns the task address, projectId and source. '
    'With inputs, run_pipeline also sends them and returns the result in the same call, with no polling '
    'needed. Without inputs, send_data feeds input and monitor waits for completion. '
    'list_running_pipelines finds addresses; terminate stops a task. Pipeline definitions are always inline '
    'JSON objects; no tool reads a pipeline from a file path. Store tools take store-relative paths. To '
    'take files over HTTP, run_dropper_pipe starts or reuses a task and returns an upload_url (a one-time, '
    'credential-free link; each upload response carries the next one) and a dropper_url; send_files '
    "(local engines only) uploads files from the engine host's own disk into a running task.\n\n"
    'Other tools: list_integrations (credential setup status; connection ids, names and levels and secret '
    'setting paths, never values), '
    'resolve_config, describe_pipeline, scaffold_node; store_read, store_list, store_stat, store_get_url; '
    'save_template, load_template; deploy_add, then deploy_to_team, then deploy_set_schedule, with '
    'deploy_list, deploy_status, deploy_versions, deploy_enable, deploy_disable, deploy_remove; '
    'log_chapters, log_read, log_traces, log_trace, keyed by projectId and source.\n\n'
    'Results: every tool returns a JSON object with ok. A recoverable failure is {ok: false, error_type, '
    'message, hint}; follow the hint when present before retrying. validate_pipeline instead returns '
    '{ok, errors, warnings}, with ok false when errors is non-empty: a validation rejection, not the shared '
    'error envelope; isError is still true. '
    'A lost connection or failed authentication is a protocol error, not a JSON object.\n\n'
    'Side effects: run_pipeline, run_dropper_pipe and send_data start or feed billable work, and the '
    "pipeline's nodes may call external services. validate_pipeline is static for a whole pipeline, but "
    "its single-component form {version, component} runs that provider's configuration probe, which can "
    'send a small request to the configured provider or database; validate whole pipelines unless the '
    'user asks for a component probe. terminate, save_template, deploy_to_team, deploy_set_schedule, '
    'deploy_enable, deploy_disable, deploy_remove, and deploy_add with deploy_to change or cancel state '
    'and may re-arm schedules; confirm with the user when the request does not ask for them explicitly. '
    'deploy_add is not idempotent: after a timeout call deploy_versions before retrying.'
)


def build_mcp_server(
    engine_factory: Callable[[], EngineClient],
    task_registry: Optional[TaskRegistry] = None,
    *,
    registry: Optional[ToolRegistry] = None,
    apps_dir: Optional[Path] = None,
    engine_origin: Optional[Callable[[], Optional[str]]] = None,
    mcp_origin: Optional[Callable[[], Optional[str]]] = None,
    local_engine: bool = False,
    ui_domain: Optional[str] = None,
) -> Server:
    """Build and return a low-level MCP Server wired with tools and resources.

    Args:
        engine_factory: Zero-arg callable returning an EngineClient. In production
            this is `__init__._make_engine_factory`'s closure, which takes one of
            two paths per call depending on `identity.CALLER_AUTH`:
              - Unset: the pre-integrations lazy SINGLETON. The first call
                constructs one long-lived `WsEngineClient` and every later call
                (with CALLER_AUTH still unset) returns that same instance, so
                those handlers share one client for the life of the process.
                Concurrent `/mcp` requests on this path multiplex a single
                underlying `RocketRideClient` WS connection — the client's
                connect lock only guards the one-time `connect()` race, it does
                not serialize or correlate concurrent in-flight requests.
              - Set (a per-request caller credential is bound by `handle_mcp`):
                a FRESH client is built for that caller and returned uncached;
                `handle_mcp` closes it once the request completes.
        task_registry: Optional pre-built `TaskRegistry`. When omitted, a fresh
            registry is created here (back-compat for callers/tests that don't
            need a pre-populated one).
        registry: Optional pre-built `ToolRegistry`. Keyword-only test seam --
            production callers never pass this; when omitted (the normal case),
            a fresh registry is built here via `tools.register_all`.
        apps_dir: Optional override for the directory MCP Apps widget HTML is
            read from. Keyword-only test seam like `registry`; production
            callers never pass this, and `apps.py` falls back to the built
            `apps/dist` directory when omitted.
        engine_origin: Zero-arg callable answering the engine's HTTP(S)
            origin, which the caller derives from its resolved engine URI (see
            `__init__._resolve_engine_uri`), for the dropper widget's CSP (see
            `apps.ui_meta`). Read when a widget resource is served, so a server
            started on port 0 names the port it bound. Reading the resolved URI
            -- rather than calling `engine_factory().base_url` -- avoids
            building (and, on the per-caller path above, leaking into the
            request's close bucket) a whole EngineClient just to read a string.
        mcp_origin: Zero-arg callable answering this MCP server's own public
            origin (see `__init__._resolve_mcp_origin`), read the same way: the
            dropper widget uploads to `/mcp/upload/{nonce}` HERE, so the widget
            CSP must admit it next to the engine origin.
        local_engine: True when the engine is bound to loopback (decided once
            in ``__init__.initModule``). Only then are ``local_engine_only``
            tools such as ``send_files`` listed and dispatched; the default is
            the deployed surface. Ignored when ``registry`` is passed.
        ui_domain: ChatGPT's widget domain (an origin) from ``MCP_UI_DOMAIN``,
            resolved once by ``__init__.initModule`` and sent on every widget
            resource as ``openai/widgetDomain`` (see ``apps.ui_meta``). None
            sends no domain, and every host uses its default.

    Returns:
        A configured mcp.server.lowlevel.Server ready to run.
    """
    if registry is None:
        registry = ToolRegistry(local_engine=local_engine)
        tools_pkg.register_all(registry)
    task_registry = task_registry if task_registry is not None else TaskRegistry()

    def _origins() -> Tuple[Optional[str], Optional[str]]:
        """Return the engine origin and this server's own origin, as they stand for this request.

        Returns:
            Tuple[Optional[str], Optional[str]]: Each origin, or None when its callable was not given.
        """
        return (engine_origin() if engine_origin else None, mcp_origin() if mcp_origin else None)

    async def _on_list_tools(ctx, params: types.PaginatedRequestParams | None) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=registry.tools(),
            ttl_ms=TOOLS_TTL_MS,
            cache_scope=CACHE_SCOPE,
        )

    async def _on_call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        name, arguments = params.name, dict(params.arguments or {})
        handler = registry.handler(name)
        if handler is None:
            result = {
                'ok': False,
                'error_type': 'UnknownTool',
                'message': f'Unknown tool: {name}',
                'hint': f'Call list_tools to see the {len(registry.names())} available tool(s).',
            }
        else:
            try:
                result = await handler(engine_factory(), task_registry, arguments)
            except HardError as exc:
                # v2 maps arbitrary exceptions to a generic -32603 'Internal server
                # error', which would swallow the message agents need (connection
                # lost, auth failed). MCPError carries it to the wire verbatim.
                raise MCPError(types.INTERNAL_ERROR, exc.message) from exc
            except Exception as exc:  # noqa: BLE001 - normalized below
                try:
                    result = normalize_error(exc)
                    # Normalized failures are expected agent behavior (missing
                    # args, validation rejections) — warn without a traceback
                    # so real hard failures stand out in the error log.
                    logger.warning('MCP tool %r returned a normalized error: %s', name, type(exc).__name__)
                except HardError as hard_exc:
                    logger.exception('Hard failure in MCP tool %r', name)
                    # normalize_error itself reclassifies some exceptions (by type
                    # name) into HardError -- that raise happens from *inside* this
                    # except block, so it is not seen by the `except HardError`
                    # clause above (a new exception raised in an except suite is
                    # never matched against sibling clauses of the same try). Map
                    # it here too, for the same reason: preserve the message
                    # instead of letting v2's catch-all reduce it to "Internal
                    # server error".
                    raise MCPError(types.INTERNAL_ERROR, hard_exc.message) from hard_exc
        # Round-trip one sanitized payload for both fields: default=str
        # coerces any non-JSON value (datetime/bytes) in the text path, and
        # json.loads of that same text guarantees structured_content can't
        # crash SDK serialization or diverge from the text content.
        text = json.dumps(result, default=str)
        return types.CallToolResult(
            content=[types.TextContent(type='text', text=text)],
            structured_content=json.loads(text),
            # Derived from the in-band contract: hosts can detect a failed
            # call without parsing the body, while the envelope still carries
            # the message/hint the agent self-corrects from.
            is_error=not result.get('ok', False),
        )

    async def _on_list_resources(ctx, params: types.PaginatedRequestParams | None) -> types.ListResourcesResult:
        return types.ListResourcesResult(
            resources=resources_mod.list_resources() + apps_mod.list_ui_resources(apps_dir, *_origins(), ui_domain),
            ttl_ms=RESOURCES_LIST_TTL_MS,
            cache_scope=CACHE_SCOPE,
        )

    async def _on_read_resource(ctx, params: types.ReadResourceRequestParams) -> types.ReadResourceResult:
        uri_str = str(params.uri)
        ui_html = apps_mod.read_ui_resource(uri_str, apps_dir)
        if ui_html is not None:
            # Hosts read the widget's CSP and domain from this content item, not
            # from the list entry, so the read carries the same _meta the list does.
            meta = apps_mod.ui_meta(apps_mod.spec_for_uri(uri_str), *_origins(), ui_domain)
            return types.ReadResourceResult(
                contents=[
                    types.TextResourceContents(
                        uri=params.uri,
                        mime_type=apps_mod.UI_MIME_TYPE,
                        text=ui_html,
                        meta=meta,
                    )
                ],
                ttl_ms=UI_READ_TTL_MS,
                cache_scope=CACHE_SCOPE,
            )
        text = await resources_mod.read_resource(engine_factory(), uri_str)
        # Per-URI cache TTL: status is live state (no caching), pipelines reflect running
        # tasks (30s), unknown URIs default to uncached (0) for safety.
        if uri_str == resources_mod.STATUS_URI:
            ttl_ms = STATUS_READ_TTL_MS
        elif uri_str == resources_mod.PIPELINES_URI:
            ttl_ms = PIPELINES_READ_TTL_MS
        else:
            ttl_ms = 0
        return types.ReadResourceResult(
            contents=[types.TextResourceContents(uri=params.uri, mime_type='application/json', text=text)],
            ttl_ms=ttl_ms,
            cache_scope=CACHE_SCOPE,
        )

    server = Server(
        'rocketride-mcp',
        version=_engine_version(),
        instructions=SERVER_INSTRUCTIONS,
        on_list_tools=_on_list_tools,
        on_call_tool=_on_call_tool,
        on_list_resources=_on_list_resources,
        on_read_resource=_on_read_resource,
    )

    if apps_mod.available_apps(apps_dir):
        server.extensions[apps_mod.UI_EXTENSION_ID] = apps_mod.extension_capability()

    return server
