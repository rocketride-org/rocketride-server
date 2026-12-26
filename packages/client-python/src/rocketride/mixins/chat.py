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
AI Chat Functionality for RocketRide Client.

This module provides chat capabilities for asking questions to RocketRide's AI system.
Use this to have conversations with AI about your documents, get analysis,
extract information, and receive both text and structured responses.

The chat system supports:
- Natural language questions about your documents
- Structured JSON responses for data extraction
- Context-aware conversations with history
- Custom instructions and examples for better responses

Usage:
    from rocketride.schema import Question

    # Simple chat
    question = Question()
    question.addQuestion("What are the main themes in these documents?")
    response = await client.chat(token="your_token", question=question)
    answer_text = response['data']['answer'].getText()

    # Structured data extraction
    question = Question(expectJson=True)
    question.addQuestion("Extract all email addresses and phone numbers")
    question.addExample("Find contacts", {"emails": ["john@company.com"], "phones": ["555-1234"]})
    response = await client.chat(token="your_token", question=question)
    structured_data = response['data']['answer'].getJson()
"""

import asyncio
import base64
import binascii
import os
import re
import uuid
from typing import Any, Dict, List, Optional

from ..core import DAPClient
from ..schema import Question
from ..schema.question import check_local_file
from ..types import PIPELINE_RESULT, PipelineTraceLevel
from .data import cancelled_error

try:
    import json5
except ImportError:
    json5 = None

#: The MIME type a serialised Question travels as: it routes the data down the ``questions`` lane.
QUESTION_MIMETYPE = 'application/rocketride-question'

#: The folder of the caller's file space an attachment is uploaded to before its question is sent,
#: and a node stores what it generates in: the short-lived ``.tmp`` (see ``tmp_file_name``).
ATTACHMENT_FOLDER = '.tmp'

#: The item types that hold media, which a question carries by path.
MEDIA_ITEM_TYPES = ('image', 'audio', 'video')

#: The file extension a media file in ``.tmp`` is named with, by its MIME type: an upload of this SDK,
#: an inline item the server stores, a file a node generates. One table with the TypeScript SDK, so
#: every writer names a file alike on every platform (``mimetypes`` reads the system's). A type's
#: canonical name comes before its aliases: the first entry of a kind with an extension is the type
#: that extension names. Both SDKs' tests pin it, in order, to ``tests/fixtures/tmp_files.json``.
MEDIA_EXTENSIONS: Dict[str, str] = {
    'image/png': '.png',
    'image/jpeg': '.jpg',
    'image/jpg': '.jpg',
    'image/gif': '.gif',
    'image/webp': '.webp',
    'image/svg+xml': '.svg',
    'image/bmp': '.bmp',
    'image/tiff': '.tiff',
    'image/heic': '.heic',
    'image/avif': '.avif',
    'audio/mpeg': '.mp3',
    'audio/mp3': '.mp3',
    'audio/wav': '.wav',
    'audio/x-wav': '.wav',
    'audio/wave': '.wav',
    'audio/ogg': '.ogg',
    'audio/opus': '.opus',
    'audio/webm': '.webm',
    'audio/flac': '.flac',
    'audio/aac': '.aac',
    'audio/mp4': '.m4a',
    'video/mp4': '.mp4',
    'video/webm': '.webm',
    'video/quicktime': '.mov',
    'video/ogg': '.ogv',
    'video/mpeg': '.mpeg',
    'video/x-msvideo': '.avi',
    'video/x-matroska': '.mkv',
}


def _field(obj: Any, name: str) -> Any:
    """One field of a model or of its wire form (a dict): the attribute, or the key."""
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _set_field(obj: Any, name: str, value: Any) -> None:
    """Set one field of a model or of its wire form (a dict)."""
    if isinstance(obj, dict):
        obj[name] = value
    else:
        setattr(obj, name, value)


#: An extension a stored file's name may carry: a dot and a few letters or digits, so a name given
#: by someone else (an HTTP part's filename) never puts anything else into a stored path.
_SAFE_EXTENSION = re.compile(r'\.[a-z0-9]{1,10}')


def file_extension(name: Optional[str]) -> str:
    """
    The extension of a file name or path (``.png``), lower-cased.

    Args:
        name: The name, or None.

    Returns:
        The extension with its dot; ``''`` when the name has none, or one that is not a dot and
        1 to 10 letters or digits.
    """
    base = re.sub(r'^.*[\\/]', '', name or '')
    dot = base.rfind('.')
    extension = base[dot:].lower() if dot > 0 else ''
    return extension if _SAFE_EXTENSION.fullmatch(extension) else ''


def media_extension(mime_type: Optional[str], file_name: str = '') -> str:
    """
    The extension a media file of this type is stored with, with its dot (``.png``).

    Args:
        mime_type: The file's type, parameters allowed (``audio/L16;rate=24000``).
        file_name: The file's own name, used when the table names no extension for the type.

    Returns:
        ``MEDIA_EXTENSIONS``' entry for the type, else the file name's own extension, else ``.bin``.
    """
    bare = (mime_type or '').split(';', 1)[0].strip().lower()
    return MEDIA_EXTENSIONS.get(bare) or file_extension(file_name) or '.bin'


def tmp_file_name(mime_type: Optional[str], file_name: str = '') -> str:
    """
    The name of a new file inside ``.tmp``: ``<32 hex digits><extension>``, directly in the folder.

    The one layout of ``.tmp`` for every Python writer: this SDK's uploads, the server's stored inline
    items, and the files media nodes generate. The random id keeps names from colliding; a clean-up
    clears a file by its own modified time. The client path is ``ATTACHMENT_FOLDER + '/' + name``.

    Args:
        mime_type: The file's type, for the extension (``media_extension``).
        file_name: The file's own name, for the extension when the type names none.

    Returns:
        The name inside ``.tmp``, such as ``0f3c...9a.png``.
    """
    return f'{uuid.uuid4().hex}{media_extension(mime_type, file_name)}'


def _decode_base64(data: str) -> bytes:
    """
    Decode inline media ``data``: base64, or a ``data:`` URL holding base64.

    Raises:
        ValueError: The text is not base64.
    """
    comma = data.find(',') if data.startswith('data:') else -1
    text = data[comma + 1 :] if comma >= 0 else data
    try:
        return base64.b64decode(re.sub(r'\s+', '', text), validate=True)
    except binascii.Error as err:
        raise ValueError(f'Inline media data is not base64: {err}') from err


class ChatMixin(DAPClient):
    """
    Provides AI chat capabilities for the RocketRide client.

    This mixin adds the ability to ask questions to RocketRide's AI system,
    which can analyze your documents, extract information, and provide
    insights based on your data. The AI can understand natural language
    questions and provide responses in both text and structured formats.

    The chat system works by:
    1. Taking your Question object with instructions, examples, and context
    2. Sending it to the AI through a data pipe
    3. Returning the AI's response in the format you requested

    This is automatically included when you use RocketRideClient, so you can
    call client.chat() directly without needing to import this mixin.
    """

    def __init__(self, **kwargs):
        """Initialize the chat functionality."""
        super().__init__(**kwargs)
        self._next_chat_id = 1

    async def chat(
        self,
        *,
        token: str = None,
        name: str = None,
        question: Question,
        on_sse=None,
        source: str = None,
        params: Dict[str, Any] = None,
        pipeline_trace_level: Optional[PipelineTraceLevel] = None,
        threads: int = None,
        args: List[str] = None,
        signal: Optional[asyncio.Event] = None,
    ) -> PIPELINE_RESULT:
        """
        Ask a question to RocketRide's AI and get an intelligent response.

        This is your main interface for AI conversations, and the one call for
        a question. The question is checked (a broken turn rule fails here,
        before anything is sent); its attachments are uploaded to the caller's
        ``.tmp/`` and put in it by path (``resolve_attachments``: a question
        never carries inline media); it is written out as JSON; and it is sent
        with ``submit()``, marked ``application/rocketride-question``, which
        routes it down the ``questions`` lane. ``submit()`` decides between one
        request and a pipe, so the two calls send a question alike.

        By ``token`` (a pipeline already running, or an address the open
        resolves) the result is the close body. By ``name``
        the pipeline is resolved, or started, as ``submit()`` resolves a name,
        and the close body carries ``submit()``'s stamps beside it (``token``,
        ``resolved``, ...). No provider is named, so a chat, webhook or dropper
        source takes it.

        The attachments are replaced on the question itself, so a question sent
        again (the next round of a conversation) uploads none of them twice.

        Args:
            token: The control id (a ``use()``/``submit()`` result's ``token``) of the chat pipeline's control,
                or its address, which the open resolves the way ``submit()`` resolves a name (XOR with ``name``)
            name: The pipeline's address, resolved as ``submit()`` resolves a name (XOR with ``token``)
            question: A Question object containing your query, instructions,
                     examples, and any context you want to provide
            on_sse: async ``callback(type, data)`` for the request's SSE events
            source: The entry component; overrides the address's third segment (``name`` calls only)
            params: Per-call parameter values by public name, such as the model: ``{'model': 'gpt-5'}``
            pipeline_trace_level: Trace level for this request
            threads: Engine threads (``name`` calls only), as on ``submit()``
            args: Engine arguments (``name`` calls only), as on ``submit()``
            signal: An ``asyncio.Event`` that cancels the request when it is set, by ``token`` or by
                ``name``, as on ``submit()``. Already set, nothing is uploaded or sent; set while the
                attachments upload, the upload under way finishes, no further one starts and the
                question is not sent

        Returns:
            Dict containing the AI response (PIPELINE_RESULT):
            - answers: List of answer strings from the AI
            - result_types: Dictionary mapping field names to types
            - objectId: Unique identifier for this operation
            - name: Question name/identifier
            - path: Processing path

            By ``name``, ``submit()``'s stamps ride beside it (``token``, ``resolved`` ...).

        Raises:
            RuntimeError: If the question is empty or if the chat operation fails
            ValueError: If a turn-mode question breaks a turn rule (see Question.checkTurn), if not
                exactly one of ``token`` and ``name`` is given, or if an option ``submit()`` refuses beside a token is passed with one
            PipeException: Code ``TASK_CANCELLED`` when ``signal`` was set before the question was
                sent or cancelled the request

        Example:
            # Simple question
            from rocketride.schema import Answer, Question

            question = Question()
            question.addQuestion("What are the key findings in these research papers?")

            response = await client.chat(token="your_token", question=question)
            answer = Answer.fromResult(response)
            print(f"AI Response: {answer.getText()}")

            # Structured data extraction (JSON)
            question = Question(expectJson=True)
            question.addQuestion("Extract sales data by quarter")
            question.addExample("Show Q1 data", {"Q1": {"revenue": 100000, "units": 500}})
            question.addInstruction("Format", "Use clear quarter labels and include both revenue and units")

            response = await client.chat(token="your_token", question=question)
            sales_data = Answer.fromResult(response).getJson()  # The answer's JSON item, as a dict
            if sales_data is not None:
                print(f"Q1 Revenue: ${sales_data['Q1']['revenue']:,}")

            # Question with context
            question = Question()
            question.addContext("These are financial reports from TechCorp for 2024")
            question.addQuestion("What were the main revenue drivers this year?")

            response = await client.chat(token="your_token", question=question)
            print(f"Analysis: {Answer.fromResult(response).getText()}")

        Tips for Better Results:
            - Be specific in your questions
            - Provide examples of the output format you want
            - Add context about the domain, time period, or specific focus
            - Use custom instructions to guide the AI's analysis approach
            - For data extraction, use expectJson=True and provide clear examples
        """
        try:
            # Validate that we have a question to ask
            if not question:
                raise RuntimeError('Question cannot be empty')

            # A broken turn rule fails here, before anything is uploaded or sent, not when the engine reads it
            question.checkTurn()

            # Exactly one place to send it: a pipeline already running, or one resolved by name
            if (token is None) == (name is None):
                raise ValueError('Pass exactly one of token or name')
            # A signal already set: nothing is uploaded or sent
            if signal is not None and signal.is_set():
                raise cancelled_error()

            # Every attachment uploaded and put in by path: a question never goes out with inline media.
            # A signal set meanwhile stops the walk before the next upload starts, and nothing is sent
            await self._resolve_attachments_until(question, signal)

            # Create unique identifier for this chat operation
            objinfo = {'name': f'Question {self._next_chat_id}'}
            self._next_chat_id += 1

            # The question as JSON data, sent by submit(), which decides between one request and a pipe
            question_data = bytes(question.model_dump_json(), 'utf-8')
            # The signal rides either form; submit() checks it again before it sends
            target = {'token': token} if token is not None else {'name': name}
            return await self.submit(
                **target,
                signal=signal,
                data=question_data,
                objinfo=objinfo,
                mimetype=QUESTION_MIMETYPE,
                on_sse=on_sse,
                params=params,
                pipeline_trace_level=pipeline_trace_level,
                source=source,
                threads=threads,
                args=args,
            )

        except Exception as exc:
            # Just use it
            exc

            # Reraise it
            raise

    async def resolve_attachments(self, question: Any) -> Any:
        """
        Upload a question's attachments and put them in it by path.

        Every media item (``image``, ``audio``, ``video``) of the question's
        ``items``, and of each ``history`` entry whose ``content`` is a list of
        items, that holds a local file (``value.file``: a ``pathlib.Path``, bytes
        or a binary file object; a string is refused, never read as a local
        path, see ``check_local_file``) or inline bytes
        (``value.data``: base64 text or a ``data:`` URL, or bytes) is uploaded
        with ``fs_upload`` to ``.tmp/<unique id><extension>`` (``tmp_file_name``) in the caller's
        file space, and its value replaced with ``{mimeType, path}``. An item
        that already holds a ``path``, or only a ``url``, is left as it is. The
        extension follows the MIME type, else the file's own name, else
        ``.bin``; an item with no ``mimeType`` takes a ``data:`` URL's type, or
        the one its path's extension names.

        ``chat()`` runs this itself; call it to build the wire data by hand
        (and send it with ``submit()``). The question is changed in place, so
        running it again uploads nothing twice; the items are uploaded one
        after another, in order, and one that fails stops the rest, leaving
        those already uploaded replaced.

        Args:
            question: A Question, or the wire form of one (a dict with ``items`` and ``history``).

        Returns:
            The same question, its attachments replaced.

        Raises:
            ValueError: An attachment's ``file`` is a string, it has no MIME type to be found, or its
                inline data is not base64.
            Exception: An upload failed (as ``fs_upload`` raises it).

        Example:
            await client.resolve_attachments(question)
            await client.submit(
                name='acme.vision', data=question.model_dump_json(), mimetype='application/rocketride-question'
            )
        """
        return await self._resolve_attachments_until(question)

    async def _resolve_attachments_until(self, question: Any, signal: Optional[asyncio.Event] = None) -> Any:
        """
        ``resolve_attachments``, stopped by ``signal``: once it is set, no further upload starts.

        Args:
            question: A Question, or the wire form of one.
            signal: Checked before each item: set, the walk stops (the upload under way has finished).

        Returns:
            The same question, its attachments replaced.

        Raises:
            PipeException: Code ``TASK_CANCELLED`` when ``signal`` was set before an item.
            ValueError: As ``resolve_attachments``.
        """
        # Read narrowly: only the item lists, whatever else the question holds
        lists = []
        items = _field(question, 'items')
        if isinstance(items, list):
            lists.append(items)
        history = _field(question, 'history')
        if isinstance(history, list):
            for entry in history:
                content = _field(entry, 'content')
                if isinstance(content, list):
                    lists.append(content)

        # One after another, in order, so the uploads are named and made in the order the question holds them
        for entries in lists:
            for item in entries:
                # Cancelled meanwhile: no further upload starts, and the caller sends nothing
                if signal is not None and signal.is_set():
                    raise cancelled_error()
                await self._resolve_attachment(item)
        return question

    async def _resolve_attachment(self, item: Any) -> None:
        """
        Upload one item's local file or inline bytes and replace its value with ``{mimeType, path}``.

        Args:
            item: One item of a question or of a history entry; anything but a media item is left alone.

        Raises:
            ValueError: The attachment's ``file`` is a string, it has no MIME type to be found, or its
                data is not base64.
        """
        # Step 1: a media item, holding something to upload (an enum type is read by its value)
        if item is None:
            return
        kind = _field(item, 'type')
        kind = getattr(kind, 'value', kind)
        if not isinstance(kind, str) or kind not in MEDIA_ITEM_TYPES:
            return
        value = _field(item, 'value')
        if value is None:
            return
        file = _field(value, 'file')
        data = _field(value, 'data')
        source = None
        data_type = None
        if file is not None:
            # A string is refused before anything is read: it may name a file of this machine in someone else's dict
            source = check_local_file(file)
        elif isinstance(data, str):
            # A data: URL names its own type: data:image/png;base64,...
            named = re.match(r'^data:([^;,]+)', data)
            data_type = named.group(1) if named else None
            source = _decode_base64(data)
        elif isinstance(data, (bytes, bytearray, memoryview)):
            source = bytes(data)
        if source is None:
            return

        # Step 2: its type, and the name it is stored under
        if isinstance(source, os.PathLike):
            file_name = os.fspath(source)
        else:
            named_file = getattr(source, 'name', '')
            file_name = named_file if isinstance(named_file, str) else ''
        mime_type = _field(value, 'mimeType')
        if not isinstance(mime_type, str) or not mime_type:
            mime_type = data_type
        if mime_type is None and file_name:
            # The type of the item's own kind that the extension names (.webm is audio or video)
            extension = file_extension(file_name)
            mime_type = next(
                (key for key, ext in MEDIA_EXTENSIONS.items() if key.startswith(f'{kind}/') and ext == extension),
                None,
            )
        if mime_type is None:
            raise ValueError(f'An {kind} attachment needs a mimeType: none is given and none can be read from the file')

        # Step 3: uploaded under .tmp's one layout, and the item now carries the path alone (a model value stays a model)
        stored = await self.fs_upload(f'{ATTACHMENT_FOLDER}/{tmp_file_name(mime_type, file_name)}', source)
        replaced = {'mimeType': mime_type, 'path': stored['path']}
        model = type(value)
        if not isinstance(value, dict) and callable(getattr(model, 'model_validate', None)):
            replaced = model.model_validate(replaced)
        _set_field(item, 'value', replaced)
