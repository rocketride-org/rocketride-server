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
TaskCommands: DAP Command Handler for Task Management.

This module implements a Debug Adapter Protocol (DAP) command handler that manages
the lifecycle of computational tasks within a distributed debugging/execution system.
It serves as the command interface layer that processes DAP messages to control
task execution, debugging sessions, and resource management.

Primary Responsibilities:
--------------------------
1. Handles DAP protocol commands for task lifecycle management (execute,
   terminate, restart)
2. Coordinates with a TaskServer to orchestrate backend task engines
3. Resolves the run team and its owning org before any task is started
4. Maintains DAP-compliant communication with clients

Architecture:
-------------
- Inherits from DAPConn to leverage DAP protocol handling
- Works in conjunction with TaskServer for actual task management
- One entry point starts a task: 'execute' (the SDK path, which REST
  ``POST /task`` and MCP reach through the SDK). The DAP 'launch' command and
  REST ``PUT /task`` that reached it are gone; a 'launch' is refused as an
  unsupported command (``TaskConn.on_command``)

Usage Context:
--------------
This is designed for integration with FastAPI applications and serves as the
command processing layer in a task execution and debugging infrastructure.
The actual task execution and management is delegated to the TaskServer.
"""

from typing import TYPE_CHECKING, Dict, Any
from ai.common.dap import DAPConn, TransportBase
from ai.account.app_deploy import _developer_id_of, namespace_of
from ai.account.audience import deploy_scope_of, parse_audience
from ai.account.base import AccountBase
from ai.account.roots import KIND_ME, KIND_ORG, KIND_PUBLIC, KIND_TEAM, format_root
from ai.modules.task.address import (
    TEAM_OPTION_RETIRED_START,
    TEAM_OPTION_RETIRED_TOKEN,
    build_address,
    refuse_team_option,
    validate_pipe_name,
)
from ai.account.models import home_team, resolve_run_permissions, run_view
from ai.account.node_deploy import begin_rail_reads, end_rail_reads
from ai.constants import CONST_TEARDOWN_WAIT_TIMEOUT
from ..address import in_endpoint_scope, validate_app_id
from .. import node_store
from .cmd_monitor import MonitorCommands
from ..app_pipe import APP_ARGUMENT, resolve_app_pipe, with_loaded_pipeline
from ..task_origin import require_restart_origin, run_origin
from ..engine_key import key_owner
from ..pipeline import is_format_marker
from ..task_control import RESOLVE_ATTACH, is_control_id
from ..types import NotAControlId, TaskError, require_session

# Only import for type checking to avoid circular import errors
if TYPE_CHECKING:
    from ..task_server import TaskServer

# Shown when a development run (execute) comes from an account with
# no development team: the run would have no team to bill to. Says where the
# team is chosen in a way that fits both layouts: the IDE's Settings > Account >
# Profile page has a "Your development team" dropdown, the cloud shell's Account >
# Profile page has a "Set as development team" button on each team. The exact
# paths and the SDK alternative are in the troubleshooting error table.
_NO_DEV_TEAM_MESSAGE = 'No development team selected. Open Account > Profile and choose your development team.'


class TaskCommands(DAPConn):
    """
    DAP command handler for task lifecycle management and debugging control.

    This class processes Debug Adapter Protocol commands to manage computational
    tasks, handle debugging sessions, and coordinate with backend task engines.
    It acts as the protocol-aware interface layer between DAP clients and the
    underlying task execution system.

    Key Features:
    - DAP-compliant command processing and response handling
    - Task lifecycle management (execute, attach, terminate)
    - Debugging session control (pause, continue, breakpoints)
    - Multi-client task attachment support
    - Error handling and diagnostic messaging

    Attributes:
        _server: Reference to the TaskServer managing actual task instances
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
        Initialize a new TaskCommands instance.

        Sets up the DAP command handler with a connection to the task management
        server and establishes the communication transport layer.

        Args:
            connection_id (int): Unique identifier for this DAP connection session
            server (TaskServer): The server instance that manages task creation,
                                execution, and resource cleanup
            transport (TransportBase): Communication transport layer for DAP messages
            **kwargs: Additional arguments passed to parent DAPConn constructor
        """
        pass

    async def on_execute(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'execute' command to start a task without debugging.

        Designed for non-interactive task execution. The task runs to
        completion without debugger attachment, making it suitable for batch
        processing or automated execution scenarios.

        Args:
            request (Dict[str, Any]): Execute request containing:
                - arguments: Task configuration including apikey for authentication.
                  ``appId`` (optional) names the app the spec is run for:
                  attribution only. Its grammar is checked, the run is
                  stamped with it (its usage rows carry ``app_id``) and
                  runs in the app's developer namespace instead of the
                  caller's. The caller pays exactly as without it.
                  ``app`` (``{appId, pipe, version}``, in place of
                  ``pipeline``) runs the app's OWN pipe by reference
                  (R252, ``app_pipe.resolve_app_pipe``): the server loads
                  it from that version, which must be one it serves the
                  caller, and the control is marked as the app's
                  (index key ``...@<appId>#ref.<version>``). No ``pipeline``,
                  ``token`` or ``appId`` beside it. ``sentFrom`` (optional)
                  names the app whose client sent the run: the control keeps
                  it with the app's publisher (``task_origin.run_origin``),
                  for consent. An ``env`` an older
                  client still sends is applied to nothing and refuses
                  nothing: the reply lists it in ``ignored``
                  (``TaskServer.start_task``)

        Returns:
            Dict[str, Any]: Execute response with the task address and initialization event; for the caller's
            own control, ``credentials`` names the connection each credentialed node of the run resolved
            (``{node id: {id, name, level}}``, ``TaskServer.start_task``)

        Raises:
            TaskError: TASK_INVALID_ARGUMENT (``field='appId'`` or
                ``'sentFrom'``) for an ``appId`` or ``sentFrom`` that is not
                an app's registry name, and for the
                by-reference refusals ``resolve_app_pipe`` names;
                (``field='team'``) for the retired ``team`` option
            PermissionError: ``app`` names a version the caller is not served;
                ``SessionChanged`` when the session was replaced before the
                run started (while the org was resolved or the app's pipe
                loaded)
            Exception: If task creation or execution startup fails
        """
        # One start asks the rail for its nodes more than once (its plans check here, then its spec):
        # within this request each node's rows are read once
        rail_reads = begin_rail_reads()
        try:
            args = request.get('arguments') or {}
            # The retired team option names no team here: ignored, the run would start on the caller's own rung
            refuse_team_option(args, TEAM_OPTION_RETIRED_START)

            # ONE snapshot of the session for the whole handler, with no await
            # before it: a second `auth` on this connection replaces
            # _account_info and bumps _session_epoch (TaskConn._end_session),
            # so every identity below (team, org, user, owner) is this one
            # session's, and a run refuses before it starts if the session
            # was replaced while it was prepared (R314)
            info = self._account_info
            epoch = getattr(self, '_session_epoch', 0)

            # A deployment run's row of the rung table (plan 8.3) rides ONLY
            # the trusted in-process dispatch (start_server_task_as_team sets
            # it on its connection), never DAP arguments, so a remote client
            # can neither spoof a deploy run nor pick the team, org or user it
            # is billed under or whose team layer it runs with
            trusted = getattr(self, '_trusted_attribution', None)

            # Defense in depth: an internal caller that re-dispatches to on_execute without
            # going through TaskConn.on_receive still cannot run execute for a scoped key.
            if trusted is None and getattr(info, 'endpoints', None) is not None:
                raise PermissionError('Command not permitted for an API key with an endpoints scope')

            # A deployment run never names an app's pipe (R252): its artifact is the pipe
            by_reference = None
            if trusted is not None and args.get(APP_ARGUMENT) is not None:
                raise ValueError("A deployment run never names an app's pipe")

            # Verify required pipeline plans. The check reads the pipeline
            # object's keys, so anything else (missing, or a .pipe path or list
            # sent as `pipeline`) is left to start_task, whose guard says what
            # to pass instead of failing here with an AttributeError.
            pipeline = args.get('pipeline')
            if isinstance(pipeline, dict):
                # Check that the pipeline's required plan is available for this account: each node's plans are
                # read from its definition, as the rail serves it to the caller (a node it is not served is
                # refused by the start, by name). Skip store resolution for unmarked pipes that start_task
                # will immediately refuse on their format marker.
                if is_format_marker(pipeline.get('schema')):
                    node_store.use(await node_store.resolve(info, pipeline, strict=False))
                self.verify_plans(info, pipeline)

            if trusted is not None:
                # The dispatch computed the whole row: owner, payer, ledger
                # user and team, team layer, caller; and the deployment the
                # run serves, which makes it a publication's run (a run with
                # none is a pipeline the caller sent, never the dispatch's)
                deployment = getattr(self, '_trusted_deployment', None)
                if deployment is None:
                    raise ValueError("A publication's run names the deployment it serves")
                response = await self._server.start_task(
                    request,
                    self,
                    wait_for_running=True,
                    client_id=trusted.user_id,
                    user_id=trusted.user_id,
                    team_id=trusted.team_id,
                    org_id=trusted.org_id,
                    developer_id=_developer_id_of(self) or '',
                    owner_kind=trusted.owner_kind,
                    trigger=getattr(self, '_trusted_trigger', '') or '',
                    deployment=deployment,
                    deployment_epoch=getattr(self, '_trusted_deployment_epoch', None),
                    rung=trusted.rung,
                    version=getattr(self, '_trusted_version', None),
                    pinned=bool(getattr(self, '_trusted_pinned', False)),
                    caller_id=trusted.caller_id,
                    env_team=trusted.env_team,
                    owner_account=getattr(self, '_trusted_caller_account', None),
                    # The store listing of that version (plan 8.4)
                    listing=getattr(self, '_trusted_listing', None),
                )
                return self.build_response(request, body=response)

            # A pipeline the caller sent runs on @me, theirs: the ledger team
            # is the session's HOME team (the first of its team order,
            # pre-resolved as devTeam; a scoped key's frozen team). A
            # client-supplied teamId is IGNORED, never honored — the caller
            # must not be able to pick the team a run is
            # billed/authorized/secret-resolved under (same doctrine as the
            # org IDOR fixes). Billing must never guess: no team = no run.
            team_id = info.devTeam
            if not team_id:
                raise PermissionError(_NO_DEV_TEAM_MESSAGE)
            # The session org's developer id, read with the snapshot (no await between)
            developer_id = _developer_id_of(self) or ''

            # Verify task.control on the run team BEFORE anything is resolved
            # for the run on that team (its nodes' connections).
            self.verify_team_permission(team_id, 'task.control')

            # Resolve the org that owns the TARGET team: members via their
            # own org, sys.admin/internal via the account backend — the task
            # file must never carry an empty
            # orgId as trusted identity, and the run's org must be the
            # TARGET team's real org.
            org_id = await self.resolve_org_for_team(team_id)

            # An app's own pipe, named by reference (R252): the server loads
            # it from a version it serves the caller, and the call runs it as
            # if it had sent it, except that the mark of what was loaded
            # rides the trusted side alone (start_task's by_reference). Its
            # plans are verified as a sent pipeline's are, above
            if args.get(APP_ARGUMENT) is not None:
                pipeline, by_reference = await resolve_app_pipe(self, args)
                # The load awaited the registry and the store: a session
                # replaced meanwhile would start the run with this session's
                # team and org beside the next one's credential, and the
                # pipe was entitled to this one. Refused, nothing started
                require_session(self, epoch, "The session changed while the app's pipe was loaded: run it again")
                request = with_loaded_pipeline(request, pipeline)
                args = request['arguments']
                if is_format_marker(pipeline.get('schema')):
                    node_store.use(await node_store.resolve(info, pipeline, strict=False))
                require_session(self, epoch, "The session changed while the app's pipe was loaded: run it again")
                self.verify_plans(info, pipeline)

            # Where the run was sent from: the app whose client sent it, or the app pipe the server loaded, with its
            # publisher from the server's own record (task_origin.run_origin). The appId below is never read for it
            sent_from = await run_origin(
                args, by_reference=by_reference, own_developer_id=developer_id, own_org_id=org_id
            )

            # The app the spec is run for, when the call names one:
            # attribution only. Nothing is checked but its grammar: the
            # caller (user, team, org) pays exactly as without it, so naming
            # an app grants nothing. The run lives in the APP's namespace, so
            # a user whose org has claimed no developer id can run a store
            # app's pipeline; who earns from its usage is the account side's
            # decision from app_id
            app_id = ''
            if args.get('appId') is not None:
                app_id = validate_app_id(args.get('appId'))
                developer_id = namespace_of(app_id)
            # A by-reference run is its pipe's app's, in that app's namespace
            if by_reference is not None:
                app_id = by_reference.app_id
                developer_id = namespace_of(app_id)

            # The org lookup (a team outside the session's own list awaits the
            # account backend) and an app pipe's load are behind: a session
            # replaced meanwhile would start a run with this session's team,
            # org and owner on a connection, and beside a credential, that are
            # the next one's (R314). Refused, nothing started
            require_session(self, epoch, 'The session changed while the run was prepared: run it again')

            # Start the task without debugger attachment. The address namespace
            # is the session org's developer id, or the app's for a run
            # started for one; start_task refuses a run without one.
            response = await self._server.start_task(
                request,
                self,
                wait_for_running=True,
                client_id=info.userId,
                user_id=info.userId,
                team_id=team_id,
                org_id=org_id,
                developer_id=developer_id,
                env_team=home_team(info) or team_id,
                owner_account=info,
                app_id=app_id,
                by_reference=by_reference,
                sent_from=sent_from,
            )

            # The start awaited (the wait for running can take seconds): the
            # run is the snapshot session's, and a session that replaced it
            # meanwhile never receives its control id and address (R314)
            require_session(self, epoch, "The session changed while the run started: it is the previous session's")

            # Confirm successful task execution startup
            return self.build_response(request, body=response)

        except Exception as e:
            # Log execution failure and re-raise
            self.debug_message(f'Failed to execute task: {str(e)}')
            raise

        finally:
            end_rail_reads(rail_reads)

    async def on_terminate(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'terminate' command to stop task execution and cleanup.

        Forcibly terminates the target task and cleans up associated resources.
        This is a graceful shutdown that may not always be called if clients
        disconnect abruptly, so cleanup logic should also be handled in
        disconnect.

        Args:
            request (Dict[str, Any]): Terminate request carrying the control id

        Returns:
            Dict[str, Any]: Acknowledgment of successful termination

        Raises:
            Exception: If task termination or cleanup fails
            RuntimeError: The engine was told to stop but did not finish
                stopping within ``CONST_TEARDOWN_WAIT_TIMEOUT``
        """
        # Bound before the try so the failure log below can reference it even
        # when get_token_slot itself raises — otherwise the UnboundLocalError
        # would replace the real error.
        control_id = '<unresolved>'

        try:
            control_id = self.get_token_slot(request)

            # Preflight endpoints-scoped keys before control lookup so a reduced
            # endpoint key cannot probe control ids. Unscoped credentials rely on
            # get_control -> _verify_control, which keeps an owner able to stop
            # their own user-owned run even after switching to an org without
            # task.control (control_by_id still hides unknown vs foreign ids).
            if getattr(self._account_info, 'endpoints', None) is not None:
                self.verify_permission('task.control')

            # The control by its id, re-checked against the caller with task.control.
            # When a connection-revocation stop left the engine running, let an authorized
            # caller retry terminate while keeping data and restart calls refused.
            try:
                control = self.get_control(request, 'task.control')
            except TaskError as exc:
                from ..task_server import CONST_CONNECTION_REVOKED_REASON

                if (
                    exc.code == TaskError.ENGINE_UNAVAILABLE
                    and exc.reason == CONST_CONNECTION_REVOKED_REASON
                    and hasattr(self._server, 'control_by_id')
                ):
                    control = self._server.control_by_id(
                        control_id, self._account_info, 'task.control', allow_connection_revoked=True
                    )
                else:
                    raise

            # Log the termination request
            self.debug_message('Terminating task and cleaning up resources')

            # Stop the task and perform resource cleanup. A stop whose engine did
            # not finish stopping in time is not reported as a success
            if not await self._server.stop_task(control.key):
                raise RuntimeError(
                    f'Task "{control.id}" was told to stop, but its engine did not finish stopping within '
                    f'{CONST_TEARDOWN_WAIT_TIMEOUT:g}s; it is removed once it has'
                )

            # Acknowledge successful termination
            return self.build_response(request)

        except Exception as e:
            # Log termination failure with task context
            self.debug_message(f'Failed to terminate task "{control_id}": {str(e)}')
            raise

    async def on_rrext_release_task(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Release this connection's attachment to its caller's sent-pipeline control without stopping other callers."""
        control = self.get_control(request, 'task.control')
        args = request.get('arguments') or {}
        created = args.get('created') is True
        terminated = await self._server.release_task_attachment(
            control, self._server._conn_id_of(self), created=created
        )
        return self.build_response(request, body={'terminated': terminated})

    async def on_restart(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'restart' command: put a new pipeline on a running control in place.

        The control keeps its id: the reply's ``token`` is the id the request
        named. Nothing is started and nothing is waited for: when the new
        spec needs another engine, the control's next request starts or
        joins it (``TaskServer.restart_task``).

        Args:
            request (Dict[str, Any]): Restart request whose arguments carry
                the control id in ``token``, the ``pipeline`` and optionally
                ``ttl``, ``pipelineTraceLevel`` and ``sentFrom`` (the app
                the new pipeline was sent from); an ``env`` is applied to
                nothing

        Returns:
            Dict[str, Any]: The control's identity stamps

        Raises:
            TaskError: TASK_INVALID_ARGUMENT (``field='sentFrom'``) when the
                run was sent from another app, or from none
                (``task_origin.require_restart_origin``)
            Exception: If the restart is refused
        """
        try:
            # Authorize against the TASK'S team, not the dev team: get_control
            # finds the control by its id and requires task.control on that
            # run (sys.admin bypasses). A dev-team check alone let any
            # task.control holder restart other teams' tasks.
            try:
                control = self.get_control(request, 'task.control')
            except NotAControlId as exc:
                if not is_control_id(self.get_token_slot(request)):
                    raise TaskError(
                        TaskError.INVALID_ARGUMENT,
                        'restart() requires the control id (=control/<32 hex>) in token: '
                        'read it with get_task_token(project_id, source) / getTaskToken({ projectId, source }) '
                        'or reuse the token returned by use()',
                        field='token',
                    ) from exc
                raise

            # A run takes a new pipeline only from where it was sent from: an app's from that app
            require_restart_origin(control, request.get('arguments') or {})

            # A restart resolves the run's node connections on the team again,
            # so re-check access to the team as on_execute does: get_control
            # gives a run's owner access without asking whether they are still
            # on the team.
            self.verify_team_permission(control.teamId, 'task.control')

            # The new spec goes on the control in place; nothing is started
            response = await self._server.restart_task(request, self)

            # The control's identity, its id unchanged
            return self.build_response(request, body=response)

        except Exception as e:
            # Log execution failure and restart
            self.debug_message(f'Failed to restart task: {str(e)}')
            raise

    async def on_rrext_get_task_status(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_get_task_status' command to retrieve the current status of a task.

        Retrieves and returns the current status information for the specified task,
        including execution state, progress metrics, errors, and other diagnostic data.
        This is a read-only operation that does not affect the running task.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - token (str): The control id to query status for

        Returns:
            Dict[str, Any]: DAP response with task status in body:
                - controlId (str): The control's id; address (str): its address
                - name (str): Task name
                - state (int): Current execution state
                - status (str): Human-readable status description
                - startTime (float): Task start timestamp
                - endTime (float, optional): Task completion timestamp
                - completed (bool): Whether task has finished
                - totalCount (int): Total items to process
                - completedCount (int): Items completed
                - failedCount (int): Items that failed
                - errors (List[str]): Error messages
                - warnings (List[str]): Warning messages
                - metrics (Dict): Performance and operational metrics

        Raises:
            Exception: If task retrieval fails or status cannot be obtained
        """
        try:
            # Resolve the caller's control; the credential keeps to its own scope, its owner's own run included
            control = self.get_control(request, 'task.monitor')
            if not MonitorCommands._credential_admits(self, run_view(self._account_info, control)):
                raise PermissionError("Permission 'task.monitor' denied for this task")

            # The engine's status projected to THIS control (plan 7.5): the
            # engine's availability always, and on a shared engine the
            # control's own counts in place of the engine-wide ones; a control
            # a restart moved to another engine reads stopped until its next
            # request
            response = control.status_view()

            # The engine behind the control: 'running', 'starting' (in the
            # start gate or not yet confirmed running) or 'stopped' (a dormant
            # control reads 'stopped' until its next request starts it); the
            # same value as engine.availability, kept for the task-list shape
            response['engineState'] = control.engine_state

            # The control the body describes: its handle and its address
            response['controlId'] = control.control_id
            response['address'] = control.address

            # Return successful response with status data
            return self.build_response(request, body=response)

        except Exception as e:
            # Log status retrieval failure with context
            self.debug_message(f'Failed to get status from task: {str(e)}')

            # Re-raise to let DAP error handling create proper error response
            raise

    async def on_rrext_engine_stop(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_engine_stop': stop an engine outright, whoever holds it.

        The operator's stop (plan 7.2), and the OWNER's (plan 7.1: the verb
        that frees a GPU). ``sys.admin`` and ``internal`` may stop any engine;
        anyone else may stop an engine whose key carries their owner id (an
        isolated run's engine, or a self-driven shape that serves one owner): their
        own user id, or a team they hold ``task.control`` on. A shared engine
        (a bare key) is nobody's: only an operator stops it, since it serves
        other callers. The engine stops regardless of holds, and every
        holder's control is told ``TASK_ENGINE_UNAVAILABLE`` on its next
        request.

        Args:
            request (Dict[str, Any]): DAP request whose arguments carry
                ``engineKey`` and an optional ``reason``.

        Returns:
            Dict[str, Any]: Acknowledgment.

        Raises:
            PermissionError: The caller is neither an operator nor the owner
                the key names.
            ValueError: ``engineKey`` is missing.
            TaskError: No engine has that key.
        """
        try:
            # Step 1: the engine key
            if not self._account_info:
                raise PermissionError('Not authenticated')
            args = request.get('arguments') or {}
            engine_key = args.get('engineKey')
            if not engine_key or not isinstance(engine_key, str):
                raise ValueError('engineKey is required')

            # Step 2: an operator, or the owner the key names. A key without
            # an owner (a shared engine) is an operator's only
            sys_perms = self._account_info.sysPermissions or []
            if 'sys.admin' not in sys_perms and 'internal' not in sys_perms:
                owner = key_owner(engine_key)
                if not owner:
                    raise PermissionError('Stopping a shared engine requires sys.admin')
                if owner != self._account_info.userId:
                    self.verify_team_permission(owner, 'task.control')

            # Step 3: stop it; its holders learn on their next request
            await self._server.stop_engine(engine_key, str(args.get('reason') or 'ops'))
            return self.build_response(request)

        except Exception as e:
            self.debug_message(f'Failed to stop engine: {str(e)}')
            raise

    def _reads_source(self, control) -> bool:
        """
        Whether this caller may read ``control``'s pipeline source (R176).

        A control's own spec (a pipeline the caller sent, ``deployment`` None)
        is its caller's to read. A control that serves through a publication runs the
        publisher's pipeline, and its source is the publisher organization's
        alone: a caller of another organization's ``@public`` agent monitors
        its run without reading what the agent is made of.

        Args:
            control: The control (``TaskControl``) the caller may monitor.

        Seeing a run (``run_view``) is not reading its source: the caller of a
        team or org run sees its events and status, and reads its pipeline
        only when they hold ``task.monitor`` on the run itself, and the key
        they connect with holds it too, its owner's own run included.

        Returns:
            True for the caller's own spec, or a publication of the caller's own organization, on a run they monitor.
        """
        if 'task.monitor' not in resolve_run_permissions(self._account_info, control):
            return False
        try:
            self.verify_permission('task.monitor')
        except PermissionError:
            return False
        if control.deployment is None:
            return True
        return control.deployment.org_id == AccountBase._org_id_of(getattr(self, '_account_info', None))

    async def on_rrext_get_pipeline(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_get_pipeline' command to retrieve the unresolved pipeline for a task.

        Returns the original pipeline dict as stored on the task, as written: nothing
        in it was filled from an environment.

        A control that serves through a publication runs its publisher's
        pipeline: its source goes only to the publisher's organization
        (``_reads_source``). A caller of another organization's agent may
        monitor its own run of it, never read the pipeline behind it.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - token (str): The control id to query

        Returns:
            Dict[str, Any]: DAP response with pipeline in body:
                - pipeline (Dict): The unresolved pipeline configuration

        Raises:
            Exception: If the task cannot be found or the caller lacks task.monitor permission
            PermissionError: The control runs another organization's published pipeline
        """
        try:
            # Step 1: locate the control — verifies task.monitor permission.
            control = self.get_control(request, 'task.monitor')

            # Step 2: seeing a run is not reading its source: the caller of a team or org run who holds no
            # task.monitor on it watches its events and status, never its pipeline
            if 'task.monitor' not in resolve_run_permissions(self._account_info, control):
                raise PermissionError(f"Permission 'task.monitor' denied for the pipeline of {control.address!r}")
            # And the key keeps to its own scope, its owner's own run included
            self.verify_permission('task.monitor')

            # Step 3: a published pipeline's source is its publisher's (R176)
            if not self._reads_source(control):
                raise PermissionError(
                    f'The pipeline of {control.address!r} is published by another organization: '
                    'only its publisher reads its source'
                )

            # Step 4: return the spec THIS control submitted, as written. The
            # engine may hold a spec of
            # another control with the same content key.
            return self.build_response(request, body={'pipeline': control.pipeline})

        except Exception as e:
            self.debug_message(f'Failed to get pipeline from task: {str(e)}')
            raise

    async def on_rrext_get_token(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_status' command to retrieve the current status of a task.

        Retrieves and returns the current status information for the specified task,
        including execution state, progress metrics, errors, and other diagnostic data.
        This is a read-only operation that does not affect the running task.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - args (Dict[str, Any]): Additional arguments for the request
                    - projectId (str): The pipe's short id, in the caller's own
                      namespace, or its registry name
                      (``developerId.pipeId``), as a deployment row has it
                    - source (str): The source id
                    - teamId (str, optional): A deployment row's audience
                      passed back unchanged, or a team id: a team's
                      audience (or id) roots the lookup at that team's
                      rung (``=team/<tid>/...``), the caller's own
                      ``=user/<uid>`` at ``@me/...``, an organization's
                      at ``=org/<oid>/...`` and the store's at
                      ``@public/...``; that rung alone is looked at.
                      Absent walks the caller's rungs

        Returns:
            Dict[str, Any]: DAP response with token
                - token (str): The control id of the caller's control
                - address (str): Its address
        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` (``field='team'``) for the
                retired ``team`` option
            ValueError: ``projectId`` or ``source`` is missing, or ``teamId``
                is no audience and no team id, or is another user's space
            PermissionError: the caller has no task right, none on the team
                ``teamId`` names (a text with no ``@`` or ``=`` in front is a
                team id), or it names another organization
            Exception: If task does not exist
        """
        try:
            # Get the arguments
            args = request.get('arguments', {})
            # The retired team option names no team here: ignored, the caller's own run would answer for it
            refuse_team_option(args, TEAM_OPTION_RETIRED_TOKEN)
            project_id = args.get('projectId', None)
            source = args.get('source', None)
            team_id = str(args.get('teamId') or '')
            if not project_id or not source:
                raise ValueError('projectId and source are required')

            # ONE snapshot of the session, with no await before it (R314): the
            # scope, the address and the resolution are this session's, and
            # the token goes back only if the session is still it once the
            # resolver's awaits are behind
            info = self._account_info
            epoch = getattr(self, '_session_epoch', 0)

            # A deployment row's audience passed back unchanged (plan 2.5): a
            # team's run, the caller's own personal one (the @me rung), or one
            # on the org's or the store's rung. Any other text is a team id
            root_kind = root_id = ''
            if team_id.startswith(('@', '=')):
                audience = parse_audience(team_id)
                if audience.kind in (KIND_ORG, KIND_PUBLIC):
                    root_kind, root_id, team_id = audience.kind, audience.id, ''
                else:
                    team_id, _kind = deploy_scope_of(team_id, str(info.userId or ''))
                    root_kind = '' if team_id else KIND_ME

            # The credential's own scope for the requested scope: the named
            # team for a team lookup, the caller's grants otherwise. task.data
            # is enough here: whose control answers is decided below by the
            # resolver, whose task.monitor asks run_view (the caller's own
            # control, an org run's included; a run with no caller only for
            # whoever sees it). The org's and the store's rung ask it too: a
            # credential that carries neither right receives no event of any
            # run (_credential_admits), so it gets no run's id here either
            if team_id:
                try:
                    self.verify_team_permission(team_id, 'task.monitor')
                except PermissionError:
                    self.verify_team_permission(team_id, 'task.data')
            else:
                try:
                    self.verify_permission('task.monitor')
                except PermissionError:
                    self.verify_permission('task.data')

            # ONE resolver (plan 3.2): the address is the pipe's registry name
            # and the source, rooted at the scope the row named; the rungs
            # decide whose control answers, registered controls only, and a
            # key's endpoints scope is enforced inside. A full name carries
            # its publisher's namespace (a run of another publisher's store
            # pipe is under it); a short id is in the caller's own
            if '.' in str(project_id):
                developer_id, pipe_id, _ = validate_pipe_name(project_id, 'projectId')
            else:
                developer_id, pipe_id = _developer_id_of(self), project_id
            if not developer_id:
                raise ValueError('Your organization has no developer id yet; an address cannot be formed')
            address = build_address(developer_id, pipe_id, source)
            if team_id:
                target = format_root(KIND_TEAM, team_id, True, address)
            elif root_kind:
                target = format_root(root_kind, root_id, bool(root_id), address)
            else:
                target = address
            resolution = await self._server.resolve_target(info, target, 'task.monitor', mode=RESOLVE_ATTACH)
            control = resolution.control

            # The control was resolved for the session above: one replaced
            # while the resolver awaited never receives its token
            require_session(self, epoch, 'The session changed while the run was looked up: ask for its token again')

            # Return the control id in the token slot, the address beside it
            return self.build_response(
                request,
                body={'token': control.control_id, 'address': control.address},
            )

        except Exception as e:
            # Log status retrieval failure with context
            self.debug_message(f'Failed to get status from task: {str(e)}')

            # Re-raise to let DAP error handling create proper error response
            raise

    async def on_rrext_get_tasks(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_get_tasks' command to retrieve list of all active tasks.

        Retrieves and returns the current tasks information for the authenticated user.
        This is a read-only operation that does not affect the running tasks.

        Returns:
            Dict[str, Any]: DAP response containing:
                - tasks: List of task descriptors with:
                    - name: Task name
                    - description: Task description
                    - source: Task source
                    - token: The control id; controlId the same; address its address
                    - status: Task status
                    - engineState: 'running', 'starting' or 'stopped'
                      (a dormant control: its engine stopped on its
                      inactivity timer or crashed after it confirmed running)
                    - pipeline: Full pipeline configuration dict; None on a run
                      of another organization's published pipeline, whose
                      source only its publisher reads (``_reads_source``)
        """
        try:
            tasks = []

            # Iterate all tasks the caller sees, by THE one rule (run_view):
            # their own runs (across an org switch: identity, not team, is the
            # key; an org run they call included), the runs of a team they
            # hold the team view of (team.admin or task.monitor on it), and
            # as an org admin every run of the org; a teammate's personal run
            # appears to nobody but its owner and the org's admins.
            # Authorization is PER RUN — a global verify_permission here
            # would evaluate the caller's current dev-team context and hide
            # their own private runs after an org or dev-team switch. A key
            # with an endpoints scope lists only the runs inside it.
            endpoints = getattr(self._account_info, 'endpoints', None)
            for control in self._server._task_control.values():
                view = run_view(self._account_info, control)
                # The credential keeps to its own scope (_credential_admits), its owner's own run included
                if view is None or not MonitorCommands._credential_admits(self, view):
                    continue
                if not in_endpoint_scope(endpoints, control.address):
                    continue

                # Get current status for name and status string
                status = control.status_view()

                # Read name and description from the flat project
                project = control.pipeline or {}
                pipeline_name = project.get('name') if isinstance(project, dict) else None
                pipeline_desc = (
                    project.get('description')
                    if isinstance(project, dict) and isinstance(project.get('description'), str)
                    else None
                )

                # Build the name and description; fall back to source/default if not present.
                name = pipeline_name or control.source
                description = pipeline_desc or 'RocketRide DTC MCP Tool'

                # Include controls whose engine runs or is starting, and
                # dormant controls (their next request starts the engine
                # again). A finished or stopping run is not surfaced.
                engine_state = control.engine_state
                if engine_state != 'stopped' or control.dormant:
                    # Where the run lives, from the one source every list
                    # reads (TaskControl.run_identity), so this row, a task
                    # event and a running-snapshot row never disagree
                    identity = control.run_identity()
                    tasks.append(
                        {
                            'name': name,
                            'description': description,
                            'source': control.source,
                            'token': control.control_id,
                            'controlId': control.control_id,
                            'address': control.address,
                            'status': status.get('status'),
                            # The engine's availability (plan 7.5)
                            'engineState': engine_state,
                            # Owning team — lets clients attribute a task to a
                            # TEAM deployment vs a sent pipeline of the same project.
                            'teamId': control.teamId,
                            # Run classification, read from the control: 'deploy'
                            # for a publication's run, 'dev' for a sent pipeline.
                            # Clients must not infer it from teamId (a sent
                            # pipeline carries an attribution team too).
                            'runKind': control.run_kind,
                            # Trusted owner scope: a personal (@me) deploy's
                            # teamId is only billing attribution — clients
                            # match personal deployments by ownerKind='user'
                            # + ownerId, never by the billing team.
                            'ownerKind': control.owner_kind or 'user',
                            'ownerId': control.owner_id,
                            # The same two facts as the server composes them
                            # (plan 2.5): who owns the run, and the audience
                            # of the publication it serves through ('' for a
                            # sent pipeline). Clients pass them back unchanged.
                            'owner': control.owner,
                            'audience': control.audience,
                            # The rung that serves the run, the registry
                            # version it SERVES (None for a sent pipeline) and
                            # whether the caller pinned that version (a `:N`
                            # call), with ONE meaning here, on every task
                            # event and on a running-snapshot row. A pinned
                            # run's own monitor key and log stream (C.36)
                            # take `version` only where `pinned` is true: an
                            # unpinned run's version names no stream of its
                            # own
                            'rung': identity.get('rung', ''),
                            'version': identity.get('version'),
                            'pinned': bool(identity.get('pinned', False)),
                            # The source only where the caller may read it (R176)
                            'pipeline': control.pipeline if self._reads_source(control) else None,
                        }
                    )

            return self.build_response(request, body={'tasks': tasks})

        except Exception as e:
            # Log and re-raise for standard error handling
            self.debug_message(f'Failed to list tasks: {str(e)}')
            raise
