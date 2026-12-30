# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Native tool calling and the structured conversation: names, specs, stop reasons, media input, and the LangChain codec.

ChatBase.chat_turn (a Question with ``messages``) and ChatBase.chat_items (a Question whose
``history`` holds items, or that carries ``tools``) drive the request; this module owns what
a conversation knows that is not transport: how caller tool names map to provider names and
back, which media a model takes and how a media item's file becomes the bytes it is sent,
how the conversation becomes LangChain messages, and how the model's AIMessage
becomes items (and, for a turn, an AssistantMessage).
"""

import base64
import contextvars
import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Annotated, Any, Callable, Dict, FrozenSet, Iterable, List, Literal, Optional, Tuple, Union

from pydantic import BaseModel, Field
from rocketride.mixins.chat import ATTACHMENT_FOLDER

from ai.common.llm_adapter import flatten_content_parts
from ai.common.schema import (
    AssistantMessage,
    Item,
    JsonItem,
    MediaItem,
    MediaValue,
    Question,
    QuestionHistory,
    ReasoningBlock,
    ReasoningItem,
    ReasoningValue,
    StopReason,
    TextBlock,
    TextItem,
    Tool,
    ToolCallBlock,
    ToolCallItem,
    ToolCallValue,
    ToolResultBlock,
    ToolResultItem,
    UserMessage,
    is_media_item,
)
from ai.common.utils.content_blocks import reasoning_text
from ai.common.validation import sanitize_prompt


def is_turn(question: Any) -> bool:
    """True for a turn-mode Question. Callers may hand in question-like objects, which never are."""
    return isinstance(question, Question) and question.isTurn()


_UNSUPPORTED = 'does not support native tool calling'


def is_structured(question: Any) -> bool:
    """
    True for a Question without ``messages`` that must reach the model as a structured conversation.

    That is one that carries ``tools``, or whose own items or ``history`` hold something
    the prompt text would leave out (``Question.hasStructuredContent``: media, tool calls,
    tool results, reasoning). Every other Question, and any question-like object, takes the
    text path and its prompt text.
    """
    return (
        isinstance(question, Question)
        and not question.isTurn()
        and (bool(question.tools) or question.hasStructuredContent())
    )


def needs_native_tools(question: Any) -> bool:
    """
    True for a Question only a driver with native tool calling can send.

    That is a turn (``messages``), or a structured Question that carries ``tools`` or holds
    a tool call or a tool result in its items or ``history``. A structured Question whose
    only structured content is media or reasoning needs no tools: every driver that sends a
    structured conversation takes it (``ChatBase.chat_items``).
    """
    if is_turn(question):
        return True
    if not is_structured(question):
        return False
    if question.tools:
        return True
    # `history` is Optional: None is no history
    history = question.history or []
    lists = [question.items, *(entry.content for entry in history if not isinstance(entry.content, str))]
    return any(isinstance(item, (ToolCallItem, ToolResultItem)) for items in lists for item in items)


class ToolsUnsupported(Exception):
    """A turn-mode or structured Question reached an LLM node without native tool calling. Raised before any provider call."""

    def __init__(self, provider: str):
        """Name the node's provider in the message."""
        super().__init__(f'{provider} {_UNSUPPORTED}')


def is_tools_unsupported(error: BaseException) -> bool:
    """True when `error` is a ToolsUnsupported refusal.

    A caller that asked through an engine invoke gets the refusal back as a plain
    Exception: only its text crosses the engine, so the text is checked too.
    """
    return isinstance(error, ToolsUnsupported) or _UNSUPPORTED in str(error)


class InvalidRequest(ValueError):
    """A Question the caller has to fix, refused before any provider call; answered as ``invalid_request``."""


class InvalidTurn(InvalidRequest):
    """A turn-mode Question the caller has to fix: a broken turn rule, or tool names that collide for the provider."""


# ---- Media input -----------------------------------------------------------------
#
# A model branch of a node's services.json names the media kinds its model takes in its
# ``mediaInput`` constant (``ChatCall.media_input``, out of ``ai.common.media.MEDIA_KINDS``);
# a model whose branch names none takes text only.

#: The most bytes one media item may hold when the provider documents no smaller
#: limit for media sent inline (``ChatBase.media_input_limit``).
MEDIA_INPUT_MAX_BYTES = 16 * 1024 * 1024

#: The most bytes of media one request may carry in all when the provider documents no
#: smaller total (``ChatBase.media_request_limit``): four items at their limit. Counted
#: from the files' sizes before any is read, so one file named again and again is refused.
MEDIA_REQUEST_MAX_BYTES = 4 * MEDIA_INPUT_MAX_BYTES

#: The most media items one request may send its model, its user-side history's included,
#: each time an item is named: each is a file stat'd and read for the request, so a tiny file
#: named again and again, which never reaches the total, is refused by its count before any is
#: stat'd (``check_media_input``). The number is provisional, and the product owner's to change.
MEDIA_REQUEST_MAX_ITEMS = 100

#: Reads the file of one media item for the call being served: the item's value (its
#: ``path`` in the caller's ``.tmp``) and the most bytes it may hold, giving the file's
#: bytes; raises ``MediaUnreadable`` or ``MediaTooLarge``. ``LLMBase`` publishes one per
#: request (``MEDIA_READER_VAR``), reading through the node's files door: the chat has
#: no instance, and so no door of its own.
MediaReader = Callable[[MediaValue, int], bytes]

#: The reader of the request being served on this thread; None outside one. A context
#: variable, like the stop sequences, because one chat serves concurrent calls.
MEDIA_READER_VAR: contextvars.ContextVar[Optional[MediaReader]] = contextvars.ContextVar(
    'rocketride_media_reader', default=None
)


class MediaInputUnsupported(InvalidRequest):
    """
    A question or a history entry holds an image, audio or video item its model does not take.

    Args:
        kind: The item's type (``image``, ``audio``, ``video``).
        model: The model the question was for.
    """

    def __init__(self, kind: str, model: str):
        """Name the kind of media and the model in the message."""
        super().__init__(
            f'the model {model!r} does not take {kind} input: remove the {kind} item from the question '
            f'and its history, or choose a model that takes {kind}'
        )
        self.kind = kind
        self.model = model


class MediaUnreadable(InvalidRequest):
    """
    A media item's file cannot be read: no path, a path outside a ``.tmp``, missing, expired, or another owner's.

    Args:
        kind: The item's type.
        path: The item's path as the caller gave it ('' for none).
        why: What is wrong, in our own words or the files door's.
    """

    def __init__(self, kind: str, path: str, why: str):
        """Name the item and what is wrong."""
        where = f'{path!r}' if path else '(no path)'
        super().__init__(f'the {kind} item {where} cannot be read: {why}')
        self.kind = kind
        self.path = path


class MediaTooLarge(InvalidRequest):
    """
    A media item's file holds more bytes than its model's provider takes inline in one item.

    Args:
        kind: The item's type.
        path: The item's path.
        size: The file's size in bytes.
        limit: The most bytes the item may hold.
    """

    def __init__(self, kind: str, path: str, size: int, limit: int):
        """Name the item, its size and the limit."""
        super().__init__(
            f'the {kind} item {path!r} is {size} bytes; this model node sends at most {limit} bytes of {kind} '
            'in one item: send a smaller file'
        )
        self.kind = kind
        self.path = path
        self.size = size
        self.limit = limit


class MediaRequestTooLarge(InvalidRequest):
    """
    A question's media holds more bytes in all than its model's provider takes inline in one request.

    Args:
        size: The bytes of media the request reaches with the item that went over (at least that many in all).
        limit: The most bytes of media one request may carry (``ChatBase.media_request_limit``).
    """

    def __init__(self, size: int, limit: int):
        """Name the total reached and the limit."""
        super().__init__(
            f"the question's media comes to at least {size} bytes; this model node sends at most {limit} bytes "
            'of media in one request: send fewer or smaller files'
        )
        self.size = size
        self.limit = limit


class MediaRequestTooManyItems(InvalidRequest):
    """
    A question sends its model more media items than one request may carry (``MEDIA_REQUEST_MAX_ITEMS``).

    Args:
        count: The media items the question sends, each time one is named.
        limit: The most media items one request may send.
    """

    def __init__(self, count: int, limit: int):
        """Name the count and the limit."""
        super().__init__(
            f'the question sends {count} media items; this model node sends at most {limit} media items '
            'in one request: send fewer files'
        )
        self.count = count
        self.limit = limit


def client_path(path: Any) -> str:
    """
    Return a path as a client writes it: forward slashes, no surrounding space, no leading slash.

    Args:
        path: The path an item or a tool result gives.

    Returns:
        The path; '' for anything that is not a string.
    """
    if not isinstance(path, str):
        return ''
    return path.strip().replace('\\', '/').lstrip('/')


def tmp_location(path: Any) -> Optional[Tuple[str, str]]:
    """
    Where a client's `.tmp` path is, as the files door reaches it: the scope word and the path inside `.tmp`.

    The client forms (the files door's ``.tmp``, the SDK's ``ATTACHMENT_FOLDER``):
    ``.tmp/<rest>`` (the caller's own), ``@<word>/.tmp/<rest>`` (``@me``, ``@team``,
    ``@org``, ``@<team name>``) and ``=team/<id>/.tmp/<rest>``. A path is read as a
    client writes it (``client_path``).

    Args:
        path: The path an item or a tool result gives.

    Returns:
        ``(scope, rest)``, the scope ``''`` for the caller's own `.tmp`; None for
        anything else, and for a path with an empty, ``.`` or ``..`` segment.
    """
    parts = client_path(path).split('/')
    if any(part in ('', '.', '..') for part in parts):
        return None
    if parts[0] == ATTACHMENT_FOLDER:
        scope, rest = '', parts[1:]
    elif parts[0].startswith('@') and len(parts) > 2 and parts[1] == ATTACHMENT_FOLDER:
        scope, rest = parts[0], parts[2:]
    elif parts[0].casefold() == '=team' and len(parts) > 3 and parts[2] == ATTACHMENT_FOLDER:
        scope, rest = f'=team/{parts[1]}', parts[3:]
    else:
        return None
    return (scope, '/'.join(rest)) if rest else None


def question_media(question: Any) -> List[MediaItem]:
    """
    Return the media items a question sends its model: its own items, then each user-side history entry's, in order.

    An assistant history entry's media is not sent (``_entry_blocks``): the providers take
    media from the user's side of a conversation only. A question-like object has none.
    """
    lists = [getattr(question, 'items', None) or []]
    for entry in getattr(question, 'history', None) or []:
        content = getattr(entry, 'content', '')
        if isinstance(content, list) and getattr(entry, 'role', '') != 'assistant':
            lists.append(content)
    return [item for items in lists for item in items if is_media_item(item)]


def check_media_input(question: Any, kinds: FrozenSet[str], model: str) -> List[MediaItem]:
    """
    Refuse, before any file is read or any provider called, media a question's model cannot be sent.

    The question may send at most ``MEDIA_REQUEST_MAX_ITEMS`` media items (``question_media``:
    its own and its user-side history's, each time one is named), counted before anything
    else. Each must be of a kind the model takes, name a file by its path in a caller's
    ``.tmp`` (a question carries media by path, never inline), and carry a MIME type of its kind.

    Args:
        question: The question about to be sent.
        kinds: The media kinds the call's model takes (``ChatCall.media_input``).
        model: The call's model, named in the refusal.

    Returns:
        The media items the question sends, in order (none for most questions).

    Raises:
        MediaRequestTooManyItems: More media items than ``MEDIA_REQUEST_MAX_ITEMS``.
        MediaInputUnsupported: An item of a kind the model does not take.
        MediaUnreadable: An item with no ``.tmp`` path.
        InvalidRequest: An item whose MIME type is not of its kind.
    """
    media = question_media(question)
    if len(media) > MEDIA_REQUEST_MAX_ITEMS:
        raise MediaRequestTooManyItems(len(media), MEDIA_REQUEST_MAX_ITEMS)
    for item in media:
        if item.type not in kinds:
            raise MediaInputUnsupported(item.type, model)
    for item in media:
        path = item.value.path or ''
        if tmp_location(path) is None:
            raise MediaUnreadable(
                item.type,
                path,
                "a model is sent a file by its path in the caller's .tmp; attach the file to the question",
            )
        mime = item.value.mimeType
        if not mime.lower().startswith(f'{item.type}/'):
            raise InvalidRequest(f'the {item.type} item {path!r} has the MIME type {mime!r}, not {item.type}/*')
    return media


class MediaBlock(BaseModel):
    """
    An image, audio or video in a user message of the structured conversation: the file's bytes, read for this request.

    Built only by ``MediaInput.block`` and read only by the codec that sends it: never
    persisted, never logged (``data`` is left out of the repr).
    """

    type: Literal['media'] = 'media'
    kind: Literal['image', 'audio', 'video']
    mimeType: str
    data: str = Field(repr=False)


#: A block of a user message in the structured conversation: a turn's, or media.
MediaUserBlock = Annotated[Union[TextBlock, ToolResultBlock, MediaBlock], Field(discriminator='type')]


class MediaUserMessage(BaseModel):
    """
    A user message of the structured conversation (``conversation``): text, tool results, and media read for this request.

    A model of its own, not a ``UserMessage``: a turn's user message cannot hold media,
    and the media is read from a ``history`` entry or the question's own items, never
    sent by a caller in a message.
    """

    role: Literal['user'] = 'user'
    content: Union[str, List[MediaUserBlock]]


#: A message the codec reads (``to_langchain``): a turn's ``messages``, or the structured conversation's.
ConversationMessage = Union[UserMessage, MediaUserMessage, AssistantMessage]


@dataclass
class MediaInput:
    """
    What one request may send of a question's media: the kinds its model takes, the size limits, and the reader.

    One is built for each request (``ChatBase.media_input``): it counts the bytes the request
    has read (``sent``), so the request's total is checked with each item's own limit.

    Attributes:
        model: The call's model, named in a refusal.
        kinds: The media kinds the model takes (``ChatCall.media_input``).
        limit: The most bytes one item of a kind may hold (``ChatBase.media_input_limit``).
        total: The most bytes of media the request may carry in all
            (``ChatBase.media_request_limit``); None when only each item's limit applies.
        read: The request's reader (``MEDIA_READER_VAR``); None when the call reads no
            files (a chat used outside ``LLMBase``), and then no media item can be sent.
        sent: The bytes of media read for the request so far.
    """

    model: str
    kinds: FrozenSet[str]
    limit: Callable[[str], int]
    total: Optional[int] = None
    read: Optional[MediaReader] = None
    sent: int = field(default=0, init=False)

    def block(self, item: MediaItem) -> MediaBlock:
        """
        Read one media item's file and return it as the block its user message carries.

        The reader is given the room the item has: its kind's limit, or less when the
        request's total leaves less, so a file over either is refused from its size before
        it is read (``LLMBase`` stats each file first).

        Args:
            item: An image, audio or video item, checked by ``check_media_input``.

        Returns:
            The block, its bytes as base64.

        Raises:
            MediaInputUnsupported: A kind the model does not take.
            MediaUnreadable: No reader, or the file cannot be read.
            MediaTooLarge: The file holds more than its kind's limit.
            MediaRequestTooLarge: The file takes the request's media over its total.
        """
        if item.type not in self.kinds:
            raise MediaInputUnsupported(item.type, self.model)
        path = item.value.path or ''
        if self.read is None:
            raise MediaUnreadable(item.type, path, 'this call reads no files: send the question through the model node')
        limit = self.limit(item.type)
        room = limit if self.total is None else min(limit, self.total - self.sent)
        try:
            data = self.read(item.value, room)
        except MediaTooLarge as e:
            raise self._over(item, e.size, limit) from e
        if len(data) > room:
            raise self._over(item, len(data), limit)
        self.sent += len(data)
        return MediaBlock(kind=item.type, mimeType=item.value.mimeType, data=base64.b64encode(data).decode('ascii'))

    def _over(self, item: MediaItem, size: int, limit: int) -> InvalidRequest:
        """
        Return the refusal of an item of `size` bytes that is over the room it had.

        Args:
            item: The media item.
            size: Its file's size in bytes.
            limit: Its kind's limit.

        Returns:
            ``MediaTooLarge`` when the file is over its kind's limit; else ``MediaRequestTooLarge``.
        """
        if size > limit or self.total is None:
            return MediaTooLarge(item.type, item.value.path or '', size, limit)
        return MediaRequestTooLarge(self.sent + size, self.total)


# The strictest rule among the providers (OpenAI: ^[a-zA-Z0-9_-]{1,64}$), so a tool keeps one
# provider name on every model and a conversation that moves between models stays cacheable.
_LEGAL = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_ILLEGAL_CHAR = re.compile(r'[^A-Za-z0-9_-]')
_HASH_LEN = 8


def provider_tool_name(name: str) -> str:
    """Map a caller tool name to one every provider accepts. Pure.

    A legal name without '__' is kept. Otherwise each '.' becomes '__', which stays reversible
    while the name has no '__' and no '_' beside a dot. Any other name, or one over 64
    characters, is sanitized, truncated and given '_' plus 8 hex characters of its sha256.
    That hashed form can equal another caller name, which ToolNames.build rejects.
    """
    if _LEGAL.match(name) and '__' not in name:
        return name
    dotted = name.replace('.', '__')
    if '__' not in name and '_.' not in name and '._' not in name and _LEGAL.match(dotted):
        return dotted
    digest = hashlib.sha256(name.encode('utf-8')).hexdigest()[:_HASH_LEN]
    return f'{_ILLEGAL_CHAR.sub("_", dotted)[: 64 - _HASH_LEN - 1]}_{digest}'


@dataclass(frozen=True)
class ToolNames:
    """Caller name to provider name for one request, and back."""

    to_caller: Dict[str, str]

    @classmethod
    def build(cls, tools: Iterable[Tool], messages: Iterable[ConversationMessage]) -> 'ToolNames':
        """Rebuilt per request from the tools and every call in the history, so it keeps no state.

        Calls are included so a call to a tool the caller has since removed still maps back.
        Raises InvalidTurn when two caller names become the same provider name.
        """
        names = {tool.name for tool in tools}
        for message in messages:
            if message.role == 'assistant' and not isinstance(message.content, str):
                names.update(block.name for block in message.content if isinstance(block, ToolCallBlock))
        to_caller: Dict[str, str] = {}
        for name in sorted(names):
            provider = provider_tool_name(name)
            if provider in to_caller:
                raise InvalidTurn(
                    f'tool names {to_caller[provider]!r} and {name!r} both become {provider!r}; rename one'
                )
            to_caller[provider] = name
        return cls(to_caller)

    def caller(self, provider_name: str) -> str:
        """Map a name the model used back to the caller's.

        A name the table does not know passes through: a model that echoes the caller's own
        dotted name gets that name, and a made-up tool fails the caller's own lookup.
        """
        return self.to_caller.get(provider_name, provider_name)


def tool_specs(tools: Iterable[Tool]) -> List[Dict[str, Any]]:
    """Return the tools as bare {name, description, parameters} dicts, which bind_tools converts per provider."""
    specs = []
    for tool in tools:
        spec: Dict[str, Any] = {'name': provider_tool_name(tool.name), 'parameters': tool.inputSchema}
        if tool.description:
            spec['description'] = tool.description
        specs.append(spec)
    return specs


# Provider stop and finish reasons, by provider: Anthropic; OpenAI Chat Completions; OpenAI
# Responses (status, incomplete_details.reason); Mistral (ChatCompletionChoice.finish_reason
# of the mistralai SDK: stop, length, model_length, error, tool_calls); Gemini (the API's
# upper-case FinishReason, as google-genai and langchain-google-genai report it).
_STOP_REASONS: Dict[str, StopReason] = {
    'end_turn': 'end_turn',
    'tool_use': 'tool_use',
    'max_tokens': 'max_tokens',
    'model_context_window_exceeded': 'max_tokens',
    'stop_sequence': 'stop_sequence',
    'refusal': 'refusal',
    'pause_turn': 'end_turn',
    'stop': 'end_turn',
    'tool_calls': 'tool_use',
    'function_call': 'tool_use',
    'length': 'max_tokens',
    'content_filter': 'refusal',
    'completed': 'end_turn',
    'max_output_tokens': 'max_tokens',
    # Mistral: the model's own context length was reached
    'model_length': 'max_tokens',
    # Gemini: a natural stop or a stop sequence; the output limit, or the per-request
    # limit with the reply not complete; a reply stopped for what it holds
    'STOP': 'end_turn',
    'MAX_TOKENS': 'max_tokens',
    'CONTINUATION': 'max_tokens',
    'SAFETY': 'refusal',
    'RECITATION': 'refusal',
    'LANGUAGE': 'refusal',
    'BLOCKLIST': 'refusal',
    'PROHIBITED_CONTENT': 'refusal',
    'SPII': 'refusal',
    'IMAGE_SAFETY': 'refusal',
    'IMAGE_PROHIBITED_CONTENT': 'refusal',
    'IMAGE_RECITATION': 'refusal',
}


def stop_reason(raw: Optional[str], has_calls: bool) -> StopReason:
    """Normalize a provider's reason, kept consistent with the calls actually returned.

    Some OpenAI-compatible servers answer 'stop' alongside tool calls, and a 'tool_use' with no
    parsable call would leave the caller looping on nothing.
    """
    reason = _STOP_REASONS.get(raw or '', 'end_turn')
    if has_calls and reason == 'end_turn':
        return 'tool_use'
    if not has_calls and reason == 'tool_use':
        return 'end_turn'
    return reason


def gemini_stop_reason(response: Any) -> StopReason:
    """
    Return the stop reason of a google-genai ``generate_content`` response.

    Gemini names it on the first candidate as a ``FinishReason`` enum, whose value is the
    API's upper-case name (``STOP``, ``MAX_TOKENS``, ``SAFETY``, ...), which ``stop_reason``
    reads; a response with no candidate, or none named, is ``end_turn``.

    Args:
        response: The SDK's response.

    Returns:
        The stop reason.
    """
    candidates = getattr(response, 'candidates', None) or []
    raw = getattr(candidates[0], 'finish_reason', None) if candidates else None
    return stop_reason(str(getattr(raw, 'value', raw)) if raw else None, False)


def model_origin(llm: Any) -> str:
    """Name the model class a turn ran on. Reasoning state is replayed only to the class that wrote it."""
    while hasattr(llm, 'bound'):
        llm = llm.bound
    return type(llm).__name__


_CACHE = {'type': 'ephemeral'}


def _cached(content: Any) -> List[Any]:
    blocks = [{'type': 'text', 'text': content}] if isinstance(content, str) else [dict(b) for b in content]
    blocks[-1]['cache_control'] = _CACHE
    return blocks


def _item_text(item: Item) -> Optional[str]:
    """Return the text a text or JSON item gives the model, or None for any other item."""
    if isinstance(item, TextItem):
        return item.value
    if isinstance(item, JsonItem):
        return json.dumps(item.value)
    return None


def _entry_blocks(role: str, items: List[Item], media: Optional[MediaInput]) -> List[Any]:
    """
    Turn one entry's items into the blocks of a message of `role`, in their order.

    Text and JSON become text. An assistant entry keeps its tool calls and reasoning; a
    user entry keeps its tool results and its media, each file read once here
    (``MediaInput.block``). Media in an assistant entry (an answer's generated image put
    back in the history) is not sent: the providers take media from the user's side only.
    Items of a type this version does not know are skipped, as every reader skips them.

    Raises:
        MediaInputUnsupported: A user entry's media item of a kind the model does not take.
        MediaUnreadable: A user entry's media item in a conversation built with no
            ``media`` (nothing reads its file), or a file that cannot be read.
        MediaTooLarge: A media item's file holds more than its model's provider takes.
        InvalidRequest: A tool call in a user entry, or a tool result in an assistant entry.
    """
    blocks: List[Any] = []
    for item in items:
        text = _item_text(item)
        if text is not None:
            blocks.append(TextBlock(text=text))
        elif is_media_item(item):
            if role == 'assistant':
                continue
            if media is None:
                raise MediaUnreadable(item.type, item.value.path or '', 'this conversation reads no files')
            blocks.append(media.block(item))
        elif isinstance(item, ToolCallItem):
            if role != 'assistant':
                raise InvalidRequest(f'tool call {item.value.id!r} belongs in an assistant history entry')
            blocks.append(ToolCallBlock(id=item.value.id, name=item.value.name, args=item.value.args))
        elif isinstance(item, ToolResultItem):
            if role == 'assistant':
                raise InvalidRequest(f'tool result {item.value.callId!r} belongs in a user history entry')
            blocks.append(
                ToolResultBlock(callId=item.value.callId, content=item.value.content, isError=item.value.isError)
            )
        elif isinstance(item, ReasoningItem) and role == 'assistant':
            blocks.append(ReasoningBlock(text=item.value.text or '', state=item.value.state))
    return blocks


def history_message(entry: QuestionHistory, media: Optional[MediaInput] = None) -> Optional[ConversationMessage]:
    """
    Turn one ``history`` entry into the message it is in a structured conversation.

    A string is the message's text, exactly as a turn sends one. Items are read in their
    order (``_entry_blocks``), a user entry's media through `media`. The role ``assistant``
    is the model's; every other role is the user's, as the text prompt shows them all as
    lines of the conversation.

    Returns:
        The message, or None for an entry with nothing in it to send.
    """
    role = 'assistant' if entry.role == 'assistant' else 'user'
    if isinstance(entry.content, str):
        content: Union[str, List[Any]] = entry.content
    else:
        content = _entry_blocks(role, entry.content, media)
    if not content:
        return None
    return AssistantMessage(content=content) if role == 'assistant' else MediaUserMessage(content=content)


def _as_messages(
    entries: Iterable[Union[ConversationMessage, QuestionHistory]], media: Optional[MediaInput] = None
) -> List[ConversationMessage]:
    """Read a conversation of messages, history entries or both as messages; empty entries are left out."""
    out: List[ConversationMessage] = []
    for entry in entries:
        message = history_message(entry, media) if isinstance(entry, QuestionHistory) else entry
        if message is not None:
            out.append(message)
    return out


def _check_results(messages: List[ConversationMessage]) -> None:
    """
    Refuse a tool result that answers no call of the assistant entry before it, or answers one twice.

    The same rule a turn's ``messages`` are held to (``Question.checkTurn``), so the caller
    hears it in our words instead of as the provider's 400.

    Raises:
        InvalidRequest: Naming the result.
    """
    for i, message in enumerate(messages):
        if message.role != 'user' or isinstance(message.content, str):
            continue
        results = [block for block in message.content if isinstance(block, ToolResultBlock)]
        if not results:
            continue
        prev = messages[i - 1] if i > 0 else None
        calls = (
            {block.id for block in prev.content if isinstance(block, ToolCallBlock)}
            if prev is not None and prev.role == 'assistant' and not isinstance(prev.content, str)
            else set()
        )
        seen: set = set()
        for block in results:
            if block.callId not in calls:
                raise InvalidRequest(
                    f'tool result {block.callId!r} has no matching tool call in the assistant history entry before it'
                )
            if block.callId in seen:
                raise InvalidRequest(f'tool call {block.callId!r} already has a result')
            seen.add(block.callId)


def conversation(question: Question, media: Optional[MediaInput] = None) -> List[ConversationMessage]:
    """
    Return the structured conversation of a Question without ``messages``.

    Its ``history`` entries in order, then the question itself as the user's message: its
    questions and its own items, with context, documents and goals added as one more text
    block (as a turn adds them to its last user message), so the cacheable start of the
    conversation stays the same between calls. When the history ends with a user entry
    (the results of the model's last calls), the question is added to that entry. Each
    media item the conversation sends is read once, through `media` (``MediaInput``).

    Raises:
        InvalidRequest: A tool result answers no call, a tool item is in the wrong entry,
            or the conversation ends with nothing from the user.
        MediaInputUnsupported: A media item of a kind the model does not take.
        MediaUnreadable: Any media item when `media` is None, or a file that cannot be read.
        MediaTooLarge: A media item's file holds more than its model's provider takes.
    """
    messages = _as_messages(question.history or [], media)
    asked: List[Item] = [TextItem(value=q.text) for q in question.questions or []]
    blocks = _entry_blocks('user', [*asked, *question.items], media)
    material = question.getMaterialPrompt().strip()
    if material:
        blocks.append(TextBlock(text=material))
    if blocks:
        last = messages[-1] if messages else None
        if last is not None and last.role == 'user':
            content = [TextBlock(text=last.content)] if isinstance(last.content, str) else list(last.content)
            messages[-1] = MediaUserMessage(content=[*content, *blocks])
        else:
            messages.append(MediaUserMessage(content=blocks))
    if not messages or messages[-1].role != 'user':
        raise InvalidRequest(
            'the conversation must end with the user: ask a question or end the history with a user entry'
        )
    _check_results(messages)
    return messages


def to_langchain(
    system: str, messages: List[Union[ConversationMessage, QuestionHistory]], origin: str, cache: bool
) -> List[Any]:
    """Encode a conversation as LangChain messages for the model class named by `origin`.

    `messages` holds turn messages, ``history`` entries (a string or items, read by
    ``history_message``), or both. Tool results come first in their user turn, as Anthropic
    requires. A user message's text and media keep their order; media is sent as
    langchain-core's standard data block (``{"type": "image", "base64": ..., "mime_type":
    ...}``, and ``audio`` / ``video`` alike), which each provider package turns into its
    own form. Reasoning written by another model class is dropped. With `cache`, the end of
    the system prompt and the end of the last message are marked for the provider's prompt
    cache.
    """
    from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

    messages = _as_messages(messages)
    out: List[Any] = []
    if system.strip():
        text = sanitize_prompt(system)
        out.append(SystemMessage(content=_cached(text) if cache else text))
    for message in messages:
        if message.role == 'assistant':
            out.append(_to_ai_message(message, origin))
            continue
        blocks = [TextBlock(text=message.content)] if isinstance(message.content, str) else message.content
        for block in blocks:
            if isinstance(block, ToolResultBlock):
                out.append(
                    ToolMessage(
                        content=sanitize_prompt(block.content),
                        tool_call_id=block.callId,
                        status='error' if block.isError else 'success',
                    )
                )
        parts: List[Dict[str, Any]] = []
        for block in blocks:
            if isinstance(block, TextBlock):
                parts.append({'type': 'text', 'text': sanitize_prompt(block.text)})
            elif isinstance(block, MediaBlock):
                parts.append({'type': block.kind, 'base64': block.data, 'mime_type': block.mimeType})
        if parts:
            out.append(HumanMessage(content=parts))
    if cache and messages and out[-1].content:
        out[-1] = out[-1].model_copy(update={'content': _cached(out[-1].content)})
    return out


def _to_ai_message(message: AssistantMessage, origin: str) -> Any:
    from langchain_core.messages import AIMessage

    if isinstance(message.content, str):
        return AIMessage(content=message.content)
    content: List[Any] = []
    calls = []
    # A block of a type this version does not know (an UnknownBlock) is not sent, as an unknown item is not
    for block in message.content:
        if isinstance(block, ReasoningBlock):
            state = block.state if isinstance(block.state, dict) else {}
            if state.get('origin') == origin and isinstance(state.get('block'), dict):
                content.append(state['block'])
        elif isinstance(block, TextBlock):
            content.append({'type': 'text', 'text': block.text})
        elif isinstance(block, ToolCallBlock):
            # A call whose arguments were not valid JSON goes back with none: some LangChain
            # versions drop invalid_tool_calls when formatting, which would orphan its result.
            args = block.args if isinstance(block.args, dict) else {}
            calls.append({'id': block.id, 'name': provider_tool_name(block.name), 'args': args})
    return AIMessage(content=content, tool_calls=calls)


def raw_stop_reason(message: Any) -> Optional[str]:
    """
    Return the stop or finish reason a provider wrote on a LangChain message, as the provider named it.

    Anthropic writes ``stop_reason``, Chat Completions ``finish_reason``, the Responses API
    ``status`` with ``incomplete_details.reason``. Normalize it with ``stop_reason``.

    Returns:
        The provider's reason, or None when the message carries none.
    """
    metadata = getattr(message, 'response_metadata', None) or {}
    return (
        metadata.get('stop_reason')
        or metadata.get('finish_reason')
        or (metadata.get('incomplete_details') or {}).get('reason')
        or metadata.get('status')
    )


# The content blocks a provider writes for a tool call at its place in the reply
# (Anthropic tool_use; the Responses API function_call; LangChain's standard tool_call)
_CALL_KINDS = ('tool_use', 'function_call', 'tool_call')


def from_langchain(message: Any, names: ToolNames, origin: str) -> Tuple[List[Item], StopReason]:
    """Decode an AIMessage (invoked, or aggregated from stream chunks) into items and the stop reason.

    The items are text, toolCall and reasoning, in the order the provider wrote them: a call
    whose content block names it sits at that block's place, and every other call follows
    the content. Provider reasoning blocks are kept whole in `state`, so the next request
    can send them back unchanged. Inline ``<think>`` text is reasoning, ahead of the text.
    """
    calls = [_call_item(call, names) for call in [*message.tool_calls, *message.invalid_tool_calls]]
    calls = [call for call in calls if call is not None]
    by_id: Dict[str, ToolCallItem] = {}
    for call in calls:
        by_id.setdefault(call.value.id, call)
    items: List[Item] = []
    # The calls already placed, by identity: two calls may share an id
    placed: set = set()
    content = message.content
    if isinstance(content, str):
        text, thinking = flatten_content_parts(content)
        if thinking:
            items.append(ReasoningItem(value=ReasoningValue(text=thinking)))
        if text:
            items.append(TextItem(value=text))
    else:
        for block in content:
            kind = block.get('type') if isinstance(block, dict) else 'text'
            if kind == 'text':
                items.append(TextItem(value=block if isinstance(block, str) else block.get('text', '')))
            elif kind in ('thinking', 'redacted_thinking', 'reasoning'):
                state = {'origin': origin, 'block': block}
                items.append(ReasoningItem(value=ReasoningValue(text=reasoning_text(block) or None, state=state)))
            elif kind in _CALL_KINDS:
                call = by_id.get(block.get('call_id') or block.get('id'))
                if call is not None and id(call) not in placed:
                    items.append(call)
                    placed.add(id(call))
    items += [call for call in calls if id(call) not in placed]
    return items, stop_reason(raw_stop_reason(message), bool(calls))


def turn_message(items: List[Item]) -> AssistantMessage:
    """
    Return a turn's message from the model's reply items (``from_langchain``).

    Reasoning first, then text, then calls: the order a turn's message has always had.
    """
    reasoning = [
        ReasoningBlock(text=item.value.text or '', state=item.value.state)
        for item in items
        if isinstance(item, ReasoningItem)
    ]
    texts = [TextBlock(text=item.value) for item in items if isinstance(item, TextItem)]
    calls = [
        ToolCallBlock(id=item.value.id, name=item.value.name, args=item.value.args)
        for item in items
        if isinstance(item, ToolCallItem)
    ]
    return AssistantMessage(content=[*reasoning, *texts, *calls])


def _call_item(call: Dict[str, Any], names: ToolNames) -> Optional[ToolCallItem]:
    """Decode one LangChain tool call, valid or not.

    A call with no name names nothing to run, so it is dropped. A call with no id (a stream
    cut off early) gets a unique one, so the caller can still answer it: the provider rejects
    an empty id, and Anthropic also rejects an id used twice in one conversation.
    """
    if not call.get('name'):
        return None
    args = call.get('args')
    return ToolCallItem(
        value=ToolCallValue(
            id=call.get('id') or f'call_{uuid.uuid4().hex}',
            name=names.caller(call['name']),
            args='' if args is None else args,
        )
    )
