# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
File system tool node — instance.

Exposes one ``@tool_function`` per operation of the node's ``self.files``
(plan 5.7: the ``.node-storage`` folder of the scope the SERVER resolves for
the calling binding: the caller's own for a request, the rung's for a run
with no caller; nothing outside that folder is reachable):

  * ``read_file(path, encoding?)``
  * ``write_file(path, content, encoding?)``
  * ``delete_file(path)``          — gated by ``allowDelete`` (default off)
  * ``list_directory(path?)``
  * ``create_directory(path)``
  * ``stat_file(path)``

Each method checks the corresponding allow-flag of the node's policy (read
from its configuration when the control starts, see ``IGlobal.py`` and
``policy.py``, so no call can widen it), validates the path against the
node's regex whitelist, and then calls ``self.files``. Every path is relative to the
folder, which every node reaching the scope shares: the agent sees the other
nodes' folders there (``tool_gcs/`` holds that node's downloads), and the
whitelist is how a pipeline narrows what the agent may touch.
A refusal from the store (``DoorError`` carrying the server's reason, or a
``ValueError`` from the node's own checks) propagates to the agent as a tool
error.
"""

from __future__ import annotations

import mimetypes
import os
from typing import TYPE_CHECKING, Any

from rocketlib import IInstanceBase, tool_function, warning

if TYPE_CHECKING:
    # Annotation-only (PEP 563 lazy annotations): keeps minimal test stubs of
    # ``rocketlib`` (which predate ``Entry``) importable at runtime.
    from rocketlib import Entry

    from .IGlobal import IGlobal

from ai.common.avi.descriptor import description_from_payload
from ai.common.utils import optional_str, register_debugger_thread, require_dict, require_str

from .policy import NodePolicy, OnConflict

# Cap on bytes returned by a single read_file call. The underlying FileStore
# defaults to 100 MB, which can blow the agent's context window or OOM the
# engine subprocess long before the LLM ever sees the result. Agents that need
# more than MAX_READ_LIMIT in one shot must use a streaming approach.
DEFAULT_READ_LIMIT = 256 * 1024  # 256 KB
MAX_READ_LIMIT = 4 * 1024 * 1024  # 4 MB

# Upper bound on the `_1`, `_2`, … collision suffixes the sink will try before
# giving up. Bounds the probe loop so a store that keeps reporting a path as
# existing (e.g. a directory, or heavy concurrent writes) can't spin forever.
MAX_COLLISION_SUFFIX = 100

# The folder ``self.files`` is rooted at, as the caller's own file tree names it
# (``ai.account.file_store.NODE_STORAGE``). The sink writes relative to it, but
# reports each file at ``<folder>/<path>``, the path the caller's ``fs_*``
# calls (SDK, MCP fs_read) take as-is.
NODE_STORAGE_FOLDER = '.node-storage'


def caller_path(store_path: str, org_id: str = '') -> str:
    """
    Where the caller's own ``fs_*`` calls find a file the node wrote at ``store_path`` in ``self.files``.

    ``self.files`` is rooted at the ``.node-storage`` folder of the scope its
    path names (``file_store.node_storage_root``): for a person's own scope
    (plain path or ``@me/``) when ``org_id`` is set, that folder is
    ``.node-storage/<org_id>``; for teams, orgs, and org-less servers it is
    ``.node-storage``. Nothing is widened: the path names the same file in the
    same scope, in the spelling the caller's file tree uses.

    Args:
        store_path: The path the node wrote, relative to ``self.files``.
        org_id: The caller's organization id, included under ``.node-storage``
            for the caller's own scope (plain path or ``@me/``).

    Returns:
        The path in the caller's files.
    """
    # Step 1: the segments as the server reads them (file_store.normalize_path): '/' only, no empty or '.' ones
    segments = [part for part in store_path.replace('\\', '/').split('/') if part not in ('', '.')]

    # Step 2: a path beginning with a scope word keeps it first: one '@' word, or '=team/<tid>'
    word = 1 if segments[0].startswith('@') else 2 if segments[0].startswith('=') else 0
    is_user_scope = word == 0 or segments[0].lower() == '@me'
    prefix = [NODE_STORAGE_FOLDER, org_id] if (is_user_scope and org_id) else [NODE_STORAGE_FOLDER]
    return '/'.join(segments[:word] + prefix + segments[word:])


# Map each @tool_function name to the node policy's allow-flag that gates it.
# Used by ``_collect_tool_methods`` to hide disabled tools from the agent
# at ``tool.query`` discovery time (not just at invocation).
_ALLOW_FLAG_BY_TOOL = {
    'read_file': 'allow_read',
    'write_file': 'allow_write',
    'delete_file': 'allow_delete',
    'list_directory': 'allow_list',
    'create_directory': 'allow_mkdir',
    'stat_file': 'allow_stat',
}


class IInstance(IInstanceBase):
    IGlobal: IGlobal

    def _policy(self) -> NodePolicy:
        """
        The node's gates, path whitelist and sink settings.

        Every call reads the control's policy, never its own settings; a call
        that sends one of these settings as a parameter is refused before this
        runs (the call's settings overlay refuses a key that is not a parameter).

        Returns:
            The policy the control read from its configuration when it started.
        """
        return self.IGlobal.policy

    # ------------------------------------------------------------------
    # Tool methods
    # ------------------------------------------------------------------

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['path'],
            'properties': {
                'path': {
                    'type': 'string',
                    'description': 'Relative path within the node storage folder (e.g. "notes/todo.md").',
                },
                'encoding': {
                    'type': 'string',
                    'description': 'Text encoding for decoding the file contents. Defaults to "utf-8".',
                    'default': 'utf-8',
                },
                'maxBytes': {
                    'type': 'integer',
                    'description': f'Maximum bytes to read. Default {DEFAULT_READ_LIMIT}, hard ceiling {MAX_READ_LIMIT}. Files larger than the cap are rejected with an error — use a smaller maxBytes for sampling, or split the file.',
                    'default': DEFAULT_READ_LIMIT,
                    'minimum': 1,
                    'maximum': MAX_READ_LIMIT,
                },
            },
            'additionalProperties': False,
        },
        description=(
            'Read a file from the node storage folder and return its contents as a decoded string. Required: "path" (relative path). Optional: "encoding" (default "utf-8"), "maxBytes" (default 256 KB, max 4 MB). Returns: {path, content, size} where size is the byte length before decoding. Files larger than maxBytes are rejected.'
        ),
    )
    def read_file(self, args):
        path, encoding, _ = self._prepare(args, 'read_file', needs_encoding=True)

        # `_prepare` accepts None for `args` but doesn't return the normalised
        # dict, so guard here before pulling the per-op `maxBytes` field.
        max_bytes = (args or {}).get('maxBytes', DEFAULT_READ_LIMIT)
        if not isinstance(max_bytes, int) or isinstance(max_bytes, bool):
            raise ValueError('maxBytes must be an integer')
        if max_bytes < 1:
            raise ValueError('maxBytes must be at least 1')
        max_bytes = min(max_bytes, MAX_READ_LIMIT)

        data = self.files.read(path, max_size=max_bytes)
        try:
            content = data.decode(encoding)
        except UnicodeDecodeError as e:
            raise ValueError(f'Failed to decode file {path!r} using encoding {encoding!r}: {e}') from e
        return {'path': path, 'content': content, 'size': len(data)}

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['path', 'content'],
            'properties': {
                'path': {
                    'type': 'string',
                    'description': 'Relative path within the node storage folder.',
                },
                'content': {
                    'type': 'string',
                    'description': 'File contents (text). Encoded using the "encoding" field before writing.',
                },
                'encoding': {
                    'type': 'string',
                    'description': 'Text encoding used to encode "content" before writing. Defaults to "utf-8".',
                    'default': 'utf-8',
                },
            },
            'additionalProperties': False,
        },
        description=(
            'Write (or overwrite) a file in the node storage folder. Required: "path", "content". Optional: "encoding" (default "utf-8"). Returns: {path, bytesWritten}.'
        ),
    )
    def write_file(self, args):
        path, encoding, content = self._prepare(args, 'write_file', needs_encoding=True, needs_content=True)

        try:
            data = content.encode(encoding)
        except UnicodeEncodeError as e:
            raise ValueError(f'Failed to encode content using encoding {encoding!r}: {e}') from e

        self.files.write(path, data)
        return {'path': path, 'bytesWritten': len(data)}

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['path'],
            'properties': {
                'path': {
                    'type': 'string',
                    'description': 'Relative path of the file to delete.',
                },
            },
            'additionalProperties': False,
        },
        description=(
            'Delete a file from the node storage folder. Only available when the operator has enabled "allowDelete" on this node. Required: "path". Returns: {path, deleted: true}.'
        ),
    )
    def delete_file(self, args):
        path, _, _ = self._prepare(args, 'delete_file')

        self.files.delete(path)
        return {'path': path, 'deleted': True}

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'path': {
                    'type': 'string',
                    'description': 'Relative directory path. Defaults to the folder root.',
                    'default': '',
                },
            },
            'additionalProperties': False,
        },
        description=(
            'List the immediate children of a directory in the node storage folder. Optional: "path" (defaults to the folder root). Returns: {entries: [{name, type, size?, modified?}], count}.'
        ),
    )
    def list_directory(self, args):
        path, _, _ = self._prepare(args, 'list_directory', path_required=False)

        result = self.files.list_dir(path)
        return result

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['path'],
            'properties': {
                'path': {
                    'type': 'string',
                    'description': 'Relative directory path to create.',
                },
            },
            'additionalProperties': False,
        },
        description=(
            'Create a directory in the node storage folder. Intermediate segments are created as needed. Required: "path". Returns: {path, created: true}.'
        ),
    )
    def create_directory(self, args):
        path, _, _ = self._prepare(args, 'create_directory')

        self.files.mkdir(path)
        return {'path': path, 'created': True}

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['path'],
            'properties': {
                'path': {
                    'type': 'string',
                    'description': 'Relative path to stat.',
                },
            },
            'additionalProperties': False,
        },
        description=(
            'Get metadata for a file or directory in the node storage folder. Required: "path". Returns: {exists, type?, size?, modified?}.'
        ),
    )
    def stat_file(self, args):
        path, _, _ = self._prepare(args, 'stat_file')

        return self.files.stat(path)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _collect_tool_methods(self):
        """Filter out tool methods whose allow-flag is disabled.

        The base implementation returns every ``@tool_function`` method on the
        class. We override here so the engine's ``tool.query`` only advertises
        ops the operator has enabled — the LLM never sees a tool it isn't
        allowed to call.
        """
        methods = super()._collect_tool_methods()
        return {name: m for name, m in methods.items() if self._is_method_allowed(name)}

    def _is_method_allowed(self, name: str) -> bool:
        flag = _ALLOW_FLAG_BY_TOOL.get(name)
        if flag is None:
            return True
        return bool(getattr(self._policy(), flag, False))

    def _prepare(
        self,
        args: Any,
        tool_name: str,
        *,
        path_required: bool = True,
        needs_encoding: bool = False,
        needs_content: bool = False,
    ) -> tuple[str, str | None, str | None]:
        """Shared prologue for every ``@tool_function`` method: validates
        ``args`` is a dict (``None`` becomes ``{}``), enforces the allow-flag,
        extracts the per-op fields, and checks ``path`` against the whitelist.

        ``path_required=False`` makes ``path`` optional (defaults to ``''``,
        meaning the folder root) — use this for directory-listing-style ops.
        ``needs_encoding`` / ``needs_content`` pull those fields for ops that
        take them. Fields not requested are returned as ``None``.

        This duplicates the filtering done by ``_collect_tool_methods``
        intentionally — defence-in-depth against direct method calls that
        bypass the tool dispatcher.
        """
        # Step 1: the arguments, and the node's allow-flag for this tool
        args = require_dict(args) if args is not None else {}
        flag_attr = _ALLOW_FLAG_BY_TOOL.get(tool_name)
        if flag_attr is None:
            raise RuntimeError(f'no allow-flag mapping for tool {tool_name!r}')
        if not getattr(self._policy(), flag_attr, False):
            label = flag_attr.removeprefix('allow_')
            raise ValueError(f'{label} access is not enabled for this filesystem tool')

        # Step 2: the path (relative to the node storage folder), checked against the whitelist
        if path_required:
            path = require_str(args, 'path', tool_name=tool_name)
            self._check_path(path)
        else:
            path = args.get('path', '')
            if not isinstance(path, str):
                raise ValueError('path must be a string')
            # Empty path means the folder root for list-style ops; skip the
            # whitelist check so a configured whitelist doesn't block listing
            # the root (an empty string can't match a non-trivial regex).
            if path:
                self._check_path(path)

        # Step 3: the fields only some operations take
        encoding: str | None = None
        if needs_encoding:
            encoding = optional_str(args, 'encoding', default='utf-8', tool_name=tool_name) or 'utf-8'

        content: str | None = None
        if needs_content:
            content = args.get('content')
            if not isinstance(content, str):
                raise ValueError('content is required and must be a string')

        return path, encoding, content

    def _check_path(self, path: str) -> None:
        """Enforce the configured path whitelist (if any)."""
        patterns = self._policy().path_patterns or []
        if patterns and not any(p.search(path) for p in patterns):
            raise ValueError(f'path {path!r} does not match any allowed path pattern')

    # ------------------------------------------------------------------
    # Pipeline sink (lanes)
    #
    # The node doubles as a pipeline sink: data arriving on a lane is written to
    # the node storage folder and a JSON reference is emitted downstream.
    # Each lane owns its own filename rule — text/table are markdown, documents
    # keep the source extension, media derive from the mime — instead of one
    # tangled precedence chain.
    # ------------------------------------------------------------------

    def _sink_base_name(self) -> str:
        """Filename stem from the source object's name, else its objectId."""
        obj = self.instance.currentObject
        name = getattr(obj, 'name', None)
        if getattr(obj, 'hasName', False) and name:
            return os.path.splitext(os.path.basename(name))[0] or str(obj.objectId)
        return str(obj.objectId)

    def _sink_source_ext(self) -> str:
        """Extension from the source object's name, or '' when nameless."""
        obj = self.instance.currentObject
        name = getattr(obj, 'name', None)
        if getattr(obj, 'hasName', False) and name:
            return os.path.splitext(os.path.basename(name))[1]
        return ''

    def _sink_target_path(self, filename: str, *, index: int | None = None) -> str | None:
        """Resolve the store path to write to under targetDir, per ``onConflict``.

        ``overwrite`` returns the path unprobed, ``skip`` yields ``None`` if a file is
        already there, ``unique`` suffixes ``_1``, ``_2``, … up to
        ``MAX_COLLISION_SUFFIX``. Each candidate is whitelist-checked *before* it is
        probed, so a rejected path never reveals whether files exist in the store.

        Args:
            filename: Name the object carries.
            index:    Ordinal used to disambiguate several files from one object.

        Returns:
            The path to write, or ``None`` when ``skip`` left an existing file alone —
            not an error, and logged here rather than at each caller.
        """
        target_dir = (self._policy().target_dir or '').strip()
        if target_dir and not target_dir.endswith('/'):
            target_dir += '/'
        stem, ext = os.path.splitext(filename)
        if index is not None:
            stem = f'{stem}_{index}'

        candidate = f'{target_dir}{stem}{ext}'
        self._check_path(candidate)

        if self._policy().on_conflict == OnConflict.OVERWRITE:
            # No probe: replacing is the point, so a stat only costs a round-trip.
            return candidate

        if self._policy().on_conflict == OnConflict.SKIP:
            # 'both' is an object store holding a key and a same-named prefix: still a file.
            if self.files.stat(candidate).get('type') in ('file', 'both'):
                warning(f'tool_filesystem: {filename!r} already exists and onConflict is skip; not written')
                return None
            return candidate

        n = 0
        while self.files.stat(candidate).get('exists'):
            n += 1
            if n > MAX_COLLISION_SUFFIX:
                raise ValueError(
                    f'could not find a free path for {filename!r} under {target_dir!r}: '
                    f'{MAX_COLLISION_SUFFIX} suffixed variants are already taken'
                )
            candidate = f'{target_dir}{stem}_{n}{ext}'
            self._check_path(candidate)
        return candidate

    def _sink_ref(self, path: str, mime: str | None = None) -> dict:
        """Reference dict for a persisted file, resolving a signed URL if configured."""
        url = None
        if self._policy().emit_url:
            url = self.files.get_url(path, expires_in=self._policy().url_expires_in)
        return {'storePath': path, 'url': url, 'name': os.path.basename(path), 'mime': mime}

    def _sink_write(self, data: bytes, filename: str, *, index: int | None = None) -> dict | None:
        """Persist ``data`` in one shot (documents/text/table) and return a ref.

        Enforces ``allow_write``; ``_sink_target_path`` applies the whitelist to
        every candidate before probing, so a rejected path never touches the store.

        Returns:
            The reference, or ``None`` when the conflict policy skipped the write.
        """
        if not self._policy().allow_write:
            raise ValueError('write access is not enabled for this filesystem tool')
        path = self._sink_target_path(filename, index=index)
        if path is None:
            return None
        self.files.write(path, data)
        return self._sink_ref(path)

    def _sink_emit(self, refs: list[dict]) -> None:
        """Emit one JSON reference per persisted file on the ``json`` lane.

        The payload is ``{'path': <path in the caller's files>}`` plus a ``'url'``
        key when a signed download URL was resolved (``emitUrl`` on). ``path`` is
        where the caller's own ``fs_*`` calls find the file
        (``.node-storage/output/x.md``), not the path relative to
        ``self.files`` the sink wrote it at (``output/x.md``): a run with a
        caller writes in that caller's own ``.node-storage``, and their plain
        paths resolve in their own tree. Plain JSON — no Doc/chunkId
        semantics — so downstream JSON consumers get the refs without
        vector-store metadata riding along.
        """
        # A skipped write yields None; dropping those keeps refs to files actually written.
        refs = [ref for ref in refs if ref]
        if not refs:
            return
        if 'json' not in self.instance.getListeners():
            return
        caller = getattr(self, 'caller', None)
        org_id = getattr(caller, 'orgId', '') if getattr(caller, 'userId', '') else ''
        for ref in refs:
            payload = {'path': caller_path(ref['storePath'], org_id)}
            if ref.get('url'):
                payload['url'] = ref['url']
            self.instance.writeJson(payload)

    # -- source render (File Store Source variant) ---------------------

    def renderObject(self, object: Entry):
        """Deliver one scanned file for the ``rocketride.filestore_source://`` variant.

        In the engine's DIRECT pipeline mode, ``IEndpoint.scanObjects`` reports
        entries through the scan callback and the engine calls back here per
        entry with the target pipe already open. Delegates the read + raw tag
        stream to :meth:`IEndpoint.renderStoreObject` with this binding's
        ``self.files``, then prevents the C++ default render (which would try
        to re-read the object through the endpoint stream API this node does
        not implement).

        The sink/tool variants of this folder never receive ``renderObject``
        (it is only invoked on pipeline-source pipes), but guard anyway so a
        non-source endpoint falls through to the engine default.
        """
        register_debugger_thread()
        render = getattr(self.IEndpoint, 'renderStoreObject', None)
        if render is None:
            return
        render(object, self.instance, self.files)
        return self.preventDefault()

    # -- lane handlers -------------------------------------------------

    def _media_abort_all(self) -> None:
        """Release every stream still in flight, whatever it has written so far."""
        for kind in list(getattr(self, '_media_streams', None) or {}):
            self._media_abort(kind)

    def open(self, object: Entry):
        """Per-object reset: stale media streams are dropped.

        A stream aborted before END (upstream error, dropped object) would
        otherwise keep its write handle and half-written file alive, and the
        next object's chunks would land in it.
        """
        self._media_abort_all()

    def close(self):
        """Drop every stream the object left unfinished: its write handle, uncommitted.

        Runs for every object, completed, failed or cancelled alike, and no further
        object may open to sweep it: without this a run whose final object is cut off
        leaves its write handle open until the call ends.
        """
        # A stream still in flight never got its END: abort it, which discards its
        # handle, so nothing it wrote reaches the store
        self._media_abort_all()

    def writeDocuments(self, documents):
        """Documents lane: ``page_content`` is parsed text, so it always stores .txt.

        The source extension never wins here — a parsed ``report.pdf`` stores as
        ``report.txt``, keeping the stored extension truthful about the bytes
        (same rule that stores text/table as .md).
        """
        docs = list(documents or [])
        base = self._sink_base_name()
        multi = len(docs) > 1
        refs = []
        for idx, doc in enumerate(docs):
            content = getattr(doc, 'page_content', None) or ''
            data = content.encode('utf-8') if isinstance(content, str) else bytes(content)
            refs.append(self._sink_write(data, f'{base}.txt', index=idx if multi else None))
        self._sink_emit(refs)
        return self.preventDefault()

    def writeText(self, text: str):
        """Text lane: content is markdown, so it is always stored as .md."""
        data = (text or '').encode('utf-8')
        self._sink_emit([self._sink_write(data, f'{self._sink_base_name()}.md')])
        return self.preventDefault()

    def writeTable(self, table: str):
        """Table lane: content is a markdown table, so it is always stored as .md."""
        data = (table or '').encode('utf-8')
        self._sink_emit([self._sink_write(data, f'{self._sink_base_name()}.md')])
        return self.preventDefault()

    # -- streamed media ------------------------------------------------

    def _media_ext(self, mime: str | None) -> str:
        """Extension for streamed media: mime first, then source ext, then .bin."""
        return _ext_from_mime(mime) or self._sink_source_ext() or '.bin'

    def _media_abort(self, kind: str) -> None:
        """Discard an in-flight stream (e.g. a fresh BEGIN before the previous END).

        The write handle is discarded, never committed (``files.discard_write``):
        what the stream wrote never becomes visible, on any backend (a filesystem
        temporary removed, an S3 multipart upload aborted, Azure blocks never
        committed), and the path keeps what it held before. So there is nothing
        to delete: deleting the path would remove a file the stream never
        touched (an ``overwrite`` written in place, when the whitelist rejects
        the staging sibling).
        """
        # Take the lane's stream out first, so nothing revisits it whatever fails below
        streams = getattr(self, '_media_streams', None)
        if not streams:
            return
        st = streams.pop(kind, None)
        if st and st.get('handle') is not None:
            # Best-effort, and never raises: close() runs this, and must not stop the nodes after it.
            # A discard that fails leaves nothing visible either: the binding's end discards the handle
            try:
                self.files.discard_write(st['handle'])
            except Exception as e:
                warning(
                    f'tool_filesystem: could not discard the write handle of an unfinished {kind} stream: '
                    f'{type(e).__name__}'
                )

    def _staging_path(self, path: str) -> str:
        """A sibling path to stream into before it replaces ``path``.

        Args:
            path: The final destination.

        Returns:
            The staging path.

        Raises:
            ValueError: If the whitelist admits the destination but not the sibling.
        """
        staged = f'{path}.part-{self.instance.currentObject.objectId}'
        self._check_path(staged)
        return staged

    def _write_path_for(self, path: str) -> str:
        """Where the stream's bytes actually go.

        Only ``overwrite`` stages: the bytes go to a sibling and rename in on success,
        keeping the existing file until a complete one can replace it. The files door
        no longer truncates at open on any backend (the write replaces the target at
        close, and an aborted one is discarded), so the staging is a belt, not the only
        guard. ``unique`` and ``skip`` probed their path free.

        Args:
            path: The final destination.

        Returns:
            The path to open for writing — the destination itself, or a staging sibling.
        """
        if self._policy().on_conflict != OnConflict.OVERWRITE:
            return path
        try:
            return self._staging_path(path)
        except ValueError:
            # Writing in place is worse than staging, better than failing a pipeline
            # that worked before staging existed.
            warning(
                f'tool_filesystem: the path whitelist rejects a staging file beside {path!r}; '
                'writing in place, so an interrupted stream will leave it incomplete'
            )
            return path

    def _media_commit(self, st: dict) -> None:
        """Finish a completed stream: close it, swap it in if staged, emit its reference.

        Args:
            st: The stream state; must carry an open ``handle``.
        """
        try:
            self.files.close_write(st['handle'])
            if st['write_path'] != st['path']:
                # Staged: the destination is replaced only now, and only by a whole file.
                self.files.rename(st['write_path'], st['path'], overwrite=True)
        except Exception:
            # A failed commit leaves an incomplete file: remove it before
            # propagating, so downstream never sees a truncated object.
            self._discard_partial(st)
            raise
        self._sink_emit([self._sink_ref(st['path'], st['mime'])])

    def _discard_partial(self, st: dict) -> None:
        """Remove what a half-written stream produced.

        Always safe: ``unique`` and ``skip`` probed the path free before opening it, and
        ``overwrite`` wrote to a staging sibling — so this file is one the stream created.

        Args:
            st: The stream state being discarded.
        """
        write_path = st.get('write_path')
        if not write_path:
            return
        try:
            self.files.delete(write_path)
        except Exception as e:
            # The leftover is inert, but silence means nobody ever learns it is there.
            warning(f'tool_filesystem: could not remove {write_path!r} after a failed write: {e}')

    def _stream_filename(self, descriptor, mime: str) -> str:
        """Filename for one media stream, preferring the name the stream carries.

        A producer that fans one object out into several streams (frame_grabber's
        frames, a cropper's crops) names each one in the BEGIN descriptor. Using it
        is what keeps those distinguishable: derived from ``currentObject`` alone
        they would all collide on the source object's name.

        The name is untrusted — it comes from whatever node is upstream and is used
        to build a store path — so it is reduced to a bare filename here. Both
        separators are checked explicitly: ``os.path.basename`` on a POSIX host
        leaves ``..\\..\\x`` untouched, and the store's own ``..`` rejection is a
        second wall, not the only one.
        """
        # Read with a default, like every other read of a description: its producer need
        # not have named the stream, and this node names it itself when nobody did
        name = descriptor.get('name') if isinstance(descriptor, dict) else None
        if name:
            name = os.path.basename(str(name).replace('\\', '/'))
        if not name or '/' in name or '\\' in name:
            name = None
        ext = self._media_ext(mime)
        if not name:
            return f'{self._sink_base_name()}{ext}'
        # A stream can legitimately arrive named without an extension, and splitext cannot tell:
        # it reads `1.crop0` as extension `.crop0`. The mime is authoritative for media, so
        # append it unless it is already there.
        return name if name.lower().endswith(ext.lower()) else f'{name}{ext}'

    def _sink_media(self, kind: str, aviAction, mimeType: str, data: bytes) -> None:
        """Stream media chunks straight to the store with bounded memory.

        The write handle is opened lazily on the first non-empty chunk, so an
        empty stream never creates a file. On END the file is committed and a
        reference emitted; a fresh BEGIN discards any half-written prior stream.
        """
        from rocketlib import AVI_ACTION

        streams = getattr(self, '_media_streams', None)
        if streams is None:
            streams = self._media_streams = {}

        if aviAction == AVI_ACTION.BEGIN:
            # A stream still open here is one the engine declined to settle: cut off, or
            # carrying no declared size to check against. Releasing it is this node's job —
            # only it knows about the open handle and the .part-* sibling.
            self._media_abort(kind)
            # BEGIN carries the stream descriptor, which is the only place the stream's
            # own name appears; keep it for _stream_filename.
            streams[kind] = {
                'handle': None,
                'path': None,
                'mime': mimeType,
                'descriptor': description_from_payload(data),
            }
        elif aviAction == AVI_ACTION.WRITE:
            st = streams.get(kind)
            if st is None or not data:
                return
            if st['handle'] is None:
                if not self._policy().allow_write:
                    raise ValueError('write access is not enabled for this filesystem tool')
                name = self._stream_filename(st.get('descriptor'), st['mime'])
                path = self._sink_target_path(name)
                if path is None:
                    # Dropped, so the remaining chunks and the END find nothing.
                    streams.pop(kind, None)
                    return
                write_path = self._write_path_for(path)
                st['handle'] = self.files.open_write(write_path)
                st['path'] = path
                st['write_path'] = write_path
            try:
                self.files.write_chunk(st['handle'], bytes(data))
            except Exception:
                # Nothing revisits this stream, so its handle would hold the store's
                # write lock until the next object's open().
                self._media_abort(kind)
                raise
        elif aviAction == AVI_ACTION.END:
            st = streams.pop(kind, None)
            # An empty stream never opened a handle, so there is nothing to commit.
            if st is None or st['handle'] is None:
                return
            self._media_commit(st)

    def writeImage(self, aviAction, mimeType: str, buffer: bytes):
        """Image lane: stream to store, emit a reference on END."""
        self._sink_media('image', aviAction, mimeType, buffer)
        return self.preventDefault()

    def writeAudio(self, aviAction, mimeType: str, data: bytes):
        """Audio lane: stream to store, emit a reference on END."""
        self._sink_media('audio', aviAction, mimeType, data)
        return self.preventDefault()

    def writeVideo(self, aviAction, mimeType: str, data: bytes):
        """Video lane: stream to store, emit a reference on END."""
        self._sink_media('video', aviAction, mimeType, data)
        return self.preventDefault()


# ----------------------------------------------------------------------
# Module-level helpers
# ----------------------------------------------------------------------

# MIME types the stdlib ``mimetypes`` module maps inconsistently (or not at all)
# across platforms. Checked before the generic subtype fallback so results are
# deterministic regardless of the host's /etc/mime.types or Windows registry.
_MIME_EXT_OVERRIDES = {
    'image/svg+xml': '.svg',
    'audio/wav': '.wav',
    'audio/x-wav': '.wav',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': '.docx',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': '.xlsx',
    'application/vnd.openxmlformats-officedocument.presentationml.presentation': '.pptx',
}


def _ext_from_mime(mime: str | None) -> str:
    """Best-effort file extension for a MIME type; '' when unknown.

    Order: explicit overrides, then ``mimetypes.guess_extension``, then the
    subtype with any structured-syntax suffix stripped (``image/svg+xml`` ->
    ``.svg``, not the naive ``.svg+xml``). Vendor-tree subtypes (``vnd.*``)
    with no override are treated as unknown rather than turned into junk
    extensions like ``.document``.
    """
    if not mime:
        return ''
    main = mime.split(';')[0].strip().lower()
    if main in _MIME_EXT_OVERRIDES:
        return _MIME_EXT_OVERRIDES[main]
    ext = mimetypes.guess_extension(main) or ''
    if ext:
        return ext
    subtype = main.split('/')[-1].split('+')[0] if '/' in main else ''
    if not subtype or subtype.startswith('vnd.'):
        return ''
    return f'.{subtype}'
