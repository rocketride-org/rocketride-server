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
MiscCommands: DAP Command Handler for Miscellaneous Operations.

This module implements a Debug Adapter Protocol (DAP) command handler for
miscellaneous utility operations that don't fit into the core task, data,
monitoring, or debugging categories. It provides access to system-level
information and metadata services.

Primary Responsibilities:
--------------------------
1. Handles DAP 'rrext_services' command for service definition retrieval
2. Provides access to connector schemas, UI schemas, and metadata
3. Returns service information for pipeline configuration and validation
4. Handles DAP 'rrext_dashboard' for the full monitoring snapshot, plus
   'rrext_list_connections' / 'rrext_list_tasks' — paginated views of the
   same caller-scoped rows following the platform list-API convention

Architecture:
-------------
- Inherits from DAPConn to leverage DAP protocol handling
- Works in conjunction with TaskServer for server context
- Provides read-only access to service metadata
"""

import time
from typing import TYPE_CHECKING, Dict, Any, List, Optional, Tuple
from rocketride import EVENT_TYPE
from rocketlib import ConfigError, resolveConfig, validatePipeline
from ai.common.dap import DAPConn, TransportBase
from ai.common.node_config import node_schema, resolve_node_config
from ai.common.parameters import validate_parameters
from ai.common.list_rows import paginate_rows
from ai.account.models import home_team, resolve_run_permissions
from ..address import SEGMENT_PATTERN, in_endpoint_scope
from ..app_pipe import APP_ARGUMENT, resolve_app_pipe
from ..task_credentials import (
    CredentialCheck,
    app_key_for,
    check_credentials,
    pipeline_key_for,
    pipeline_requirements,
    record_requirements,
)
from ..task_convert import convert_component, convert_pipeline, value_free_entries
from ..types import SessionChanged, session_standing, standing_holds
from ..pipeline import (
    MultipleSourcesError,
    _holds_engine_env_macro,
    engine_env_macro_errors,
    resolve_implied_source,
    resolve_pipeline_env,
    substituted_env,
    validate_placeholders,
)
from .. import node_store, services_catalog
from .cmd_monitor import owner_key, owner_wildcard_key

# Only import for type checking to avoid circular import errors
if TYPE_CHECKING:
    from ..task_server import TaskServer


# Root keys where the validator writes its own diagnostics
_DIAGNOSTICS = ('errors', 'warnings')

# The only reply keys a pipe named by app reference is answered with: what validate found, never the pipe
_DIAGNOSTICS_ONLY = ('errors', 'warnings', 'conversion')


# What a by-reference reply says of a credential error: the component, never the check's own text, which may
# quote what the publisher's pipe holds (a scope's bucket or host)
_CREDENTIALS_VALUE_FREE = '{component}: its credentials declaration is not valid for this caller'


def _diagnostics_only(data: Dict[str, Any], conversion: Any, credential_errors: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    A by-reference reply: the diagnostics only, each entry that could quote the pipe rebuilt value-free.

    Args:
        data: The reply as built.
        conversion: The conversion's result, or None.
        credential_errors: The credential check's error entries, as added to ``data['errors']``.

    Returns:
        Only ``errors``, ``warnings`` and ``conversion`` of ``data``. A
        conversion notice and every converter error among the errors are
        rebuilt by ``task_convert.value_free_entries``; every credential
        error names its component and says its credentials declaration is not
        valid for this caller. The caller's bindings report (``credentials``)
        is not among them.
    """
    kept = {key: data[key] for key in _DIAGNOSTICS_ONLY if key in data}
    rebuilt: Dict[int, Dict[str, Any]] = {}
    if conversion is not None:
        errors, warnings = value_free_entries(conversion)
        rebuilt.update(errors)
        if 'conversion' in kept:
            kept['conversion'] = warnings
    for entry in credential_errors:
        component = entry.get('id')
        message = (
            _CREDENTIALS_VALUE_FREE.format(component=component)
            if component
            else 'a credentials declaration is not valid for this caller'
        )
        rebuilt[id(entry)] = {**({'id': component} if component else {}), 'message': message}
    if 'errors' in kept:
        kept['errors'] = [rebuilt.get(id(entry), entry) for entry in kept['errors']]
    return kept


# Added when no source resolves, the case where start refuses the pipeline
_NO_SOURCE_WARNING = 'Pipeline has no source component: add "source": "<component id>" at the top level, or pass a source when starting; without one it will not start.'


def _submitted_ids(resolved: Any, submitted: Any) -> Dict[str, Any]:
    """Map validated component ids to the ids the caller sent.

    ``resolved`` and ``submitted`` are the same list of components after and
    before :func:`resolve_pipeline_env`, which keeps their order.
    """
    if not isinstance(resolved, list) or not isinstance(submitted, list):
        return {}
    ids = {}
    for after, before in zip(resolved, submitted):
        if isinstance(after, dict) and isinstance(before, dict) and isinstance(after.get('id'), str):
            ids[after['id']] = before.get('id')
    return ids


def _session_identity(info: Any) -> Tuple[str, str]:
    """
    Whose a session is, as validation reads it: ``(user id, org id)``.

    The same reading builds a validation's merged environment and later
    checks the connection still has that session, so requirements resolved
    from one person's environment are never recorded for another.

    Args:
        info: The connection's ``_account_info``, or None.

    Returns:
        The person's and their org's ids; '' for one the session lacks.
    """
    if not info:
        return '', ''
    org = getattr(info, 'organization', None)
    org_id = (org.get('id', '') if isinstance(org, dict) else getattr(org, 'id', '')) if org else ''
    return str(getattr(info, 'userId', '') or ''), str(org_id or '')


def _ladder_team(info: Any) -> str:
    """
    The team level of the ladder a session's run reads its connection choices from.

    As ``cmd_task`` sets a dev run's environment team: the person's home
    team, else their dev team. Read when a validation begins and again each
    time it checks the session is still the one it began for.

    Args:
        info: The connection's ``_account_info``, or None.

    Returns:
        The team id, or '' for none.
    """
    return (home_team(info) or getattr(info, 'devTeam', '') or '') if info else ''


def _template_message(substituted: Dict[str, str], kind: str) -> str:
    """Describe validation using submitted references, independent of value formatting."""
    references = ', '.join('${' + name + '}' for name in sorted(substituted))
    return f'Pipeline validation {kind} for config with template references: {references}'


def _restored_diagnostics(
    data: Dict[str, Any],
    substituted: Dict[str, str],
    ids: Dict[str, Any],
    submitted_pass: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Keep diagnostic counts, numeric codes and submitted component ids.

    Node messages may transform or quote only part of a configured value.
    Use fixed text when substitution occurred so every format follows the
    same template-reference contract. The exception is a message that
    ``submitted_pass``, the validator's result for the submitted config,
    gives too: it is built from the caller's own text, so it holds no
    resolved value. The wiring errors keep their text this way unless a
    reference sits in an id, provider, lane or class they name.
    """
    restored = {}
    for kind in _DIAGNOSTICS:
        if kind not in data:
            continue
        own = {
            entry['message']
            for entry in (submitted_pass or {}).get(kind) or []
            if isinstance(entry, dict) and isinstance(entry.get('message'), str)
        }
        restored[kind] = []
        for entry in data[kind]:
            message = entry.get('message')
            if not isinstance(message, str) or message not in own:
                message = _template_message(substituted, 'error' if kind == 'errors' else 'warning')
            diagnostic = {'message': message}
            if type(entry.get('ccode')) is int:
                diagnostic['ccode'] = entry['ccode']
            if isinstance(entry.get('id'), str) and entry['id'] in ids:
                diagnostic['id'] = ids[entry['id']]
            restored[kind].append(diagnostic)
    return restored


def _resolved_env_macro_errors(submitted: Dict[str, Any], env: Dict[str, str]) -> list:
    """
    Where a pipeline holds the engine's ``$ENV[...]`` macro only once its ``${ROCKETRIDE_*}`` references resolve.

    A hosted start checks the pipeline as it will run (``task_engine.hosted_refusal`` on
    ``resolve_pipeline_env``), so a reference whose value holds the macro refuses the run. Each string is
    resolved by that same function, and the walk is ``engine_env_macro_errors``'s, over a copy that keeps the
    SUBMITTED keys and component names: an error names the field or reference as written, never the resolved
    text. A key whose resolved form holds the macro takes that form in the copy, where it is named by its
    position only. A place the submitted text already holds the macro is left to the submitted pass.

    Args:
        submitted: The pipeline as submitted (its references unresolved).
        env: The values its references resolve from (the validation's merged environment).

    Returns:
        Error entries ``{id, message}`` the submitted pass does not give; empty when none.
    """

    def resolved(text: str) -> str:
        """``text`` with its references resolved as the start resolves them."""
        return resolve_pipeline_env({'text': text}, env)['text']

    def copy_resolved(value: Any) -> Any:
        """``value`` with its strings resolved and its keys as submitted, unless a key resolves to the macro."""
        if isinstance(value, str):
            return resolved(value)
        if isinstance(value, dict):
            out = {}
            for key, item in value.items():
                after = resolved(key) if isinstance(key, str) else key
                out[after if isinstance(after, str) and _holds_engine_env_macro(after) else key] = copy_resolved(item)
            return out
        if isinstance(value, (list, tuple)):
            return [copy_resolved(item) for item in value]
        return value

    # Step 1: the copy, each component named as submitted (a reference in an id or a provider is refused by
    # validate_placeholders, and its resolved text must not name the component here)
    probe = copy_resolved(submitted)
    components = submitted.get('components')
    probed = probe.get('components')
    if isinstance(components, list) and isinstance(probed, list):
        for before, after in zip(components, probed):
            if isinstance(before, dict) and isinstance(after, dict):
                for field in ('id', 'provider'):
                    if field in before:
                        after[field] = before[field]

    # Step 2: what the resolved values add to what the submitted text already gives
    own = {entry['message'] for entry in engine_env_macro_errors(submitted)}
    return [entry for entry in engine_env_macro_errors(probe) if entry['message'] not in own]


def _can_validate_echo(pipeline: Dict[str, Any]) -> bool:
    """Check structural types before sending a submitted config through the native pass."""
    if type(pipeline.get('version', 1)) is not int or not isinstance(pipeline.get('components'), list):
        return False
    if 'source' in pipeline and not isinstance(pipeline['source'], str):
        return False
    for component in pipeline['components']:
        if not isinstance(component, dict):
            return False
        if not all(isinstance(component.get(key), str) for key in ('id', 'provider')):
            return False
        config = component.get('config')
        if not isinstance(config, dict):
            return False
        if 'type' in config and not isinstance(config['type'], str):
            return False
        for key, fields in (('input', ('lane', 'from')), ('control', ('classType', 'from'))):
            if key not in component:
                continue
            if not isinstance(component[key], list):
                return False
            for link in component[key]:
                if not isinstance(link, dict) or not all(isinstance(link.get(field), str) for field in fields):
                    return False
    return True


def _config_errors(components: List[Any]) -> List[Dict[str, Any]]:
    """Resolve every component's config; one error entry per component that does not fit.

    The entries follow the engine's own ``errors`` shape (``id`` + ``message``) so
    a client reads them off the same list. A component without a provider, or
    with one the engine does not know, is the engine's structural error and is
    not repeated here.

    Args:
        components: The pipeline's ``components`` list, or ``[component]``.

    Returns:
        The hard config errors: unknown keys, type/min/max/enum/required
        violations, stale selector values. Keys under an unreachable branch and
        the editor-owned ``name`` are tolerated by the resolver.
    """
    errors: List[Dict[str, Any]] = []
    for component in components:
        if not isinstance(component, dict):
            continue
        provider = component.get('provider')
        schema = node_schema(provider) if provider else None
        if schema is None:
            continue
        config = component.get('config')
        if config is None:
            config = {}
        if not isinstance(config, dict):
            # The same rule on_rrext_resolve_config applies: a config that is
            # not an object is malformed, not empty
            errors.append({'id': component.get('id') or provider, 'message': f'{provider}: config must be an object'})
            continue
        try:
            resolveConfig(schema, config)
        except ConfigError as e:
            errors.append({'id': component.get('id') or provider, 'message': f'{provider}: {e}'})
    return errors


class MiscCommands(DAPConn):
    """
    DAP command handler for miscellaneous utility commands.

    This class processes DAP commands for system-level utilities and metadata
    access. It provides a clean interface for clients to query service
    definitions, schemas, and other configuration information.

    Key Features:
    - Service definition retrieval (single or all services)
    - DAP-compliant request/response handling
    - Access to connector schemas and UI configuration

    Attributes:
        _server: Reference to the TaskServer for context
        connection_id: Unique identifier for this DAP connection
        transport: Underlying transport mechanism for DAP communication
    """

    def __init__(
        self,
        connection_id: int,
        server: 'TaskServer',
        transport: TransportBase,
        **kwargs,
    ) -> None:
        """
        Initialize a new MiscCommands instance.

        Sets up the miscellaneous command handler with a connection to the task
        management server and establishes the communication transport layer.

        Args:
            connection_id (int): Unique identifier for this DAP connection session
            server (TaskServer): The server instance for context and utilities
            transport (TransportBase): Communication transport layer for DAP messages
            **kwargs: Additional arguments passed to parent DAPConn constructor
        """
        pass

    async def on_rrext_services(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_services' command to retrieve service definitions.

        Serves the cached service catalog (see ``services_catalog``): the
        bulk call returns each service's SUMMARY — display fields plus the
        deduplicated ``icons`` table (each summary's ``icon`` field is an
        id into it) — which is everything a client needs to render the
        canvas. The single-service call returns the FULL entry with the
        configuration schema, fetched by the configure panel on demand.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments (Dict[str, Any], optional):
                    - service (str, optional): Name of specific service to retrieve
                    - definitions (bool, optional): Return every service's FULL
                      entry (configuration schema included) instead of the
                      summary view; no icon table

        Returns:
            Dict[str, Any]: DAP response containing:
                - body: If service specified, that service's full entry
                  (config schema included); otherwise
                  ``{'services': {name: summary}, 'icons': {id: svg}, 'version': N}``.

        Raises:
            Exception: If the specified service is not found

        Usage Examples:
        - Get all summaries: { "command": "rrext_services" }
        - Get one full entry: { "command": "rrext_services", "arguments": { "service": "ocr" } }
        """
        try:
            # Extract optional service name from request arguments
            args = request.get('arguments', {})
            service = args.get('service', None)

            if service:
                # Retrieve the full cached entry (config schema included)
                schema = await services_catalog.get_service(service)

                # Validate the service exists
                if not schema:
                    raise ValueError(f"Service '{service}' not found. Please check the service name and try again.")
            elif args.get('definitions'):
                # Every full entry at once (credential discovery)
                schema = await services_catalog.get_definitions()
            else:
                # The cached summary view: display fields + inline icons
                schema = await services_catalog.get_summary()

            # Return successful response with service definition(s)
            return self.build_response(request, body=schema)

        except Exception as e:
            # Log service retrieval failure with context
            self.debug_message(f'Failed to retrieve service definitions: {str(e)}')

            # Re-raise to let DAP error handling create proper error response
            raise

    async def on_rrext_validate(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_validate' command to validate a pipeline configuration.

        Validates pipeline structure using rocketlib's validatePipeline function.

        Before validation, ``${ROCKETRIDE_*}`` environment variable references
        are resolved using the same merged environment as pipeline execution,
        so that fields containing variable references validate correctly.
        The reply returns the config as submitted (the conversion's when one
        ran), never the engine's echo of it, which carries the secrets sealed
        in a block a start removes unread. A pipe named by app reference was
        not sent by the caller, so its reply carries the diagnostics only
        (``errors``, ``warnings``, ``conversion``), and its conversion notices
        and converter errors, and its credential errors, name components and
        settings, never a value. When anything was substituted, diagnostics
        use fixed messages listing the submitted references, with
        numeric codes and submitted component ids retained. For a whole
        pipeline, a message a second pass over the caller's own config gives
        too keeps its text.

        Source resolution follows the same logic as execute:
        1. Explicit ``source`` argument (if provided)
        2. ``source`` field inside the pipeline config
        3. Implied source: the single component whose config.mode == 'Source'

        The ``pipeline`` argument may be flat (the shape the SDK documents) or
        already wrapped in the ``{'pipeline': {...}}`` envelope; either way a
        full pipeline reaches the engine in exactly one envelope. The
        single-component form ``{'version', 'component'}`` is passed through
        unwrapped — the engine dispatches on a root-level ``component`` key
        (#2263).

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments (Dict[str, Any]):
                    - pipeline (Dict[str, Any]): Pipeline configuration to validate,
                      flat or already enveloped. Also accepts the
                      single-component form ``{'version', 'component'}`` a node
                      editor sends on save, passed through unwrapped so the
                      engine's single-component validator runs.
                    - source (str, optional): Override source component ID
                    - app (Dict[str, Any], optional): ``{appId, pipe,
                      version}`` in place of ``pipeline``: an app's own pipe,
                      loaded as a by-reference run loads it (R252,
                      ``app_pipe.resolve_app_pipe``, its refusals included);
                      its connections are checked, and its requirements
                      recorded, under ``app:<appId>/<project_id>``

        Returns:
            Dict[str, Any]: DAP response containing:
                - body: Validation result with errors, warnings, resolved
                  component, and execution chain

        Usage Example:
        { "command": "rrext_validate", "arguments": { "pipeline": { "components": [], ... }, "source": "chat_1" } }
        """
        substituted: Dict[str, str] = {}
        try:
            from ai.account import account

            args = request.get('arguments', {})
            pipeline = args.get('pipeline', {})

            # Whose session this validation is, read before the first await:
            # the credential checks and the requirements below are that
            # identity's or not made at all. The ladder's team is the one a
            # run of theirs reads (cmd_task: their home team, else the dev team)
            info = getattr(self, '_account_info', None)
            identity = _session_identity(info)
            ladder_team = _ladder_team(info)
            # And what the session may do (R324): a refresh that takes a right away is a change, a plain one is not
            standing = session_standing(info)

            # An app's own pipe, named by reference (R252): loaded exactly as
            # a run loads it, from a version the server serves the caller,
            # and its requirements kept under the app's key, the org's. The
            # load awaits the registry and the store, and was entitled to the
            # session above: one replaced meanwhile is refused, the pipe
            # neither returned nor its requirements recorded
            app_key, app_org = '', ''
            by_reference = args.get(APP_ARGUMENT) is not None
            if by_reference:
                pipeline, ref = await resolve_app_pipe(self, args)
                if not self._validating_still(identity, ladder_team, standing):
                    raise SessionChanged("The session changed while the app's pipe was loaded: validate it again")
                app_key, app_org = app_key_for(ref.app_id, ref.project_id), ref.org_id
            # Accept the wrapped .pipe file form too — the config is
            # whatever sits under its 'pipeline' key; everything below
            # (env resolution, source inference) walks the flat config.
            if isinstance(pipeline.get('pipeline'), dict):
                pipeline = pipeline['pipeline']

            # Callers that already send the {'pipeline': ...} envelope must not be
            # double-wrapped: the MCP validate_pipeline tool (modules/mcp/tools/
            # introspection.py, #2082) pre-wraps client-side as a workaround for
            # the very bug this handler now fixes. Unwrap first, wrap once below.
            if isinstance(pipeline.get('pipeline'), dict):
                pipeline = pipeline['pipeline']

            # Old-format node config is converted before anything else sees
            # it (plan 5.6.8): the reply validates and echoes the CONVERTED
            # pipeline and carries it as `converted`, with the conversion's
            # warnings as `conversion`; a component the converter cannot map
            # is one of this reply's errors. The single-component form (the
            # drawer's own save) is converted the same way, so validate checks
            # the config a start will run: the engine validates the converted
            # component, the reply's `component` stays the one the caller sent
            # (the drawer's form values are never swapped under it), and the
            # converted one rides as `converted`; a current-shape component the
            # conversion leaves as it is gets neither key, as before.
            conversion = None
            sent_component: Any = None
            if 'components' in pipeline:
                conversion = convert_pipeline(pipeline)
                if conversion.touched:
                    # The components that converted are validated as converted;
                    # one the converter refused keeps its config and its error
                    pipeline = conversion.pipeline
                elif not conversion.errors:
                    conversion = None
            elif isinstance(pipeline.get('component'), dict) and pipeline['component'].get('provider'):
                sent_component = pipeline['component']
                conversion = convert_component(sent_component)
                if conversion.touched:
                    pipeline = {**pipeline, 'component': conversion.pipeline['components'][0]}
                elif not conversion.errors:
                    # A current-shape component the conversion leaves as it is, and does not refuse: the
                    # reply is as before, the engine's own findings only. One it refuses keeps its errors,
                    # as the full form does, since a start would refuse it the same way
                    conversion = None

            # Build merged environment for variable resolution (same as
            # execute), for the session read above
            merged_env: Dict[str, str] = {}
            if info:
                # The dev team's environment layer — one of devTeam's two
                # legitimate jobs (billing being the other).
                team_id = getattr(info, 'devTeam', '') or ''

                # Layer org → team → user secrets on top
                merged_env.update(
                    await account.get_merged_env(
                        user_id=info.userId,
                        org_id=identity[1],
                        team_id=team_id,
                    )
                )

            # Resolve ${ROCKETRIDE_*} variables before validation
            substituted = substituted_env(pipeline, merged_env)
            submitted = pipeline
            pipeline = resolve_pipeline_env(pipeline, merged_env)

            # The node config panel validates one component at a time and sends
            # {version, component} — the IComponentValidatePayload shape the
            # shell contract declares this endpoint accepts (shell/src/types/
            # project.ts). The engine dispatches on a root-level 'component'
            # (#2263); wrapping that payload as {'pipeline': ...} hides the
            # key and the engine answers "'pipeline.components' must be an
            # array". A payload carrying both keys is not one the union type
            # can produce, so `components` wins and the stray `component` is
            # wrapped as a full pipeline rather than passed through.
            if 'component' in pipeline and 'components' not in pipeline:
                # This payload is the validator's root, where it writes its own
                # errors and warnings, so ones the caller sent are not passed in.
                data = validatePipeline(
                    {k: v for k, v in pipeline.items() if k not in _DIAGNOSTICS}, node_store.custom()
                )
                components = [pipeline['component']]
                submitted_components = [submitted['component']]
                # The reply's component is the one the caller sent: never the
                # engine's echo of it (the engine moves every secret it finds
                # into a sealed secureParameters block, which the conversion
                # removes unread at the next start, so a caller that stored the
                # echo would lose those values), nor the converted one, which
                # rides as `converted`. The caller sent it, so answering it back
                # repeats nothing it did not already hold.
                answered = sent_component if sent_component is not None else submitted['component']
                if isinstance(data, dict) and 'component' in data:
                    data = {**data, 'component': answered}
                # When anything was substituted, the reply is rebuilt from the
                # caller's own input so it returns the config as submitted:
                # only the errors and warnings come from the resolved pass,
                # with fixed messages listing the submitted references.
                if substituted:
                    ids = _submitted_ids(components, submitted_components)
                    root = {k: v for k, v in submitted.items() if k not in _DIAGNOSTICS}
                    data = {
                        **root,
                        'component': answered,
                        **_restored_diagnostics(data, substituted, ids),
                    }
            else:
                # Resolve source: explicit arg > pipeline field > implied from components
                source = args.get('source', None) or pipeline.get('source', None)
                if not source:
                    source = resolve_implied_source(pipeline)
                no_source = not source

                # Build the C++ payload with resolved source and default version.
                # The engine's config loader requires the FILE-form root
                # ({'pipeline': <config>}) — handing it the flat config rejects
                # every wire-correct client with "'pipeline' is missing or
                # invalid". Clients send the flat config per the DAP contract
                # above; the wrap happens HERE.
                inner = {**pipeline, 'version': pipeline.get('version', 1)}
                if source:
                    inner['source'] = source

                # Same envelope pipe_Validate (modules/pipe) builds — the version
                # rides INSIDE the wrapped config (see the FILE-form note above).
                data = validatePipeline({'pipeline': inner}, node_store.custom())
                components = pipeline.get('components') or []
                submitted_components = submitted.get('components')
                # The reply's pipeline is the one handed to the engine, as the
                # caller wrote it (the conversion's when one ran), never the
                # engine's echo, for the reason the single-component form gives
                if isinstance(data, dict) and 'pipeline' in data:
                    sent = {**submitted, 'version': submitted.get('version', 1)}
                    if source:
                        sent['source'] = source
                    data = {**data, 'pipeline': sent}
                # Rebuilt from the caller's own input, as above. A message the
                # second pass gives too keeps its text, so the wiring errors
                # still name the ids, providers and lanes that are wrong; the
                # second pass's echo is not answered either
                if substituted:
                    echo = {**submitted, 'version': submitted.get('version', 1)}
                    echo_source = args.get('source', None) or submitted.get('source', None)
                    if not echo_source and _can_validate_echo(echo):
                        echo_source = resolve_implied_source(submitted)
                    if echo_source:
                        echo['source'] = echo_source
                    second = (
                        validatePipeline({'pipeline': echo}, node_store.custom())
                        if _can_validate_echo(echo)
                        else {'pipeline': echo}
                    )
                    ids = _submitted_ids(components, submitted_components)
                    data = {'pipeline': echo, **_restored_diagnostics(data, substituted, ids, second)}

                # Start refuses a pipeline with no resolvable source. This is a
                # warning, not an error: validate also runs on partial pipelines
                # while editing, and a source can still be passed when starting.
                if no_source:
                    data['warnings'] = [*(data.get('warnings') or []), {'message': _NO_SOURCE_WARNING}]

            # Config values are validated by the resolver the node itself runs at
            # start, so what fails here is exactly what would fail the run: hard
            # errors, on the engine's own errors list.
            config_errors = _config_errors(components)
            # The parameters map (plan 5.4 item 3): the same rules the start
            # and publish doors enforce, on the same errors list. The map is
            # checked as SUBMITTED: a placeholder in a target would be expanded
            # by the substitution above, and the start and publish doors never
            # expand it (plan 5.3: params are literal)
            if 'components' in pipeline:
                as_written = (
                    {**pipeline, 'parameters': submitted['parameters']} if 'parameters' in submitted else pipeline
                )
                config_errors = config_errors + validate_parameters(as_written)
            if config_errors:
                if substituted:
                    # A resolver message may quote the resolved value, so under
                    # substitution it follows the same template-reference
                    # contract as the engine's own diagnostics above.
                    ids = _submitted_ids(components, submitted_components)
                    config_errors = [
                        {
                            'message': _template_message(substituted, 'error'),
                            **(
                                {'id': ids[entry['id']]}
                                if isinstance(entry.get('id'), str) and entry['id'] in ids
                                else {}
                            ),
                        }
                        for entry in config_errors
                    ]
                data = dict(data)
                data['errors'] = list(data.get('errors') or []) + config_errors
            # Placeholders: only ROCKETRIDE_* names, only in config values (plan
            # 6.2). Checked on the SUBMITTED text, so the message names what the
            # author wrote and is never templated; both payload forms are checked,
            # the single component moved into the list (and only there, so a
            # check that walks the whole pipeline names it once, by its id)
            as_pipeline = (
                submitted
                if 'components' in submitted
                else {
                    **{key: value for key, value in submitted.items() if key != 'component'},
                    'components': [submitted.get('component') or {}],
                }
            )
            placeholder_errors = validate_placeholders(as_pipeline)
            # A hosted engine refuses the engine's $ENV[...] macro at every start (R468 (b),
            # task_engine.hosted_refusal), so its validate says so first: in the text as written, and in
            # what its references resolve to (the start checks the resolved pipeline), each named as
            # submitted, never by the resolved text
            from ..task_engine import _is_saas_engine  # deferred: task_engine loads this command package

            if _is_saas_engine():
                placeholder_errors = placeholder_errors + engine_env_macro_errors(as_pipeline)
                if substituted:
                    placeholder_errors = placeholder_errors + _resolved_env_macro_errors(as_pipeline, merged_env)
            if placeholder_errors:
                data = dict(data)
                data['errors'] = list(data.get('errors') or []) + placeholder_errors

            # Credentials (spec §6), from the SUBMITTED text: each field a
            # scope reads a literal (rule 6), V1 to V3, then the person's
            # connection for each node (V4) and what it allows. No message
            # quotes an environment value: scopes are literals of the .pipe.
            # Added to the reply after the last await below
            credentials = await self._credential_check(submitted, identity, ladder_team, key=app_key, standing=standing)

            if conversion is not None:
                data = dict(data)
                # `converted` is what the conversion produced and the engine
                # validated: the pipeline a start of this text would run (for
                # the single-component form, that component), so a caller that
                # saves it saves what was checked. It is built from what the
                # caller sent, so it repeats nothing the caller did not hold; a
                # key the conversion dropped (a legacy key, a sealed block) is
                # not in it
                single = sent_component is not None
                data['converted'] = conversion.pipeline['components'][0] if single else conversion.pipeline
                data['conversion'] = list(conversion.warnings)
                if conversion.errors:
                    data['errors'] = list(data.get('errors') or []) + list(conversion.errors)

            # What the pipeline's credentialed nodes need, recorded for the
            # Agent Connections screens under the key its dev run reads its
            # choices under; the single-component form names no pipeline. A
            # scope field set from the environment refuses the pipeline before
            # any keyring is read (rule 6): nothing is read or recorded then
            if 'components' in submitted and not credentials.from_env:
                await self._record_validated_requirements(submitted, identity, key=app_key, served_org=app_org)

            # The last await is behind: the credential findings were read from
            # the validating person's keyring, under their home team, so a
            # session that is no longer that person, org and team is answered
            # the .pipe's own checks only, never what that keyring held
            if not self._validating_still(identity, ladder_team, standing):
                credentials = await self._credential_check(submitted, None, unchecked='session_changed')
            if credentials.errors:
                data = dict(data)
                data['errors'] = list(data.get('errors') or []) + credentials.errors
            if credentials.warnings:
                data = dict(data)
                data['warnings'] = list(data.get('warnings') or []) + credentials.warnings
            # Each credentialed node's binding, for this caller: bound (with
            # the connection and its level), unbound (and why), short of
            # scopes, or not looked up (and why). A keyring lookup only, the
            # one above, which a start makes too; no secret is opened (R344
            # group 4a). Beside the errors, which are what they were; a
            # pipeline with no credentialed node is answered as it always was.
            # A connection is named in them only where the caller's own list
            # shows it: check_credentials judges that by levels_seen, the list's
            # own reach (a dev team the caller administers included), the one rule
            if credentials.bindings:
                data = dict(data)
                data['credentials'] = credentials.bindings

            # An app's own pipe (R252) goes back only to the session it was
            # loaded for: one replaced during any await since the load (the
            # environment, the keyring, the requirements) is refused here,
            # after the last await, so the reply never carries the pipe to it
            if app_key and not self._validating_still(identity, ladder_team, standing):
                raise SessionChanged("The session changed while the app's pipe was validated: validate it again")

            # A pipe named by app reference is the publisher's, loaded here
            # from the app's version: the caller never held it, so the reply
            # is an allow-list (errors, warnings, conversion; nothing else from
            # the root), and every conversion notice and converter error in it
            # is rebuilt to name components and settings only, never a value the
            # pipe holds (task_convert.value_free_entries)
            if by_reference:
                data = _diagnostics_only(data, conversion, credentials.errors)

            # Return the results
            return self.build_response(request, body=data)

        except SessionChanged:
            # The session-change refusal quotes no value, so it needs no
            # redaction, and its instruction (validate it again) is the
            # caller's to read: it is raised as it is, never rewritten into
            # the template failure below (R314)
            self.debug_message('Pipeline validation refused: the session changed')
            raise

        except Exception as e:
            message = _template_message(substituted, 'failed') if substituted else str(e)
            if substituted and isinstance(e, MultipleSourcesError):
                message = 'Pipeline has multiple source components, please specify one explicitly. ' + message
            self.debug_message(f'Pipeline validation failed: {message}')
            if substituted:
                raise RuntimeError(message) from None
            raise

    def _validating_still(
        self, identity: Optional[Tuple[str, str]], team_id: str, standing: Optional[Tuple[Any, ...]] = None
    ) -> bool:
        """
        Whether the connection's session is still the one a validation began for: the same person, org and home team.

        A refresh of the same person's session can move their home team
        (their team order), and the ladder's team level is that team, so the
        team is compared too, read as the validation read it at its start.
        So are the session's rights when the validation took them (R324): a
        refresh that took one away is not the session the keyring was read
        for, while a plain refresh still is.

        Args:
            identity: ``(user id, org id)`` the validation began for.
            team_id: The ladder's team it began with (:func:`_ladder_team`).
            standing: ``session_standing`` as the validation began, or None
                when the rights are not compared.

        Returns:
            True while all of them are unchanged.
        """
        info = getattr(self, '_account_info', None)
        if standing is not None and not standing_holds(self, standing):
            return False
        return _session_identity(info) == identity and _ladder_team(info) == team_id

    async def _credential_check(
        self,
        submitted: Dict[str, Any],
        identity: Optional[Tuple[str, str]],
        team_id: str = '',
        *,
        key: str = '',
        unchecked: Optional[str] = None,
        standing: Optional[Tuple[Any, ...]] = None,
    ) -> CredentialCheck:
        """
        A validation's credential checks, for the person validating (``task_credentials.check_credentials``).

        Both payload forms are checked from the ``.pipe`` alone (rule 6, V1
        to V3). The person's connections (V4, and what each allows) are read
        only for a full pipeline that names its ``project_id`` (the key its
        dev run reads its choices under), with no scope field set from the
        environment, and only while the session is still the person, org
        and home team the validation began for, asked before and after each
        keyring lookup: a session that changed since, the last lookup's
        answer included, is not answered about that keyring.

        Args:
            submitted: The pipeline as submitted (after conversion), or the single-component form.
            identity: ``(user id, org id)`` of the session the validation
                began for; None for the ``.pipe``'s own checks alone, no keyring read.
            team_id: That person's home team, the ladder's team level.
            key: The key an app's own pipe (``app``, R252) reads its
                choices under (``task_credentials.app_key_for``); '' for a
                pipeline the call sent, whose dev key is derived here.
            unchecked: Why no keyring is read at all, for the bindings
                (``session_changed``), when the caller knows it.
            standing: The session's ``session_standing`` as the validation
                began (R324): a session that lost a right since is not
                answered about the keyring either. None compares no rights.

        Returns:
            The errors (``{id, message}``), the warnings (``{message}``),
            whether a scope field is set from the environment, and each
            credentialed node's binding (R344 group 4a).
        """
        full = 'components' in submitted
        components = submitted.get('components') if full else [submitted.get('component') or {}]
        user_id, org_id = identity or ('', '')
        project_id = submitted.get('project_id')
        if not key and full and isinstance(project_id, str) and SEGMENT_PATTERN.fullmatch(project_id):
            key = pipeline_key_for(project_id)

        def current() -> bool:
            """Whether the connection's session is still the person, org and home team the validation began for."""
            return self._validating_still(identity, team_id, standing)

        return await check_credentials(
            components if isinstance(components, list) else [],
            org_id=org_id,
            user_id=user_id,
            team_id=team_id,
            key=key,
            current=current,
            single=not full,
            unchecked=unchecked,
            # The validating person: a connection their own list does not show is named by its level alone
            told=getattr(self, '_account_info', None),
        )

    async def _record_validated_requirements(
        self, pipeline: Dict[str, Any], identity: Tuple[str, str], *, key: str = '', served_org: str = ''
    ) -> None:
        """
        Record a validated dev pipeline's credential requirements in the keyring.

        Only for a signed-in caller with an org, and a pipeline that names
        its ``project_id``: the key is the one its dev run reads its choices
        under (``task_credentials.pipeline_key_for``). They are recorded for
        the caller, who alone is shown them (``rrext_credentials``
        ``agents``): a dev pipeline is one person's unpublished work. The
        caller is the identity the validation began for; a connection that
        signed in as another person or org since (``task_conn`` replaces
        ``_account_info`` while a request waits) records nothing, for
        either. The requirements are read from the ``.pipe`` alone: a scope
        field is a literal (rule 6). Never raises: a validation does not fail
        over what the connections screens list.

        An app's own pipe (``app``, R252) passes its ``key``
        (``task_credentials.app_key_for``): its rows are the org's, a function
        of the app versions actually served (``served_requirements``), so the
        validation writes none of its own and asks for that recompute once per
        key per process, as a run of it does (R76 gap 1, R301).

        Args:
            pipeline: The pipeline as submitted (after conversion).
            identity: ``(user id, org id)`` of the session the validation
                began for (:func:`_session_identity`).
            key: The app pipe's key; '' for a pipeline the call sent (its dev key).
            served_org: The org that publishes the app pipe (``AppPipeRef.org_id``):
                another org's public app is recomputed from what ITS publisher
                serves, as a run of it is; '' for the caller's own.
        """
        try:
            user_id, org_id = identity
            project_id = pipeline.get('project_id')
            if (
                not org_id
                or not user_id
                or not isinstance(project_id, str)
                or not SEGMENT_PATTERN.fullmatch(project_id)
            ):
                return
            # The validation began for that identity: recorded for it while
            # the session is still its own, never for the one now in place
            if _session_identity(getattr(self, '_account_info', None)) != identity:
                self.debug_message('The requirements of a validated pipeline were not recorded: the session changed')
                return
            await record_requirements(
                org_id,
                key or pipeline_key_for(project_id),
                pipeline_requirements(pipeline),
                user_id,
                served_org=served_org if key else '',
            )
        except Exception as e:
            self.debug_message(f'The requirements of a validated pipeline were not recorded: {type(e).__name__}')

    async def on_rrext_convert(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_convert': rewrite a pipeline from the old node-config format.

        Plan 5.6.8. The IDE calls this when a loaded pipeline has a node with
        keys the current schema does not declare, replaces the document text
        with ``pipeline`` from the reply, and shows ``warnings``; a component
        the converter cannot map is listed in ``errors`` and keeps its original
        config. Nothing is written server-side. A pipeline already in the
        current format comes back unchanged with ``touched`` false. A nameless
        pipeline the conversion rewrites is named after ``nameHint`` (the IDE's
        file name), else its ``project_id``, never a GUID.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments (Dict[str, Any]):
                    - pipeline (Dict[str, Any]): The pipeline, flat or in the
                      ``{'pipeline': {...}}`` file envelope.
                    - nameHint (str, optional): The name a nameless pipeline
                      takes when the conversion fills it in.

        Returns:
            Dict[str, Any]: DAP response whose body is
            ``{pipeline, warnings, errors, touched}`` (``warnings``/``errors``
            entries are ``{message, id?}``).

        Usage Example:
        { "command": "rrext_convert", "arguments": { "pipeline": { "components": [...] }, "nameHint": "docBrain" } }
        """
        args = request.get('arguments', {}) or {}
        pipeline = args.get('pipeline')
        if isinstance(pipeline, dict) and isinstance(pipeline.get('pipeline'), dict):
            pipeline = pipeline['pipeline']
        if not isinstance(pipeline, dict) or not isinstance(pipeline.get('components'), list):
            raise ValueError("'pipeline' must be a pipeline object with a 'components' list")
        name_hint = args.get('nameHint')
        if name_hint is not None and not isinstance(name_hint, str):
            raise ValueError("'nameHint' must be a string")
        return self.build_response(request, body=convert_pipeline(pipeline, name_hint=name_hint).as_body())

    async def on_rrext_resolve_config(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_resolve_config' to resolve a component config as a node sees it.

        Runs the config through ``rocketlib.resolveConfig`` on the engine-resolved
        schema, the same pass ``IGlobalBase.config`` runs at start, so an author
        sees what the node actually receives rather than what the .pipe appears
        to say: defaults applied, the active selector branch flattened, keys
        under an unselected branch left out.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments (Dict[str, Any]):
                    - provider (str): Component provider, e.g. 'llm_openai'.
                    - config (Dict[str, Any], optional): The component's config block.

        Returns:
            Dict[str, Any]: DAP response whose body carries:
                - provider (str): The provider that was resolved.
                - resolved (Dict[str, Any]): What the node receives, by short key.
                - paths (Dict[str, str]): Each resolved key's dotted schema path,
                  which is where the value is stored in the config tree.
                - params (List[Dict[str, Any]]): The node's ``params`` descriptors.
                - paramKeys (List[str]): Resolved keys that are per-call parameters.
                - envKeys (List[str]): Resolved keys still holding a ``${ROCKETRIDE_*}``
                  placeholder, filled from the caller's environment at run time.

        Raises:
            ValueError: If provider is missing or config is not an object.
            ConfigError: If the service is unknown or the config does not fit its
                schema (unknown key, stale selector value, type/range violation).
        """
        try:
            args = request.get('arguments', {})
            provider = args.get('provider')
            if not provider:
                raise ValueError('provider is required')

            # Default only a genuinely absent config: `or {}` would coerce a
            # falsy non-object such as [] and skip the type check below.
            config = args.get('config')
            if config is None:
                config = {}
            if not isinstance(config, dict):
                raise ValueError('config must be an object')

            view = resolve_node_config(provider, config)

            # The view plus the schema facts an author cannot read off the values:
            # where each key lives in the stored tree, and which keys a caller can
            # set per call or that the caller's environment fills at run time.
            body = {
                'provider': provider,
                'resolved': view.to_dict(),
                'paths': {key: view.path_of(key) for key in view},
                'params': view.params,
                'paramKeys': sorted(view.param_keys),
                'envKeys': sorted(view.env_keys),
            }
            return self.build_response(request, body=body)

        except Exception as e:
            self.debug_message(f'Config resolution failed for {request.get("arguments", {}).get("provider")}: {str(e)}')
            raise

    async def on_rrext_dashboard(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_dashboard' command to retrieve server dashboard data.

        Returns a snapshot of the server's current state including overview
        metrics, active connections, and task information for administrative
        monitoring dashboards.

        Args:
            request (Dict[str, Any]): DAP request (no arguments required)

        Returns:
            Dict[str, Any]: DAP response containing:
                - body.overview: Server-level aggregate metrics
                - body.connections: List of active connection details
                - body.tasks: List of task details with status and metrics
        """
        try:
            # Require monitor permission
            self.verify_permission('task.monitor')

            current_time = time.time()

            # Snapshot the caller-visible server state (permission scoping)
            task_controls, conn_items = self._scoped_state()

            # Materialize the connection and task row lists via the shared builders
            connections = self._build_connection_rows(task_controls, conn_items, current_time)
            tasks = self._build_task_rows(task_controls, current_time)

            # Build overview — derive from sanitized tasks list to avoid
            # re-calling get_status() on potentially torn-down controls
            active_count = sum(1 for task in tasks if not task['completed'])
            start_time = getattr(self._server._server, '_startTime', None) or current_time
            overview = {
                'totalConnections': len(conn_items),
                'activeTasks': active_count,
                'serverUptime': current_time - start_time,
            }

            return self.build_response(
                request,
                body={
                    'overview': overview,
                    'connections': connections,
                    'tasks': tasks,
                },
            )

        except Exception as e:
            self.debug_message(f'Failed to retrieve dashboard data: {str(e)}')
            raise

    async def on_rrext_list_connections(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_list_connections' command: a paginated view of the
        caller's active connections following the platform list-API
        convention. Same permission gate and caller scoping as
        on_rrext_dashboard — connections are filtered to the caller's userId.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments (Dict[str, Any], optional):
                    - page (int): 1-based page number (default 1)
                    - page_size (int): Rows per page (clamped 1..100, default 50)
                    - search (str): Free text over clientId / clientInfo /
                      attachedTasks / userName / orgName
                    - sort (List[Dict]): [{'field': <row key>, 'dir': 'asc'|'desc'}]
                    - filters (Dict): Flat {key: value} record — string means
                      contains/equality by the row value's type, array means
                      set membership, __gte/__lte suffixes carry range bounds

        Returns:
            Dict[str, Any]: DAP response containing:
                - body: { rows, total, page, pageSize } — rows carry the same
                  shape as the dashboard's connections list
        """
        try:
            # Require monitor permission (same gate as the dashboard snapshot)
            self.verify_permission('task.monitor')

            # Extract the list-convention arguments
            args = request.get('arguments', {}) or {}
            current_time = time.time()

            # Snapshot the caller-visible server state (permission scoping)
            task_controls, conn_items = self._scoped_state()

            # Materialize the full row set, then apply search / filters /
            # sort / paging via the shared in-memory paginator
            rows = self._build_connection_rows(task_controls, conn_items, current_time)
            body = paginate_rows(
                rows,
                args,
                # Name-ish/text fields of a connection row (identity names
                # included so the grid search finds users and organizations)
                searchable_keys=('clientId', 'clientInfo', 'attachedTasks', 'userName', 'orgName'),
                # Default sort mirrors the dashboard's display order: the
                # connection registry iterates in registration order (oldest
                # first), i.e. ascending 'connectedAt'; the monotonic 'id'
                # row key is the deterministic tiebreak.
                default_sort=('connectedAt', 'asc'),
                tiebreak_key='id',
            )
            return self.build_response(request, body=body)

        except Exception as e:
            self.debug_message(f'Failed to list connections: {str(e)}')
            raise

    async def on_rrext_list_tasks(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_list_tasks' command: a paginated view of the
        caller's tasks following the platform list-API convention. Same
        permission gate and caller scoping as on_rrext_dashboard — tasks are
        limited to those resolve_task_permissions grants the caller (own,
        teammate, org admin).

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments (Dict[str, Any], optional):
                    - page (int): 1-based page number (default 1)
                    - page_size (int): Rows per page (clamped 1..100, default 50)
                    - search (str): Free text over id / name / source /
                      provider / projectId
                    - sort (List[Dict]): [{'field': <row key>, 'dir': 'asc'|'desc'}]
                    - filters (Dict): Flat {key: value} record — string means
                      contains/equality by the row value's type, array means
                      set membership, __gte/__lte suffixes carry range bounds

        Returns:
            Dict[str, Any]: DAP response containing:
                - body: { rows, total, page, pageSize } — rows carry the same
                  shape as the dashboard's tasks list
        """
        try:
            # Require monitor permission (same gate as the dashboard snapshot)
            self.verify_permission('task.monitor')

            # Extract the list-convention arguments
            args = request.get('arguments', {}) or {}
            current_time = time.time()

            # Snapshot the caller-visible server state (permission scoping)
            task_controls, _conn_items = self._scoped_state()

            # Materialize the full row set, then apply search / filters /
            # sort / paging via the shared in-memory paginator
            rows = self._build_task_rows(task_controls, current_time)
            body = paginate_rows(
                rows,
                args,
                # Name-ish/text fields of a task row
                searchable_keys=('id', 'name', 'source', 'provider', 'projectId'),
                # Default sort mirrors the dashboard's display order: the
                # task registry iterates in creation order (oldest first),
                # i.e. ascending 'startTime' (the row's launch timestamp);
                # the 'id' row key is the deterministic tiebreak.
                default_sort=('startTime', 'asc'),
                tiebreak_key='id',
            )
            return self.build_response(request, body=body)

        except Exception as e:
            self.debug_message(f'Failed to list tasks: {str(e)}')
            raise

    # =========================================================================
    # CALLER SCOPING + ROW BUILDERS (shared by dashboard and list commands)
    # =========================================================================

    def _scoped_state(self) -> Tuple[List[Any], List[Tuple[int, Any]]]:
        """
        Snapshot the server state visible to the calling account.

        Applies the shared caller scoping used by on_rrext_dashboard and the
        rrext_list_* commands: tasks the caller may monitor (own, teammate,
        org admin — via resolve_task_permissions) and connections owned by
        the caller's userId.

        Returns:
            Tuple[List[Any], List[Tuple[int, Any]]]:
                (task controls, [(connection id, connection), ...]).
        """
        server = self._server
        caller_user_id = self._account_info.userId

        # Snapshot tasks the caller may monitor (run-scoped: user-owned runs
        # are owner-only; team-owned runs need task.monitor on the run's team;
        # org-owned runs are their admins', the caller of one holding
        # task.data alone; a key with an endpoints scope sees only the runs
        # inside it)
        endpoints = getattr(self._account_info, 'endpoints', None)
        task_controls = [
            c
            for c in server._task_control.values()
            if 'task.monitor' in resolve_run_permissions(self._account_info, c)
            and in_endpoint_scope(endpoints, c.address)
        ]
        # Connections are user-scoped, so filter by userId
        conn_items = [
            (cid, conn)
            for cid, conn in server._connections.items()
            if hasattr(conn, '_account_info') and conn._account_info and conn._account_info.userId == caller_user_id
        ]

        return task_controls, conn_items

    def _build_connection_rows(
        self,
        task_controls: List[Any],
        conn_items: List[Tuple[int, Any]],
        current_time: float,
    ) -> List[Dict[str, Any]]:
        """
        Build the wire row dicts for a list of active connections.

        Each row carries the connection's identity, traffic counters, active
        monitor subscriptions (with human-friendly labels), and the display
        names of the tasks it is attached to. Identity is resolved
        server-side from the connection's AccountInfo: the stable userId, a
        human userName (displayName falling back to email), and the org
        membership (orgId/orgName). All four are None until the connection
        authenticates (and org keys stay None without an org membership).

        Args:
            task_controls (List[Any]): Caller-visible task controls (used to
                resolve monitor labels and attached-task names).
            conn_items (List[Tuple[int, Any]]): Caller-visible (id, conn) pairs.
            current_time (float): Timestamp used for fallback values.

        Returns:
            List[Dict[str, Any]]: One wire row per connection.
        """
        # Build connection-to-task mapping by scanning task controls
        conn_tasks: Dict[int, List[str]] = {}
        for control in task_controls:
            if control.task is None:
                continue
            try:
                status = control.status_view()
            except Exception as e:
                # Control torn down between snapshot and row build — skip it, the
                # same defensive stance _build_task_rows takes, so one dead task
                # never fails the whole connections/dashboard response.
                self.debug_message(f'Error reading task status for connection map "{control.id}": {e}')
                continue
            task_name = status.get('name') or control.source
            # Monitor keys are owner-scoped — build from the control's owner
            # (once per control; they do not vary per connection).
            project_key = owner_key(
                control.run_kind, control.owner_id, control.project_id, control.source, control.pinned_version
            )
            project_wildcard_key = owner_wildcard_key(control.run_kind, control.owner_id, control.project_id)
            for cid, conn in conn_items:
                if not hasattr(conn, '_monitors'):
                    continue
                # A pipe-scoped key matches by ADDRESS EQUALITY of its prefix
                # (everything before the last dot), never by startswith.
                if (
                    project_key in conn._monitors
                    or project_wildcard_key in conn._monitors
                    or '*' in conn._monitors
                    or any(k.rsplit('.', 1)[0] == project_key for k in conn._monitors)
                ):
                    conn_tasks.setdefault(cid, []).append(task_name)

        # Build project ID → friendly name map from task controls
        # so monitor keys like p.{uuid}.{source} can be displayed readably
        project_names: Dict[str, str] = {}
        source_names: Dict[str, str] = {}
        for control in task_controls:
            if control.task is None:
                continue
            try:
                status = control.status_view()
            except Exception as e:
                # Control torn down mid-snapshot — skip it (matches _build_task_rows).
                self.debug_message(f'Error reading task status for project map "{control.id}": {e}')
                continue
            task_name = status.get('name') or control.source
            # Use the task_name prefix (before the dot) as project label
            name_parts = task_name.split('.', 1)
            project_names.setdefault(control.project_id, name_parts[0])
            source_names.setdefault(
                f'{control.project_id}.{control.source}', name_parts[-1] if len(name_parts) > 1 else control.source
            )

        # Build connections list
        connections = []
        for conn_id, conn in conn_items:
            conn_info: Dict[str, Any] = {
                'id': conn_id,
                'connectedAt': getattr(conn, '_connected_at', current_time),
                'lastActivity': getattr(conn, '_last_activity', current_time),
                'messagesIn': getattr(conn, '_messages_in', 0),
                'messagesOut': getattr(conn, '_messages_out', 0),
                'authenticated': getattr(conn, '_authenticated', False),
                'clientId': None,
                # Resolved caller identity — all None until the connection
                # authenticates (unauthenticated connections carry no account).
                'userId': None,
                'userName': None,
                'orgId': None,
                'orgName': None,
                'clientInfo': getattr(conn, '_client_info', {}),
                'monitors': self._build_monitors_list(conn._monitors, project_names, source_names)
                if hasattr(conn, '_monitors')
                else [],
                'attachedTasks': conn_tasks.get(conn_id, []),
            }
            if hasattr(conn, '_account_info') and conn._account_info:
                account = conn._account_info
                conn_info['clientId'] = account.userId
                # Server-side identity resolution from AccountInfo: the stable
                # user id plus a human display name, preferring displayName and
                # falling back to the account email (None when both are empty).
                conn_info['userId'] = account.userId
                conn_info['userName'] = getattr(account, 'displayName', '') or getattr(account, 'email', '') or None
                # Org membership — AccountInfo.organization is an OrgInfo dict
                # (None when the user has no org); mirror on_rrext_validate's
                # dict/object dual handling for test doubles.
                org = getattr(account, 'organization', None)
                if org:
                    conn_info['orgId'] = org.get('id') if isinstance(org, dict) else getattr(org, 'id', None)
                    conn_info['orgName'] = org.get('name') if isinstance(org, dict) else getattr(org, 'name', None)
            connections.append(conn_info)

        return connections

    def _build_task_rows(
        self,
        task_controls: List[Any],
        current_time: float,
    ) -> List[Dict[str, Any]]:
        """
        Build the wire row dicts for a list of task controls.

        Each row carries the task's identity, launch info, timing (startTime
        plus a live elapsedTime for running tasks), completion state, and
        processing metrics. Controls whose status cannot be read (torn down
        mid-snapshot) are logged and skipped.

        Args:
            task_controls (List[Any]): Caller-visible task controls.
            current_time (float): Timestamp used to compute running elapsed time.

        Returns:
            List[Dict[str, Any]]: One wire row per readable task control.
        """
        # Build tasks list
        tasks = []
        for control in task_controls:
            try:
                # The control's own view: on a shared engine its own counts,
                # its own name and no engine totals (plan 7.5)
                task_status = control.status_view()
                start = task_status.get('startTime', 0) or 0
                end = task_status.get('endTime', 0) or 0
                completed = task_status.get('completed', False)
                if completed and start > 0 and end > 0:
                    elapsed = end - start
                elif start > 0:
                    elapsed = current_time - start
                else:
                    elapsed = 0

                tasks.append(
                    {
                        'id': control.id,
                        'name': task_status.get('name', control.source),
                        # The control's address: what a front end hands to
                        # tool()/interfaces to reach this run (plan 3.6)
                        'address': control.address,
                        'projectId': control.project_id,
                        'source': control.source,
                        # Run classification stamp: dashboards and sidebars
                        # filter deploy runs out of dev views by this field.
                        'runKind': control.run_kind,
                        'provider': control.provider,
                        'launchType': control.launch_type.value,
                        'startTime': start,
                        'elapsedTime': elapsed,
                        'completed': completed,
                        'status': task_status.get('status') if not completed else None,
                        'exitCode': task_status.get('exitCode') if completed else None,
                        'endTime': end if completed else None,
                        'state': task_status.get('state', 0),
                        # The CONTROL's idle time: each holder ages on its own
                        'idleTime': int(control.idle_seconds()),
                        # Its engine: 'running', 'starting' or 'stopped' (a
                        # dormant control reads 'stopped'), the same value the
                        # status body carries as engine.availability (plan 7.5)
                        'engineState': control.engine_state,
                        'ttl': getattr(control, 'ttl', 0),
                        'metrics': task_status.get('metrics'),
                        'totalCount': task_status.get('totalCount', 0),
                        'completedCount': task_status.get('completedCount', 0),
                        'rateCount': task_status.get('rateCount', 0),
                        'rateSize': task_status.get('rateSize', 0),
                    }
                )
            except Exception as e:
                self.debug_message(f'Error building task info for "{control.id}": {e}')
                continue

        return tasks

    @staticmethod
    def _mask_apikey(apikey: str) -> str:
        """Mask an API key for display, showing only first 4 and last 4 characters."""
        if not apikey or len(apikey) <= 8:
            return '****'
        return f'{apikey[:4]}****{apikey[-4:]}'

    @staticmethod
    def _build_monitors_list(
        monitors: Dict[str, 'EVENT_TYPE'],
        project_names: Dict[str, str],
        source_names: Dict[str, str],
    ) -> List[Dict[str, Any]]:
        """Convert the _monitors dict into a list of {key, flags} objects for the dashboard."""
        result = []
        for key, flags in monitors.items():
            flag_names = [f.name.lower() for f in EVENT_TYPE if f.value and f in flags]
            label = MiscCommands._resolve_monitor_label(key, project_names, source_names)
            result.append({'key': label, 'flags': flag_names})
        return result

    @staticmethod
    def _resolve_monitor_label(
        key: str,
        project_names: Dict[str, str],
        source_names: Dict[str, str],
    ) -> str:
        """Resolve a raw monitor key into a human-friendly label."""
        if key == '*':
            return 'All tasks'

        if not key.startswith('p.'):
            return 'Task monitor'

        # Strip the 'p.' prefix and split the owner-scoped key layout
        # p.{runKind}.{ownerId}.{projectId}.{source}[:{version}] — the leading
        # runKind segment (added with @me run identity) shifts every field
        # right by one, so projectId is parts[2] and source parts[3], NOT
        # parts[1]/[2]. A pinned run's source carries ':<version>' (C.36),
        # and a pipe-scoped key one more '.<pipeId>' after it.
        parts = key[2:].split('.', 3)
        if len(parts) < 3:
            return 'Task monitor'
        project_id = parts[2]
        project_label = project_names.get(project_id, project_id)

        if len(parts) == 3 or parts[3] == '*':
            return f'{project_label}.*'

        source, _, version = parts[3].split('.', 1)[0].partition(':')
        source_label = source_names.get(f'{project_id}.{source}', source)
        pinned = f' v{version}' if version.isdigit() else ''
        return f'{project_label}.{source_label}{pinned}'
