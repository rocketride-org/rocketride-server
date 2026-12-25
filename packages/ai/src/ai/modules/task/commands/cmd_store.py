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
StoreCommands: DAP command handler for user-scoped file storage.

Handles the ``rrext_store`` command and its ``fs_*`` subcommands
(open, read, write, close, delete, list_dir, mkdir, rmdir, stat, rename,
geturl).

Extracted from TaskCommands so that any pod needing file storage
(EAAS, Account) can include it via MRO without pulling in the full
task lifecycle.
"""

from typing import TYPE_CHECKING, Dict, Any
from ai.account.file_store import MAX_URL_EXPIRES_IN, SYSTEM_TREES, UNCONDITIONAL, normalize_path, parse_scope
from ai.account.roots import KIND_ME, KIND_ORG, KIND_TEAM, RootError, format_root
from ai.account.store import VersionMismatchError
from ai.common.dap import DAPConn, TransportBase
from ..types import SessionChanged, TaskError, require_session, require_standing, session_standing, standing_holds

#: The store subcommands that change storage: once the session changed, what they changed stands
_STORE_CHANGES = frozenset({'fs_write', 'fs_close', 'fs_delete', 'fs_mkdir', 'fs_rmdir', 'fs_rename', 'fs_put_json'})


def _store_session_changed(subcommand: str) -> str:
    """
    The refusal of a store request whose session was replaced while it ran.

    An open of either mode is not a change: an open that spans a session
    change ends its handle unsaved (a write handle is discarded, so the file
    keeps its content; ``_store_fs_open``), and sending it again is safe.

    Args:
        subcommand: The store subcommand that ran.

    Returns:
        For a change, that it may have been made and how to see it (sending
        it again could make it twice); for a read or an open, that its answer
        was not sent.
    """
    if subcommand in _STORE_CHANGES:
        return (
            'The session changed while the request ran, so its answer was not sent: look at the file to see what stands'
        )
    return 'The session changed while the request ran, so its answer was not sent: send it again'


if TYPE_CHECKING:
    from ..task_server import TaskServer


def _version_mismatch(path: str, verb: str) -> TaskError:
    """
    The refusal of a conditional write or delete whose condition did not hold: coded, naming the path only.

    The stored version is never in it (nor the physical path the backend's
    error names): the caller reads the file again to see what stands. It
    speaks for the refused attempt only: an earlier request whose answer was
    lost, or on S3 an earlier attempt of the same call (a retry after a
    transport failure), may already have stored the caller's bytes, and
    another writer may since have replaced them.

    Args:
        path: The path as the caller sent it.
        verb: What was refused ('written', 'deleted').
    """
    return TaskError(
        TaskError.STORE_VERSION_MISMATCH,
        f'{path} was not {verb} by the refused attempt: it changed since it was read (another writer replaced, '
        f'created or deleted it). An earlier request whose answer was lost, or an earlier attempt of this call, may '
        f'already have stored these bytes, and another writer may since have replaced them. Read it again to see '
        f'what stands.',
    )


def _if_version(args: Dict[str, Any], *, absent_allowed: bool) -> Any:
    """
    The condition a store request carries: ``ifVersion`` as sent, or UNCONDITIONAL when the key is not there.

    The key's ABSENCE is the unconditional request every client sent before
    versions existed, so an older client is served exactly as before. A
    string is a version the caller read; JSON null (where ``absent_allowed``)
    means "only while no file is there".

    Raises:
        ValueError: ``ifVersion`` is there but is neither a non-empty string nor (where allowed) null.
    """
    if 'ifVersion' not in args:
        return UNCONDITIONAL
    value = args['ifVersion']
    if (isinstance(value, str) and value) or (value is None and absent_allowed):
        return value
    allowed = 'a non-empty version string or null' if absent_allowed else 'a non-empty version string'
    raise ValueError(f'"ifVersion" must be {allowed}')


class _CapExceeded(ValueError):
    """fs_read_many total-payload cap violation — fails the whole request.

    Distinct from ValueError so per-path validation errors (traversal,
    reserved segments, malformed ids) stay per-entry data instead of
    aborting the batch; subclassing ValueError keeps upstream DAP error
    conversion unchanged.
    """


# =============================================================================
# STORE COMMANDS MIXIN
# =============================================================================


class StoreCommands(DAPConn):
    """
    DAP command handler for user-scoped file storage operations.

    Provides ``on_rrext_store`` which dispatches to ``fs_*`` subcommands.
    Requires ``self._server.store`` for the Store instance and
    ``self._account_info.userId`` for user-scoped file access.
    """

    def __init__(
        self,
        connection_id: int,
        server: 'TaskServer',
        transport: TransportBase,
        **kwargs,
    ) -> None:
        """Initialise the subcommand handler lookup table."""
        # Map of store subcommand names to handler methods.
        self._store_subcommand_handlers = {
            'fs_open': self._store_fs_open,
            'fs_read': self._store_fs_read,
            'fs_write': self._store_fs_write,
            'fs_close': self._store_fs_close,
            'fs_delete': self._store_fs_delete,
            'fs_list_dir': self._store_fs_list_dir,
            'fs_mkdir': self._store_fs_mkdir,
            'fs_rmdir': self._store_fs_rmdir,
            'fs_stat': self._store_fs_stat,
            'fs_rename': self._store_fs_rename,
            'fs_geturl': self._store_fs_geturl,
            'fs_read_many': self._store_fs_read_many,
            'fs_put_json': self._store_fs_put_json,
            'fs_get_json': self._store_fs_get_json,
        }

    # =========================================================================
    # DISPATCHER
    # =========================================================================

    async def on_rrext_store(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_store' command — unified file storage operations.

        Verifies permissions once and routes to the appropriate fs_* handler.

        Args:
            request: DAP request with arguments.subcommand and subcommand-specific args.

        Returns:
            DAP response (format depends on subcommand).
        """
        try:
            # NO permission check here: the STORE is the security boundary.
            # Every path resolution inside the identity-bound FileStore
            # enforces the policy-required permission for the addressed scope
            # (plain paths are the caller's OWN storage tree, authorized by
            # ownership alone; @<team>/, =team/<tid>/ and @org/ paths check
            # the addressed team/org; reserved subtrees like .logs apply their
            # own rules).

            # Extract subcommand
            args = request.get('arguments', {})
            subcommand = args.get('subcommand')

            if not subcommand:
                raise ValueError('Subcommand is required')

            # Dispatch to appropriate handler. The store each handler takes is
            # bound to the session as it began (_get_file_store, before the
            # handler's first await), so what it read or wrote was that
            # session's, and its answer (the bytes, the entries, a path in an
            # error) goes only to that session: once another principal
            # holds the connection (session_standing: another person, org, or
            # fewer rights; a plain token refresh is not one), it gets a
            # refusal saying what stands
            if handler := self._store_subcommand_handlers.get(subcommand):
                standing = session_standing(getattr(self, '_account_info', None))
                try:
                    response = await handler(request, args)
                except SessionChanged:
                    raise
                except Exception:
                    if not standing_holds(self, standing):
                        raise SessionChanged(_store_session_changed(subcommand)) from None
                    raise
                require_standing(self, standing, _store_session_changed(subcommand))
                return response
            else:
                raise ValueError(f'Unknown subcommand: {subcommand}')

        except Exception as e:
            self.debug_message(f'Store operation failed: {str(e)}')
            raise

    # =========================================================================
    # FILE STORE ACCESS
    # =========================================================================

    def _get_file_store(self):
        """
        Get a FileStore bound to the authenticated session's identity.

        Returns:
            FileStore whose every path resolution authorizes against THIS
            session (plain paths under the user's namespace as before; the
            team and org roots against the addressed scope's permissions).
        """
        from ai.account import Store

        return Store.file_store(self.request_context())

    # =========================================================================
    # FS SUBCOMMAND HANDLERS
    # =========================================================================

    async def _store_fs_open(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Open a file handle for reading or writing.

        Args:
            request: Original DAP request.
            args:    Must contain ``path``.  Optional ``mode`` ('r' or 'w', default 'r').

        Returns:
            DAP response with handle ID (and metadata for read mode).
        """
        # Capture the session this open runs under together with the store
        # bound to its identity, with no await in between: _end_session
        # clears the identity and bumps the epoch before it awaits anything,
        # so both belong to the same session or the open is refused here
        if not self._authenticated:
            raise PermissionError('The session ended before the file was opened')
        epoch = self._session_epoch
        fs = self._get_file_store()
        path = args.get('path')
        mode = args.get('mode', 'r')

        if mode == 'w':
            # Create a write handle tied to this connection: one still open when the connection ends is discarded
            handle_id = await fs.open_write(path)
            body = {'handle': handle_id}
        else:
            # Open for reading; returns handle ID plus file metadata
            body = await fs.open_read(path)
            handle_id = body['handle']

        # The session ended (deauth, or an auth replacing the identity) while
        # the open was awaiting the backend. The session's handle cleanup may
        # have run before this handle was registered, so end it here: it
        # must not outlive the session that opened it. A write handle is
        # discarded, as the session's cleanup discards one: nothing was
        # written to it, and a commit would replace the file with an empty one
        if self._session_epoch != epoch or not self._authenticated:
            try:
                if mode == 'w':
                    await fs.discard_write(handle_id)
                else:
                    await fs.close_read(handle_id)
            except Exception as e:
                self.debug_message(f'Error closing a handle opened across deauth: {e}')
            raise PermissionError('The session ended while the file was being opened')

        return self.build_response(request, body=body)

    async def _store_fs_read(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Read data from an open read handle.

        Args:
            request: Original DAP request.
            args:    Must contain ``handle``.  Optional ``offset`` (default 0)
                     and ``length`` (default and max 4 MiB).

        Returns:
            DAP response with body.size and arguments.data.
        """
        fs = self._get_file_store()
        handle = args.get('handle')
        offset = args.get('offset', 0)
        length = args.get('length', 4_194_304)

        # Clamp to safe defaults
        if not isinstance(offset, int) or offset < 0:
            offset = 0
        if not isinstance(length, int) or length <= 0:
            length = 4_194_304
        length = min(length, 4_194_304)

        # Read the chunk
        data = await fs.read_chunk(handle, offset, length)

        # body carries byte count; arguments carries raw data separately
        response = self.build_response(request, body={'size': len(data)})
        response['arguments'] = {'data': data}
        return response

    async def _store_fs_read_many(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Batch-read many small files in one round trip.

        Motivation: the web App Builder lazily reads many small files (the
        lockfile-resolved node_modules view, type manifests); per-file
        open/read/close over DAP is too chatty for that access pattern.

        Args:
            request: Original DAP request.
            args:    Must contain ``paths`` (list of store paths). Caps:
                     256 paths per call, 32 MiB total payload.

        Returns:
            DAP response whose body carries ``entries`` — one
            ``{path, size, ok, error?}`` per requested path IN ORDER — and
            whose ``arguments.data`` carries the binary frame: each blob
            prefixed with a 4-byte big-endian length, concatenated in the
            same order (failed entries contribute a zero-length blob).
            Missing/unreadable files are per-entry errors, never a request
            failure; exceeding a cap IS a request failure.
        """
        fs = self._get_file_store()
        paths = args.get('paths')
        if not isinstance(paths, list) or not paths:
            raise ValueError('paths (non-empty list) is required')
        if len(paths) > 256:
            raise ValueError(f'fs_read_many caps at 256 paths per call (got {len(paths)})')

        # Total-payload budget: exceeding it fails the request rather than
        # silently truncating — the caller re-batches with fewer paths.
        budget = 32 * 1024 * 1024

        entries: list = []
        blobs: list = []
        total = 0
        for path in paths:
            # Reject malformed elements up front, without echoing the raw
            # value into the store layer or the response body.
            if not isinstance(path, str) or not path:
                blobs.append(b'')
                entries.append({'path': str(path), 'size': 0, 'ok': False, 'error': 'path must be a non-empty string'})
                continue
            # Each entry succeeds or fails alone (missing files are data,
            # not errors); authorization runs inside every open_read.
            try:
                info = await fs.open_read(path)
                handle = info['handle']
                try:
                    # Whole-file read in chunk-sized steps
                    size = int(info.get('size', 0))
                    # Budget check BEFORE buffering: never allocate a file
                    # the cap cannot admit ('while offset < size' bounds the
                    # read, so the opened size is the allocation bound).
                    if total + size > budget:
                        raise _CapExceeded('fs_read_many caps at 32 MiB total payload — re-batch with fewer paths')
                    buf = bytearray()
                    offset = 0
                    while offset < size:
                        chunk = await fs.read_chunk(handle, offset, 4_194_304)
                        if not chunk:
                            break
                        buf.extend(chunk)
                        offset += len(chunk)
                finally:
                    await fs.close_read(handle)

                total += len(buf)
                if total > budget:
                    raise _CapExceeded('fs_read_many caps at 32 MiB total payload — re-batch with fewer paths')
                blobs.append(bytes(buf))
                entries.append({'path': path, 'size': len(buf), 'ok': True})
            except _CapExceeded:
                # Cap violations abort the whole request (see docstring)
                raise
            except Exception as exc:
                blobs.append(b'')
                entries.append({'path': path, 'size': 0, 'ok': False, 'error': str(exc)})

        # Binary frame: 4-byte BE length prefix per blob, concatenated in order
        frame = bytearray()
        for blob in blobs:
            frame.extend(len(blob).to_bytes(4, 'big'))
            frame.extend(blob)

        response = self.build_response(request, body={'entries': entries})
        response['arguments'] = {'data': bytes(frame)}
        return response

    async def _store_fs_write(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Write data to an open write handle.

        Args:
            request: Original DAP request.
            args:    Must contain ``handle``.  Optional ``data`` (bytes or str).

        Returns:
            DAP response with body.bytesWritten.
        """
        fs = self._get_file_store()
        handle = args.get('handle')
        data = args.get('data', b'')

        # Normalise string data to bytes
        if isinstance(data, str):
            data = data.encode('utf-8')

        written = await fs.write_chunk(handle, data)
        return self.build_response(request, body={'bytesWritten': written})

    async def _store_fs_close(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Close a file handle.

        Args:
            request: Original DAP request.
            args:    Must contain ``handle``.  Optional ``mode`` ('r' or 'w', default 'r').
                     Optional ``discard`` (write handles): end the write without
                     committing it, so the file keeps what it had.

        Returns:
            Empty success DAP response.
        """
        fs = self._get_file_store()
        handle = args.get('handle')
        mode = args.get('mode', 'r')

        if mode == 'w':
            await (fs.discard_write if args.get('discard') else fs.close_write)(handle)
        else:
            await fs.close_read(handle)
        return self.build_response(request)

    async def _store_fs_put_json(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Write a JSON value in ONE operation — no handle, no round trips.

        The handle sequence (fs_open -> fs_write -> fs_close) takes three
        round trips and leaves a write handle open between messages: a write
        still open when the connection ends is discarded, so the document is
        saved only if the client lived to send fs_close. This subcommand
        writes a whole small document (a workspace file, a prefs blob) in one
        request, saved or not as that one request is.

        Optional ``ifVersion`` makes the write conditional, decided
        atomically by the storage backend (``FileStore.put_json_with_version``):
        a version string (as ``fs_get_json`` answered it) writes only while the
        file is still at that version; JSON null writes only while no file is
        there. Without the key the write is unconditional, as it always was.
        A condition that does not hold is refused with the code
        ``STORE_VERSION_MISMATCH`` and nothing is written. The path is
        authorized before any of this: a path the caller may not write is
        refused the same way with or without ``ifVersion``.

        A version is an opaque string: clients compare it for equality only.

        Args:
            request: Original DAP request.
            args:    Must contain ``path`` and ``value`` (any JSON value);
                     optional ``ifVersion`` (a string, or null).

        Returns:
            DAP response with body.bytesWritten and body.version (the file's
            new version, or null when the backend gave none: always null for
            an unconditional write).
        """
        fs = self._get_file_store()
        path = args.get('path')
        if not isinstance(path, str) or not path:
            return self.build_error(request, 'put_json requires a non-empty "path" string')
        # A request that omits "value" must NOT write literal null over the
        # target file — that is the data-loss class this command prevents.
        if 'value' not in args:
            return self.build_error(request, 'put_json requires a "value"')
        try:
            if_version = _if_version(args, absent_allowed=True)
        except ValueError as e:
            return self.build_error(request, f'put_json: {e}')
        try:
            written, version = await fs.put_json_with_version(path, args['value'], if_version=if_version)
        except VersionMismatchError:
            raise _version_mismatch(path, 'written') from None
        return self.build_response(request, body={'bytesWritten': written, 'version': version})

    async def _store_fs_get_json(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Read and parse a JSON file in ONE operation — the counterpart to
        ``fs_put_json``.

        With ``withVersion: true`` the answer also carries ``version``: the
        version of exactly what was read, from the same backend read
        (``FileStore.get_json_with_version``), for a later ``fs_put_json`` or
        ``fs_delete`` to send as ``ifVersion``. Without it, the read is the one
        it always was (no version is looked up). The path is authorized before
        the backend is read either way, so a refusal carries no version and
        says nothing of whether the file exists.

        A version is an opaque string: clients compare it for equality only.

        Args:
            request: Original DAP request.
            args:    Must contain ``path``; optional ``withVersion`` (bool).

        Returns:
            DAP response with body.value, and body.version when asked for.
        """
        fs = self._get_file_store()
        path = args.get('path')
        if not isinstance(path, str) or not path:
            return self.build_error(request, 'get_json requires a non-empty "path" string')
        if args.get('withVersion') is True:
            value, version = await fs.get_json_with_version(path)
            return self.build_response(request, body={'value': value, 'version': version})
        value = await fs.get_json(path)
        return self.build_response(request, body={'value': value})

    async def _store_fs_delete(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Delete a file; with ``ifVersion``, only while it is at that version.

        ``ifVersion`` (a version string, as ``fs_get_json`` answered it) has
        the backend check the version as it deletes (``IStore.delete_file``):
        a file at another version is refused with ``STORE_VERSION_MISMATCH``
        and left as it is. Without the key the delete is unconditional, as it
        always was.

        Args:
            request: Original DAP request.
            args:    Must contain ``path``; optional ``ifVersion``.

        Returns:
            Empty success DAP response.
        """
        path = args.get('path')
        try:
            if_version = _if_version(args, absent_allowed=False)
        except ValueError as e:
            return self.build_error(request, f'fs_delete: {e}')
        fs = self._get_file_store()
        if if_version is UNCONDITIONAL:
            await fs.delete(path)
            return self.build_response(request)
        try:
            await fs.delete(path, if_version=if_version)
        except VersionMismatchError:
            raise _version_mismatch(path, 'deleted') from None
        return self.build_response(request)

    def _virtual_scope_mounts(self) -> list:
        """The '@' listing: one entry per root the caller can open (plan 2.5).

        ``@me`` always; one ``@<team>`` per team of the caller's membership
        (the display name, with the id in the entry body); ``@org`` only for
        org.admin (or sys.admin) holders — org storage is admin-only, a dead
        entry would just confuse. Each entry's name IS its path: a root is
        the first part of a path, so a client opens the entry by its name and
        never joins it under '@'. An ``=`` root is never listed. Entries are
        VIRTUAL — synthesized from the session, never from a physical listing
        (which would leak other orgs' scopes).
        """
        org = getattr(self._account_info, 'organization', None) or {}
        sys_perms = getattr(self._account_info, 'sysPermissions', None) or []
        entries = [{'name': format_root(KIND_ME), 'type': 'dir', 'virtual': True}]
        for row in org.get('teams') or []:
            if not row.get('id'):
                continue
            # A team whose name the grammar cannot carry has no @ spelling;
            # it stays reachable by id and is not listed
            try:
                name = format_root(KIND_TEAM, row.get('name') or '')
            except RootError:
                continue
            entries.append({'name': name, 'type': 'dir', 'id': row['id'], 'virtual': True})
        if 'org.admin' in (org.get('permissions') or []) or 'sys.admin' in sys_perms:
            entries.append({'name': format_root(KIND_ORG), 'type': 'dir', 'virtual': True})
        return entries

    def _list_scope_mount(self) -> Dict[str, Any]:
        """Directory listing for the virtual mount '@': the roots themselves.

        Every root's tree (``@me``, ``@<team>``, ``@org``) is a REAL tree —
        the store lists it.
        """
        entries = self._virtual_scope_mounts()
        return {'entries': entries, 'count': len(entries)}

    @staticmethod
    def _is_scope_root(path: str) -> bool:
        """True when ``path`` (NORMALIZED) lists the TOP of a user/team/org tree.

        Scope roots are where the system trees live and where reserved
        names get filtered: '' and '@me' (own root), '@org' and '=org/<oid>'
        (an org root), '@<team>' and '=team/<tid>' (a team root), and the
        support spelling '=user/<uid>'. The decision is the store's own
        parser's, so the filter and the resolver can never disagree.
        """
        return not parse_scope(path).rest

    async def _store_fs_list_dir(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        List directory contents of the joined filesystem.

        Plain paths list the caller's own tree (simple mode). '@' lists the
        roots the caller can open — virtual. Everything else ('@me/...',
        '@<team>/...', '=team/<tid>/...', '@org/...') is a real store
        listing. Scope-root listings hide the system trees from
        non-sys.admin callers and drop reserved '@'/'='-prefixed physical
        names (unaddressable artifacts from before the grammar).

        Args:
            request: Original DAP request.
            args:    Optional ``path`` (defaults to root).

        Returns:
            DAP response with directory listing.
        """
        # ONE normalization (the store's own) drives BOTH the scope-root
        # filter decision and the store resolution below — deciding on a raw
        # spelling while resolving the normalized one would let '@me//'-
        # style paths reach the user root with the system trees unfiltered.
        path = normalize_path(args.get('path', '') or '')

        # The virtual mount lists from the session, not storage.
        if path == '@':
            return self.build_response(request, body=self._list_scope_mount())

        # The store and the filter's permissions are one session's, read
        # before the listing awaits, and the listing goes back only to that
        # session: a second `auth` meanwhile never filters this tree by
        # the next session's sys.admin, nor receives it
        epoch = getattr(self, '_session_epoch', 0)
        sys_perms = getattr(self._account_info, 'sysPermissions', None) or []
        result = await self._get_file_store().list_dir(path)
        require_session(self, epoch, 'The session changed while the folder was listed: list it again')

        if self._is_scope_root(path):
            entries = result['entries']
            # SYSTEM TREES (.logs, .deployments) are invisible at scope
            # roots for everyone except sys.admin: they are engine-written,
            # served by their own domain APIs, and may hold data the user
            # must not see raw.
            if 'sys.admin' not in sys_perms:
                entries = [e for e in entries if e['name'] not in SYSTEM_TREES]
            # Reserved sigils: physical '@*' / '=*' names at a scope root
            # predate the grammar, cannot be created or addressed anymore —
            # drop them rather than show dead entries.
            entries = [e for e in entries if not e['name'].startswith(('@', '='))]
            result = {'entries': entries, 'count': len(entries)}

        return self.build_response(request, body=result)

    async def _store_fs_mkdir(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a directory.

        Args:
            request: Original DAP request.
            args:    Must contain ``path``.

        Returns:
            Empty success DAP response.
        """
        await self._get_file_store().mkdir(args.get('path'))
        return self.build_response(request)

    async def _store_fs_rmdir(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Remove a directory.

        Args:
            request: Original DAP request.
            args:    Must contain ``path`` (non-empty string).  Optional ``recursive``
                     (strict bool).

        Returns:
            Empty success DAP response, or error if validation fails.
        """
        path = args.get('path')
        if not isinstance(path, str) or not path:
            return self.build_error(request, 'rmdir requires a non-empty "path" string')

        recursive = args.get('recursive', False)
        if not isinstance(recursive, bool):
            return self.build_error(request, 'rmdir "recursive" must be a boolean')

        await self._get_file_store().rmdir(path, recursive=recursive)
        return self.build_response(request)

    async def _store_fs_stat(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Get file/directory metadata.

        Args:
            request: Original DAP request.
            args:    Must contain ``path``.

        Returns:
            DAP response with metadata (size, modified time, type, etc.).
        """
        # The mount and the roots stat as directories: '@' has no physical
        # existence at all, and '@me' and '@org' always exist conceptually
        # (access control applies on ENTRY, not on the root). Same rule as
        # _store_fs_list_dir: ONE normalization (the store's own) drives
        # BOTH the mount decision and the store resolution below — and it
        # rejects traversal outright instead of letting a raw spelling slide
        # through to the resolver.
        path = normalize_path(args.get('path') or '')
        if path == '@' or path.casefold() in (format_root(KIND_ME), format_root(KIND_ORG)):
            return self.build_response(request, body={'exists': True, 'type': 'dir', 'virtual': True})

        result = await self._get_file_store().stat(path)
        return self.build_response(request, body=result)

    async def _store_fs_rename(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Rename a file or directory.

        Args:
            request: Original DAP request.
            args:    Must contain ``old_path`` and ``new_path`` (non-empty strings).

        Returns:
            Empty success DAP response, or error if validation fails.
        """
        old_path = args.get('old_path')
        new_path = args.get('new_path')
        if not isinstance(old_path, str) or not old_path:
            return self.build_error(request, 'rename requires a non-empty "old_path" string')
        if not isinstance(new_path, str) or not new_path:
            return self.build_error(request, 'rename requires a non-empty "new_path" string')

        await self._get_file_store().rename(old_path, new_path)
        return self.build_response(request)

    async def _store_fs_geturl(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Get a direct HTTP URL for accessing a file in the store.

        For cloud backends (S3, Azure), returns a presigned/SAS URL.
        For filesystem backends, returns a JWT-signed ``/task/fetch`` URL
        that the server's HTTP endpoint validates and serves.

        Args:
            request: Original DAP request.
            args:    Must contain ``path`` (relative store path). Optional
                     ``expires_in`` (seconds, default 3600) and ``download_name``
                     (forces a browser download with this filename via
                     ``Content-Disposition: attachment``).

        Returns:
            DAP response with ``url`` in the body, or error if validation fails.
        """
        path = args.get('path')
        if not isinstance(path, str) or not path:
            return self.build_error(request, 'geturl requires a non-empty "path" string')

        raw_expires = args.get('expires_in', MAX_URL_EXPIRES_IN)
        if raw_expires is None:
            expires_in = MAX_URL_EXPIRES_IN
        elif (
            isinstance(raw_expires, bool)
            or not isinstance(raw_expires, int)
            or raw_expires <= 0
            or raw_expires > MAX_URL_EXPIRES_IN
        ):
            return self.build_error(
                request, f'expires_in must be an integer between 1 and {MAX_URL_EXPIRES_IN} seconds'
            )
        else:
            expires_in = raw_expires
        # Optional download filename — when present the fetch URL forces a
        # browser download via Content-Disposition: attachment.
        download_name = args.get('download_name') or None
        url = await self._get_file_store().get_url(path, expires_in, download_name=download_name)
        return self.build_response(request, body={'url': url})
