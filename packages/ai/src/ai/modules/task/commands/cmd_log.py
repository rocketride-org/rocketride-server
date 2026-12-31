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

# =============================================================================
# CMD LOG — DAP router for the rrext_log command
#
# ONE read path over the per-task run-log continuum: EaaS serves every log
# read (live and completed alike) by composing store segments + local spool
# via the stream's control file — clients never touch storage directly.
# Dispatches on ``arguments.subcommand`` (streams / chapters / read / segment /
# delete), the same shape as rrext_store and rrext_deploy. Streams are addressed by the plain
# identity pair (projectId + source) — NEVER by token: tokens are
# credentials and appear nowhere in the log system. The SCOPE IS THE OWNER:
# ``owner`` (the string a task row carries) names the tree the run lives in;
# without it ``teamId`` names a deployment's audience, and absent both the
# caller's own tree, ``runKind`` picking its dev or @me continuum. A pinned
# version's run (``version``) is a stream of its own.
# =============================================================================

import asyncio
import math
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ai.account import Store
from ai.account.audience import compose_owner, deploy_scope_of, parse_audience, parse_owner
from ai.account.models import resolve_org_permissions, resolve_task_permissions, run_view
from ai.account.roots import KIND_ORG, KIND_TEAM, KIND_USER
from ai.common.dap import DAPConn, TransportBase
from ai.modules.task.run_log import WRITERS, RunLogReader, writer_key
from ai.modules.task.run_log_view import VIEW_FULL, VIEW_OWN_LINES, reader_view, reader_view_segment, visible_line

from ..address import in_endpoint_scope

if TYPE_CHECKING:
    from ..task_server import TaskServer


# =============================================================================
# LOG COMMANDS MIXIN
# =============================================================================


class LogCommands(DAPConn):
    """
    DAP router for the ``rrext_log`` command.

    Provides ``on_rrext_log`` which dispatches on ``arguments.subcommand`` to
    the matching ``_log_*`` handler. Permissions differ per subcommand
    (``task.monitor`` for reads, ``task.control`` for the destructive
    delete), so each handler verifies its own permission. Unscoped requests
    serve the caller their OWN streams; ``owner`` (or a deployment's
    audience in ``teamId``) targets another owner's tree. Who reads a tree,
    and whether every line or only their own, follows the one rule every
    surface asks (``run_view``, through ``_log_view``); delete keeps its
    ``task.control`` gate (``_verify_log_access``).
    """

    def __init__(
        self,
        connection_id: int,
        server: 'TaskServer',
        transport: TransportBase,
        **kwargs,
    ) -> None:
        """Initialise the log subcommand handler lookup table."""
        # Map of log subcommand names to handler methods. All other state
        # (account info, server, transport) lives on TaskConn via the other
        # mixins, so nothing else is set up here.
        self._log_subcommand_handlers = {
            'streams': self._log_streams,
            'chapters': self._log_chapters,
            'read': self._log_read,
            'segment': self._log_segment,
            'delete': self._log_delete,
        }

    # =========================================================================
    # DISPATCHER
    # =========================================================================

    async def on_rrext_log(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle the DAP ``rrext_log`` command — run-log continuum access.

        Extracts ``arguments.subcommand`` and routes to the matching
        ``_log_*`` handler. Permission checks live in each handler because
        they differ per subcommand.

        Args:
            request: DAP request with ``arguments.subcommand`` and
                subcommand-specific arguments.

        Returns:
            DAP response (shape depends on the subcommand).
        """
        try:
            # Extract the subcommand selector.
            args = request.get('arguments') or {}
            subcommand = args.get('subcommand')

            if not subcommand:
                raise ValueError('Subcommand is required')

            # Dispatch to the appropriate handler, passing pre-extracted args.
            if handler := self._log_subcommand_handlers.get(subcommand):
                return await handler(request, args)
            else:
                raise ValueError(f'Unknown subcommand: {subcommand}')

        except Exception as e:
            self.debug_message(f'Log operation failed: {str(e)}')
            raise

    # =========================================================================
    # SHARED RESOLUTION
    # =========================================================================

    def _scope_for(self, args: Dict[str, Any]) -> Tuple[str, str]:
        """
        Resolve the stream scope from the addressing arguments: the run's OWNER and its continuum.

        ``owner`` is the owner string a task row carried (``=user/<uid>``,
        ``=team/<tid>`` or ``=org/<oid>``, plan 2.5), passed back unchanged:
        the tree the run's log lives in, whatever team it was billed to (an
        ``@me`` deploy run's row names its billing team in ``teamId``, its
        logs live in its owner's tree). A team or org owner is always the
        deploy continuum; a user owner's continuum is ``runKind`` (absent:
        dev).

        Without ``owner``, ``teamId`` names a publication's audience the way a
        deployment row carries it: ``=team/<tid>`` (or a bare team id) is that
        team's continuum, the caller's own ``=user/<uid>`` their personal
        deploy continuum, ``=org/<oid>`` the org's. Absent both, the scope is
        the caller's OWN tree, where ``runKind`` picks the continuum:
        absent/'dev' is the stream of the pipelines they sent, 'deploy' the
        caller's personal @me deploy stream.

        Args:
            args: The subcommand arguments.

        Returns:
            ``(owner, run_kind)``.

        Raises:
            ValueError: An owner or audience this reader cannot address (the
                store, a malformed string).
        """
        caller = str(self._account_info.userId or '')
        owner = str(args.get('owner') or '')
        run_kind = 'deploy' if args.get('runKind') == 'deploy' else 'dev'
        if owner:
            decoded = parse_owner(owner)
            return compose_owner(decoded.kind, decoded.id), (run_kind if decoded.kind == KIND_USER else 'deploy')
        team_id = str(args.get('teamId') or '')
        if team_id.startswith(('@', '=')):
            decoded = parse_audience(team_id)
            if decoded.kind == KIND_ORG:
                return compose_owner(KIND_ORG, decoded.id), 'deploy'
            team, kind = deploy_scope_of(team_id, caller)
            return (compose_owner(KIND_TEAM, team) if team else compose_owner(KIND_USER, caller)), kind
        if team_id:
            return compose_owner(KIND_TEAM, team_id), 'deploy'
        if not caller:
            raise PermissionError('Not authenticated')
        return compose_owner(KIND_USER, caller), run_kind

    async def _tree_view(self, owner: str) -> Optional[str]:
        """
        This reader's view of one owner's tree: every line, only their own, or nothing.

        A tree holds the runs of one owner, so the reader's view of it is
        ``run_view`` of a run with no caller that the tree's owner owns (THE
        one rule, the same every other surface asks):

        - ``=user/<uid>/``: its owner (``own``) reads every line; nobody else reads
          any of it, an org or team admin included (a personal run is the
          person's, and the tree holds the person's runs in every org they
          ran in).
        - ``=team/<tid>/``: the team view (``team.admin`` or ``task.monitor``
          on the team) and the org's admins read every line; any other
          member of the team only the lines stamped with their own user id.
        - ``=org/<oid>/``: the org's admins read every line; any other member
          of the org only their own lines. Another org: nothing.

        Args:
            owner: The tree's owner string (``=user/<uid>``, ``=team/<tid>``
                or ``=org/<oid>``).

        Returns:
            ``VIEW_FULL``, ``VIEW_OWN_LINES`` or None.
        """
        decoded = parse_owner(owner)
        info = self._account_info
        org = info.organization or {}
        org_id = str(org.get('id') or '')
        teams = [str(team.get('id') or '') for team in org.get('teams') or []]

        # Step 1: the tree's run with no caller, as run_view is asked it. A personal tree is no org's: it holds
        # the person's runs from every org they ran in, so only its owner reads it
        run_org = ''
        if decoded.kind == KIND_TEAM:
            run_org = org_id if decoded.id in teams else ''
        elif decoded.kind == KIND_ORG:
            run_org = decoded.id
        tree_run = SimpleNamespace(
            owner_kind=decoded.kind,
            owner_id=decoded.id,
            run_kind='deploy' if decoded.kind != KIND_USER else 'dev',
            caller_id='',
            teamId=decoded.id if decoded.kind == KIND_TEAM else '',
            orgId=run_org,
        )
        if run_view(info, tree_run) is not None:
            return VIEW_FULL

        # Step 2: a member who holds no view of the tree's runs reads only their own lines in it
        if decoded.kind == KIND_TEAM and resolve_task_permissions(info, decoded.id):
            return VIEW_OWN_LINES
        if decoded.kind == KIND_ORG and org_id and decoded.id == org_id:
            return VIEW_OWN_LINES
        return None

    def _credential_admits_own(self) -> None:
        """
        The credential's own scope for reading a person's own lines: ``task.monitor`` or ``task.data``.

        ``verify_permission`` is the union over the person's teams, so it
        never decides which logs are read, only what the key may carry; a data
        key reads its own runs' logs, as it receives their live events.

        Raises:
            PermissionError: The credential holds neither.
        """
        try:
            self.verify_permission('task.monitor')
        except PermissionError:
            self.verify_permission('task.data')

    async def _log_view(self, args: Dict[str, Any]) -> str:
        """
        The read gate of ``chapters``, ``read`` and ``segment``: this reader's view of the stream, once per request.

        Args:
            args: The subcommand arguments (``owner``, ``teamId``, ``runKind``).

        Returns:
            ``VIEW_FULL`` (the reader's own tree, the team view, an org admin)
            or ``VIEW_OWN_LINES`` (a member served only their own lines).

        Raises:
            PermissionError: The reader has no view of the tree (uniform: a
                foreign or unknown owner reads the same as a permission
                miss), the credential does not reach it, or the key's
                endpoints scope excludes the stream's address.
        """
        # Step 1: the owner the request addresses, and the reader's view of its tree
        owner, _ = self._scope_for(args)
        decoded = parse_owner(owner)
        view = await self._tree_view(owner)
        if view is None:
            if decoded.kind == KIND_TEAM:
                raise PermissionError(f'Access denied: no permissions for team {decoded.id!r}')
            if decoded.kind == KIND_ORG:
                raise PermissionError("Access denied: the org's run logs are its members'")
            raise PermissionError("Access denied: a personal run log is its owner's")

        # Step 2: the credential's own scope for what is read as the reader's own (their tree, their lines);
        # a team or org view was granted by the permissions it holds there
        if view == VIEW_OWN_LINES or (decoded.kind == KIND_USER and decoded.id == self._account_info.userId):
            self._credential_admits_own()

        # Step 3: a key with an endpoints scope reaches only the streams of the addresses inside it
        self._verify_log_endpoint_scope(args)
        return view

    async def _holds_own_line(self, reader: RunLogReader) -> bool:
        """
        Whether a stream holds a line stamped with this reader's user id (an own-lines reader's listing).

        Args:
            reader: The stream's reader.

        Returns:
            True at the first such line; False when the stream has none (or
            was never logged).
        """
        # COST: measured before done (plan section 10). Every page of the stream is read and decoded until
        # the first line of the reader's; a stream without one is read whole.
        user_id = str(self._account_info.userId or '')
        cursor: Optional[int] = None
        while True:
            try:
                page = await reader.read(cursor=cursor)
            except FileNotFoundError:
                return False
            if any(visible_line(event, user_id, VIEW_OWN_LINES) for event in page.get('events') or []):
                return True
            next_seq = page.get('nextSeq')
            if next_seq is None:
                return False
            # A page that holds nothing (one event above the byte limit) moves past that event
            cursor = next_seq if next_seq != cursor else next_seq + 1

    def _verify_log_access(self, args: Dict[str, Any], perm: str) -> None:
        """
        The permission gate of ``delete``: the watchers of plan 8.3.

        Reading follows the one rule (``_log_view``); deleting a log is
        acting on it and keeps this gate.

        A user-owned run's log is its owner's alone (sys.admin and internal
        identities pass); a team-owned run's is read with ``perm`` on THAT
        team — membership is the read/write right, exactly the deployment
        model; an org-owned run's is the active org's admins'. Denials are
        uniform: a foreign or unknown owner reads the same as a permission
        miss (no existence leak).

        Args:
            args: The subcommand arguments (``owner``, ``teamId``, ``runKind``).
            perm: 'task.monitor' for reads, 'task.control' for delete.

        Raises:
            PermissionError: Caller lacks ``perm`` in the resolved scope, or
                the key's endpoints scope excludes the stream's address.
        """
        # Step 1: resolve the owner the request addresses
        owner, _ = self._scope_for(args)
        decoded = parse_owner(owner)

        # Step 2: the owner's watchers
        sys_perms = self._account_info.sysPermissions or []
        operator = 'sys.admin' in sys_perms or 'internal' in sys_perms
        if decoded.kind == KIND_TEAM:
            self.verify_team_permission(decoded.id, perm)
        elif decoded.kind == KIND_ORG:
            org = self._account_info.organization or {}
            if not operator and (
                str(org.get('id') or '') != decoded.id or not resolve_org_permissions(self._account_info)
            ):
                raise PermissionError("Access denied: the org's run logs are its admins'")
        elif decoded.id == self._account_info.userId:
            self.verify_permission(perm)
        elif not operator:
            raise PermissionError("Access denied: a personal run log is its owner's")

        # Step 3: a key with an endpoints scope reaches only the streams of
        # the addresses inside it.
        self._verify_log_endpoint_scope(args)

    def _verify_log_endpoint_scope(self, args: Dict[str, Any]) -> None:
        """
        Apply the API key's ``endpoints`` scope to the stream a request names.

        Team permissions say WHOSE logs the caller may read; the scope says
        WHICH addresses this credential may reach at all, and the permission
        resolvers never look at it. A stream is the log of the address
        ``developerId.projectId.source``: every run in the caller's own tree
        and in its org's teams was started under the org's developer id. A
        stream outside the scope (or an address that does not parse, such as
        a missing projectId) is denied exactly like a permission miss, so a
        scoped key holding ``task.monitor`` cannot replay other runs.

        Args:
            args: The subcommand arguments (``projectId`` and ``source``).

        Raises:
            PermissionError: The key's endpoints scope excludes the stream.
        """
        # Step 1: an unscoped key reaches every stream its permissions allow.
        endpoints = getattr(self._account_info, 'endpoints', None)
        if endpoints is None:
            return

        # Step 2: the stream's address under the caller's developer namespace.
        org = self._account_info.organization or {}
        address = f'{org.get("developerId") or ""}.{args.get("projectId") or ""}.{args.get("source") or ""}'

        # Step 3: outside the scope reads the same as any other denial.
        if not in_endpoint_scope(endpoints, address):
            raise PermissionError('This API key is scoped to other endpoints')

    def _reader_for(self, args: Dict[str, Any]) -> RunLogReader:
        """
        Build a reader for the stream named by the addressing arguments.

        Args:
            args: Must contain ``projectId`` and ``source``; ``owner`` (or
                ``teamId``) and ``runKind`` select the continuum (see
                ``_scope_for``); ``version`` a pinned version's stream.

        Returns:
            A RunLogReader over the OWNER's tree (permission-checked by the
            handler).

        Raises:
            ValueError: On missing/invalid identity arguments.
        """
        project_id = args.get('projectId')
        source = args.get('source')

        if not project_id:
            raise ValueError('projectId is required')
        if not source:
            raise ValueError('source is required')
        owner, run_kind = self._scope_for(args)
        version = args.get('version')
        if version is not None and (isinstance(version, bool) or not isinstance(version, int) or version < 1):
            raise ValueError('version must be a positive integer')

        # The owner is permission-checked at the handler before this runs.
        # .logs is a SYSTEM TREE — the file API denies it to every session
        # identity — so the reader acts through an INTERNAL identity; the
        # reader's scope helper turns the owner into its '=<kind>/<id>/'
        # prefix, the same one the writer wrote under. The DOMAIN permission
        # gate is _log_view above (reads), _verify_log_access (delete).
        from ai.account import RequestContext

        return RunLogReader(
            Store.file_store(RequestContext.internal('log-reader'), client_id=parse_owner(owner).id),
            owner,
            project_id,
            source,
            run_kind,
            version=version,
        )

    # =========================================================================
    # SUBCOMMAND HANDLERS
    # =========================================================================

    def _scope(self, run_kind: str, team: Optional[Dict[str, Any]] = None, org: str = '') -> Dict[str, Any]:
        """One place a stream can live: a team's tree, the org's, or the caller's own."""
        if org:
            kind, ident = KIND_ORG, org
        elif team:
            kind, ident = KIND_TEAM, str(team['id'])
        else:
            kind, ident = KIND_USER, str(self._account_info.userId or '')
        return {
            'teamId': team['id'] if team else '',
            'teamName': team.get('name', '') if team else '',
            'runKind': run_kind,
            'ownerKind': kind,
            'owner': compose_owner(kind, ident),
        }

    # ── streams ──────────────────────────────────────────────────────────────

    async def _log_streams(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """The continua of one source in each scope the caller may read, with their chapters: own dev,
        own @me deploy, each team deploy the caller can monitor, then the org's for an org admin. In each
        scope the published version's continuum comes first, then each pinned version's (C.36), ascending,
        carrying its ``version`` (the value a reader opens it with). Never-logged streams are left out.
        """
        self._credential_admits_own()
        self._verify_log_endpoint_scope(args)

        # Own tree first (sent pipelines, @me deploy), then the deploy stream of each team, then the org's, each in
        # the view a direct read would get (_tree_view: nothing listed here could be denied on a direct read).
        # A member who reads only their own lines in a tree sees its stream listed only when it holds one.
        org = self._account_info.organization or {}
        scopes: List[Tuple[Dict[str, Any], str]] = [(self._scope(kind), VIEW_FULL) for kind in ('dev', 'deploy')]
        for team in org.get('teams', []):
            view = await self._tree_view(compose_owner(KIND_TEAM, str(team['id'])))
            if view is not None:
                scopes.append((self._scope('deploy', team), view))
        if org.get('id'):
            view = await self._tree_view(compose_owner(KIND_ORG, str(org['id'])))
            if view is not None:
                scopes.append((self._scope('deploy', org=str(org['id'])), view))

        identity = {'projectId': args.get('projectId'), 'source': args.get('source')}
        # One control-file read per scope, a few at a time: an org admin can monitor every team.
        limit = asyncio.Semaphore(8)

        async def chapters_of(
            scope: Dict[str, Any], view: str, version: Optional[int] = None
        ) -> Optional[Dict[str, Any]]:
            async with limit:
                try:
                    reader = self._reader_for(
                        {**identity, 'owner': scope['owner'], 'runKind': scope['runKind'], 'version': version}
                    )
                    body = await reader.chapters()
                except FileNotFoundError:
                    return None
                if view == VIEW_OWN_LINES:
                    try:
                        if not await self._holds_own_line(reader):
                            return None
                    except Exception as exc:  # noqa: BLE001 - isolate one corrupt/unreadable stream during discovery
                        from rocketlib import warning

                        warning(
                            f'Run-log discovery skipped unreadable/corrupt stream '
                            f'{scope.get("owner")}/{scope.get("runKind")}: {exc}'
                        )
                        return None
            return body if version is None else {**body, 'version': version}

        async def streams_of(scope: Dict[str, Any], view: str) -> List[Dict[str, Any]]:
            # The published version's continuum, then each pinned version's the scope logged
            async with limit:
                versions = await self._reader_for(
                    {**identity, 'owner': scope['owner'], 'runKind': scope['runKind']}
                ).pinned_versions()
            bodies = await asyncio.gather(
                chapters_of(scope, view), *(chapters_of(scope, view, version) for version in versions)
            )
            return [{**scope, **body} for body in bodies if body is not None]

        per_scope = await asyncio.gather(*(streams_of(scope, view) for scope, view in scopes))
        streams = [stream for scope_streams in per_scope for stream in scope_streams]
        return self.build_response(request, body={'streams': streams})

    # ── chapters ─────────────────────────────────────────────────────────────

    async def _log_chapters(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        List a stream's chapters (tracks) + activity-bar metadata.

        Each chapter carries begin date/time, end date/time, and the starting
        seq (+ outcome); segments contribute the activity spans; stream
        start/end + horizon complete the timeline — everything the UI needs
        from ONE small read, no segment access. A reader served only their
        own lines of a team or org stream sees its timeline only when it
        holds a line of theirs; otherwise it reads as a never-logged stream.
        """
        view = await self._log_view(args)

        try:
            reader = self._reader_for(args)
            body = await reader.chapters()
            if view == VIEW_OWN_LINES and not await self._holds_own_line(reader):
                raise FileNotFoundError(args.get('projectId'))
        except FileNotFoundError:
            # A never-logged stream is an empty timeline, not an error.
            body = {
                'chapters': [],
                'segments': [],
                'startTime': None,
                'endTime': None,
                'horizonSeq': 0,
                'completed': True,
            }
        return self.build_response(request, body=body)

    # ── read ─────────────────────────────────────────────────────────────────

    async def _log_read(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Ranged, paged event read over the continuum.

        Range forms: ``fromSeq``/``toSeq``, ``fromTime``/``toTime`` (omit the
        upper bound for "to now"), ``fromTime``→``toSegment``. ``cursor``
        continues a previous page. ``types`` filters server-side. Responses
        carry ``nextSeq`` when paged and ``truncatedAtSeq`` when the request
        reached below the retention horizon. A reader served only their own
        lines gets those of the page (``nextSeq`` still continues it).
        """
        view = await self._log_view(args)

        reader = self._reader_for(args)
        try:
            body = await reader.read(
                from_seq=args.get('fromSeq'),
                to_seq=args.get('toSeq'),
                from_time=args.get('fromTime'),
                to_time=args.get('toTime'),
                to_segment=args.get('toSegment'),
                cursor=args.get('cursor'),
                max_events=args.get('maxEvents') or 0,
                max_bytes=args.get('maxBytes') or 0,
                types=args.get('types'),
            )
        except FileNotFoundError:
            body = {'events': []}
        # Each record this reader is served (their view: visibility first), each status record without
        # another user's per-control figures (F74)
        reader = str(self._account_info.userId or '')
        if isinstance(body.get('events'), list):
            served = (reader_view(event, reader, view=view) for event in body['events'])
            body = {**body, 'events': [event for event in served if event is not None]}
        return self.build_response(request, body=body)

    # ── segment ──────────────────────────────────────────────────────────────

    async def _log_segment(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Raw JSONL bytes of ONE segment, chunked by byte offset.

        The DVR v2 bulk path: no server-side line scanning, filtering, or
        parsing — the immutable segment content is handed over as-is in
        whole-line-aligned chunks (each response ends on a newline, so the
        client parses every chunk standalone). Repeat with the returned
        ``nextOffset`` until ``final``. The active segment is served up to
        its current length; the live subscription covers growth past that.
        A reader served only their own lines gets those of each chunk.
        """
        view = await self._log_view(args)

        segment = args.get('segment')
        if segment is None:
            raise ValueError('segment is required')

        offset = int(args.get('offset') or 0)
        try:
            # The chunk as this reader may be served it: the lines of their view, another user's figures
            # removed from the status records (F74), the stored offsets kept (the client follows nextOffset,
            # never the length it received)
            reader = str(self._account_info.userId or '')
            body = await self._reader_for(args).segment_raw(
                int(segment),
                offset=offset,
                max_bytes=int(args.get('maxBytes') or 0),
                view=lambda raw, start, end: reader_view_segment(raw, start, end, reader, view=view),
            )
        except FileNotFoundError:
            # Continuing a walk past offset 0 on a segment that vanished mid-walk
            # must fail rather than report an empty final chunk as a complete read.
            if offset > 0:
                raise
            # A missing segment at offset 0 (evicted / never existed) is an empty
            # final chunk, not an error — the client's coverage map handles it.
            body = {
                'segment': int(segment),
                'offset': 0,
                'data': '',
                'size': 0,
                'nextOffset': None,
                'final': True,
            }
        return self.build_response(request, body=body)

    # ── delete ───────────────────────────────────────────────────────────────

    async def _log_delete(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Delete log data for a stream (destructive — ``task.control``).

        ``beforeTime``: drop segments wholly older than the cutoff (control
        file consulted for what to delete), trim chapters, advance the
        horizon. ``all: true``: remove every segment and the control file.
        Deletes hit BOTH locations (store + spool) with the lease/ordering
        disciplines; a live stream's mutation routes through its writer.
        Every argument is taken only as its own type (``_delete_arguments``).
        """
        # The arguments first: a value of the wrong type must never select what is deleted
        before_time, delete_all = self._delete_arguments(args)
        self._verify_log_access(args, 'task.control')

        reader = self._reader_for(args)
        try:
            body = await reader.delete(before_time=before_time, delete_all=delete_all)
        except FileNotFoundError:
            body = {'deletedSegments': 0}
        if delete_all:
            scope_id = getattr(reader, '_scope_id', None)
            stream = getattr(reader, '_stream', None)
            if isinstance(scope_id, str) and isinstance(stream, str):
                stream_key = writer_key(scope_id, stream)
                live = WRITERS.get(stream_key)
                if live is None or not live.is_live:
                    watermarks = getattr(self._server, '_continuum_seq_watermarks', None)
                    if isinstance(watermarks, dict):
                        watermarks.pop(stream_key, None)
        return self.build_response(request, body=body)

    @staticmethod
    def _delete_arguments(args: Dict[str, Any]) -> Tuple[Optional[float], bool]:
        """
        The arguments of ``delete``, each refused unless it is of its own type.

        Delete is destructive, so no argument is coerced: a string ``'false'``
        is truthy and would wipe the stream (``all`` wins over the cutoff),
        and a scope argument that is not a string, or a ``runKind`` that is
        not one of the two kinds, would fall back to the caller's own dev
        stream. ``None`` reads as absent for every argument.

        Args:
            args: The subcommand arguments.

        Returns:
            ``(before_time, delete_all)``: the cutoff (None when absent) and
            the delete-all flag.

        Raises:
            ValueError: ``all`` is not a boolean, ``beforeTime`` not a finite
                number, ``projectId``/``source``/``owner``/``teamId`` not a
                string, ``runKind`` neither 'dev' nor 'deploy', or neither a
                cutoff nor ``all: true`` was given.
        """
        # Step 1: the flag is a real boolean; a bool is an int, so it is tested by its own type
        delete_all = args.get('all')
        if delete_all is None:
            delete_all = False
        if not isinstance(delete_all, bool):
            raise ValueError('all must be a boolean')

        # Step 2: the cutoff is a finite epoch-seconds number: a bool would read as 1 or 0, and an infinite
        # cutoff would drop every segment the way all does
        before_time = args.get('beforeTime')
        if before_time is not None and (
            isinstance(before_time, bool) or not isinstance(before_time, (int, float)) or not math.isfinite(before_time)
        ):
            raise ValueError('beforeTime must be a finite number')

        # Step 3: the scope is named only by strings and one of the two run kinds (the scope resolution
        # reads any other value as absent, which is the caller's own dev stream)
        for name in ('projectId', 'source', 'owner', 'teamId'):
            if args.get(name) is not None and not isinstance(args[name], str):
                raise ValueError(f'{name} must be a string')
        if args.get('runKind') not in (None, 'dev', 'deploy'):
            raise ValueError("runKind must be 'dev' or 'deploy'")

        # Step 4: something to delete must be named
        if before_time is None and not delete_all:
            raise ValueError('Either beforeTime or all is required')
        return before_time, delete_all
