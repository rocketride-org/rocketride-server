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
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple
from rocketride import EVENT_TYPE
from rocketlib import validatePipeline
from ai.common.dap import DAPConn, TransportBase
from ai.common.node_config import resolve_node_config
from ai.common.parameters import validate_parameters
from ai.common.list_rows import paginate_rows
from ai.account.models import RUN_VIEW_OWN, home_team, run_view
from ..address import SEGMENT_PATTERN, in_endpoint_scope
from ..component_checks import (
    NO_SOURCE_NODE_RULES,
    no_source_problem,
    chain_depth_problems,
    component_problems,
    lifecycle_region_problems,
    node_rule_problems,
    reached_ids,
    start_sources,
)
from ..app_pipe import APP_ARGUMENT, resolve_app_pipe
from ..task_credentials import (
    CredentialCheck,
    app_key_for,
    check_credentials,
    pipeline_key_for,
    pipeline_requirements,
    record_requirements,
)
from ..types import SessionChanged, TaskError, session_standing, standing_holds
from ..pipeline import (
    format_marker_problem,
    engine_env_macro_errors,
    non_finite_number_errors,
    resolve_implied_source,
    without_notes,
)
from .. import node_store, services_catalog
from .cmd_monitor import owner_key, owner_wildcard_key

# Only import for type checking to avoid circular import errors
if TYPE_CHECKING:
    from ..task_server import TaskServer


# Root keys where the validator writes its own diagnostics
_DIAGNOSTICS = ('errors', 'warnings')

# The only reply keys a pipe named by app reference is answered with: what validate found, never the pipe
_DIAGNOSTICS_ONLY = ('errors', 'warnings')


# What a by-reference reply says of a credential error: the component, never the check's own text, which may
# quote what the publisher's pipe holds (a scope's bucket or host)
_CREDENTIALS_VALUE_FREE = '{component}: its credentials declaration is not valid for this caller'


def _diagnostics_only(data: Dict[str, Any], credential_errors: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    A by-reference reply: the diagnostics only, each entry that could quote the pipe rebuilt value-free.

    Args:
        data: The reply as built.
        credential_errors: The credential check's error entries, as added to ``data['errors']``.

    Returns:
        Only ``errors`` and ``warnings`` of ``data``. Every credential
        error names its component and says its credentials declaration is not
        valid for this caller. The caller's bindings report (``credentials``)
        is not among them.
    """
    kept = {key: data[key] for key in _DIAGNOSTICS_ONLY if key in data}
    rebuilt: Dict[int, Dict[str, Any]] = {}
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
#: With no source, validate also checks no node rule (they are checked from a source), and says so in the same warning
_NO_SOURCE_WARNING = (
    'Pipeline has no source component: add "source": "<component id>" at the top level, or pass a source when '
    f'starting; without one it will not start. {NO_SOURCE_NODE_RULES}'
)

#: What validate adds to publish's own refusal of a pipeline nothing can enter: validate only warns, publish refuses
_PUBLISH_REFUSES = 'Publish refuses this pipeline.'


def _no_source_warning(pipeline: Dict[str, Any]) -> str:
    """
    The warning for a pipeline validate resolved no source for.

    Validate warns and never refuses here: it also runs on a pipeline still being drawn. When the pipeline is one
    nothing can enter (no named or marked source and no source node, ``component_checks.no_source_problem``),
    publish refuses it, so the warning is publish's own sentence, followed by the fact that publish refuses it: an
    author who validates is told what the next door will say, in its words. A pipeline that holds a source node
    but names none still starts when the start names it, and publish takes it: it keeps the plain warning.

    Args:
        pipeline: The flat pipeline validate read.

    Returns:
        The warning's message, ending in the note that node rules were not checked.
    """
    refused = no_source_problem(pipeline)
    if refused is None:
        return _NO_SOURCE_WARNING
    return f'{refused}. {_PUBLISH_REFUSES} {NO_SOURCE_NODE_RULES}'


def _session_identity(info: Any) -> Tuple[str, str]:
    """
    Whose a session is, as validation reads it: ``(user id, org id)``.

    The same reading is taken when a validation begins and again when it
    checks the connection still has that session, so requirements read for
    one person are never recorded for another.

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


class MiscCommands(DAPConn):
    """
    DAP command handler for miscellaneous utility commands.

    This class processes DAP commands for system-level utilities and metadata
    access. It provides a clean interface for clients to query service
    definitions, schemas, and other configuration information.

    Key Features:
    - Service retrieval: the list of the nodes a caller is served, or one node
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
        Handle DAP 'rrext_services' command: the list of the nodes the caller is served, or one node.

        Two forms (see ``services_catalog``). With no argument: the SUMMARY
        of every node the rail serves the caller, built from the rail's
        rows alone — display fields, ``credentials`` or ``secrets``, and an
        ``icon`` id into the deduplicated ``icons`` table — everything a
        client needs to render the canvas. With ``service``: that one node's
        FULL entry with its configuration schema, as the rail serves it to
        the caller, fetched by the configure panel on demand. No form
        returns several nodes' full entries.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments (Dict[str, Any], optional):
                    - service (str, optional): Name of the one node to retrieve

        Returns:
            Dict[str, Any]: DAP response containing:
                - body: If service specified, that node's full entry
                  (config schema included) with ``sha256``, the digest of
                  the version answered; otherwise
                  ``{'services': {name: summary}, 'icons': {id: svg}, 'version': N}``.

        Raises:
            TaskError: TASK_INVALID_ARGUMENT for ``definitions``, the bulk form, which is removed.
            ValueError: The node is unknown, or not served to the caller.

        Usage Examples:
        - Get the list: { "command": "rrext_services" }
        - Get one full entry: { "command": "rrext_services", "arguments": { "service": "rocketride.ocr" } }
        """
        try:
            # Extract optional service name from request arguments
            args = request.get('arguments', {}) or {}
            service = args.get('service', None)

            if 'definitions' in args:
                # Every node's full entry at once is no question a client can ask: the list, or one node
                raise TaskError(
                    TaskError.INVALID_ARGUMENT,
                    'definitions is removed: ask for the list of nodes (no argument) or one node by its service name',
                    field='definitions',
                )
            if service:
                # The one node's full entry (config schema included), as the rail serves it to the caller, with
                # the digest of the version it is (``sha256``), which a client that keeps definitions records
                schema = await services_catalog.get_served(service, self._account_info)

                # Validate the service exists
                if not schema:
                    raise ValueError(f"Service '{service}' not found. Please check the service name and try again.")
            else:
                # The list: each served node's summary and the icon table, from the rail's rows alone
                schema = await services_catalog.get_summary(self._account_info)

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

        The pipeline is checked as written: nothing in it is filled from any
        environment, and a ``${...}`` in it is text like any other.
        A whole pipeline without its format marker (the root ``schema: 2``)
        is refused before anything reads it; the single-component form is
        not a pipeline and carries none. The reply returns the config as
        submitted, never the engine's echo of it, which carries the secrets
        sealed in a block. A pipe named by app reference was not sent by the
        caller, so its reply carries the diagnostics only (``errors``,
        ``warnings``), and its credential errors name components and
        settings, never a value. Diagnostics are reported as the validators
        give them.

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
        try:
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
            # (source inference included) walks the flat config.
            if isinstance(pipeline.get('pipeline'), dict):
                pipeline = pipeline['pipeline']

            # Callers that already send the {'pipeline': ...} envelope must not be
            # double-wrapped: the MCP validate_pipeline tool (modules/mcp/tools/
            # introspection.py, #2082) pre-wraps client-side as a workaround for
            # the very bug this handler now fixes. Unwrap first, wrap once below.
            if isinstance(pipeline.get('pipeline'), dict):
                pipeline = pipeline['pipeline']

            # A whole pipeline carries its format marker, or nothing reads it; an app's
            # pipe is a registry version, whose refusal says to publish again. The
            # single-component form is no pipeline and carries none. Checked BEFORE
            # without_notes and node_store.resolve so unmarked pipelines fail in O(1)
            # without store/DB lookups or PermissionError on dotted providers.
            if 'components' in pipeline or 'component' not in pipeline:
                problem = format_marker_problem(pipeline, version=by_reference, source=args.get('source'))
                if problem is not None:
                    raise TaskError(TaskError.INVALID_ARGUMENT, problem, field='pipeline')

            # A note is no node: everything below reads the pipeline without its
            # notes. The reply's pipeline is the caller's own, notes and all
            written = pipeline
            pipeline = without_notes(pipeline)

            # The nodes it names, seeded and published, as the rail serves them to the caller: every lookup below
            # sees their definitions
            node_store.use(await node_store.resolve(self._account_info, pipeline))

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
                # The reply's component is the one the caller sent, never the
                # engine's echo of it (the echo is the engine's working copy:
                # it adds a source's mode and type, and an older engine moved
                # secrets out of it, so a caller that stored the echo would not
                # hold what it sent). The caller sent it, so answering it back
                # repeats nothing it did not already hold.
                if isinstance(data, dict) and 'component' in data:
                    data = {**data, 'component': pipeline['component']}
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
                # The reply's pipeline is the one handed to the engine, as the
                # caller wrote it, never the engine's echo, for the reason the
                # single-component form gives
                if isinstance(data, dict) and 'pipeline' in data:
                    sent = {**written, 'version': written.get('version', 1)}
                    if source:
                        sent['source'] = source
                    data = {**data, 'pipeline': sent}

                # Start refuses a pipeline with no resolvable source. This is a
                # warning, not an error: validate also runs on partial pipelines
                # while editing, and a source can still be passed when starting.
                if no_source:
                    data['warnings'] = [*(data.get('warnings') or []), {'message': _no_source_warning(pipeline)}]

            # What a start refuses in each component (an id its address cannot
            # hold, a config its node's schema refuses), by the check publish runs
            # too, on the engine's own errors list. A missing or unknown provider
            # is the engine's structural error, already on that list.
            config_errors = component_problems(components, structural=False)
            has_pipeline_error = False
            # The parameters map (plan 5.4 item 3): the same rules the start
            # and publish doors enforce, on the same errors list
            if 'components' in pipeline:
                parameter_errors = validate_parameters(pipeline)
                if parameter_errors:
                    has_pipeline_error = True
                    config_errors = config_errors + parameter_errors
                # A node's own rules (a reserved value), for the nodes the source reaches: the ones a start from it
                # would call. No source, no node rules (the warning above says so)
                if not no_source:
                    config_errors = config_errors + node_rule_problems(components, reached_ids(pipeline, [source]))
                # A component the source's lanes reach deeper than the engine calls: every object reaching it fails,
                # and publish refuses it from any of its sources. With no source resolved, an address naming a
                # source node still starts it, so it is measured from those nodes, as publish measures it
                measured = [source] if source else start_sources(pipeline)
                graph_errors = chain_depth_problems(pipeline, measured) + lifecycle_region_problems(pipeline, measured)
                if graph_errors:
                    has_pipeline_error = True
                    config_errors = config_errors + graph_errors
            if config_errors:
                data = dict(data)
                data['errors'] = list(data.get('errors') or []) + config_errors
            # Both payload forms are checked as one pipeline, the single
            # component moved into the list (and only there, so a check that
            # walks the whole pipeline names it once, by its id)
            as_pipeline = (
                pipeline
                if 'components' in pipeline
                else {
                    **{key: value for key, value in pipeline.items() if key != 'component'},
                    'components': [pipeline.get('component') or {}],
                }
            )
            # Every engine refuses the engine's $ENV[...] macro at every start (task_engine.hosted_refusal), so
            # validate says so too, each named as written. A NaN or an infinity is no JSON (the CLI's reader, the
            # TypeScript client and the engine's reader refuse it), so validate names each where it sits too, as
            # publish refuses it. The numbers are those of the document as written, its notes included: the
            # notes are saved and published with it
            numbered = written if 'components' in pipeline else as_pipeline
            field_errors = engine_env_macro_errors(as_pipeline) + non_finite_number_errors(numbered)
            if field_errors:
                data = dict(data)
                data['errors'] = list(data.get('errors') or []) + field_errors

            # Credentials (spec §6), from the .pipe as written: V1 to V3, then
            # the person's connection for each node (V4) and what it allows.
            # Added to the reply after the last await below
            credentials = await self._credential_check(pipeline, identity, ladder_team, key=app_key, standing=standing)

            # What the pipeline's credentialed nodes need, recorded for the
            # Agent Connections screens under the key its dev run reads its
            # choices under; the single-component form names no pipeline.
            # Missing-credential errors in ``credentials.errors`` are added
            # below, so a structurally valid pipeline with unbound connections
            # is still recorded; pipelines with pipeline-level errors or where
            # every credentialed node failed schema/config validation are not.
            if 'components' in pipeline:
                await self._record_validated_requirements(
                    pipeline,
                    identity,
                    key=app_key,
                    served_org=app_org,
                    errors=data.get('errors') or (),
                    pipeline_error=has_pipeline_error,
                    written=written,
                )

            # The last await is behind: the credential findings were read from
            # the validating person's keyring, under their home team, so a
            # session that is no longer that person, org and team is answered
            # the .pipe's own checks only, never what that keyring held
            if not self._validating_still(identity, ladder_team, standing):
                credentials = await self._credential_check(pipeline, None, unchecked='session_changed')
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
            # keyring, the requirements) is refused here,
            # after the last await, so the reply never carries the pipe to it
            if app_key and not self._validating_still(identity, ladder_team, standing):
                raise SessionChanged("The session changed while the app's pipe was validated: validate it again")

            # A pipe named by app reference is the publisher's, loaded here
            # from the app's version: the caller never held it, so the reply
            # is an allow-list (errors and warnings; nothing else from the root),
            # and every credential error in it names components and settings
            # only, never a value the pipe holds
            if by_reference:
                data = _diagnostics_only(data, credentials.errors)

            # Return the results
            return self.build_response(request, body=data)

        except SessionChanged:
            # The session-change refusal's instruction (validate it again) is
            # the caller's to read: it is raised as it is (R314)
            self.debug_message('Pipeline validation refused: the session changed')
            raise

        except Exception as e:
            self.debug_message(f'Pipeline validation failed: {e}')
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
        dev run reads its choices under), and only while the session is still the person, org
        and home team the validation began for, asked before and after each
        keyring lookup: a session that changed since, the last lookup's
        answer included, is not answered about that keyring.

        Args:
            submitted: The pipeline as submitted, or the single-component form.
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
            The errors (``{id, message}``), the warnings (``{message}``), and
            each credentialed node's binding (R344 group 4a).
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

    @staticmethod
    def _is_omission_notice(error: Any) -> bool:
        """Whether ``error`` is a diagnostic-truncation sentinel rather than a pipeline-level validation failure."""
        if not isinstance(error, Mapping) or error.get('id'):
            return False
        message = error.get('message')
        return isinstance(message, str) and (
            message.startswith('Additional component problems omitted')
            or message.startswith('Additional field errors omitted')
            or message.startswith('Additional parameter errors omitted')
        )

    async def _record_validated_requirements(
        self,
        pipeline: Dict[str, Any],
        identity: Tuple[str, str],
        *,
        key: str = '',
        served_org: str = '',
        errors: Sequence[Any] = (),
        pipeline_error: bool = False,
        written: Optional[Dict[str, Any]] = None,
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
            pipeline: The pipeline as submitted.
            identity: ``(user id, org id)`` of the session the validation
                began for (:func:`_session_identity`).
            key: The app pipe's key; '' for a pipeline the call sent (its dev key).
            served_org: The org that publishes the app pipe (``AppPipeRef.org_id``):
                another org's public app is recomputed from what ITS publisher
                serves, as a run of it is; '' for the caller's own.
            errors: Structural/schema/config validation errors collected before
                credential checks; ignored for ``app:`` keys (whose rows come
                from served versions) and used for ``dev:`` keys to skip
                recording invalid pipelines or errored nodes.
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
            nodes = pipeline_requirements(pipeline)
            if not key and (pipeline_error or errors):
                if pipeline_error:
                    return
                component_ids = {
                    c.get('id')
                    for c in (pipeline.get('components') or ())
                    if isinstance(c, Mapping) and isinstance(c.get('id'), str)
                }
                errored_ids: Set[str] = set()
                truncated = False
                for error in errors:
                    if self._is_omission_notice(error):
                        truncated = True
                        continue
                    node_id = error.get('id') if isinstance(error, Mapping) else None
                    if (
                        not isinstance(node_id, str)
                        or not node_id
                        or (node_id == 'pipeline' and 'pipeline' not in component_ids)
                    ):
                        # Pipeline-level structural/schema error: do not persist dev requirements
                        return
                    errored_ids.add(node_id)
                if truncated:
                    # Diagnostic truncation in component scans stops before root-level fields;
                    # recheck root fields directly so hidden pipeline-level errors still block recording.
                    root_only = {k: v for k, v in pipeline.items() if k != 'components'}
                    written_root = {
                        k: v for k, v in (written if written is not None else pipeline).items() if k != 'components'
                    }
                    if engine_env_macro_errors(root_only) or non_finite_number_errors(written_root):
                        return
                    if nodes:
                        # Validate each remaining candidate independently so diagnostic caps cannot
                        # omit an invalid candidate while valid credentialed nodes still record.
                        candidate_ids = {
                            node.get('node_id') for node in nodes if node.get('node_id') not in errored_ids
                        }
                        for comp in pipeline.get('components') or ():
                            if not isinstance(comp, Mapping):
                                continue
                            comp_id = comp.get('id')
                            if not isinstance(comp_id, str) or comp_id not in candidate_ids:
                                continue
                            single_pipe = {'schema': pipeline.get('schema', 2), 'components': [comp]}
                            if (
                                component_problems([comp], structural=False)
                                or engine_env_macro_errors(single_pipe)
                                or non_finite_number_errors(single_pipe)
                            ):
                                errored_ids.add(comp_id)
                if errored_ids:
                    nodes = [node for node in nodes if node.get('node_id') not in errored_ids]
                    # Every credentialed node failed validation (or none were valid): avoid writing empty/ghost rows
                    if not nodes:
                        return
            await record_requirements(
                org_id,
                key or pipeline_key_for(project_id),
                nodes,
                user_id,
                served_org=served_org if key else '',
            )
        except Exception as e:
            self.debug_message(f'The requirements of a validated pipeline were not recorded: {type(e).__name__}')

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
                    - provider (str): Component provider, e.g. 'rocketride.llm_openai'.
                    - config (Dict[str, Any], optional): The component's config block.

        Returns:
            Dict[str, Any]: DAP response whose body carries:
                - provider (str): The provider that was resolved.
                - resolved (Dict[str, Any]): What the node receives, by short key.
                - paths (Dict[str, str]): Each resolved key's dotted schema path,
                  which is where the value is stored in the config tree.
                - params (List[Dict[str, Any]]): The node's ``params`` descriptors.
                - paramKeys (List[str]): Resolved keys that are per-call parameters.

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

            # The node as the rail serves it to the caller (the engine answers for one it has itself)
            node_store.use(await node_store.resolve(self._account_info, {'components': [{'provider': provider}]}))
            view = resolve_node_config(provider, config)

            # The view plus the schema facts an author cannot read off the values:
            # where each key lives in the stored tree, and which keys a caller can
            # set per call.
            body = {
                'provider': provider,
                'resolved': view.to_dict(),
                'paths': {key: view.path_of(key) for key in view},
                'params': view.params,
                'paramKeys': sorted(view.param_keys),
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
            # The credential's own scope: task.monitor, or task.data for the
            # caller's own runs alone
            monitor = self._monitor_credential()

            current_time = time.time()

            # Snapshot the caller-visible server state (permission scoping)
            task_controls, conn_items = self._scoped_state(own_only=not monitor)

            # Materialize the connection and task row lists via the shared builders
            # Snapshot each control's status view once so neither builder re-projects it
            status_by_control = self._snapshot_control_statuses(task_controls)
            connections = self._build_connection_rows(
                task_controls, conn_items, current_time, status_by_control=status_by_control
            )
            tasks = self._build_task_rows(task_controls, current_time, status_by_control=status_by_control)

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
            # The credential's own scope (same gate as the dashboard snapshot)
            monitor = self._monitor_credential()

            # Extract the list-convention arguments
            args = request.get('arguments', {}) or {}
            current_time = time.time()

            # Snapshot the caller-visible server state (permission scoping)
            task_controls, conn_items = self._scoped_state(own_only=not monitor)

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
        limited to those the caller sees (``run_view``: own, the team view's,
        an org admin's).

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
            # The credential's own scope (same gate as the dashboard snapshot)
            monitor = self._monitor_credential()

            # Extract the list-convention arguments
            args = request.get('arguments', {}) or {}
            current_time = time.time()

            # Snapshot the caller-visible server state (permission scoping)
            task_controls, _conn_items = self._scoped_state(own_only=not monitor)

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

    def _monitor_credential(self) -> bool:
        """
        The credential's own scope for the dashboard and the lists, beside ``run_view``.

        ``verify_permission`` is the union over the person's teams, so it
        never decides which runs are seen, only what the key may carry: with
        ``task.monitor`` every run the person sees, with ``task.data`` alone
        only their own runs (a data key that opened its own run still sees
        it, as live delivery does).

        Returns:
            bool: True for ``task.monitor``; False for ``task.data`` alone.

        Raises:
            PermissionError: The credential holds neither.
        """
        try:
            self.verify_permission('task.monitor')
            return True
        except PermissionError:
            self.verify_permission('task.data')
            return False

    def _scoped_state(self, own_only: bool = False) -> Tuple[List[Any], List[Tuple[int, Any]]]:
        """
        Snapshot the server state visible to the calling account.

        Applies the shared caller scoping used by on_rrext_dashboard and the
        rrext_list_* commands: the tasks the caller sees (``run_view``: own,
        the team view's, an org admin's) and connections owned by the
        caller's userId.

        Args:
            own_only: Only the caller's own runs (a credential holding
                ``task.data`` and not ``task.monitor``, ``_monitor_credential``).

        Returns:
            Tuple[List[Any], List[Tuple[int, Any]]]:
                (task controls, [(connection id, connection), ...]).
        """
        server = self._server
        caller_user_id = self._account_info.userId

        # Snapshot the tasks the caller sees, by THE one rule (run_view): their
        # own runs, the runs of a team they hold the team view of, and as an
        # org admin every run of the org; a key with an endpoints scope sees
        # only the runs inside it
        endpoints = getattr(self._account_info, 'endpoints', None)
        task_controls = [
            c
            for c in server._task_control.values()
            if (view := run_view(self._account_info, c)) is not None
            and (not own_only or view == RUN_VIEW_OWN)
            and in_endpoint_scope(endpoints, c.address)
        ]
        # Connections are user-scoped, so filter by userId
        conn_items = [
            (cid, conn)
            for cid, conn in server._connections.items()
            if hasattr(conn, '_account_info') and conn._account_info and conn._account_info.userId == caller_user_id
        ]

        return task_controls, conn_items

    def _snapshot_control_statuses(self, task_controls: List[Any]) -> Dict[int, Dict[str, Any]]:
        """Read status_view() once per control so shared builders do not re-project."""
        statuses: Dict[int, Dict[str, Any]] = {}
        for control in task_controls:
            try:
                statuses[id(control)] = control.status_view()
            except Exception as e:
                self.debug_message(f'Error reading task status for "{control.id}": {e}')
        return statuses

    def _build_connection_rows(
        self,
        task_controls: List[Any],
        conn_items: List[Tuple[int, Any]],
        current_time: float,
        status_by_control: Optional[Dict[int, Dict[str, Any]]] = None,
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
            status_by_control (Optional[Dict[int, Dict[str, Any]]]): Pre-snapshotted
                status_view() map keyed by id(control) to avoid redundant projections.

        Returns:
            List[Dict[str, Any]]: One wire row per connection.
        """
        if not conn_items:
            return []

        # Pre-index each connection's monitor subscriptions once in O(C * M) so
        # matching each control is O(1 + matches) instead of scanning every
        # connection's monitors per control (O(N * C * M)).
        # A pipe-scoped key matches by ADDRESS EQUALITY of its prefix
        # (everything before the last dot), never by startswith.
        wildcard_cids: List[int] = []
        project_wildcard_cids: Dict[str, List[int]] = {}
        project_match_cids: Dict[str, List[int]] = {}
        for cid, conn in conn_items:
            monitors = getattr(conn, '_monitors', None)
            if not monitors:
                continue
            if '*' in monitors:
                wildcard_cids.append(cid)
                continue
            seen_project: set[str] = set()
            for k in monitors:
                if k.endswith('.*'):
                    project_wildcard_cids.setdefault(k, []).append(cid)
                if k not in seen_project:
                    seen_project.add(k)
                    project_match_cids.setdefault(k, []).append(cid)
                prefix = k.rsplit('.', 1)[0]
                if prefix not in seen_project:
                    seen_project.add(prefix)
                    project_match_cids.setdefault(prefix, []).append(cid)

        # Single pass over task controls to build both attached-task lists and
        # project/source display name maps, reading status_view() at most once.
        conn_tasks: Dict[int, List[str]] = {}
        project_names: Dict[str, str] = {}
        source_names: Dict[str, str] = {}
        for control in task_controls:
            if control.task is None:
                continue
            if status_by_control is not None:
                status = status_by_control.get(id(control))
                if status is None:
                    continue
            else:
                try:
                    status = control.status_view()
                except Exception as e:
                    # Control torn down between snapshot and row build — skip it, the
                    # same defensive stance _build_task_rows takes, so one dead task
                    # never fails the whole connections/dashboard response.
                    self.debug_message(f'Error reading task status for connection map "{control.id}": {e}')
                    continue
            task_name = status.get('name') or control.source
            name_parts = task_name.split('.', 1)
            project_names.setdefault(control.project_id, name_parts[0])
            source_names.setdefault(
                f'{control.project_id}.{control.source}', name_parts[-1] if len(name_parts) > 1 else control.source
            )
            # Monitor keys are owner-scoped — build from the control's owner
            # (once per control; they do not vary per connection).
            project_key = owner_key(
                control.run_kind, control.owner_id, control.project_id, control.source, control.pinned_version
            )
            project_wildcard_key = owner_wildcard_key(control.run_kind, control.owner_id, control.project_id)
            for cid in wildcard_cids:
                conn_tasks.setdefault(cid, []).append(task_name)
            matched_pk = project_match_cids.get(project_key)
            matched_wk = project_wildcard_cids.get(project_wildcard_key)
            if matched_pk and matched_wk:
                seen_cids: set[int] = set()
                for cid in matched_pk:
                    seen_cids.add(cid)
                    conn_tasks.setdefault(cid, []).append(task_name)
                for cid in matched_wk:
                    if cid not in seen_cids:
                        conn_tasks.setdefault(cid, []).append(task_name)
            elif matched_pk:
                for cid in matched_pk:
                    conn_tasks.setdefault(cid, []).append(task_name)
            elif matched_wk:
                for cid in matched_wk:
                    conn_tasks.setdefault(cid, []).append(task_name)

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
        status_by_control: Optional[Dict[int, Dict[str, Any]]] = None,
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
            status_by_control (Optional[Dict[int, Dict[str, Any]]]): Pre-snapshotted
                status_view() map keyed by id(control) to avoid redundant projections.

        Returns:
            List[Dict[str, Any]]: One wire row per readable task control.
        """
        # Build tasks list
        tasks = []
        for control in task_controls:
            try:
                # The control's own view: on a shared engine its own counts,
                # its own name and no engine totals (plan 7.5)
                if status_by_control is not None:
                    task_status = status_by_control.get(id(control))
                    if task_status is None:
                        continue
                else:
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
                        # The requests not answered yet (this control's own on a shared engine)
                        'requestsInFlight': task_status.get('requestsInFlight', 0),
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
