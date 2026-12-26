# Copyright 2026 Aparavi Software AG. MIT License.
"""``upload_file``: save a file of up to 500 MB to the caller's store, with the dropper widget.

Every route ends the same way, a file at ``path`` in the caller's store, written with the Store's
streaming writes (``apps.save_stream``) and capped at 500 MB. File bytes never travel in an MCP
message.

- An app that sends files itself through MCP's files extension (Claude's file transfers) passes
  ``file``. The server answers ``upload_required`` with a single-use link as the target, the app
  sends the bytes there, then calls again with the same arguments, and the server confirms what
  was stored.
- ChatGPT passes ``chatgpt_file`` (its ``openai/fileParams``), and the server downloads it.
- Otherwise the result carries a single-use ``upload_url``: the dropper widget sends the user's
  file there, or the model runs ``curl -T``.

Every link comes from the registry's one issuer: single use, one hour, the caller and one path.
Saving into ``@org`` or ``@public`` asks the user first, as ``fs_write`` does.
"""

import asyncio
import copy
import hashlib
import json
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urljoin, urlsplit

import mcp.types as types
import requests
from mcp.server.request_state import RequestStateBoundary
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import BaseModel, ConfigDict, Field

from ai.common.utils.pinned_http import pinned_session, resolve_public_addresses

from .. import identity
from ..apps import DROPPER_URI, WRITE_BYTES, UploadTooLarge, save_stream, upload_url
from ..errors import ToolError, declined
from ..registry import MAX_UPLOAD_BYTES
from ..tooling import Outcome, ToolCall, ToolHints, ToolRegistry
from .execute import _can_ask, _is_wide

FILES_EXTENSION = 'io.modelcontextprotocol/files'
UPLOAD_REQUIRED = 'upload_required'

_CONFIRM = 'confirm'
_MAX_REDIRECTS = 3

DESCRIPTION = (
    'Save a file of up to 500 MB to your store at path, replacing any file there. ChatGPT, and Claude where '
    'it supports file transfers, can send a file the user attached themselves. Otherwise the result gives '
    'upload_url, a link that works once, for one hour: run curl -T <file> "<upload_url>" where the file is, or '
    'the user drops the file in the widget. Never put file bytes in a tool call. A published pipe then takes '
    'the file by its path, in args.files. Saving into @org or @public asks the user first in apps that '
    'can show the question.'
)

HINTS = ToolHints(
    read_only=False,
    destructive=True,
    open_world=True,
    reason="Saves one file into the caller's store at the path given, replacing any file there. Open world "
    'because for ChatGPT it downloads the file from the link ChatGPT gives.',
)

# The file argument of MCP's files extension, as Claude's docs give it: apps that send files themselves
# recognise it by this exact shape, so it is written out rather than generated.
_FILE = {
    'type': 'object',
    'description': 'Set by apps that send the file themselves (Claude). Leave it out otherwise.',
    'x-mcp-file': {'maxSize': MAX_UPLOAD_BYTES},
    'properties': {
        'id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
        'name': {'type': 'string'},
        'mimeType': {'type': 'string'},
        'size': {'type': 'integer', 'minimum': 0},
        'digest': {
            'type': 'object',
            'properties': {'algorithm': {'const': 'sha-256'}, 'value': {'type': 'string'}},
            'required': ['algorithm', 'value'],
        },
    },
    'required': ['id', 'mimeType', 'size'],
}

# ChatGPT's file parameter: all four properties declared, exactly two required, as its docs ask.
_CHATGPT_FILE = {
    'type': 'object',
    'description': 'Set by ChatGPT when the user attached the file in the chat. Leave it out otherwise.',
    'properties': {
        'download_url': {'type': 'string'},
        'file_id': {'type': 'string'},
        'mime_type': {'type': 'string'},
        'file_name': {'type': 'string'},
    },
    'required': ['download_url', 'file_id'],
}

SCHEMA = {
    'type': 'object',
    'properties': {
        'path': {
            'type': 'string',
            'minLength': 1,
            'description': 'Where to save the file in your store, such as uploads/report.pdf.',
        },
        'file': {'anyOf': [_FILE, {'type': 'null'}]},
        'chatgpt_file': _CHATGPT_FILE,
    },
    'required': ['path'],
}


class FileInput(BaseModel):
    """A file an app sends itself, described by MCP's files extension."""

    model_config = ConfigDict(extra='ignore')

    id: str = Field(min_length=1, max_length=128)
    name: Optional[str] = None
    mimeType: str
    size: int = Field(ge=0)
    digest: Optional[Dict[str, Any]] = None
    data: Optional[str] = None


class ChatGPTFile(BaseModel):
    """A file ChatGPT attached, as its ``openai/fileParams`` sends it."""

    model_config = ConfigDict(extra='ignore')

    download_url: str
    file_id: str
    mime_type: Optional[str] = None
    file_name: Optional[str] = None


class UploadArgs(BaseModel):
    """The arguments ``upload_file`` takes."""

    model_config = ConfigDict(extra='forbid')

    path: str = Field(min_length=1)
    file: Optional[FileInput] = None
    chatgpt_file: Optional[ChatGPTFile] = None

    @classmethod
    def model_json_schema(cls, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        """The listed schema, written out so the file arguments keep the shapes the apps look for."""
        return copy.deepcopy(SCHEMA)


class UploadStateBoundary(RequestStateBoundary):
    """MCP's ``requestState`` seal, extended to the files extension's upload request.

    The library seals the ``requestState`` of ``input_required`` results only. An
    ``upload_required`` result carries one too, which the app echoes on its retry, where the
    library checks the seal as for any other.
    """

    def _seal_result(self, ctx: Any, result: Any, binding: Any) -> Any:
        if isinstance(result, Mapping) and result.get('resultType') == UPLOAD_REQUIRED:
            return {**result, 'requestState': self._seal(ctx, result['requestState'], binding)}
        return super()._seal_result(ctx, result, binding)


def register(registry: ToolRegistry, *, local_engine: bool) -> None:
    """Register ``upload_file``, carrying the dropper widget and ChatGPT's file parameter.

    ``local_engine`` lets ChatGPT's download link name any address, as on a laptop, for a request that
    came straight over loopback; otherwise it must be https to a public address.
    """

    @registry.register(
        'upload_file',
        DESCRIPTION,
        UploadArgs,
        hints=HINTS,
        ui_resource_uri=DROPPER_URI,
        always_load=True,
        meta={'openai/fileParams': ['chatgpt_file']},
    )
    async def upload_file(call: ToolCall) -> Any:
        args: UploadArgs = call.args
        state = _state_of(call)
        if 'upload' in state:
            return await _confirm(call, state['upload'])
        if args.file is not None:
            _check_file(call, args.file)
        if _is_wide(args.path):
            answer = _answer(call, state)
            if answer is False:
                raise declined('upload_file')
            if answer is None and _can_ask(call.request):
                return _ask(args.path)

        async def save(sdk: Any) -> Any:
            if args.file is not None and args.file.size == 0:
                await _open_and_close(sdk, args.path, discard=False)
                return _saved(args.path, 0)
            await _open_and_close(sdk, args.path, discard=True)
            if args.chatgpt_file is not None:
                local = local_engine and identity.LOCAL_REQUEST.get() is not False
                return _saved(args.path, await _download(sdk, args.path, args.chatgpt_file.download_url, local))
            link = call.tasks.issue_upload_link(
                args.path, identity.CALLER_AUTH.get(), size=args.file.size if args.file else None
            )
            url = upload_url(identity.MCP_ORIGIN.get(), link.nonce)
            expires = datetime.fromtimestamp(link.expires_at, timezone.utc).isoformat(timespec='seconds')
            if args.file is not None:
                return {
                    'resultType': UPLOAD_REQUIRED,
                    'uploads': [
                        {
                            'fileId': args.file.id,
                            'url': url,
                            'method': 'PUT',
                            'headers': {'Content-Type': 'application/octet-stream'},
                            'credentials': 'omit',
                            'expiresAt': expires,
                        }
                    ],
                    'requestState': _state(upload=link.nonce),
                }
            return Outcome(
                {
                    'ok': True,
                    'path': args.path,
                    'upload_url': url,
                    'expires_at': expires,
                    'max_bytes': link.max_bytes,
                    'curl': f'curl -T <file> "{url}"',
                }
            )

        try:
            return await call.engine.with_sdk(save)
        except UploadTooLarge as exc:
            raise ToolError('TooLarge', str(exc), 'upload_file saves files of up to 500 MB.') from None


def _check_file(call: ToolCall, file: FileInput) -> None:
    """Refuse, before any byte moves, a file argument this server can't take."""
    if not _can_transfer(call.request):
        raise ToolError(
            'InvalidArguments',
            "file is for apps that send the file themselves, and this app didn't say it does.",
            'Call upload_file with path only, then send the file to the upload_url it returns.',
        )
    if file.data is not None:
        raise ToolError(
            'InvalidArguments', 'This server takes no file bytes in the call.', 'Send the file without data.'
        )
    if file.size > MAX_UPLOAD_BYTES:
        raise ToolError(
            'TooLarge', f'{file.name or "The file"} is {file.size} bytes.', 'upload_file saves files of up to 500 MB.'
        )


def _can_transfer(request: Any) -> bool:
    """Whether the app said on this call that it sends files itself (files extension, 2026-07-28)."""
    if getattr(request, 'protocol_version', None) not in MODERN_PROTOCOL_VERSIONS:
        return False
    capabilities = getattr(getattr(request, 'session', None), 'client_capabilities', None)
    settings = (getattr(capabilities, 'extensions', None) or {}).get(FILES_EXTENSION) or {}
    return isinstance(settings.get('upload'), dict)


async def _confirm(call: ToolCall, nonce: str) -> Outcome:
    """The app's retry after its transfer: confirm with the store that the whole file arrived."""
    link = call.tasks.stored_upload(nonce)
    stat = await call.engine.with_sdk(lambda sdk: sdk.fs_stat(link.path)) if link else {}
    if not link or not stat.get('exists') or stat.get('size') != link.stored:
        raise ToolError(
            'NotFound', 'The file did not arrive in your store, or its upload link expired.', 'Attach the file again.'
        )
    return _saved(link.path, link.stored)


async def _open_and_close(sdk: Any, path: str, *, discard: bool) -> None:
    """Open ``path`` for writing as the caller: discarded, it checks they may write there; kept, it saves an empty file."""
    handle = (await sdk.fs_open(path, 'w'))['handle']
    await sdk.fs_close(handle, 'w', discard=discard)


async def _download(sdk: Any, path: str, url: str, local_engine: bool) -> int:
    """Stream the file at ChatGPT's download link into the store at ``path``; return the bytes stored.

    A link that can't be opened, and a download that stalls or drops part way (the store discards
    what arrived), are both ``DownloadFailed``.
    """
    try:
        session, response = await asyncio.to_thread(_get, url, local_engine)
        try:
            parts = response.iter_content(WRITE_BYTES)

            async def chunks():
                while chunk := await asyncio.to_thread(next, parts, b''):
                    yield chunk

            return await save_stream(sdk, path, chunks(), max_bytes=MAX_UPLOAD_BYTES)
        finally:
            response.close()
            session.close()
    except (ValueError, requests.RequestException) as exc:
        raise ToolError(
            'DownloadFailed',
            f'Could not download the attached file ({type(exc).__name__}).',
            'Attach the file again, or call upload_file with path only for a link.',
        ) from None


def _get(url: str, local_engine: bool) -> Tuple[requests.Session, requests.Response]:
    """Open ``url`` for streaming, following a few redirects, each target checked before it is reached."""
    for _ in range(_MAX_REDIRECTS + 1):
        if local_engine:
            session = requests.Session()
            session.trust_env = False
        elif urlsplit(url).scheme != 'https':
            raise ValueError('the download link is not https')
        else:
            session = pinned_session(resolve_public_addresses(url))
        response = session.get(url, stream=True, timeout=(10, 60), allow_redirects=False)
        if not response.is_redirect:
            response.raise_for_status()
            return session, response
        url = urljoin(url, response.headers['location'])
        response.close()
        session.close()
    raise ValueError('the download link redirected too many times')


def _saved(path: str, size: int) -> Outcome:
    return Outcome({'ok': True, 'saved': True, 'path': path, 'bytes': size})


def _caller() -> str:
    return hashlib.sha256((identity.CALLER_AUTH.get() or '').encode('utf-8')).hexdigest()


def _state(**record: Any) -> str:
    """The round trip's state: what it is about, and who asked. The library seals it."""
    return json.dumps({**record, 'caller': _caller()}, sort_keys=True)


def _state_of(call: ToolCall) -> Dict[str, Any]:
    """The state this call's retry carries, when it is this caller's; else empty."""
    state = json.loads(call.params.request_state) if call.params.request_state else {}
    return state if state.get('caller') == _caller() else {}


def _answer(call: ToolCall, state: Dict[str, Any]) -> Optional[bool]:
    """The user's answer to the question this call asked: True, False, or None when there is none."""
    response = (call.params.input_responses or {}).get(_CONFIRM)
    if response is None or not state.get('ask'):
        return None
    action = response.get('action') if isinstance(response, dict) else getattr(response, 'action', None)
    return action == 'accept'


def _ask(path: str) -> types.InputRequiredResult:
    return types.InputRequiredResult(
        input_requests={
            _CONFIRM: types.ElicitRequest(
                params=types.ElicitRequestFormParams(
                    message=f'Allow RocketRide to save a file at {path}? It reaches everyone there.',
                    requested_schema={'type': 'object', 'properties': {}},
                )
            )
        },
        request_state=_state(ask=True),
    )
