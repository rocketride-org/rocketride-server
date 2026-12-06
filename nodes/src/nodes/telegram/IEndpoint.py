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

import asyncio
import secrets
import threading
import uuid
from collections.abc import Mapping
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse
from requests.status_codes import codes as status_codes
from fastapi.responses import JSONResponse

from rocketlib import (
    IEndpointBase,
    NoConnectionError,
    monitorUser,
    monitorStatus,
    monitorCompleted,
    monitorFailed,
    debug,
    getObject,
    AVI_ACTION,
)

from ai.egress.client import proxy_refusal

#: The authMode that runs on the node's telegram connection; any other value (or none) is the bot token path.
_CONNECTION_MODE = 'connection'

#: The root key of the node's config under which the server puts its connection's resolved value
#: (``rocketlib.config.CREDENTIAL_KEY``); a self-driven source's endpoint reads it from its serviceConfig.
_CREDENTIAL_KEY = 'credential'

#: What a connection-mode node with no connection says.
_NO_CONNECTION = (
    'Telegram Bot has no connection: its Authentication is Telegram Connection, so its bot token is held by '
    'a Telegram connection: choose one for this node in Settings > Agent Connections'
)

#: The message kinds that carry a file. In the connection mode no file is downloaded: Telegram serves a
#: file's bytes only from https://api.telegram.org/file/bot<token>/<path>, a second key prefix the
#: telegram connection cannot write (its one url placement is "/bot$token").
_FILE_KINDS = ('photo', 'document', 'audio', 'voice', 'video')

#: The reply a file message gets in the connection mode, so its sender is not left without an answer.
_FILES_NOT_READ = 'This bot reads text messages only; files sent to it are not read.'


class IEndpoint(IEndpointBase):
    """
    IEndpoint for the Telegram Bot source node.

    Receives messages from a Telegram bot via long polling or webhook,
    routes each message type to the appropriate pipeline lane, and
    sends the pipeline response back to the Telegram chat.

    Two authentication modes (the root setting ``authMode``):

    * ``settings`` (the default, and every pipe saved without the setting):
      the pipeline's Bot Token, sent by an aiohttp session straight to
      https://api.telegram.org/bot<token>/<method>, as always.
    * ``connection``: the node holds no token. Every Bot API call goes
      through the egress proxy on the node's telegram connection (an httpx
      client, ``self.server.async_http``), which writes the token into the
      call's path. Files are not downloaded in this mode (see
      :data:`_FILE_KINDS`): a file message gets :data:`_FILES_NOT_READ`.
    """

    _MAX_FILE_BYTES: int = 20 * 1024 * 1024  # 20 MB — Telegram's own bot file limit

    target: IEndpointBase | None = None
    _poll_task: asyncio.Task | None = None
    _http_session = None  # aiohttp.ClientSession (settings mode)
    _bot_token: str = ''
    _client = None  # httpx.AsyncClient on the node's connection at the egress proxy (connection mode)
    _account: Optional[Mapping] = None
    _auth_mode: str = 'settings'
    _mode: str = 'polling'
    _webhook_url: str = ''
    _webhook_secret: str = ''
    _inflight: set

    def _get_telegram_config(self) -> Dict[str, Any]:
        """Read the Telegram config block from serviceConfig parameters.

        The engine strips the field namespace prefix ('telegram.') before
        storing values, so keys arrive flat: 'botToken', 'mode', 'webhookUrl'.

        Returns:
            Dict[str, Any]: Flat configuration dictionary with keys such as
                'botToken', 'mode', and 'webhookUrl'. Returns an empty dict
                if the config block is missing or cannot be read.
        """
        try:
            parameters = self.endpoint.serviceConfig['parameters']
            return parameters
        except Exception as e:
            debug(f'Telegram _get_telegram_config: EXCEPTION {e}')
            return {}

    def _get_auth_mode(self) -> str:
        """Read the root setting ``authMode`` from the serviceConfig.

        A pipe saved before the setting existed holds none: it is in the
        settings mode, the bot token path, exactly as before.

        Returns:
            str: ``connection`` or ``settings``.
        """
        try:
            mode = self.endpoint.serviceConfig['authMode']
        except Exception:  # noqa: BLE001 - no such key (a pipe saved before the setting): the default
            return 'settings'
        return _CONNECTION_MODE if mode == _CONNECTION_MODE else 'settings'

    def _get_credential_account(self) -> Optional[Mapping]:
        """Read the node's connection, as the server resolved it, from the endpoint's serviceConfig.

        A self-driven source's endpoint is built from its task file, whose
        config for this component carries the connection's resolved value at
        its root under ``credential`` (written by the server, never by the
        pipeline, and only in the connection mode). It names this control and
        the proxy URL; it holds no token.

        Returns:
            Optional[Mapping]: The resolved value, or None when the config holds none.
        """
        try:
            account = self.endpoint.serviceConfig[_CREDENTIAL_KEY]
        except Exception:  # noqa: BLE001 - no such key, or no config at all: the node has no connection
            return None
        return account if isinstance(account, Mapping) else None

    async def _proxy_api(self, http_method: str, method: str, **kwargs: Any) -> Dict[str, Any]:
        """Call one Bot API method on the node's connection, through the egress proxy (connection mode).

        The client's base URL is the connection's at the proxy and its hook
        adds the connection's label and the engine's token; the proxy writes
        ``/bot<token>`` in front of the method's path. A request the proxy
        refuses itself (a method the connection does not allow, Telegram
        unreachable from the server) comes back as Telegram's own failures
        do, ``ok`` false, its ``description`` the proxy's sentence, which
        names the connection's type and what was refused, never the token.

        Args:
            http_method (str): ``GET`` or ``POST``.
            method (str): The Bot API method, such as ``sendMessage``.
            **kwargs: Further ``httpx.AsyncClient.request`` arguments
                (``json``, ``params``, ``timeout``).

        Returns:
            Dict[str, Any]: Telegram's answer (``{'ok': ..., 'result': ...}``),
                or ``{'ok': False, 'description': ...}`` for a refusal or an
                answer that is not a JSON object.
        """
        resp = await self._client.request(http_method, f'/{method}', **kwargs)
        refused = proxy_refusal(resp)
        if refused:
            return {'ok': False, 'description': f'refused by the egress proxy: {refused}'}
        try:
            data = resp.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return {'ok': False, 'description': f'HTTP {resp.status_code} with no Bot API answer'}
        return data

    async def _startup(self):
        """Initialize the bot session and start the chosen update-delivery mode.

        Called by the WebServer on startup. Reads the already-loaded config from
        instance attributes, opens an aiohttp session (settings mode) or builds
        the client on the node's connection at the egress proxy (connection
        mode), and either registers a webhook with Telegram or starts the
        long-polling background task.
        Publishes connection info and a ready status via monitorUser/monitorStatus.

        Returns:
            None

        Raises:
            NoConnectionError: Connection mode, and the node's config holds no connection.
            RuntimeError: Settings mode with no bot token, or webhook mode and
                Telegram did not accept the webhook.
        """
        self._inflight = set()

        if self._auth_mode == _CONNECTION_MODE:
            # The connection's URL and label at the proxy, with no token in either
            if self._account is None:
                monitorStatus('Telegram Bot: no connection')
                raise NoConnectionError(_NO_CONNECTION)
            self._client = self.server.async_http(self._account)
        else:
            # Config was already loaded in _run() (sync context) — use stored values
            if not self._bot_token:
                monitorStatus('Telegram Bot: missing bot token')
                raise RuntimeError('Telegram Bot startup aborted: bot token not configured')

            import aiohttp

            self._http_session = aiohttp.ClientSession()

        if self._mode == 'webhook':
            self._webhook_secret = secrets.token_hex(32)
            if not await self._setup_webhook():
                monitorStatus('Telegram Bot: webhook setup failed')
                raise RuntimeError('Telegram Bot startup aborted: webhook registration failed')
        else:
            await self._clear_webhook()
            self._poll_task = asyncio.create_task(self._poll_loop())

        if self._client is not None:
            # The token is the connection's: nothing of it is shown, not even its last characters
            info = {
                'url-text': 'Telegram Bot',
                'url-link': 'https://t.me/',
                'auth-text': 'Bot Token',
                'auth-key': 'held by the Telegram connection',
            }
        else:
            info = {
                'url-text': 'Telegram Bot',
                'url-link': 'https://t.me/',
                'auth-text': 'Bot Token (last 6 chars)',
                'auth-key': f'...{self._bot_token[-6:]}' if len(self._bot_token) >= 6 else '(set)',
            }
        monitorUser([info])
        monitorStatus('Telegram Bot ready - waiting for messages')

    async def _shutdown(self):
        """Gracefully tear down the bot session.

        Called by the WebServer on shutdown. Cancels the polling task (if any),
        awaits all in-flight message handlers, removes the registered webhook
        from Telegram (webhook mode only), and closes the aiohttp session
        (settings mode) or the connection's client (connection mode).
        Clears the monitor user-info panel via monitorUser.

        Returns:
            None
        """
        if self._poll_task:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
            self._poll_task = None

        if self._inflight:
            await asyncio.gather(*self._inflight, return_exceptions=True)

        if self._mode == 'webhook' and (self._bot_token or self._client is not None):
            await self._delete_webhook()

        if self._http_session:
            await self._http_session.close()
            self._http_session = None

        if self._client is not None:
            await self._client.aclose()
            self._client = None

        monitorUser()

    # -------------------------------------------------------------------------
    # Webhook management
    # -------------------------------------------------------------------------

    async def _setup_webhook(self) -> bool:
        """Register the webhook URL with Telegram.

        Deletes any previously registered webhook first, then calls the
        Telegram setWebhook API with the configured URL and a freshly
        generated HMAC secret token.

        Returns:
            bool: True if Telegram accepted the webhook registration,
                False if the configured URL is empty or Telegram returned
                an error response.
        """
        if not self._webhook_url:
            debug('Telegram: webhook mode selected but no webhook URL configured')
            return False
        await self._delete_webhook()
        if self._client is not None:
            # Connection mode. The secret_token is this run's own random value, which Telegram
            # echoes in the X-Telegram-Bot-Api-Secret-Token header of each update; not the bot token
            data = await self._proxy_api(
                'POST', 'setWebhook', json={'url': self._webhook_url, 'secret_token': self._webhook_secret}
            )
            if not data.get('ok'):
                debug(f'Telegram: setWebhook failed: {data}')
                return False
            return True
        url = f'https://api.telegram.org/bot{self._bot_token}/setWebhook'
        async with self._http_session.post(
            url, json={'url': self._webhook_url, 'secret_token': self._webhook_secret}
        ) as resp:
            data = await resp.json()
            if not data.get('ok'):
                debug(f'Telegram: setWebhook failed: {data}')
                return False
        return True

    async def _delete_webhook(self):
        """Tell Telegram to stop sending webhook calls.

        Calls the Telegram deleteWebhook API. Errors are logged via debug()
        and silently swallowed so they never interrupt the shutdown path.

        Returns:
            None
        """
        try:
            if self._client is not None:
                # Connection mode: through the proxy; a refusal is named in its words
                data = await self._proxy_api('POST', 'deleteWebhook')
                if not data.get('ok'):
                    debug(f'Telegram: deleteWebhook failed: {data}')
                return
            url = f'https://api.telegram.org/bot{self._bot_token}/deleteWebhook'
            async with self._http_session.post(url) as resp:
                await resp.json()
        except Exception as e:
            debug(f'Telegram: deleteWebhook error: {e}')

    async def _clear_webhook(self):
        """Clear any previously registered webhook before starting polling.

        Delegates to _delete_webhook to ensure Telegram does not try to POST
        updates to a stale URL while the node is operating in polling mode.

        Returns:
            None
        """
        await self._delete_webhook()

    # -------------------------------------------------------------------------
    # Long polling loop
    # -------------------------------------------------------------------------

    async def _poll_loop(self):
        """Background task: long-poll Telegram getUpdates indefinitely.

        Calls the Telegram getUpdates API in a continuous loop using a 30-second
        server-side timeout and a batch size of 100. Advances the offset after
        each processed update so acknowledged messages are not re-delivered.
        Sleeps 5 seconds on network/API errors before retrying. Exits cleanly on
        asyncio.CancelledError (triggered by _shutdown).

        Returns:
            None
        """
        # `aiohttp` is installed lazily by `IGlobal.beginGlobal`; import it here
        # rather than at module top so this file loads in clean environments.
        import aiohttp

        offset = 0
        poll_count = 0
        while True:
            try:
                params = {'offset': offset, 'timeout': 30, 'limit': 100}

                if self._client is not None:
                    # Connection mode: the same call through the proxy, the same 35-second limit
                    data = await self._proxy_api('GET', 'getUpdates', params=params, timeout=35.0)
                else:
                    url = f'https://api.telegram.org/bot{self._bot_token}/getUpdates'
                    async with self._http_session.get(
                        url,
                        params=params,
                        timeout=aiohttp.ClientTimeout(total=35),
                    ) as resp:
                        data = await resp.json()

                poll_count += 1
                ok = data.get('ok')
                updates = data.get('result', []) if ok else []

                if not ok:
                    debug(f'Telegram: getUpdates error response: {data}')
                    await asyncio.sleep(5)
                    continue

                for update in updates:
                    uid = update.get('update_id')
                    await self._handle_update(update)
                    offset = uid + 1

            except asyncio.CancelledError:
                break
            except Exception as e:
                debug(f'Telegram polling error: {e}')
                await asyncio.sleep(5)

    # -------------------------------------------------------------------------
    # Webhook route handler
    # -------------------------------------------------------------------------

    async def _webhook_handler(self, request):
        """FastAPI POST handler for incoming Telegram webhook calls.

        Validates the X-Telegram-Bot-Api-Secret-Token header against the
        instance secret, then dispatches the update to _handle_update as a
        fire-and-forget asyncio task tracked in _inflight.

        Args:
            request: The FastAPI/Starlette Request object containing the
                incoming HTTP POST data from Telegram.

        Returns:
            JSONResponse: ``{'ok': True}`` with HTTP 200 on success.
                ``{'ok': False}`` with HTTP 404 if webhook mode is not active,
                HTTP 403 if the secret token is invalid, or HTTP 500 if the
                request body cannot be parsed.
        """
        if self._mode != 'webhook' or not self._webhook_secret:
            debug('Telegram: webhook mode not enabled')
            return JSONResponse({'ok': False}, status_code=status_codes.not_found)

        secret = request.headers.get('X-Telegram-Bot-Api-Secret-Token', '')
        if secret != self._webhook_secret:
            return JSONResponse({'ok': False}, status_code=status_codes.forbidden)

        try:
            update = await request.json()
            task = asyncio.create_task(self._handle_update(update))
            self._inflight.add(task)
            task.add_done_callback(self._inflight.discard)
        except Exception as e:
            debug(f'Telegram webhook handler error: {e}')
            return JSONResponse({'ok': False}, status_code=status_codes.internal_server_error)

        return JSONResponse({'ok': True})

    # -------------------------------------------------------------------------
    # Update routing
    # -------------------------------------------------------------------------

    async def _handle_update(self, update: dict):
        """Route a Telegram update to the correct pipeline lane.

        Inspects the message payload to determine the content type (text,
        photo, document, audio, voice, or video) and calls the corresponding
        pipeline helper. Sends the pipeline reply back to the originating chat
        via _send_message if a non-empty answer is returned. Unsupported
        message types are silently ignored. In the connection mode a file
        message is not downloaded (see :data:`_FILE_KINDS`): its sender gets
        :data:`_FILES_NOT_READ`.

        Args:
            update (dict): A single Telegram Update object as returned by
                getUpdates or delivered via webhook. Must contain an
                'update_id' field and either a 'message' or 'edited_message'
                sub-object.

        Returns:
            None
        """
        uid = update.get('update_id')

        message = update.get('message') or update.get('edited_message')
        if not message:
            return

        chat_id = message.get('chat', {}).get('id')
        if not chat_id:
            return

        try:
            if 'text' in message:
                text = message['text']
                reply = await asyncio.to_thread(self._run_text_pipeline, text, chat_id)
            elif self._client is not None and any(kind in message for kind in _FILE_KINDS):
                # Connection mode: a file's bytes are served only under a second key prefix
                # (/file/bot<token>/...), which the connection cannot write
                debug(f'Telegram: update {uid} carries a file, which is not downloaded on a connection')
                reply = _FILES_NOT_READ
            elif 'photo' in message:
                file_id = message['photo'][-1]['file_id']
                reply = await self._run_file_pipeline(file_id, 'image/jpeg', chat_id)
            elif 'document' in message:
                doc = message['document']
                mime = doc.get('mime_type', 'application/octet-stream')
                reply = await self._run_file_pipeline(doc['file_id'], mime, chat_id)
            elif 'audio' in message:
                audio = message['audio']
                mime = audio.get('mime_type', 'audio/mpeg')
                reply = await self._run_file_pipeline(audio['file_id'], mime, chat_id)
            elif 'voice' in message:
                voice = message['voice']
                mime = voice.get('mime_type', 'audio/ogg')
                reply = await self._run_file_pipeline(voice['file_id'], mime, chat_id)
            elif 'video' in message:
                video = message['video']
                mime = video.get('mime_type', 'video/mp4')
                reply = await self._run_file_pipeline(video['file_id'], mime, chat_id)
            else:
                return
            if reply:
                await self._send_message(chat_id, reply)

        except Exception as e:
            debug(f'Telegram: error processing update {uid}: {e}')

    # -------------------------------------------------------------------------
    # Pipeline execution — text
    # -------------------------------------------------------------------------

    def _run_text_pipeline(self, text: str, chat_id: int) -> str:
        """Push a text message through the pipeline on the text lane.

        Constructs a pipeline entry with a ``telegram://`` URL, writes the
        plain text to the pipe, closes it, and extracts the first answer from
        the response. Reports byte counts to monitorCompleted/monitorFailed.
        This method is blocking and must be called via asyncio.to_thread.

        Args:
            text (str): The raw text content of the Telegram message.
            chat_id (int): The Telegram chat identifier, used to build the
                entry URL and to scope the pipeline execution.

        Returns:
            str: The first answer string produced by the pipeline, or an
                empty string if the pipeline produced no answers or raised
                an exception.
        """
        entry = getObject(
            obj={
                'url': f'telegram://{chat_id}/{uuid.uuid4()}',
                'name': text[:200],
            }
        )
        pipe = self.target.getPipe()
        try:
            pipe.open(entry)
            pipe.writeText(text)
            pipe.close()
            results = entry.response.toDict()
            answers = results.get('answers', [])
            monitorCompleted(len(text.encode('utf-8')))
            return answers[0] if answers else ''
        except Exception as e:
            monitorFailed(len(text.encode('utf-8')))
            debug(f'Telegram: text pipeline error: {e}')
            return ''
        finally:
            self.target.putPipe(pipe)

    # -------------------------------------------------------------------------
    # Pipeline execution — binary files (images, audio, video, documents)
    # -------------------------------------------------------------------------

    async def _run_file_pipeline(self, file_id: str, mime_type: str, chat_id: int) -> str:
        """Download a Telegram file and push it through the appropriate pipeline lane.

        Fetches the raw bytes for the given file_id via _download_telegram_file,
        then delegates to _run_binary_pipeline (run in a thread) to write the
        data to the correct lane based on the MIME type.

        Args:
            file_id (str): The Telegram file identifier returned in the message
                payload (photo, document, audio, voice, or video).
            mime_type (str): The MIME type of the file, used to select the
                correct pipeline lane (image/*, audio/*, video/*, or document).
            chat_id (int): The Telegram chat identifier, used to build the
                entry URL.

        Returns:
            str: The first answer string produced by the pipeline, or an
                empty string if the download failed or the pipeline produced
                no answers.
        """
        file_data = await self._download_telegram_file(file_id)
        if not file_data:
            return ''

        return await asyncio.to_thread(self._run_binary_pipeline, file_data, mime_type, file_id, chat_id)

    def _run_binary_pipeline(self, file_data: bytes, mime_type: str, file_id: str, chat_id: int) -> str:
        """Push binary file data through the appropriate pipeline lane.

        Constructs a pipeline entry with size and MIME type metadata, then
        writes the bytes using the lane-specific write method:
        writeImage / writeAudio / writeVideo for the respective media types,
        or writeTag* helpers for all other document types. Reports byte counts
        to monitorCompleted/monitorFailed.
        This method is blocking and must be called via asyncio.to_thread.

        Args:
            file_data (bytes): The raw binary content of the downloaded file.
            mime_type (str): The MIME type of the file, used to select the
                correct write method and pipeline lane.
            file_id (str): The Telegram file identifier, used to build the
                entry URL and as the entry name.
            chat_id (int): The Telegram chat identifier, used to build the
                entry URL.

        Returns:
            str: The first answer string produced by the pipeline, or an
                empty string if the pipeline produced no answers or raised
                an exception.
        """
        entry = getObject(
            obj={
                'url': f'telegram://{chat_id}/{file_id}',
                'name': file_id,
                'size': len(file_data),
                'mimeType': mime_type,
            }
        )
        pipe = self.target.getPipe()
        try:
            pipe.open(entry)

            if mime_type.startswith('image/'):
                pipe.writeImage(AVI_ACTION.BEGIN, mime_type)
                pipe.writeImage(AVI_ACTION.WRITE, mime_type, file_data)
                pipe.writeImage(AVI_ACTION.END, mime_type)
            elif mime_type.startswith('audio/'):
                pipe.writeAudio(AVI_ACTION.BEGIN, mime_type)
                pipe.writeAudio(AVI_ACTION.WRITE, mime_type, file_data)
                pipe.writeAudio(AVI_ACTION.END, mime_type)
            elif mime_type.startswith('video/'):
                pipe.writeVideo(AVI_ACTION.BEGIN, mime_type)
                pipe.writeVideo(AVI_ACTION.WRITE, mime_type, file_data)
                pipe.writeVideo(AVI_ACTION.END, mime_type)
            else:
                # Document (PDF, Word, etc.) — write as tagged data for the tags lane,
                # which connects to a Parser node downstream
                pipe.writeTagBeginObject()
                pipe.writeTagBeginStream()
                pipe.writeTagData(file_data)
                pipe.writeTagEndStream()
                pipe.writeTagEndObject()

            pipe.close()
            results = entry.response.toDict()
            answers = results.get('answers', [])
            monitorCompleted(len(file_data))
            return answers[0] if answers else ''

        except Exception as e:
            monitorFailed(len(file_data))
            debug(f'Telegram: binary pipeline error ({mime_type}): {e}')
            return ''
        finally:
            self.target.putPipe(pipe)

    # -------------------------------------------------------------------------
    # Telegram API helpers
    # -------------------------------------------------------------------------

    async def _download_telegram_file(self, file_id: str) -> bytes | None:
        """Resolve a Telegram file_id to its download URL and fetch the bytes.

        Calls the Telegram getFile API to obtain the server-side file path,
        enforces the _MAX_FILE_BYTES size limit, then downloads the file
        content in a single request.

        Args:
            file_id (str): The Telegram file identifier to resolve and download.

        Returns:
            bytes | None: The raw file content, or None if the getFile API call
                failed, the file exceeds _MAX_FILE_BYTES, or any network/HTTP
                error occurred.
        """
        try:
            url = f'https://api.telegram.org/bot{self._bot_token}/getFile'
            async with self._http_session.get(url, params={'file_id': file_id}) as resp:
                data = await resp.json()
            if not data.get('ok'):
                debug(f'Telegram: getFile failed for {file_id}: {data}')
                return None
            file_path = data['result']['file_path']
            file_size = data['result'].get('file_size')
            debug(f'Telegram: file_path={file_path}, file_size={file_size}')
            if file_size is not None and file_size > self._MAX_FILE_BYTES:
                debug(f'Telegram: file {file_id} too large ({file_size} bytes), skipping')
                return None
            download_url = f'https://api.telegram.org/file/bot{self._bot_token}/{file_path}'
            async with self._http_session.get(download_url) as resp:
                content = await resp.read()
                if len(content) == 0:
                    debug(f'Telegram: WARNING — 0 bytes downloaded! headers={dict(resp.headers)}')
                return content
        except Exception as e:
            debug(f'Telegram: download error for {file_id}: {e}')
            return None

    async def _send_message(self, chat_id: int, text: str):
        """Send a text reply back to a Telegram chat.

        Truncates the message to 4096 characters (Telegram's limit) before
        calling the sendMessage API. Errors are logged via debug() and
        silently swallowed so a failed reply never crashes the update handler.

        Args:
            chat_id (int): The Telegram chat identifier to send the message to.
            text (str): The reply text. Strings longer than 4096 characters
                are truncated with a trailing ellipsis.

        Returns:
            None
        """
        try:
            # Telegram message limit is 4096 chars; truncate if needed
            if len(text) > 4096:
                text = text[:4093] + '...'
            if self._client is not None:
                # Connection mode: through the proxy; a refusal is named in its words
                data = await self._proxy_api('POST', 'sendMessage', json={'chat_id': chat_id, 'text': text})
                if not data.get('ok'):
                    debug(f'Telegram: sendMessage failed: {data}')
                return
            url = f'https://api.telegram.org/bot{self._bot_token}/sendMessage'
            async with self._http_session.post(url, json={'chat_id': chat_id, 'text': text}) as resp:
                data = await resp.json()
                if not data.get('ok'):
                    debug(f'Telegram: sendMessage failed: {data}')
        except Exception as e:
            debug(f'Telegram: sendMessage error: {e}')

    # -------------------------------------------------------------------------
    # Server lifecycle
    # -------------------------------------------------------------------------

    def _run(self):
        """Register on the shared WebServer from ``node.py`` and block on shutdown.

        EaaS spawns this subprocess with ``--data_port=N``; ``node.py``
        bootstraps a shared :class:`WebServer` on the background event loop
        and exposes it as ``ai.node.shared_web_server``. We register our
        target endpoint and (in webhook mode) the inbound POST route on
        that server, then block on a shutdown event so ``scanObjects()``
        doesn't return.

        Note on cloud reachability: telegram webhook mode is inherently
        self-hosted-only regardless of routing. Cloud users share a
        multi-tenant engine and cannot expose their pipeline's
        subprocess port to Telegram; only polling mode works in cloud.
        See the project plan ("HTTP-over-DAP pattern" / "push-message
        source nodes") for the architectural reasoning.
        """
        # Read config HERE (sync context)
        config = self._get_telegram_config()
        self._auth_mode = self._get_auth_mode()
        if self._auth_mode == _CONNECTION_MODE:
            # The connection holds the token: a Bot Token the pipe still stores is never read
            self._account = self._get_credential_account()
            self._bot_token = ''
        else:
            self._bot_token = config.get('botToken', '')
        self._mode = config.get('mode', 'polling')
        self._webhook_url = config.get('webhookUrl', '')
        if self._auth_mode == _CONNECTION_MODE:
            debug(f'Telegram _run: mode={self._mode!r} connection_present={self._account is not None}')
        else:
            debug(f'Telegram _run: mode={self._mode!r} token_present={bool(self._bot_token)}')

        # Discover the shared server. The lazy attribute lookup is
        # required — node.py assigns to its module-level
        # `shared_web_server` at runtime, after this file has been
        # imported.
        from ai import node

        # Raises a self-explaining error if this process has no shared
        # server; without the guard the next line dies on `NoneType`.
        shared = node.require_shared_web_server('telegram')

        shared.app.state.target = self.target

        if self._mode == 'webhook':
            # Register the inbound POST route so Telegram's callback URL
            # resolves to our handler. Cloud users can't actually reach
            # this externally (see docstring) but the registration is
            # harmless and the route works for self-hosted users.
            webhook_path = urlparse(self._webhook_url).path or '/telegram/webhook'
            shared.add_route(webhook_path, self._webhook_handler, ['POST'], public=True)

        # Drive our lifespan startup hook on the SHARED server_loop —
        # not on a fresh asyncio.run() loop. _startup spawns a polling
        # task via `asyncio.create_task(self._poll_loop())`. That task
        # must outlive _startup itself (it runs for the whole pipeline
        # lifetime). If we ran _startup inside `asyncio.run()`, the
        # temporary loop would close when _startup returned and the
        # polling task would die with it. Scheduling on `server_loop`
        # (the existing daemon-thread loop that hosts the shared
        # WebServer) gives the polling task a stable home for the
        # duration of the subprocess.
        from ai.node import server_loop

        try:
            startup_future = asyncio.run_coroutine_threadsafe(self._startup(), server_loop)
            startup_future.result(timeout=30)
        except Exception as e:
            debug(f'telegram _startup raised: {e}')
            raise

        # Block scanObjects() until something signals shutdown. Today
        # nothing in the codebase sets this event in production — the
        # subprocess is killed by EaaS / `--autoterm` and the wait is
        # interrupted by process termination, mirroring how uvicorn's
        # `server.run()` blocked until the same external signal.
        self._shutdown_event = threading.Event()
        self._shutdown_event.wait()

        # Same pattern for shutdown — _shutdown cancels the polling
        # task and closes the aiohttp session, both of which were
        # created on server_loop, so the cancel/await must also run on
        # server_loop.
        try:
            shutdown_future = asyncio.run_coroutine_threadsafe(self._shutdown(), server_loop)
            shutdown_future.result(timeout=10)
        except Exception as e:
            debug(f'telegram _shutdown raised: {e}')

    def scanObjects(self, _path: str, _scanCallback: Callable[[Dict[str, Any]], None]):
        """Entry point called by the RocketRide engine to start the node.

        Stores the engine-provided target endpoint, then delegates to _run()
        which starts the WebServer (blocking). The ``_path`` and
        ``_scanCallback`` arguments are part of the IEndpointBase interface
        contract but are not used by this source node because it receives data
        via Telegram push rather than by scanning a file system path.

        Args:
            _path (str): Unused. Provided by the engine as the scan root path.
            _scanCallback (Callable[[Dict[str, Any]], None]): Unused. Provided
                by the engine as the callback for discovered objects.

        Returns:
            None
        """
        self.target = self.endpoint.target
        self._run()
