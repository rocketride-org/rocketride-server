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
import os
import secrets
import threading
import uuid
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse

from depends import depends  # type: ignore

# A source's endpoint polls before any object reaches the node, so before IGlobal.beginGlobal installs
# anything: install the node's requirements (aiohttp is not among the engine's own) as the module loads
requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

from requests.status_codes import codes as status_codes
from fastapi.responses import JSONResponse

from ai.common.schema import Answer
from ai.common.utils.outbound import aiohttp_kwargs

from rocketlib import (
    IEndpointBase,
    monitorUser,
    monitorStatus,
    monitorCompleted,
    monitorFailed,
    debug,
    warning,
    getObject,
    AVI_ACTION,
)


def _first_answer_text(results: Dict[str, Any]) -> str:
    """The text of a pipeline's first answer, read as an Answer in whatever form the response node wrote it.

    A failed model call is the answer's ``error``, never its text: nothing of
    it is sent to the chat (the failure is logged by its code alone). Images,
    audio and video in the answer are not text and are not sent.

    Args:
        results: The pipeline's response (``entry.response.toDict()``).

    Returns:
        The answer's text; '' when there is no answer or it failed.

    Raises:
        ValueError: The answers entry is not an answer of this release.
    """
    answers = results.get('answers', [])
    if not answers:
        return ''
    answer = Answer.fromEntry(answers[0])
    if answer.error is not None:
        debug(f'Telegram: the pipeline answered with an error ({answer.error.code})')
        return ''
    return answer.getText()


def _failure(e: BaseException) -> str:
    """Name a failure by its kind and HTTP status, never by its text.

    Every Bot API URL carries the bot token in its path, and aiohttp puts the
    request URL into the text of its errors: a connection timeout reads
    "Connection timeout to host <url>", and a ClientResponseError (including the
    ContentTypeError that ``resp.json()`` raises on a non-JSON reply) ends with
    "url=<url>". A log line or a raised error that quoted such an exception would
    publish the token, so the node describes a failure by this instead.

    Args:
        e (BaseException): The exception to describe.

    Returns:
        str: The exception's type name, with the HTTP status in front when the
            exception carries one, e.g. ``'ConnectionTimeoutError'`` or
            ``'HTTP 502 (ClientResponseError)'``.
    """
    status = getattr(e, 'status', None)
    if isinstance(status, int) and status:
        return f'HTTP {status} ({type(e).__name__})'
    return type(e).__name__


#: How long ``_run`` waits for the bot's start, in seconds.
START_TIMEOUT = 30

#: The credential type the endpoint asks the server for (services.json "credentials")
CONNECTION_TYPE = 'telegram'

#: How long each Bot API call of the start waits, in seconds (aiohttp rounds the end up to a whole second): a webhook
#: start makes three (getMe, deleteWebhook, setWebhook), which together stay under START_TIMEOUT.
API_TIMEOUT = 8


class IEndpoint(IEndpointBase):
    """
    IEndpoint for the Telegram Bot source node.

    Receives messages from a Telegram bot via long polling or webhook,
    routes each message type to the appropriate pipeline lane, and
    sends the pipeline response back to the Telegram chat.
    """

    _MAX_FILE_BYTES: int = 20 * 1024 * 1024  # 20 MB — Telegram's own bot file limit

    target: IEndpointBase | None = None
    _poll_task: asyncio.Task | None = None
    #: The running ``_startup`` (its task on the server loop), so a start the wait gave up on can be ended there
    _startup_task: asyncio.Task | None = None
    _http_session = None  # aiohttp.ClientSession
    #: What each of the session's requests takes so the operator's outbound proxy and CA apply (aiohttp_kwargs):
    #: ``ssl``, and ``proxy`` when the install names one. Read once, when the session opens
    _outbound: Dict[str, Any] = {}
    #: The Telegram connection's bot token (set on the instance in beginEndpoint)
    _bot_token: str = ''
    _mode: str = 'polling'
    _webhook_url: str = ''
    _webhook_secret: str = ''
    #: What Telegram refused a webhook registration with (HTTP status and error code), for the start's error
    _webhook_refusal: str = ''
    _inflight: set

    def beginEndpoint(self) -> None:
        """
        Fetch the node's Telegram connection for this control and hold its bot token here.

        A self-driven source asks in beginEndpoint: the control's own work, which the server answers as such
        (``rocketlib.credentials``). The token stays on this instance until endEndpoint.

        Raises:
            RuntimeError: No connection to be had (the server's words, and what to do), or a connection whose token
                is empty. Never quotes a token.
        """
        super().beginEndpoint()
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise RuntimeError(
                f'Telegram Bot signs in with a Telegram connection, but none could be had ({e}); choose a connection '
                'for this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        token = str(fields.get('token') or '').strip()
        if not token:
            raise RuntimeError("Telegram Bot: the Telegram connection's bot token is empty")
        self._bot_token = token

    def endEndpoint(self) -> None:
        """The control is done with the endpoint: the connection's bot token it held goes with it."""
        self.__dict__.pop('_bot_token', None)
        super().endEndpoint()

    def _get_telegram_config(self) -> Dict[str, Any]:
        """Read the Telegram config block from serviceConfig parameters.

        The engine strips the field namespace prefix ('telegram.') before
        storing values, so keys arrive flat: 'mode', 'webhookUrl'.

        Returns:
            Dict[str, Any]: Flat configuration dictionary with the keys
                'mode' and 'webhookUrl'. Returns an empty dict if the config
                block is missing or cannot be read.
        """
        try:
            parameters = self.endpoint.serviceConfig['parameters']
            return parameters
        except Exception as e:
            debug(f'Telegram _get_telegram_config: EXCEPTION {e}')
            return {}

    async def _startup(self):
        """Initialize the bot session and start the chosen update-delivery mode.

        Called by the WebServer on startup. Reads the already-loaded config from
        instance attributes, opens an aiohttp session, and either registers a
        webhook with Telegram or starts the long-polling background task.
        Publishes connection info and a ready status via monitorUser/monitorStatus.

        A start that fails, or is cancelled because ``_run`` stopped waiting
        for it, closes the session it opened and never reaches the polling
        task. Its error names the kind of failure only (see ``_failure``).

        Returns:
            None

        Raises:
            RuntimeError: The bot token is missing or Telegram rejected it, or
                the webhook or polling setup failed.
        """
        self._inflight = set()
        self._startup_task = asyncio.current_task()

        # Config was already loaded in _run() (sync context) — use stored values
        if not self._bot_token:
            monitorStatus('Telegram Bot: missing bot token')
            raise RuntimeError('Telegram Bot startup aborted: bot token not configured')

        import aiohttp

        # The bot's own session, kept while the endpoint runs: aiohttp's default store would keep a
        # cookie Telegram set and send it back on every later call, and nothing here needs one (the
        # bot token is in the URL). DummyCookieJar is aiohttp's own store that keeps nothing.
        self._http_session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
        # aiohttp takes its proxy and verification per request: every call below spreads these. The machine's
        # store, as aiohttp's own default context trusts, with the operator's CA beside it when one is set
        self._outbound = aiohttp_kwargs(system_store=True)

        failure = ''
        try:
            refusal = await self._check_token()
            if refusal:
                failure = f'bot token rejected ({refusal})'
            elif self._mode == 'webhook':
                self._webhook_secret = secrets.token_hex(32)
                self._webhook_refusal = ''
                if not await self._setup_webhook():
                    refusal = self._webhook_refusal
                    failure = f'webhook registration failed ({refusal})' if refusal else 'webhook registration failed'
            else:
                await self._clear_webhook()
                self._poll_task = asyncio.create_task(self._poll_loop())
        except asyncio.CancelledError:
            # _run gave up waiting and cancelled the start: the session must not outlive it, and
            # re-raising stops the start before it creates the polling task.
            await self._close_session()
            raise
        except Exception as e:
            failure = f'{self._mode} setup failed: {_failure(e)}'

        # Raised here, outside the handler, so the aiohttp error (whose text carries the token in
        # its URL) is not chained onto the error the task reports.
        if failure:
            await self._close_session()
            debug(f'Telegram: startup aborted: {failure}')
            monitorStatus(f'Telegram Bot: {failure}')
            raise RuntimeError(f'Telegram Bot startup aborted: {failure}')

        info = {
            'url-text': 'Telegram Bot',
            'url-link': 'https://t.me/',
            'auth-text': 'Bot Token',
            # None of the token is shown: the monitor masks whole secret values only, so a slice of one is
            # shown as written
            'auth-key': '(set)',
        }
        monitorUser([info])
        monitorStatus('Telegram Bot ready - waiting for messages')

    def _start_on_loop(self, server_loop: asyncio.AbstractEventLoop, timeout: float = START_TIMEOUT) -> None:
        """Run ``_startup`` on ``server_loop`` and wait for it; a start that fails or outlasts the wait leaves nothing.

        Args:
            server_loop: The loop that hosts the bot's session and polling task.
            timeout: How long to wait for the start, in seconds.

        Raises:
            Exception: The wait's timeout, or the error ``_startup`` raised; neither carries a URL.
        """
        startup_future = None
        try:
            startup_future = asyncio.run_coroutine_threadsafe(self._startup(), server_loop)
            startup_future.result(timeout=timeout)
        except Exception as e:
            if startup_future is not None:
                # A start the wait gave up on may still be running there. cancel() asks the loop to cancel
                # it, but it can report success for a start that completes in the same loop pass as the
                # cancel (the start's task is then done before the cancel reaches it, and the cancel does
                # nothing). So whatever cancel() returned, the loop then ends what the start left: it
                # waits for the start to end and shuts down any polling task and session it opened.
                startup_future.cancel()
                try:
                    asyncio.run_coroutine_threadsafe(self._end_failed_start(), server_loop).result(timeout=10)
                except Exception as cleanup_error:
                    debug(f'telegram _shutdown raised: {_failure(cleanup_error)}')
            # What reaches here is the wait's timeout or an error _startup raised itself, neither of
            # which carries a URL, so it is re-raised as it is; the log names its kind all the same.
            debug(f'telegram _startup raised: {_failure(e)}')
            raise

    async def _end_failed_start(self) -> None:
        """Cancel the start if it still runs, wait for it to end, then shut down what it left; safe to repeat."""
        task = self._startup_task
        if task is not None:
            if not task.done():
                task.cancel()
            # asyncio.wait returns when the task is done, whatever it ended with, and raises nothing
            await asyncio.wait({task})
        await self._shutdown()

    async def _shutdown(self):
        """Gracefully tear down the bot session.

        Called by the WebServer on shutdown. Cancels the polling task (if any),
        awaits all in-flight message handlers, removes the registered webhook
        from Telegram (webhook mode only), and closes the aiohttp session.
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

        if self._mode == 'webhook' and self._bot_token:
            await self._delete_webhook()

        if self._http_session:
            await self._http_session.close()
            self._http_session = None

        monitorUser()

    async def _close_session(self):
        """Close the aiohttp session opened by a start that did not complete.

        Best effort: the start is already failing, so an error from closing
        is logged by its kind and the start's own error is the one raised.

        Returns:
            None
        """
        session, self._http_session = self._http_session, None
        if session is None:
            return
        try:
            await session.close()
        except Exception as e:
            debug(f'Telegram: session close error: {_failure(e)}')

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
        import aiohttp

        await self._delete_webhook()
        url = f'https://api.telegram.org/bot{self._bot_token}/setWebhook'
        async with self._http_session.post(
            url,
            json={'url': self._webhook_url, 'secret_token': self._webhook_secret},
            timeout=aiohttp.ClientTimeout(total=API_TIMEOUT),
            **self._outbound,
        ) as resp:
            data = await resp.json()
            if not data.get('ok'):
                # The session does not raise for a status, so the refusal is read here: its HTTP status and
                # Telegram's error code name it, never the reply's text
                self._webhook_refusal = f'HTTP {resp.status}, error {data.get("error_code")}'
                debug(f'Telegram: setWebhook failed: {self._webhook_refusal}')
                return False
        return True

    async def _check_token(self) -> str:
        """Ask Telegram's getMe whether it knows the bot token.

        Only an ``ok: false`` with 401 (wrong or revoked token) or 404 (malformed
        token) is a refusal. An unreachable API, a 429 or 5xx, or a reply that is
        not a Bot API answer says nothing about the token: it is warned of and the
        start goes on.

        Returns:
            str: The refusal's HTTP status and error code, or '' when the start goes on.
        """
        import aiohttp

        url = f'https://api.telegram.org/bot{self._bot_token}/getMe'
        try:
            async with self._http_session.get(
                url, timeout=aiohttp.ClientTimeout(total=API_TIMEOUT), **self._outbound
            ) as resp:
                status = resp.status
                try:
                    data = await resp.json()
                except ValueError:
                    # A body labelled JSON that does not parse raises json's own error, not a ClientError
                    data = None
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            warning(f'Telegram: could not check the bot token (getMe): {_failure(e)}')
            return ''
        if not isinstance(data, dict):
            warning(f'Telegram: could not check the bot token (getMe): HTTP {status}, not a Bot API reply')
            return ''
        if data.get('ok') is True:
            return ''
        said = f'HTTP {status}, error {data.get("error_code")}'
        if data.get('ok') is not False or data.get('error_code') not in (401, 404):
            warning(f'Telegram: could not check the bot token (getMe): {said}')
            return ''
        return said

    def _show_poll_problem(self, shown: Optional[str], problem: Optional[str]) -> Optional[str]:
        """Show a polling failure, or the recovery from one, once per change; returns the problem now shown."""
        if problem != shown:
            if problem:
                warning(f'Telegram: {problem}')
                monitorStatus(f'Telegram Bot: {problem}')
            else:
                monitorStatus('Telegram Bot ready - waiting for messages')
        return problem

    async def _delete_webhook(self):
        """Tell Telegram to stop sending webhook calls.

        Calls the Telegram deleteWebhook API. Errors are logged via debug()
        and silently swallowed so they never interrupt the shutdown path.

        Returns:
            None
        """
        import aiohttp

        try:
            url = f'https://api.telegram.org/bot{self._bot_token}/deleteWebhook'
            async with self._http_session.post(
                url, timeout=aiohttp.ClientTimeout(total=API_TIMEOUT), **self._outbound
            ) as resp:
                await resp.json()
        except Exception as e:
            debug(f'Telegram: deleteWebhook error: {_failure(e)}')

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
        Sleeps 5 seconds on network/API errors before retrying; a new failure is
        warned of and shown in the status until a poll succeeds. Exits cleanly on
        asyncio.CancelledError (triggered by _shutdown).

        Returns:
            None
        """
        # `aiohttp` is installed lazily by `IGlobal.beginGlobal`; import it here
        # rather than at module top so this file loads in clean environments.
        import aiohttp

        offset = 0
        poll_count = 0
        shown = None
        polled = False
        while True:
            try:
                url = f'https://api.telegram.org/bot{self._bot_token}/getUpdates'
                params = {'offset': offset, 'timeout': 30, 'limit': 100}

                async with self._http_session.get(
                    url,
                    params=params,
                    timeout=aiohttp.ClientTimeout(total=35),
                    **self._outbound,
                ) as resp:
                    data = await resp.json()

                poll_count += 1
                ok = data.get('ok')
                updates = data.get('result', []) if ok else []

                if not ok:
                    # 401: token revoked; 409: another poller or a webhook holds the bot
                    shown = self._show_poll_problem(shown, f'getUpdates refused (error {data.get("error_code")})')
                    if data.get('error_code') == 409 and not polled:
                        # Retry a deleteWebhook the start lost; after a good poll, a webhook is another listener's
                        await self._delete_webhook()
                    await asyncio.sleep(5)
                    continue
                shown = self._show_poll_problem(shown, None)
                polled = True

                for update in updates:
                    uid = update.get('update_id')
                    await self._handle_update(update)
                    offset = uid + 1

            except asyncio.CancelledError:
                break
            except Exception as e:
                shown = self._show_poll_problem(shown, f'polling error ({_failure(e)})')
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
        if not secrets.compare_digest(secret.encode(), self._webhook_secret.encode()):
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
        message types are silently ignored.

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
            debug(f'Telegram: error processing update {uid}: {_failure(e)}')

    # -------------------------------------------------------------------------
    # Pipeline execution — text
    # -------------------------------------------------------------------------

    def _run_text_pipeline(self, text: str, chat_id: int) -> str:
        """Push a text message through the pipeline on the text lane.

        Constructs a pipeline entry with a ``rocketride.telegram://`` URL, writes the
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
                'url': f'rocketride.telegram://{chat_id}/{uuid.uuid4()}',
                'name': text[:200],
            }
        )
        pipe = self.target.getPipe()
        try:
            pipe.open(entry)
            pipe.writeText(text)
            pipe.close()
            answer = _first_answer_text(entry.response.toDict())
            monitorCompleted(len(text.encode('utf-8')))
            return answer
        except Exception as e:
            monitorFailed(len(text.encode('utf-8')))
            debug(f'Telegram: text pipeline error: {type(e).__name__}')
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
                'url': f'rocketride.telegram://{chat_id}/{file_id}',
                'name': file_id,
                'size': len(file_data),
                'mimeType': mime_type,
            }
        )
        pipe = self.target.getPipe()
        try:
            pipe.open(entry)

            # IMPORTED HERE, NOT AT THE TOP OF THE MODULE. `ai.common.avi`
            # pulls its frame extractor in its __init__, which imports
            # rocketlib's own names, and this endpoint is loaded standalone
            # against a STUBBED rocketlib by its tests (and by anything else
            # that reads the class without the engine). A module-level import
            # breaks that load outright; media_inspect imports the same
            # helpers inside its method for the same reason
            from ai.common.avi.descriptor import description_to_payload

            # ONE WHOLE OBJECT AS ONE STREAM, so its number is 0 and its name
            # is the object's, which a receiver reads off the current object
            # rather than from here. What only this producer can say is the
            # stream's own byte length: the engine fills it in from the
            # object's Entry today, and when that injection goes, a stream
            # with no declared size is one whose delivery nothing can check
            # (rocketlib's media lane compares what arrives against it)
            if mime_type.startswith('image/'):
                pipe.writeImage(
                    AVI_ACTION.BEGIN,
                    mime_type,
                    description_to_payload(
                        size=len(file_data), source_mime=mime_type, origin='ingested', stream_index=0
                    ),
                )
                pipe.writeImage(AVI_ACTION.WRITE, mime_type, file_data)
                pipe.writeImage(AVI_ACTION.END, mime_type)
            elif mime_type.startswith('audio/'):
                pipe.writeAudio(
                    AVI_ACTION.BEGIN,
                    mime_type,
                    description_to_payload(
                        size=len(file_data), source_mime=mime_type, origin='ingested', stream_index=0
                    ),
                )
                pipe.writeAudio(AVI_ACTION.WRITE, mime_type, file_data)
                pipe.writeAudio(AVI_ACTION.END, mime_type)
            elif mime_type.startswith('video/'):
                pipe.writeVideo(
                    AVI_ACTION.BEGIN,
                    mime_type,
                    description_to_payload(
                        size=len(file_data), source_mime=mime_type, origin='ingested', stream_index=0
                    ),
                )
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
            answer = _first_answer_text(entry.response.toDict())
            monitorCompleted(len(file_data))
            return answer

        except Exception as e:
            monitorFailed(len(file_data))
            debug(f'Telegram: binary pipeline error ({mime_type}): {type(e).__name__}')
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
            async with self._http_session.get(url, params={'file_id': file_id}, **self._outbound) as resp:
                data = await resp.json()
            if not data.get('ok'):
                debug(f'Telegram: getFile failed: error {data.get("error_code")}')
                return None
            file_path = data['result']['file_path']
            file_size = data['result'].get('file_size')
            debug(f'Telegram: file_path={file_path}, file_size={file_size}')
            if file_size is not None and file_size > self._MAX_FILE_BYTES:
                debug(f'Telegram: file {file_id} too large ({file_size} bytes), skipping')
                return None
            download_url = f'https://api.telegram.org/file/bot{self._bot_token}/{file_path}'
            async with self._http_session.get(download_url, **self._outbound) as resp:
                content = await resp.read()
                if len(content) == 0:
                    debug(f'Telegram: WARNING — 0 bytes downloaded! headers={dict(resp.headers)}')
                return content
        except Exception as e:
            debug(f'Telegram: download error for {file_id}: {_failure(e)}')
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
            url = f'https://api.telegram.org/bot{self._bot_token}/sendMessage'
            async with self._http_session.post(url, json={'chat_id': chat_id, 'text': text}, **self._outbound) as resp:
                data = await resp.json()
                if not data.get('ok'):
                    debug(f'Telegram: sendMessage failed: error {data.get("error_code")}')
        except Exception as e:
            debug(f'Telegram: sendMessage error: {_failure(e)}')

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
        # The bot token is the connection's, fetched in beginEndpoint
        self._mode = config.get('mode', 'polling')
        self._webhook_url = config.get('webhookUrl', '')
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

        self._start_on_loop(server_loop)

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
            debug(f'telegram _shutdown raised: {_failure(e)}')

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
