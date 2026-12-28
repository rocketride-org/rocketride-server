import asyncio
import contextlib
import logging
import re
import uuid
import weakref
from email.message import Message
from email.utils import collapse_rfc2231_value
from typing import Any, AsyncIterator, Callable, Dict, List, Mapping, Union, Optional, Coroutine, Set, Tuple
from pydantic import BaseModel
from rocketlib import Entry, getObject
from rocketlib.config import coerce
from ai.account.base import OutOfCreditsError, SubscriptionRequiredError
from ai.common.handshake_gate import handshake_gate
from ai.common.schema import AudioItem, ImageItem, MediaValue, Question, VideoItem
from ai.constants import CONST_HTTP_KEPT_MAX_BYTES, CONST_HTTP_UNPACK_WRITE_BYTES
from ai.web import WebServer, response, Request, Result, Header, formatException
from ai.modules.task.address import Target, check_endpoint_scope, format_target, parse_target
from ai.modules.task import refusal_log
from ai.modules.task.types import TaskError
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import UploadFile
from starlette.requests import ClientDisconnect
from rocketride import RocketRideClient
from rocketride.mixins.chat import (
    ATTACHMENT_FOLDER,
    MEDIA_EXTENSIONS,
    QUESTION_MIMETYPE,
    file_extension,
    tmp_file_name,
)
from .body import (
    BodyTooLarge,
    FormField,
    _amount,
    body_of,
    is_gzip,
    pieces_of,
    read_form,
    spooled,
    typed_field,
    unread_without_a_length,
    write_body,
)

# The codes the server refuses an object's open with: the target, the caller's
# rights, the plan and credits, the engine. Raised at the open, no node has
# seen the object. A refused parameter (TASK_PARAM_REJECTED) is not here: the
# docs describe it as the object's own failure, in a 200.
OPEN_REFUSED_CODES = frozenset(
    {
        TaskError.NOT_REGISTERED,
        TaskError.PERMISSION_DENIED,
        TaskError.INVALID_ARGUMENT,
        TaskError.SOURCE_REQUIRED,
        TaskError.AUTH_REQUIRED,
        TaskError.ENGINE_UNAVAILABLE,
        TaskError.ENGINE_START_FAILED,
        TaskError.STOPPED,
        TaskError.COMPLETED,
        SubscriptionRequiredError.code,
        OutOfCreditsError.code,
    }
)

_log = logging.getLogger(__name__)

# The item a file beside a form's question part is attached as, by the kind its media type names
_MEDIA_ITEMS = {'image': ImageItem, 'audio': AudioItem, 'video': VideoItem}

# The most bytes one file attached to a question may be: what the server keeps of a body it cannot stream
ATTACHMENT_MAX_BYTES = CONST_HTTP_KEPT_MAX_BYTES

# The most bytes the question part of a form with files may be, checked from its size before any of it is
# read: its media goes as file parts of the form, so the question is text, and it is parsed before anything
# runs. Provisional: the number is the product owner's to change
QUESTION_PART_MAX_BYTES = 4 * 1024 * 1024

# The most question parts parsed, or serialized, in worker threads at once; a request past them waits its turn
# without holding a thread. Provisional: the number is the product owner's to change
QUESTION_PARSE_SLOTS = 4

# The parse slots of each running event loop: an asyncio semaphore serves only the loop it first waits on
_PARSE_SLOTS: 'weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]' = weakref.WeakKeyDictionary()


def _parse_slots() -> asyncio.Semaphore:
    """The running loop's question parse slots, ``QUESTION_PARSE_SLOTS`` of them, made on its first use."""
    loop = asyncio.get_running_loop()
    slots = _PARSE_SLOTS.get(loop)
    if slots is None:
        slots = _PARSE_SLOTS[loop] = asyncio.Semaphore(QUESTION_PARSE_SLOTS)
    return slots


def _error_envelope(e: Exception) -> Dict[str, Any]:
    """
    The error envelope for ``e``, with the server's machine-readable code when it has one.

    The code (SUBSCRIPTION_REQUIRED, OUT_OF_CREDITS, TASK_*) crosses the DAP
    hop on the exception, so an HTTP caller classifies on it the way an SDK
    caller does.

    Args:
        e: The failure.

    Returns:
        ``{status: 'Error', error: {message, file?, lineno?, code?, mayHaveRun?}}``.
    """
    envelope = formatException(e).model_dump()
    code = getattr(e, 'code', None)
    if isinstance(code, str) and code and isinstance(envelope.get('error'), dict):
        envelope['error']['code'] = code
        # Whether it may have run in part: sending it again is then the caller's decision
        if (getattr(e, 'dap_result', None) or {}).get('mayHaveRun') is True:
            envelope['error']['mayHaveRun'] = True
    return envelope


def _refusal(e: Exception) -> Response:
    """
    The ``400`` a request that cannot be served answers with; ``413`` for a body too large to keep (``BodyTooLarge``).

    Args:
        e: Why it cannot.

    Returns:
        The error envelope (``_error_envelope``) as the response.
    """
    content = Result(**_error_envelope(e))
    return JSONResponse(
        content=content.model_dump(exclude_none=True), status_code=413 if isinstance(e, BodyTooLarge) else 400
    )


@contextlib.asynccontextmanager
async def _connected_client(client: RocketRideClient) -> AsyncIterator[RocketRideClient]:
    """Connect and disconnect ``client`` under the shared loopback handshake gate."""
    gate = handshake_gate()
    async with gate:
        try:
            await client.connect()
        except BaseException:
            # Release the unauthenticated socket before freeing the gate slot.
            with contextlib.suppress(Exception):
                await client.disconnect()
            raise
    try:
        yield client
    finally:
        acquired = False
        try:
            await gate.acquire()
            acquired = True
            await client.disconnect()
        except asyncio.CancelledError:
            if not acquired:
                with contextlib.suppress(Exception):
                    await client.disconnect()
            raise
        finally:
            if acquired:
                gate.release()


class DataResult(BaseModel):
    """
    Holds the data for tracking the number of objects requested, completed, and the status of each object.
    """

    objectsRequested: int = 0  # Tracks how many objects have been requested
    objectsCompleted: int = 0  # Tracks how many objects have been successfully processed
    resultTypes: Dict = {}
    objects: Dict[str, Optional[Dict]] = {}  # Dictionary mapping unique field names to pipe results


class RequestProcessing:
    """
    Processes incoming FastAPI requests and routes them through RocketRideClient.

    This class handles multipart form uploads and raw body streams by sending data directly
    through standalone pipes without temporary files or memory buffering.
    """

    def __init__(self, client: RocketRideClient, address: str, params: Optional[Dict[str, Any]] = None):
        """
        Initialize the RequestProcessing instance.

        Args:
            client: Connected RocketRideClient instance for processing data
            address: The task target (``[<root>/]developerId.pipelineId.source``) the
                data goes to — what the SDK sends in the token slot
            params: The caller's per-call parameters from the query string,
                reserved names refused and each value converted to its
                parameter's declared type (``_typed_params``). Every pipe the request
                opens carries them (raw stream, multipart file and string
                fields alike); the per-call allow-list in ``cmd_data`` checks
                them at the open, so a name the pipe does not expose is
                refused there (TASK_PARAM_REJECTED). They never ride the
                object metadata.
        """
        # The connection the data goes through, the target it goes to, and the
        # caller's own parameters for the call
        self._client = client
        self._token = address
        self.params: Dict[str, Any] = dict(params or {})

        # The pipes this request holds open right now, and whether its caller
        # has gone away: a caller who disconnects has every one of them aborted
        # (see _abort), because nobody is left to receive what they produce
        self._pipes: Set[Any] = set()
        self._abandoned = False
        # Set with _abandoned, so a wait for a parse slot ends when the caller goes
        self._gone = asyncio.Event()

        # The opens the server refused (OPEN_REFUSED_CODES): when every object
        # of the request is among them, the request itself is refused
        self._refused: List[Exception] = []

        # How many of this request's pipes opened: one that never opened ran
        # nothing, whatever refused it
        self._opened = 0

    async def _abort(self) -> None:
        """
        Abort the request because its caller has gone: cancel every pipe it holds open.

        The caller's HTTP connection is the only place the results could go, so
        the work stops instead of finishing for nobody. Each pipe is cancelled
        the way an SDK caller stops a request (``DataPipe.cancel``): the engine
        refuses the request's next node, and the close that follows only
        releases the pipe (``DataConn._close``): the text body it still holds
        is dropped, no END framing marks a partial stream whole, the object is
        failed, and the close answers ``TASK_CANCELLED``. A cancel that lands
        inside the close, while the text is worked on or the nodes flush their
        output, ends it the same way. A pipe that finishes opening after this
        is cancelled as it opens (see ``_pipe``).
        """
        # Step 1: remember that the caller has gone, so a pipe whose open is
        # still in flight is cancelled the moment it opens, and a wait for a parse slot ends
        self._abandoned = True
        self._gone.set()

        # Step 2: cancel every pipe open now. A pipe whose close finished in the
        # meantime, or whose engine close pass has begun (its close answers its
        # result), refuses the cancel; that is the race ending, not an error
        for pipe in list(self._pipes):
            try:
                await pipe.cancel()
            except Exception as e:
                self._client.debug_message(f'Could not cancel pipe {pipe.pipe_id} of an abandoned request: {e}')

    @contextlib.asynccontextmanager
    async def _pipe(self, metadata: Dict, mime_type: str) -> AsyncIterator[Any]:
        """
        Open a pipe for one object of this request, held where an abort can reach it.

        The SDK pipe's own context manager still opens and closes it; this
        only keeps the open pipe in ``self._pipes`` from its open until that
        context manager's exit has finished. The exit closes a pipe the block
        left open (the block failed before its own close), and a text body's
        pipeline work runs inside that close, so an abort must still reach it
        there.

        Args:
            metadata: The object's metadata for the open.
            mime_type: The object's MIME type.

        Yields:
            The open pipe.

        Raises:
            ClientDisconnect: The caller went away while the pipe was opening;
                the pipe has been cancelled and is closed on the way out.
        """
        # The pipe once open, so the way out can let go of it; None while the
        # open is in flight or if it failed
        held = None
        try:
            # The caller's query-string parameters go to every pipe the
            # request opens; None when the call had none
            async with await self._client.pipe(self._token, metadata, mime_type, params=self.params or None) as pipe:
                # Step 1: hold the pipe for the request, so an abort reaches it
                held = pipe
                self._pipes.add(pipe)
                self._opened += 1

                # Step 2: a caller who went away while this pipe was opening
                # missed it in the abort: cancel it now and send nothing
                if self._abandoned:
                    await pipe.cancel()
                    raise ClientDisconnect()
                yield pipe
        except Exception as e:
            # The open itself was refused: no node has seen the object. The
            # same code on a later write or close is the object's own failure
            if held is None and getattr(e, 'code', None) in OPEN_REFUSED_CODES:
                self._refused.append(e)
            raise
        finally:
            # Step 3: done or failed, and the SDK context manager's close has
            # finished: the pipe is no longer this request's to cancel
            if held is not None:
                self._pipes.discard(held)

    async def _abort_when_disconnected(self, request: Request) -> None:
        """
        Wait for the caller to go away, then abort the request.

        Started only once the request body has been read: until then the
        connection's messages ARE the body, and this would take them from the
        reader. From then on the next message the server delivers is the
        disconnect, held until the connection drops (uvicorn, and Starlette's
        middleware, do so), so this waits on it rather than polling.

        Args:
            request: The request, its body already read.
        """
        # Step 1: wait for the disconnect; with the body read nothing else arrives
        while (await request.receive()).get('type') != 'http.disconnect':
            pass

        # Step 2: nobody is left to receive the results, so stop producing them
        self._client.debug_message(f'The caller of "{self._token}" disconnected; aborting its request')
        await self._abort()

    @contextlib.asynccontextmanager
    async def _abort_on_disconnect(self, request: Request) -> AsyncIterator[None]:
        """
        Abort the request when its caller goes away while the block runs.

        Entered once the body has been read, around the work that produces
        the results (see ``_abort_when_disconnected``).

        Args:
            request: The request, its body already read.

        Yields:
            Nothing; the block is the work being watched.
        """
        # Step 1: watch the connection while the pipeline works on the request
        watcher = asyncio.create_task(self._abort_when_disconnected(request))
        try:
            yield
        finally:
            # Step 2: the work is over, or failed: stop watching before the
            # response goes out, so the watcher never outlives the request
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)

    async def _send_stream(
        self, request: Request, unique_key: str = 'body'
    ) -> tuple[str, Union[Dict, Exception], Entry]:
        """
        Send request stream directly through RocketRideClient.

        Args:
            request: The HTTP request containing the stream
            unique_key: Unique key for tracking this item

        Returns:
            tuple: (unique_key, result, obj) where unique_key is for mapping, result is processing result, obj is Entry
        """
        # Get metadata from headers: the type, with the charset the sender declared
        mime_type = self._getDeclaredMimeType(request.headers.get('Content-Type', 'application/octet-stream'))

        # Try to get filename from Content-Disposition header
        filename = None
        content_disposition = request.headers.get('Content-Disposition', '')
        if content_disposition:
            filename_match = re.search(r'filename[*]?=([^;]+)', content_disposition)
            if filename_match:
                filename = filename_match.group(1).strip('"\'')

        # Fallback filename
        if not filename:
            filename = f'stream-{str(uuid.uuid4())}'

        # Generate an object for tracking
        obj = getObject(filename)

        # A body whose length is not known before it ends, kept until it does
        spool: Optional[UploadFile] = None

        try:
            # The body's length: a packed body's is not the size of the object, and one beside
            # Transfer-Encoding counts for nothing, since the body ends where its chunks do
            size: Optional[int] = None
            content_length = request.headers.get('Content-Length')
            if content_length and not is_gzip(request.headers) and 'Transfer-Encoding' not in request.headers:
                try:
                    size = int(content_length)
                except ValueError:
                    pass
                # A negative length declares nothing: keep the body until it ends
                if size is not None and size < 0:
                    size = None

            # Any other body is kept until it ends: the engine takes the object's size at its open,
            # and the parser skips an object of size 0 as empty
            pieces = body_of(request, kept=size is None)
            if size is None:
                spool = await spooled(pieces)
                size = spool.size
                pieces = pieces_of(spool, CONST_HTTP_UNPACK_WRITE_BYTES)
            obj.size = obj.storeSize = size

            # Create object metadata
            obj_metadata = {
                'name': filename,
                'objectId': obj.objectId,
                'size': size,
            }

            self._client.debug_message(f'Starting stream for {filename} with MIME type: {mime_type}')

            # A kept body has been read to its end, so a caller who disconnects
            # is watched for from here: through the open, the write and the close.
            # A body still arriving is watched for once it has arrived
            kept = self._abort_on_disconnect(request) if spool is not None else contextlib.nullcontext()
            arrived = contextlib.nullcontext() if spool is not None else self._abort_on_disconnect(request)

            # Allocate a pipe with context manager
            async with kept, self._pipe(obj_metadata, mime_type) as pipe:
                self._client.debug_message(f'Opened pipe {pipe.pipe_id} for stream {filename}')

                # Stream the request body directly through the pipe. A caller
                # who disconnects mid-body leaves only part of the object: it is
                # aborted, never closed as if what arrived were the whole of it
                try:
                    total_bytes = await write_body(pipe, pieces, size)
                except ClientDisconnect:
                    await self._abort()
                    raise

                # Get result before context manager closes. A text body's
                # pipeline work runs inside this close, so a caller who
                # disconnects while it runs aborts it
                async with arrived:
                    results = await pipe.close()

                self._client.debug_message(
                    f'Successfully streamed {total_bytes} bytes for {filename} through pipe {pipe.pipe_id}'
                )

                return (unique_key, results, obj)

        except BodyTooLarge:
            # Too large to keep: nothing opened, and the request is refused as a whole (413)
            raise

        except Exception as e:
            # A body that broke off while it was kept (BrokenBody, ClientDisconnect) opened nothing
            self._client.debug_message(f'Error streaming {filename}: {str(e)}')
            return (unique_key, e, obj)

        finally:
            if spool is not None:
                await spool.close()

    async def _send_file(self, file: UploadFile, unique_key: str = '') -> tuple[str, Union[Dict, Exception], Entry]:
        """
        Send file content through RocketRideClient.

        Args:
            file: UploadFile to send
            unique_key: Unique key for tracking this item

        Returns:
            tuple: (unique_key, result, obj) where unique_key is for mapping, result is processing result, obj is Entry
        """
        # Generate an object for tracking
        filename = file.filename or f'upload_{str(uuid.uuid4())}'
        obj = getObject(filename)

        try:
            # Get MIME type and setup metadata: the part's type, with the charset it declared
            mime_type = self._getDeclaredMimeType(file.content_type or 'application/octet-stream')

            # Create object metadata; omit size when unknown
            obj_metadata: Dict[str, Any] = {
                'name': filename,
                'objectId': obj.objectId,
            }
            file_size = getattr(file, 'size', None)
            if file_size is not None:
                obj_metadata['size'] = file_size

            self._client.debug_message(f'Starting streaming upload for {filename} with MIME type: {mime_type}')

            # Allocate a pipe
            async with self._pipe(obj_metadata, mime_type) as pipe:
                self._client.debug_message(f'Opened pipe {pipe.pipe_id} for file {filename}')

                # Stream the file content directly through the pipe (no intermediate storage)
                total_bytes = await write_body(pipe, pieces_of(file), file_size)

                # Get result before context manager closes
                results = await pipe.close()

                # Output a message
                self._client.debug_message(
                    f'Successfully streamed {total_bytes} bytes for file {filename} through pipe {pipe.pipe_id}'
                )

                return (unique_key, results, obj)

        except Exception as e:
            self._client.debug_message(f'Error streaming file {filename}: {str(e)}')
            return (unique_key, e, obj)

    async def _send_bytes(
        self, content: bytes, mime_type: str = 'text/plain', filename: Optional[str] = None, unique_key: str = ''
    ) -> tuple[str, Union[Dict, Exception], Entry]:
        """
        Send bytes content through RocketRideClient.

        Args:
            content: Bytes content to send
            mime_type: MIME type for the content
            filename: Optional filename, generates UUID-based name if not provided
            unique_key: Unique key for tracking this item

        Returns:
            tuple: (unique_key, result, obj) where unique_key is for mapping, result is processing result, obj is Entry
        """
        # Generate filename if not provided
        if filename is None:
            filename = f'content-{str(uuid.uuid4())}'

        # Generate an object for tracking
        obj = getObject(filename=filename)

        try:
            # Update object metadata
            obj.size = len(content)
            obj.storeSize = obj.size

            # Allocate a pipe
            async with self._pipe(obj.toDict(), mime_type) as pipe:
                self._client.debug_message(
                    f'Opened pipe {pipe.pipe_id} for content "{filename}" with MIME type: {mime_type}'
                )

                # Write the content to pipe
                await pipe.write(content)

                # Get result before context manager closes
                results = await pipe.close()

                self._client.debug_message(f'Successfully processed content "{filename}" through pipe {pipe.pipe_id}')

                return (unique_key, results, obj)

        except Exception as e:
            self._client.debug_message(f'Error processing content "{filename}": {str(e)}')
            return (unique_key, e, obj)

    def _getMimeType(self, mimeType: str) -> str:
        """
        Extract and normalize the MIME type from a given raw MIME type string.

        Args:
            mimeType (str): The raw MIME type, which may include additional parameters.

        Returns:
            str: The normalized MIME type without any additional parameters.
        """
        return mimeType.split(';')[0].strip().lower()

    def _getDeclaredMimeType(self, mimeType: str) -> str:
        """
        The normalized MIME type an object's pipe opens with: the type, and the charset the sender declared.

        The charset is the one statement of how a text body is encoded, so it
        rides with the type to the data path, which routes on the type alone
        and hands the charset to the text decoder only; every other parameter
        is dropped. A type with no charset is the type alone, and the data
        path keeps its own detection for it.

        Args:
            mimeType (str): The raw Content-Type, which may carry parameters.

        Returns:
            str: ``type/subtype`` lowercased, followed by ``; charset=<value>``
            (unquoted, as declared) when the sender declared one.
        """
        # Step 1: the type itself, as routing and lane detection read it
        base = self._getMimeType(mimeType)

        # Step 2: the declared charset, read as the standard library reads a Content-Type header: a quoted
        # value is taken whole, so a ';' or a 'charset=' inside another parameter's quotes declares nothing
        # (as the data path reads it, data_conn.declared_charset)
        header = Message()
        header['content-type'] = mimeType
        value = header.get_param('charset')
        # An RFC 2231 value (charset*=) arrives as (encoding, language, text): the text is the charset
        if isinstance(value, tuple):
            value = collapse_rfc2231_value(value)
        # Single quotes are no MIME quoting, but senders write them; an empty value declares nothing
        charset = (value or '').strip().strip('"\'')
        return f'{base}; charset={charset}' if charset else base

    def _getMimeRequestType(self, request: Request) -> str:
        """
        Extract and normalize the MIME type from the request headers.

        Args:
            request: The FastAPI request object

        Returns:
            str: The normalized MIME type
        """
        mimeType = request.headers.get('Content-Type', 'application/octet-stream')
        return self._getMimeType(mimeType)

    def _processSingleResult(
        self, result: Union[Dict, Exception], obj: Entry, dataResults: DataResult, unique_key: str
    ):
        """
        Process the result of a single upload.

        Args:
            result: The processing result
            obj: The RocketRide object
            dataResults: The data results to update
            unique_key: The unique key for this item
        """
        if isinstance(result, Exception):
            # For failed uploads, add formatted exception to results dict
            dataResults.objects[unique_key] = _error_envelope(result)
        else:
            # Get the data returned (it was in binary)
            # Handle types if present
            result_types = result.pop('result_types', None)
            if result_types:
                for type_key in result_types:
                    dataResults.resultTypes[type_key] = result_types[type_key]

            # Say it was ok
            result['status'] = 'OK'

            # Put the pipe result directly in results dict with unique key
            dataResults.objects[unique_key] = result
            dataResults.objectsCompleted += 1

    async def _typed(self, field: FormField) -> Tuple[str, bytes]:
        """
        What a form part without a filename goes on as (``typed_field``).

        Args:
            field: The part.

        Returns:
            ``(mime type, bytes)`` for the part's pipe.
        """
        # A type that cannot be read names none: the part is text then, as it always was
        try:
            declared = self._getDeclaredMimeType(field.content_type)
        except (LookupError, ValueError):
            declared = ''
        # In a thread, so other requests get their turn between the parts of a large form. A JSON parse may
        # hold Python's lock while it runs, so a part of the full 1 MiB can still hold them up for a moment
        return await asyncio.to_thread(typed_field, declared, field.content, field.form_charset)

    def _is_question_part(self, value: Any) -> bool:
        """
        Whether a form part is marked as the question (``application/rocketride-question``), with a filename or without.

        Args:
            value: The part: a ``FormField``, an ``UploadFile``, or a string.

        Returns:
            True for a part whose own Content-Type is the question type; a field's name or text never makes one.
        """
        if isinstance(value, FormField):
            content_type = value.content_type
        elif isinstance(value, UploadFile):
            content_type = value.content_type or ''
        else:
            return False
        return self._getMimeType(content_type).startswith(QUESTION_MIMETYPE)

    async def _in_parse_slot(self, work: Callable[..., Any], *args: Any) -> Any:
        """
        Run ``work(*args)`` in a worker thread once one of the loop's question parse slots is free.

        At most ``QUESTION_PARSE_SLOTS`` parses or serializations of a question part
        hold a thread at once. The wait does not block the loop, and a request that
        stops waiting (its caller gone, ``_abort``, or its task cancelled) takes no slot.
        A request cancelled while its thread works keeps the slot until that thread ends.

        Args:
            work: The parse or serialization.
            args: Its arguments.

        Returns:
            What ``work`` returns.

        Raises:
            ClientDisconnect: The caller went away before a slot was free.
        """
        slots = _parse_slots()
        acquired = asyncio.ensure_future(slots.acquire())
        gone = asyncio.ensure_future(self._gone.wait())

        def give_up() -> None:
            """Leave the queue: a pending wait is cancelled (the semaphore keeps its slot), a slot already given is given back."""
            gone.cancel()
            if not acquired.cancel() and not acquired.cancelled():
                slots.release()

        try:
            await asyncio.wait({acquired, gone}, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:
            give_up()
            raise
        if self._abandoned:
            give_up()
            raise ClientDisconnect()
        gone.cancel()

        def ended(running: asyncio.Future) -> None:
            """Give the slot back once the thread has ended, and take its failure when nobody awaits it any more."""
            slots.release()
            if not running.cancelled():
                failure = running.exception()
                if failure is not None:
                    _log.debug('a question part failed in its worker thread: %r', failure)

        # The slot follows the thread, not this request: a request cancelled while its
        # thread works leaves, and the slot stays taken until that thread ends
        running = asyncio.ensure_future(asyncio.to_thread(work, *args))
        running.add_done_callback(ended)
        return await asyncio.shield(running)

    async def _question_part_bytes(self, unique_key: str, value: Any) -> bytes:
        """
        The question part's JSON: a field's bytes, or a file part read whole, at most ``QUESTION_PART_MAX_BYTES``.

        A field (a part without a filename) is held to 1 MiB by the form parser,
        which refuses a larger one with ``400``. A file part has been spooled by the
        form parser, which counted its size as it arrived: one over the limit is
        refused before any of it is read back into memory, and a part whose size
        was not counted is read to one byte past the limit and refused there.

        Args:
            unique_key: The part's key, for the refusal.
            value: The part (``_is_question_part``).

        Returns:
            Its bytes.

        Raises:
            BodyTooLarge: A file part larger than ``QUESTION_PART_MAX_BYTES``.
        """
        if isinstance(value, FormField):
            return value.content
        too_large = BodyTooLarge(
            f'The question part "{unique_key}" may be at most {_amount(QUESTION_PART_MAX_BYTES)}: '
            'send its images, audio and video as file parts of the form, not inside the question'
        )
        if (value.size or 0) > QUESTION_PART_MAX_BYTES:
            raise too_large
        # Read to one byte past the limit, for a part whose size was not counted
        content = await value.read(QUESTION_PART_MAX_BYTES + 1)
        if len(content) > QUESTION_PART_MAX_BYTES:
            raise too_large
        return content

    def _attachment_of(self, unique_key: str, value: Any) -> Optional[Tuple[str, str]]:
        """
        What a form part beside the question is attached as: the item kind and the media type.

        Only an image, audio or video file attaches. Its type is the part's own,
        or, when the part names none (or ``application/octet-stream``), the one
        its filename's extension names in the SDKs' table (``MEDIA_EXTENSIONS``).

        Args:
            unique_key: The part's key, for a refusal.
            value: The part.

        Returns:
            ``(kind, mime type)``; None for a file input left empty (no filename, no bytes), which a browser sends.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for a part that is not a file, or a file that is not media.
        """
        # Step 1: text is text, never an attachment: it belongs in the question itself
        if not isinstance(value, UploadFile):
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                f'The form part "{unique_key}" is not a file: beside a part marked {QUESTION_MIMETYPE} a form takes '
                'image, audio and video files only; put text in the question itself',
                field=unique_key,
            )
        if not value.filename and not value.size:
            return None

        # Step 2: the part's own type; else the one its extension names
        mime_type = self._getMimeType(value.content_type or '')
        if mime_type in ('', 'application/octet-stream'):
            extension = file_extension(value.filename)
            mime_type = next(
                (name for name, ext in MEDIA_EXTENSIONS.items() if extension and ext == extension), mime_type
            )

        # Step 3: only media attaches to a question
        kind = mime_type.split('/', 1)[0]
        if kind not in _MEDIA_ITEMS:
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                f'The file "{value.filename or unique_key}" is {mime_type or "of no type"}: only image, audio and '
                f'video files attach to a question ({QUESTION_MIMETYPE}); send other files in a form without a '
                'question part, where each is its own object',
                field=unique_key,
            )
        return kind, mime_type

    async def _store_attachment(self, unique_key: str, upload: UploadFile, mime_type: str) -> str:
        """
        Store one attached file in the caller's ``.tmp``, written in chunks through one write handle as it is read.

        The part was spooled by the form parser (in memory up to 1 MiB, on disk
        past it), so it is never held whole here. A write that fails partway is
        discarded, never committed.

        Args:
            unique_key: The part's key, for a refusal.
            upload: The part.
            mime_type: Its media type (``_attachment_of``), which names the extension.

        Returns:
            The client path it was stored at: ``.tmp/<unique id><extension>``.

        Raises:
            BodyTooLarge: The file is larger than ``ATTACHMENT_MAX_BYTES``.
            Exception: The store refused or failed.
        """
        # Step 1: too large by the size the parser counted, before anything is opened
        too_large = BodyTooLarge(
            f'The file "{upload.filename or unique_key}" is larger than the {ATTACHMENT_MAX_BYTES} bytes a file '
            'attached to a question may be'
        )
        if (upload.size or 0) > ATTACHMENT_MAX_BYTES:
            raise too_large

        # Step 2: a name of its own in .tmp's one layout, its extension the one its type names, else the file's own
        path = f'{ATTACHMENT_FOLDER}/{tmp_file_name(mime_type, upload.filename or "")}'

        # Step 3: written piece by piece on one handle; the close commits it
        handle = (await self._client.fs_open(path, 'w'))['handle']
        written = 0
        try:
            await upload.seek(0)
            while piece := await upload.read(CONST_HTTP_UNPACK_WRITE_BYTES):
                written += len(piece)
                if written > ATTACHMENT_MAX_BYTES:
                    raise too_large
                await self._client.fs_write(handle, piece)
            await self._client.fs_close(handle, 'w')
        except BaseException:
            # Discarded, so the file is never created; the server discards a handle left open when the connection ends
            with contextlib.suppress(Exception):
                await self._client.fs_close(handle, 'w', discard=True)
            raise
        self._client.debug_message(f'Stored {written} bytes of "{upload.filename or unique_key}" at {path}')
        return path

    async def _remove_attachments(self, paths: List[str]) -> None:
        """
        Delete the files this request stored for its question, which never ran: best effort.

        Args:
            paths: Their client paths.
        """
        for path in paths:
            try:
                await self._client.fs_delete(path)
            except Exception as e:
                self._client.debug_message(f'Could not remove {path}, stored for a question that never ran: {e}')

    async def _processQuestionForm(
        self, request: Request, keyed: List[Tuple[str, Any]], question_index: int
    ) -> DataResult:
        """
        Run a form with one question part as ONE question: every other part is a file attached to it.

        Each image, audio or video file is stored in the caller's ``.tmp`` and
        attached to the question as a media item by its path, in the order the
        parts were sent, before the pipe is opened. Then the question
        goes as one object on one pipe, and the request has one result, under
        the question part's key. Every part is checked before anything is
        stored: a part that is not a media file refuses the whole form, so
        nothing runs apart from the question and nothing is silently dropped.
        A request that fails before its pipe opens (a later file too large, a
        store that fails, the open refused, the caller gone) leaves none of
        its files behind.

        Args:
            request: The request, its form read whole.
            keyed: Every part, ``(unique key, value)``, in the order sent.
            question_index: The place of the one question part in ``keyed``. Its place, not its key, tells it
                apart: a part sent named ``image_0`` has the key the second of two parts named ``image`` gets.

        Returns:
            The result of the one object.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for a question that does not parse, a part that does not attach,
                files with a turn-mode question (``messages``), or a caller with no user (and so no ``.tmp``).
            BodyTooLarge: The question part, or a file, is too large.
        """
        dataResults = DataResult(objectsRequested=1)
        question_key, question_part = keyed[question_index]

        # Step 1: the question, parsed before anything is stored
        content = await self._question_part_bytes(question_key, question_part)
        try:
            # In a worker thread, a few at once: parsing a part near its limit takes about half a second, which
            # on the event loop would hold up every other caller. In a thread the loop takes its turns between
            # parses and while one waits for a slot; whether the parser also lets Python's lock go while it
            # runs is not relied on. The form has been read whole, so a caller who leaves while it waits for a
            # slot leaves the queue
            async with self._abort_on_disconnect(request):
                question = await self._in_parse_slot(Question.model_validate_json, content)
        except ClientDisconnect:
            raise
        except Exception as e:
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                f'The form part "{question_key}" is marked {QUESTION_MIMETYPE} and is not a question: {e}',
                field=question_key,
            ) from None

        # Step 2: every other part attaches, or the form is refused; in the order sent
        attachments = []
        for place, (unique_key, value) in enumerate(keyed):
            if place == question_index:
                continue
            attachment = self._attachment_of(unique_key, value)
            if attachment is not None:
                attachments.append((unique_key, value, *attachment))

        if attachments:
            # Step 3: media items cannot ride a turn-mode question, as Question.addItem refuses them
            if question.isTurn():
                raise TaskError(
                    TaskError.INVALID_ARGUMENT,
                    f'The question in "{question_key}" carries messages, and files attach to a question as items, '
                    'which cannot be used with messages: send the conversation in history',
                    field=question_key,
                )

            # Step 4: the files go to the caller's own .tmp, which a credential that names no user does not have
            account = getattr(request.state, 'account', None)
            if account is not None and not getattr(account, 'userId', ''):
                raise TaskError(
                    TaskError.INVALID_ARGUMENT,
                    "Files attached to a question are stored in the caller's .tmp, and this credential names no "
                    'user, so it has no .tmp: use a key that belongs to a user, or send the files without a question part',
                    field=question_key,
                )

        # The pipe's type: the question part's own, without its parameters
        mime_type = self._getMimeType(question_part.content_type or QUESTION_MIMETYPE)
        stored: List[str] = []
        try:
            # The form has been read whole: from here a caller who leaves aborts the request
            async with self._abort_on_disconnect(request):
                # Step 5: each file stored and attached, in the order sent
                for unique_key, upload, kind, media_type in attachments:
                    path = await self._store_attachment(unique_key, upload, media_type)
                    stored.append(path)
                    question.addItem(_MEDIA_ITEMS[kind](value=MediaValue(mimeType=media_type, path=path)))

                # A caller who left while the files were stored opens nothing
                if self._abandoned:
                    raise ClientDisconnect()

                # Step 6: the question, with its files, as one object on one pipe
                filename = f'{question_key}-{str(uuid.uuid4())}'
                body = (await self._in_parse_slot(question.model_dump_json)).encode('utf-8')
                unique_key, result, obj = await self._send_bytes(body, mime_type, filename, question_key)
        except BaseException:
            await self._remove_attachments(stored)
            raise

        # Step 7: a pipe that never opened ran nothing (an open the server refused, a per-call parameter
        # it rejected), so nothing it was given is kept
        if not self._opened:
            await self._remove_attachments(stored)
        self._processSingleResult(result, obj, dataResults, unique_key)
        return dataResults

    async def _processMultipart(self, request: Request) -> DataResult:
        """
        Process all form data fields using concurrent streaming, handling both files and strings.

        A form with exactly one part marked ``application/rocketride-question``
        and other parts is that one question, its files attached
        (``_processQuestionForm``); a form with more than one is refused. Any
        other form, a question part alone among them, runs each part as its
        own object.

        Args:
            request: The incoming HTTP request containing form data

        Returns:
            DataResult: Results of the processing operations with unique key mapping
        """
        self._client.debug_message('Processing multipart form data')
        dataResults = DataResult()

        try:
            # Extract form data from the request
            formData = await read_form(request)

            # Get all form items in exact submission order using multi_items()
            # This preserves the original order including duplicate keys
            all_items = list(formData.multi_items())

            if not all_items:
                self._client.debug_message('No form data found')
                return dataResults

            # Extract just the keys to count duplicates
            all_keys = [key for key, value in all_items]

            # First pass: count occurrences of each key
            key_counts = {}
            for key in all_keys:
                key_counts[key] = key_counts.get(key, 0) + 1

            # Second pass: create unique keys in submission order
            key_counters = {}  # Track current counter for each key
            keyed: List[Tuple[str, Any]] = []

            for key, value in all_items:
                # Determine unique key based on whether this key appears multiple times
                if key_counts[key] > 1:
                    # Key appears multiple times, use counter
                    if key not in key_counters:
                        key_counters[key] = 0
                    else:
                        key_counters[key] += 1
                    unique_key = f'{key}_{key_counters[key]}'
                else:
                    # Key is unique, use as-is
                    unique_key = key
                keyed.append((unique_key, value))

            # A form with ONE part marked as a question and other parts is that question, its files attached to
            # it: one object, one run. More than one cannot say which the files belong to. A question
            # part alone has nothing to attach: it is its own object below, its bytes as sent, as before
            question_places = [place for place, (_key, value) in enumerate(keyed) if self._is_question_part(value)]
            question_keys = [keyed[place][0] for place in question_places]
            if len(question_keys) > 1:
                raise TaskError(
                    TaskError.INVALID_ARGUMENT,
                    f'A form may hold one part marked {QUESTION_MIMETYPE}, the question its files are attached to; '
                    f'this one holds {len(question_keys)} ({", ".join(question_keys)}): send each question on its own',
                    field=question_keys[1],
                )
            if question_keys and len(keyed) > 1:
                return await self._processQuestionForm(request, keyed, question_places[0])

            # No question part: every part is its own object, on its own pipe
            form_items = []
            for unique_key, value in keyed:
                if isinstance(value, UploadFile):  # It's a file upload
                    form_items.append(('file', unique_key, value))
                elif isinstance(value, FormField):  # It's a part without a filename, with the type it names
                    form_items.append(('field', unique_key, await self._typed(value)))
                else:  # It's a string value
                    form_items.append(('string', unique_key, str(value)))

            # Track the requests
            dataResults.objectsRequested = len(form_items)

            self._client.debug_message(f'Starting concurrent streaming for {len(form_items)} form fields')

            # Create coroutines for concurrent processing
            send_coroutines: List[Coroutine] = []
            for item_type, unique_key, value in form_items:
                if item_type == 'file':
                    coro = self._send_file(value, unique_key)
                else:
                    # Use the unique key as part of the filename for better identification
                    filename = f'{unique_key}-{str(uuid.uuid4())}'
                    if item_type == 'field':
                        mime_type, content_bytes = value
                    else:  # item_type == 'string'
                        mime_type, content_bytes = 'text/plain', str(value).encode('utf-8')
                    coro = self._send_bytes(content_bytes, mime_type, filename, unique_key)

                send_coroutines.append(coro)

            # Execute all coroutines concurrently. The form has been read whole,
            # so from here a caller who disconnects aborts every pipe still running
            async with self._abort_on_disconnect(request):
                keyed_results = await asyncio.gather(*send_coroutines, return_exceptions=False)

            # Process results
            for unique_key, result, obj in keyed_results:
                self._processSingleResult(result, obj, dataResults, unique_key)

            self._client.debug_message(f'Completed concurrent streaming for {len(form_items)} form fields')

        except Exception as e:
            self._client.debug_message(f'Error in concurrent streaming form processing: {e}')
            raise e

        return dataResults

    async def _processSingle(self, request: Request) -> DataResult:
        """
        Process a single request by streaming the body directly to pipe.

        Args:
            request: The HTTP request containing the data to process

        Returns:
            DataResult: Results of the processing operation
        """
        self._client.debug_message('Processing single request - streaming body to pipe')
        dataResults = DataResult()
        dataResults.objectsRequested = 1

        try:
            unique_key, result, obj = await self._send_stream(request, 'body')
            self._processSingleResult(result, obj, dataResults, unique_key)
        except BodyTooLarge:
            raise
        except Exception as e:
            obj = getObject(filename=f'error-{str(uuid.uuid4())}')
            self._processSingleResult(e, obj, dataResults, 'error')

        return dataResults

    async def process(self, request: Request) -> Union[response, Dict]:
        """
        Process an incoming request by routing it through RocketRideClient using streaming.

        Two simple paths:
        1. Multipart form data -> process form fields
        2. Everything else -> stream request body directly to pipe

        Args:
            request: The FastAPI request containing the data to process

        Returns:
            Union[response, Dict]: The response containing processing results with unique key mapping;
            ``400`` when the server refused every object at its open (``OPEN_REFUSED_CODES``), or
            when the request cannot be read; ``413`` for a body without a length too large to keep
        """
        try:
            # Get the MIME type from the request to determine processing method
            mimeType = self._getMimeRequestType(request)

            self._client.debug_message(f'Processing request with MIME type: {mimeType} for "{self._token}"')

            # Simple routing logic: multipart form or raw stream
            if mimeType == 'multipart/form-data':
                self._client.debug_message('Routing to multipart form data processing')
                results = await self._processMultipart(request)
            else:
                self._client.debug_message('Routing to single request processing')
                results = await self._processSingle(request)

            # Every object refused at its open: nothing ran, so the request
            # answers as a refusal, not as a success whose objects all failed.
            # The per-object results stay beside the error
            if self._refused and len(self._refused) == results.objectsRequested:
                error = next(iter(results.objects.values()))['error']
                content = Result(status='Error', data=results.model_dump(), error=error)
                return JSONResponse(content=content.model_dump(exclude_none=True), status_code=400)

            return response(results.model_dump())

        except Exception as e:
            self._client.debug_message(f'Error in request processing: {e}')
            return _refusal(e)


# Query-string names that are NOT parameters: addressing and credentials
# never ride the query string on this door. ``teamId``/``runKind`` (rung
# selectors) are unreachable by design — a root in the path names the rung
# — ``auth`` is retired (log-exposed) and ``token`` is the path.
RESERVED_QUERY_NAMES = frozenset({'teamId', 'runKind', 'auth', 'token'})

# The declared types a query-string value converts to; every other type
# (text, an enum of text) takes the value as sent.
_TYPED_SCALARS = frozenset({'number', 'integer', 'boolean'})


def _target_of(request: Request) -> Target:
    """
    The task target this request names: the path, else the ONE endpoint a scoped key carries.

    ``/webhook/{address:path}`` and ``/task/data/{address:path}`` take the
    whole target grammar (plan 3.5): a bare dotted address
    (``acme.docBrain.parsePDF``) walks the key owner's ladder, a rooted one
    names its rung (``@Production/acme.billing.webhook_1``,
    ``=team/<tid>/acme.billing.webhook_1``; ``@`` and ``=`` are legal in a
    URL path, and the path converter keeps the root's ``/``). The bare
    ``/webhook`` is allowed ONLY when the key carries exactly one exact
    ``endpoints`` entry: the key already names the pipe, so the path need
    not repeat it; a full key (or an any-source scope) must give the address.

    Args:
        request: The authenticated request (``request.state.account`` set).

    Returns:
        The parsed target (resolved by the DAP side, under the caller).

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` when neither names an address,
            or the path is not a target.
    """
    path = request.path_params.get('address')
    if path:
        return parse_target(str(path))
    endpoints = getattr(request.state.account, 'endpoints', None)
    if endpoints and len(endpoints) == 1 and not str(endpoints[0]).endswith('.*'):
        return parse_target(str(endpoints[0]))
    raise TaskError(
        TaskError.INVALID_ARGUMENT,
        'A task address is required: POST /webhook/{developerId.pipelineId.source} '
        '(the bare /webhook serves only a key scoped to exactly one endpoint)',
        field='address',
    )


def _query_of(request: Request) -> List[Tuple[str, str]]:
    """
    The query string's ``(name, value)`` pairs, every occurrence kept, in the order sent.

    Reserved names are refused outright (never silently dropped): a request
    that tries to steer the rung or carry a credential in the URL is an
    error, not a different call.

    Args:
        request: The incoming request.

    Returns:
        The pairs as text; a repeated name appears once per occurrence.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` naming the reserved parameter.
    """
    pairs: List[Tuple[str, str]] = []
    for name, value in request.query_params.multi_items():
        # A reserved name refuses the whole request, before any connection opens
        if name in RESERVED_QUERY_NAMES:
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                f'{name!r} is not a parameter on this door: the address rides the path and the '
                'credential the Authorization header',
                field=name,
            )
        pairs.append((str(name), str(value)))
    return pairs


def _from_text(text: str, declared: Mapping[str, Any]) -> Any:
    """
    One query-string value as the type its parameter (or list item) declares.

    Args:
        text: The value as sent.
        declared: The parameter's or the item's declaration; its ``type`` decides.

    Returns:
        The converted value (``rocketlib.config.coerce``): a number, an
        integer or a boolean when the text is one, else the text unchanged,
        which the open's value check then refuses with its own message.
        None for empty text on a number, integer or boolean: no value.
    """
    # Step 1: empty text is no value for a number, integer or boolean, as the
    # validator counts it; it is left out, so the pipe's configured value
    # stands, rather than set as text into a typed leaf
    if declared.get('type') in _TYPED_SCALARS and not text.strip():
        return None

    # Step 2: the declared type, where the text parses as one
    return coerce(text, declared)


def _typed_params(pairs: List[Tuple[str, str]], declared: List[Mapping[str, Any]]) -> Dict[str, Any]:
    """
    The per-call params from the query string, each value converted to its parameter's declared type.

    A list parameter takes every occurrence of its key, in order, each item
    converted by the list's item type (``?tags=a&tags=b`` is ``['a', 'b']``,
    ``?tags=a`` is ``['a']``). Any other parameter takes one occurrence: a
    repeated key is refused, never decided by which value came last. A text
    parameter keeps its text as sent (``?code=007`` is ``'007'``). A name
    the pipeline does not declare goes on as text, last value, and the
    open's name check refuses it as it refuses any unknown name.

    Args:
        pairs: The query string's ``(name, value)`` pairs (``_query_of``).
        declared: The pipeline's parameters as ``interfaces()`` describes
            them: ``[{name, type?, items?, ...}]``.

    Returns:
        ``name -> value`` for the open's ``params``.

    Raises:
        TaskError: ``TASK_PARAM_REJECTED`` naming a single-value parameter
            whose key was repeated.
    """
    # Step 1: what the pipeline declares, by public name
    by_name = {
        entry['name']: entry for entry in declared if isinstance(entry, Mapping) and isinstance(entry.get('name'), str)
    }

    # Step 2: every occurrence of each name, in the order sent
    texts: Dict[str, List[str]] = {}
    for name, value in pairs:
        texts.setdefault(name, []).append(value)

    params: Dict[str, Any] = {}
    for name, values in texts.items():
        # Step 3: a name the pipeline does not declare goes on as text; the
        # open's name check is the one that refuses it
        entry = by_name.get(name)
        if entry is None:
            params[name] = values[-1]
            continue

        # Step 4: a list takes every occurrence, each by the list's item type;
        # an empty occurrence of a typed item is no item
        if entry.get('type') == 'array':
            items = entry.get('items') if isinstance(entry.get('items'), Mapping) else {}
            converted = [_from_text(value, items) for value in values]
            params[name] = [item for item in converted if item is not None]
            continue

        # Step 5: any other parameter takes one value; a second occurrence is
        # refused rather than one of them chosen in silence
        if len(values) > 1:
            reason = f'takes one value, got {len(values)}; repeat a key only for a list parameter'
            raise TaskError(
                TaskError.PARAM_REJECTED,
                f'params rejected: {name!r} {reason}',
                errors=[{'name': name, 'reason': reason}],
            )
        value = _from_text(values[0], entry)
        if value is not None:
            params[name] = value
    return params


async def _params_of(client: RocketRideClient, address: str, pairs: List[Tuple[str, str]]) -> Dict[str, Any]:
    """
    The caller's per-call params from the query string, typed as the target pipeline declares them.

    The declaration is the one the open checks the values against:
    ``interfaces()`` resolves the address the way the open does
    (``TaskServer.resolve_target``, read mode, under the caller) and
    describes the parameters of what answers (``describe_parameters``).
    Only this door converts: an SDK caller sends typed values, and the open
    keeps refusing a string for an integer from it.

    Args:
        client: The loopback client, connected as the caller.
        address: The task target the data goes to.
        pairs: The query string's pairs (``_query_of``).

    Returns:
        ``name -> value``; empty when the query string is.

    Raises:
        TaskError: ``TASK_PARAM_REJECTED`` for a repeated single-value key.
    """
    # Step 1: no query string, no params, and no round trip for a declaration
    if not pairs:
        return {}

    # Step 2: the declared parameters. A target the caller cannot reach is
    # refused by the open, which runs the same resolver and every gate, and
    # its refusal carries the code; this door does not answer for it first,
    # and the values go on as text
    try:
        declared = (await client.interfaces(address)).get('parameters') or []
    except Exception as e:
        client.debug_message(f'No parameter declaration for "{address}": {e}')
        declared = []

    # Step 3: each value as its parameter's declared type
    return _typed_params(pairs, declared)


async def task_Data(
    request: Request,
    authorization: Optional[str] = Header(
        None,
        description='The account API key (rr_) as a Bearer credential. Header ONLY: there is no '
        'query-string credential on this door.',
    ),
) -> Response:
    r"""
    Process data uploads through RocketRide pipelines.

    ONE path form: the task target, bare or rooted (``/task/data/{address:path}``,
    alias ``/webhook/{address:path}``). The door runs the same account ->
    resolver -> permission path as the DAP ``send``: the caller's account
    resolves the target (``TaskServer.resolve_target``: the ladder for a
    bare address, one rung for a rooted one), a scoped key is held to its
    ``endpoints``, and the caller is who pays.

    This endpoint handles two types of uploads:
    1. Multipart form data with files and text fields: each part its own
       object; but a form with one part marked ``application/rocketride-question``
       is ONE question, its image, audio and video files stored in the
       caller's ``.tmp`` and attached to it by path, in the order sent
    2. Raw request body streams (PUT/POST with direct content)

    A question's inline media (base64 ``data`` in an item or a history entry)
    is stored in the caller's ``.tmp`` on arrival and passed on by path
    (``ai.modules.data.question_media``).

    Query-string parameters are per-call parameters (the reserved names
    ``teamId``/``runKind``/``auth``/``token`` are refused), each converted
    to the type its public parameter declares; a list parameter takes
    every occurrence of its key (``_typed_params``).

    Args:
        request (Request): The FastAPI request object
        authorization (str): ``Bearer <rr_ key>``; the ONLY place a credential
            is accepted. Machine webhooks use the owner's SCOPED key
            (``permissions=['task.data'], endpoints=[address]``).

    Example Usage:
        # Multipart form upload
        curl -X POST "http://localhost:8000/webhook/acme.docBrain.parsePDF"              -H "Authorization: Bearer $ROCKETRIDE_APIKEY"              -F "file=@document.pdf"              -F "question=What is this about?"

        # One question with two pictures attached, in this order
        curl -X POST "http://localhost:8000/webhook/acme.vision.chat"              -H "Authorization: Bearer $ROCKETRIDE_APIKEY"              -F 'question={"questions":[{"text":"What changed?"}]};type=application/rocketride-question'              -F "before=@before.png"              -F "after=@after.png"

        # Raw stream upload (PUT or POST)
        curl -X PUT "http://localhost:8000/task/data/acme.docBrain.parsePDF"              -H "Authorization: Bearer $ROCKETRIDE_APIKEY"              -H "Content-Type: application/pdf"              -H "Content-Disposition: attachment; filename=document.pdf"              --data-binary @document.pdf

        # A rooted address names one rung: the Production team's publication only
        curl -X POST "http://localhost:8000/webhook/@Production/acme.billing.webhook_1"              -H "Authorization: Bearer $ROCKETRIDE_APIKEY"              -H "Content-Type: text/plain"              -d "Some text content"

        # A key scoped to exactly one endpoint may omit the address
        curl -X POST "http://localhost:8000/webhook"              -H "Authorization: Bearer $ROCKETRIDE_APIKEY"              -H "Content-Type: text/plain"              -d "Some text content"
    """
    loopback_token: Optional[str] = None
    server: Optional[WebServer] = None
    address = None

    try:
        # Step 1: the target (path, or the scoped key's one endpoint) and
        # the query string — both refused before any connection opens
        target = _target_of(request)
        address = format_target(target)
        pairs = _query_of(request)
        # A body packed in a way this server cannot unpack is refused here too
        is_gzip(request.headers)

        # Step 2: a scoped key is bound to its endpoints here, before the
        # request ever reaches the engine: the dotted address, a root being a
        # selector (a control id is re-checked by its own lookup)
        if target.address is not None:
            check_endpoint_scope(getattr(request.state.account, 'endpoints', None), target.dotted)

        # Get the WebServer instance from application state
        server = request.app.state.server
        port = server.get_port()

        # Hand the already-authenticated AccountInfo across the loopback WebSocket
        # via a single-use in-process token so the loopback connect never re-runs
        # full authentication or UI app-manifest scans.
        mint = getattr(server, 'mint_loopback_auth', None)
        loopback_auth = mint(request.state.account) if isinstance(server, WebServer) and callable(mint) else None
        if isinstance(loopback_auth, str):
            loopback_token = loopback_auth
            auth_credential = loopback_auth
        else:
            auth_credential = request.state.account.auth

        # Create RocketRideClient instance for data streaming operations,
        # authenticated as the caller: the DAP side resolves the address
        # under this account and checks task.data on every call
        client = RocketRideClient(
            uri=f'http://localhost:{port}',
            auth=auth_credential,
        )

        # Establish connection to the RocketRide service
        async with _connected_client(client):
            # The query string's values as the target's parameters declare them
            params = await _params_of(client, address, pairs)

            # Create request processor
            process = RequestProcessing(client, address, params)

            # Process it
            result = await process.process(request)

    except Exception as e:
        # A request this door refused itself leaves its line in the server's log, as the server's own refusals do
        refusal_log.write_at_door(request, address, e)
        # Handle any unexpected errors during processing
        result = _refusal(e)

    finally:
        # The client itself is disconnected by _connected_client; the single-use token is revoked here
        if loopback_token and server is not None:
            revoke = getattr(server, 'revoke_loopback_auth', None)
            if callable(revoke):
                revoke(loopback_token)

    # An answer sent before a body in chunks has all been read (a refusal, a
    # body too large or broken) closes the connection: the server would read
    # the rest to keep it, and such a body may never end. The rest of a body
    # with a length is read, so its caller hears the answer
    if unread_without_a_length(request):
        result.headers['Connection'] = 'close'
    return result
