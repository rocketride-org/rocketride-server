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
AI Question and Chat System for RocketRide.

This module provides classes for asking questions to RocketRide's AI, managing chat conversations,
and handling both text and structured JSON responses. Use these classes to build intelligent
applications that can query your documents and data.

Basic Usage:
    from rocketride.schema import Question, DocFilter

    # Simple question
    question = Question()
    question.addQuestion("What are the key findings in the research papers?")
    response = await client.chat(token="chat_token", question=question)

    # Structured JSON response
    question = Question(expectJson=True)
    question.addQuestion("Extract the sales figures by quarter")
    question.addExample("Show Q1 sales", {"Q1": 100000, "Q2": 150000})
    response = await client.chat(token="chat_token", question=question)

Advanced Usage:
    # Question with context and examples
    question = Question()
    question.addInstruction("Analysis", "Focus on financial metrics and trends")
    question.addExample("Revenue analysis", "Total revenue increased 15% year-over-year")
    question.addContext("This is quarterly financial data from 2024")
    question.addQuestion("What were the main revenue drivers?")

Items:
    # An answer is a list of items: text, JSON, images, audio, video, tool calls, reasoning
    answer = Answer.fromResult(response)
    print(answer.getText())
    for item in answer.media():
        print(item.value.mimeType, item.value.path)

    # A question and a history entry can carry items too
    question.addItem(ImageItem(value=MediaValue(mimeType="image/png", path="photos/cat.png")))
    question.addHistory(QuestionHistory(role="assistant", content=answer.items()))
"""

import json
import textwrap
from enum import Enum
from typing import Annotated, Literal, Union, List, Dict, Optional, Any, TypeGuard, get_args
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    Tag,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_serializer,
    model_validator,
)
from .doc import Doc
from .doc_filter import DocFilter


class Tool(BaseModel):
    """
    A tool the model may call, with the conversation in messages or in history.

    The same shape tool nodes publish. `name` is yours and may contain dots
    (`tool_github_1.create_issue`); the engine maps it to a name the provider
    accepts and maps calls back, so you only ever see your own names.
    """

    name: str = Field(min_length=1)
    description: str = ''
    inputSchema: Dict[str, Any] = Field(default_factory=lambda: {'type': 'object', 'properties': {}})


class TextBlock(BaseModel):
    """Plain text inside a message."""

    type: Literal['text'] = 'text'
    text: str


class ToolCallBlock(BaseModel):
    """
    A call the model asked for. Answer it with a ToolResultBlock carrying the same `id`.

    `args` is a dict when the provider returned valid JSON arguments, and the raw string
    when it did not. Answer a string with an error result rather than guessing.
    """

    type: Literal['tool_call'] = 'tool_call'
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    args: Union[Dict[str, Any], str]


class ToolResultBlock(BaseModel):
    """The result of one tool call, sent back in the next user message."""

    type: Literal['tool_result'] = 'tool_result'
    callId: str
    content: str
    isError: bool = False


class ReasoningBlock(BaseModel):
    """
    Model reasoning the provider needs back on the next request.

    `text` is for display. `state` is opaque provider data (an Anthropic thinking
    signature, an OpenAI encrypted reasoning item); keep it unchanged so tool loops
    with reasoning stay valid.
    """

    type: Literal['reasoning'] = 'reasoning'
    text: str = ''
    state: Any = None


def _block_type(model: type) -> str:
    """Return a block model's own tag: the one value of its `type` Literal."""
    return get_args(model.model_fields['type'].annotation)[0]


# The content block types this version knows, and those an assistant turn holds
_BLOCK_TYPES = frozenset(_block_type(model) for model in (TextBlock, ToolCallBlock, ToolResultBlock, ReasoningBlock))
_ASSISTANT_BLOCK_TYPES = frozenset(_block_type(model) for model in (TextBlock, ToolCallBlock, ReasoningBlock))


class UnknownBlock(BaseModel):
    """
    A content block of an assistant turn of a type this version does not know.

    Kept as it came, every field, so the message sent back with `addMessage` does not lose
    it (the TypeScript SDK keeps it alike). `items()` gives it as an UnknownItem of type
    `block` holding the block; `getText()` and `toolCalls()` skip it.
    """

    model_config = ConfigDict(extra='allow')

    type: str

    @field_validator('type')
    @classmethod
    def _type_is_unknown(cls, value: str) -> str:
        """Refuse a known type here: it is validated by its own model, or does not belong in an assistant turn."""
        if value in _ASSISTANT_BLOCK_TYPES:
            raise ValueError(f'{value!r} is a known block type; use its own model')
        if value in _BLOCK_TYPES:
            raise ValueError(f'a {value} block does not belong in an assistant turn')
        return value


def _assistant_block_tag(raw: Any) -> str:
    """Name the model to validate `raw` as: its own type, or 'unknown' for a type an assistant turn does not hold."""
    kind = raw.get('type') if isinstance(raw, dict) else getattr(raw, 'type', None)
    return kind if kind in _ASSISTANT_BLOCK_TYPES else 'unknown'


def _block_shape(raw: Any) -> Any:
    """Refuse a content block that is no object with a string `type`, in the TypeScript SDK's words."""
    if isinstance(raw, dict):
        kind = raw.get('type')
    elif isinstance(raw, BaseModel):
        kind = getattr(raw, 'type', None)
    else:
        kind = None
    if not isinstance(kind, str):
        raise ValueError('each content block must be an object with a string type')
    return raw


UserBlock = Annotated[Union[TextBlock, ToolResultBlock], Field(discriminator='type')]
AssistantBlock = Annotated[
    Union[
        Annotated[TextBlock, Tag('text')],
        Annotated[ToolCallBlock, Tag('tool_call')],
        Annotated[ReasoningBlock, Tag('reasoning')],
        Annotated[UnknownBlock, Tag('unknown')],
    ],
    Discriminator(_assistant_block_tag),
    BeforeValidator(_block_shape),
]


class UserMessage(BaseModel):
    """A user turn: text, and the results of the calls in the assistant turn before it."""

    role: Literal['user'] = 'user'
    content: Union[str, List[UserBlock]]


class AssistantMessage(BaseModel):
    """
    A model turn: text, tool calls and reasoning. Append it to Question.messages as is.

    A block of a type this version does not know is kept as an UnknownBlock, so the turn
    goes back as it came. A `role` left out is `assistant`; any other role is refused.
    """

    role: Literal['assistant'] = 'assistant'
    content: Union[str, List[AssistantBlock]]


Message = Annotated[Union[UserMessage, AssistantMessage], Field(discriminator='role')]
_MESSAGE = TypeAdapter(Message)

# Why the model stopped: 'end_turn', 'tool_use', 'max_tokens', 'stop_sequence' or 'refusal' today.
# A str, not a Literal: a newer server may add a reason, and a client keeps one it does not know as
# it came (an addition stays within protocol 2), so compare it with the values above, never only them.
StopReason = str

# How generated media comes back: stored in the caller's file storage (`download`, the
# default) or as base64 in the answer (`inline`, honoured only under 16 MiB)
MediaReturn = Literal['download', 'inline']


class AnswerError(BaseModel):
    """
    Why a turn produced no message.

    `tools_unsupported` and `invalid_request` are decided before any provider call, so
    they cost no tokens. `invalid_request` means two tool names become the same provider
    name, or a node changed the Question so it breaks a turn rule: fix it, do not retry.
    A Question sent with a broken turn rule is refused when the engine reads it.
    `provider_error` is a call the provider failed or refused: a refused key, a rate
    limit, a model it lacks, an outage. Where the node knows the cause, `message` is the
    node's own sentence for it, naming where to fix it; otherwise only the exception type.
    Never the provider's own words: they are in the engine log.
    A value the node's connection does not allow (a model it does not list) is an
    `invalid_request` whose `reason` is `not_allowed`: it is refused before any provider
    call, and `message` is the server's sentence naming the connection.

    `code` and `reason` are strings: a newer server may add a code or a reason, and a client
    keeps one it does not know as it came (an addition stays within protocol 2). Treat an
    unknown code as a failure, as any error is.
    """

    code: str
    message: str
    reason: Optional[str] = None


# ---------------------------------------------------------------------------
# Items: the content of an Answer, of a Question and of a history entry
# ---------------------------------------------------------------------------
#
# Every item is {"type": ..., "value": ...} on the wire. Attribute names are the
# wire names (camelCase), as on every other model in this module, so a dump is
# the wire form with no aliases.


def check_local_file(file: Any) -> Any:
    """
    Return a media item's local file as given, refusing a string.

    A string is never read as a local path: an item can come from someone else's JSON (an
    app forwarding what it received), and the SDK must not upload whatever file it names.
    A local file to upload is a `pathlib.Path`, bytes or an open binary file object; a file
    already stored goes in `path`. `MediaValue` checks its `file` with this, and `chat()` /
    `resolve_attachments()` check a dict question's items with it before anything is read.
    The TypeScript SDK refuses a string `file` with the same sentence, naming its own kinds.

    Args:
        file: The value of a media item's `file`.

    Returns:
        The same value.

    Raises:
        ValueError: `file` is a string.
    """
    if isinstance(file, str):
        raise ValueError(
            "a media item's file cannot be a string: pass the local file as a pathlib.Path, its bytes "
            'or an open binary file object, or name a stored file in path'
        )
    return file


class MediaValue(BaseModel):
    """
    An image, audio or video file inside an item.

    `path` is in the caller's file storage and is permanent. `url` is a signed HTTP GET
    link to the same file; it expires at `urlExpires`, so anything that stores an item
    keeps the path. `data` is the bytes as base64, when the item is sent or returned
    inline. An item has at least one of `path`, `url`, `data` and `file`. Fields that are
    not set are left out of the dump.

    `file` is a local file not uploaded yet: a `pathlib.Path`, bytes or a binary file object.
    A string is refused (`check_local_file`): it is never read as a local path, so an item
    forwarded from someone else's JSON cannot name a file on this machine. `chat()` uploads
    it to the caller's `.tmp/` and replaces the value with `{mimeType, path}` before anything
    is sent. It is never dumped, and an item read from its wire form (a dict) has no `file`:
    attach one by building a MediaValue, or with `addItem` / `setItems`, which keep it.
    """

    mimeType: str = Field(min_length=1)
    path: Optional[str] = None
    url: Optional[str] = None
    urlExpires: Optional[str] = None
    data: Optional[str] = None
    file: Optional[Any] = Field(default=None, exclude=True)

    @field_validator('file')
    @classmethod
    def _local_file(cls, value: Any) -> Any:
        """Refuse a string `file`: a local file is never read from a string (`check_local_file`)."""
        return check_local_file(value)

    @model_validator(mode='after')
    def _has_content(self) -> 'MediaValue':
        """Refuse a media value that says where nothing is."""
        if self.path is None and self.url is None and self.data is None and self.file is None:
            raise ValueError('a media item needs a path, a url, data or a file')
        return self

    @model_serializer(mode='wrap')
    def _omit_unset(self, handler):
        """Leave unset fields out of the dump, as the TypeScript SDK does."""
        return {key: value for key, value in handler(self).items() if value is not None}


class ToolCallValue(BaseModel):
    """
    A call the model asked for. Answer it with a toolResult item carrying the same `id` as `callId`.

    `args` is a dict when the provider returned valid JSON arguments, and the raw string
    when it did not.
    """

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    args: Union[Dict[str, Any], str]


class ToolResultValue(BaseModel):
    """The result of one tool call, sent back in the next user history entry."""

    callId: str = Field(min_length=1)
    content: str
    isError: bool = False


class ReasoningValue(BaseModel):
    """
    Model reasoning. `text` is for display; keep `state` unchanged when sending it back.

    Fields that are not set are left out of the dump.
    """

    text: Optional[str] = None
    state: Any = None

    @model_serializer(mode='wrap')
    def _omit_unset(self, handler):
        """Leave unset fields out of the dump, as the TypeScript SDK does."""
        return {key: value for key, value in handler(self).items() if value is not None}


def _drop_wire_file(value: Any, info: ValidationInfo) -> Any:
    """
    Leave `file` out of a media value given in its wire form (a dict).

    A local file never comes from the wire; a MediaValue built by the caller keeps it,
    and so does a dict passed to `addItem` / `setItems` (they validate with `keep_file`).
    """
    if isinstance(value, dict) and 'file' in value and not (info.context or {}).get('keep_file'):
        return {key: field for key, field in value.items() if key != 'file'}
    return value


_MediaField = Annotated[MediaValue, BeforeValidator(_drop_wire_file)]


class TextItem(BaseModel):
    """Text."""

    type: Literal['text'] = 'text'
    value: str


class JsonItem(BaseModel):
    """A JSON object or list: the answer to a Question with `expectJson`."""

    type: Literal['json'] = 'json'
    value: Union[dict, list]


class ImageItem(BaseModel):
    """An image."""

    type: Literal['image'] = 'image'
    value: _MediaField


class AudioItem(BaseModel):
    """An audio clip."""

    type: Literal['audio'] = 'audio'
    value: _MediaField


class VideoItem(BaseModel):
    """A video."""

    type: Literal['video'] = 'video'
    value: _MediaField


class ToolCallItem(BaseModel):
    """A tool call the model made."""

    type: Literal['toolCall'] = 'toolCall'
    value: ToolCallValue


class ToolResultItem(BaseModel):
    """The result of a tool call, sent back to the model."""

    type: Literal['toolResult'] = 'toolResult'
    value: ToolResultValue


class ReasoningItem(BaseModel):
    """The model's reasoning."""

    type: Literal['reasoning'] = 'reasoning'
    value: ReasoningValue


# The item types this version knows, in the order of the union below
ITEM_TYPES = ('text', 'json', 'image', 'audio', 'video', 'toolCall', 'toolResult', 'reasoning')


class UnknownItem(BaseModel):
    """
    An item of a type this version does not know.

    Kept as it came, so an Answer passed on does not lose it; `getText()`, `getJson()`,
    `media()` and `toolCalls()` skip it.
    """

    type: str
    value: Any = None

    @field_validator('type')
    @classmethod
    def _type_is_unknown(cls, value: str) -> str:
        """Refuse a known type here: it is validated by its own model."""
        if value in ITEM_TYPES:
            raise ValueError(f'{value!r} is a known item type; use its own model')
        return value


def _item_tag(raw: Any) -> str:
    """Name the model to validate `raw` as: its own type, or 'unknown' for a type this version does not know."""
    kind = raw.get('type') if isinstance(raw, dict) else getattr(raw, 'type', None)
    return kind if kind in ITEM_TYPES else 'unknown'


Item = Annotated[
    Union[
        Annotated[TextItem, Tag('text')],
        Annotated[JsonItem, Tag('json')],
        Annotated[ImageItem, Tag('image')],
        Annotated[AudioItem, Tag('audio')],
        Annotated[VideoItem, Tag('video')],
        Annotated[ToolCallItem, Tag('toolCall')],
        Annotated[ToolResultItem, Tag('toolResult')],
        Annotated[ReasoningItem, Tag('reasoning')],
        Annotated[UnknownItem, Tag('unknown')],
    ],
    Discriminator(_item_tag),
]
KnownItem = Union[TextItem, JsonItem, ImageItem, AudioItem, VideoItem, ToolCallItem, ToolResultItem, ReasoningItem]
MediaItem = Union[ImageItem, AudioItem, VideoItem]
# The items the prompt text cannot carry (see Question.hasStructuredContent)
_STRUCTURED_ITEMS = (ImageItem, AudioItem, VideoItem, ToolCallItem, ToolResultItem, ReasoningItem)
_ITEM = TypeAdapter(Item)

# The keys each of the two forms this release writes is read from (`Answer.fromEntry`): every other key is ignored
_ANSWER_KEYS = frozenset({'answer', 'expectJson', 'stopReason', 'error', 'tokens', 'message'})
_TURN_KEYS = frozenset({'message', 'stopReason', 'error', 'tokens'})


def parse_item(raw: Any) -> Item:
    """
    Validate one item from its wire form (or return an item model as it is).

    Args:
        raw: A dict `{"type": ..., "value": ...}`, or an item model.

    A `file` key in a media value's dict is ignored: a local file never comes from the wire.

    Returns:
        Item: The item's model; `UnknownItem` for a type this version does not know.

    Raises:
        pydantic.ValidationError: If a known type's value has the wrong shape (a ValueError).
    """
    return _ITEM.validate_python(raw)


def _caller_item(raw: Any) -> Item:
    """Validate one item a caller hands to `addItem` / `setItems`: as `parse_item`, but a media dict keeps its `file`."""
    return _ITEM.validate_python(raw, context={'keep_file': True})


def is_text_item(item: Any) -> TypeGuard[TextItem]:
    """Return True for a text item."""
    return isinstance(item, TextItem)


def is_json_item(item: Any) -> TypeGuard[JsonItem]:
    """Return True for a JSON item."""
    return isinstance(item, JsonItem)


def is_image_item(item: Any) -> TypeGuard[ImageItem]:
    """Return True for an image item."""
    return isinstance(item, ImageItem)


def is_audio_item(item: Any) -> TypeGuard[AudioItem]:
    """Return True for an audio item."""
    return isinstance(item, AudioItem)


def is_video_item(item: Any) -> TypeGuard[VideoItem]:
    """Return True for a video item."""
    return isinstance(item, VideoItem)


def is_media_item(item: Any) -> TypeGuard[MediaItem]:
    """Return True for an image, audio or video item."""
    return isinstance(item, (ImageItem, AudioItem, VideoItem))


def is_tool_call_item(item: Any) -> TypeGuard[ToolCallItem]:
    """Return True for a tool call item."""
    return isinstance(item, ToolCallItem)


def is_tool_result_item(item: Any) -> TypeGuard[ToolResultItem]:
    """Return True for a tool result item."""
    return isinstance(item, ToolResultItem)


def is_reasoning_item(item: Any) -> TypeGuard[ReasoningItem]:
    """Return True for a reasoning item."""
    return isinstance(item, ReasoningItem)


def is_known_item(item: Any) -> TypeGuard[KnownItem]:
    """Return True for an item of a type this version knows; False for an UnknownItem."""
    return isinstance(item, get_args(KnownItem))


def _text_of(items: List[Any]) -> str:
    """
    Return the text of a list of items: the text items joined.

    With no text item, the first JSON item serialised, so a JSON answer reads as text.
    Every other item is skipped.
    """
    texts = [item.value for item in items if isinstance(item, TextItem)]
    if texts:
        return ''.join(texts)
    for item in items:
        if isinstance(item, JsonItem):
            return json.dumps(item.value)
    return ''


# The item type a content block of a type this version does not know becomes in `items()`. Not the
# block's own type: that may name an item type (an `image` block is no image item)
_UNKNOWN_BLOCK_ITEM = 'block'


def _message_items(message: 'AssistantMessage') -> List[Item]:
    """
    Return a turn-mode message's content as items, in its order.

    A block of a type this version does not know is an UnknownItem of type `block` whose value is the block as it came.
    """
    content = message.content
    if isinstance(content, str):
        return [TextItem(value=content)] if content else []
    items: List[Item] = []
    for block in content:
        if isinstance(block, TextBlock):
            items.append(TextItem(value=block.text))
        elif isinstance(block, ToolCallBlock):
            items.append(ToolCallItem(value=ToolCallValue(id=block.id, name=block.name, args=block.args)))
        elif isinstance(block, ReasoningBlock):
            items.append(ReasoningItem(value=ReasoningValue(text=block.text or None, state=block.state)))
        else:
            items.append(UnknownItem(type=_UNKNOWN_BLOCK_ITEM, value=block.model_dump()))
    return items


def _is_item_list(value: Any) -> bool:
    """Return True for a list of `{type, ...}` objects: the items of an Answer's dump, before each is read."""
    return isinstance(value, list) and all(
        isinstance(item, dict) and isinstance(item.get('type'), str) for item in value
    )


def _found(entry: Any) -> str:
    """Name what an answers entry that is neither form of this release is, for the refusal: the TypeScript SDK's words."""
    if isinstance(entry, str):
        return 'a string'
    if isinstance(entry, list):
        return 'a list'
    if entry is None:
        return 'null'
    if isinstance(entry, bool):
        return 'a boolean'
    if isinstance(entry, (int, float)):
        return 'a number'
    if isinstance(entry, dict):
        if 'answer' in entry and 'expectJson' in entry:
            return 'an object whose answer is not a list of items'
        return 'an object with neither answer and expectJson nor a message object'
    return f'a {type(entry).__name__}'


def _not_an_answer(entry: Any) -> ValueError:
    """Return the refusal of an answers entry that is neither form this release writes (`Answer.fromEntry`)."""
    return ValueError(
        'not an answer of this release: an answers entry is an Answer (answer, a list of items, and expectJson) '
        f'or a turn (a message object), and this one is {_found(entry)}; an earlier version of RocketRide may have '
        'saved it'
    )


def _check_assistant_block(block: Any) -> None:
    """
    Refuse a content block of an answer's message that is of the wrong kind, in the TypeScript SDK's sentence.

    A block of a type this version does not know passes, and is kept as an UnknownBlock.

    Raises:
        ValueError: Naming the block and why.
    """
    if not isinstance(block, dict) or not isinstance(block.get('type'), str):
        raise ValueError('invalid message.content: each content block must be an object with a string type')
    kind = block['type']
    if kind == 'text':
        if not isinstance(block.get('text'), str):
            raise ValueError('invalid message.content: a text block needs its text')
    elif kind == 'tool_call':
        for key in ('id', 'name'):
            if not isinstance(block.get(key), str) or block[key] == '':
                raise ValueError(f'invalid message.content: a tool_call block needs a non-empty {key}')
        if not isinstance(block.get('args'), (str, dict)):
            raise ValueError('invalid message.content: a tool_call block needs its args as an object or a string')
    elif kind == 'reasoning':
        if 'text' in block and not isinstance(block['text'], str):
            raise ValueError("invalid message.content: a reasoning block's text must be a string")
    elif kind in _BLOCK_TYPES:
        raise ValueError(f'invalid message.content: a {kind} block does not belong in an assistant turn')


def _check_message(message: Any) -> None:
    """
    Refuse an answer's `message` that is of the wrong kind, in the TypeScript SDK's sentence.

    Raises:
        ValueError: Naming the field and why.
    """
    if not isinstance(message, dict):
        raise ValueError('invalid message: it must be an object')
    if 'role' in message and message['role'] != 'assistant':
        raise ValueError("invalid message.role: an answer's message is the assistant's turn")
    content = message.get('content')
    if isinstance(content, str):
        return
    if not isinstance(content, list):
        raise ValueError('invalid message.content: it must be a string or a list of blocks')
    for block in content:
        _check_assistant_block(block)


def _check_entry_fields(entry: Dict[str, Any]) -> None:
    """
    Refuse an answer entry whose own fields are of the wrong kind, in the TypeScript SDK's sentences and order.

    `message` (and each of its content blocks), `stopReason`, `error` and `tokens` are checked here
    before the models read them, so the caller hears the one sentence both SDKs give for each
    refusal, never the models' own text. A key or a value this version does not know passes.

    Args:
        entry: The answer entry.

    Raises:
        ValueError: Naming the field and why.
    """
    if entry.get('message') is not None:
        _check_message(entry['message'])
    stop_reason = entry.get('stopReason')
    if stop_reason is not None and not isinstance(stop_reason, str):
        raise ValueError('invalid stopReason: it must be a string')
    error = entry.get('error')
    if error is not None:
        if not isinstance(error, dict):
            raise ValueError('invalid error: it must be an object with a code and a message')
        for key in ('code', 'message'):
            if not isinstance(error.get(key), str):
                raise ValueError(f'invalid error.{key}: it must be a string')
        if error.get('reason') is not None and not isinstance(error['reason'], str):
            raise ValueError('invalid error.reason: it must be a string')
    tokens = entry.get('tokens')
    if tokens is not None and not isinstance(tokens, dict):
        raise ValueError('invalid tokens: it must be an object')


def _entry_fields(entry: Dict[str, Any], keys: frozenset) -> Dict[str, Any]:
    """
    Return the fields of an answer entry that its Answer is built from: the keys named, every other key ignored.

    Args:
        entry: The answer entry.
        keys: The keys its form is read from.

    Returns:
        The fields, ready for `Answer.model_validate`.
    """
    return {key: entry[key] for key in keys if key in entry}


def answer_items(entry: Any) -> List[Item]:
    """
    Return the items of one answer entry, in either form this release writes.

    The same as `Answer.fromEntry(entry).items()`; see there for the forms read.

    Args:
        entry: One entry under a result's `answers` key.

    Returns:
        List[Item]: The answer's items, in order. Unknown item types are kept.

    Raises:
        ValueError: If the entry is neither form, or an item or the message is malformed.
    """
    return Answer.fromEntry(entry).items()


def join_text_items(items: List[Item]) -> List[Item]:
    """
    Return items with each run of consecutive text items joined into one text item.

    The same as the TypeScript SDK's `joinTextItems`: text split across items (markdown above
    all) then reads as one piece. Every other item is kept as it is, in order, and ends the run
    before it; a run of one text item is kept as it is. The list given is not changed. A caller
    that draws only some item types filters them out first, so a skipped item does not split
    the text around it.

    Args:
        items: The items, in order.

    Returns:
        List[Item]: A new list with the text runs joined.
    """
    joined: List[Item] = []
    for item in items:
        if isinstance(item, TextItem) and joined and isinstance(joined[-1], TextItem):
            joined[-1] = TextItem(value=joined[-1].value + item.value)
        else:
            joined.append(item)
    return joined


class Answer(BaseModel):
    """
    Handles AI responses from RocketRide chat operations.

    The content of an Answer is a list of items (`answer`), in the order the model
    issued them: text, JSON, images, audio, video, tool calls and reasoning. A text
    answer is one text item; a JSON answer is one JSON item. `stopReason` says why the
    model stopped; `error` is set when the call failed, and the Answer then has no
    content. You typically receive Answer objects from chat operations rather than
    creating them directly; read one from a result with `Answer.fromResult` or
    `Answer.fromEntry`, which read the two forms this release writes and refuse anything else.

    Example:
        result = await client.chat(token="chat_token", question=question)
        answer = Answer.fromResult(result)

        # Get response as text
        text_response = answer.getText()
        print(text_response)

        # If expecting JSON, get structured data
        if answer.isJson():
            data = answer.getJson()
            print(data['sales_total'])

        # Images, audio and video
        for item in answer.media():
            print(item.type, item.value.mimeType, item.value.path)
    """

    answer: List[Item] = Field(default_factory=list)
    expectJson: bool = False
    # Turn-total LLM token usage (input/output/cache/model/calls) plus a per-call
    # `breakdown` list; surfaced in the Trace and the action history. Billing is
    # unaffected — it flows through the separate per-call metrics.counter path.
    tokens: Optional[Dict[str, Any]] = None
    # Set only for a turn-mode Question: the model's turn and why it stopped, or the error.
    message: Optional[AssistantMessage] = None
    stopReason: Optional[StopReason] = None
    error: Optional[AnswerError] = None

    @field_validator('answer', mode='before')
    @classmethod
    def prohibit_answer_on_creation(cls, value):
        """Take only a list of items here; a string or a JSON value is set with setAnswer(), which wraps it."""
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("Field 'answer' takes a list of items; use setAnswer() for a string or a JSON value")
        return value

    @model_serializer(mode='wrap')
    def _omit_unset_turn_fields(self, handler):
        """Leave the turn fields out of a text answer's dump, so it stays as it was."""
        data = handler(self)
        for key in ('message', 'stopReason', 'error'):
            if data.get(key) is None:
                data.pop(key, None)
        return data

    def toolCalls(self) -> List[ToolCallBlock]:
        """
        Return the calls in this answer, in the order the model made them.

        For a turn-mode answer, the calls in `message`; otherwise the toolCall items, as
        blocks. Empty for an answer that made no calls.
        """
        if self.message is not None:
            if isinstance(self.message.content, str):
                return []
            return [block for block in self.message.content if isinstance(block, ToolCallBlock)]
        return [
            ToolCallBlock(id=item.value.id, name=item.value.name, args=item.value.args)
            for item in self.answer
            if isinstance(item, ToolCallItem)
        ]

    def items(self) -> List[Item]:
        """
        Return the answer's items, in the order the model issued them.

        For a turn-mode answer (`message` set), the message's content as items: text,
        toolCall and reasoning, and a block of a type this version does not know as an
        UnknownItem of type `block` holding the block as it came. Items of a type this
        version does not know are kept as UnknownItem; skip them. The list is a copy.
        """
        if self.message is not None:
            return _message_items(self.message)
        return list(self.answer)

    def media(self) -> List[MediaItem]:
        """Return the image, audio and video items, in order."""
        return [item for item in self.items() if is_media_item(item)]

    def setItems(self, items: List[Union[Item, Dict[str, Any]]]):
        """
        Set the answer's items, replacing any it had (used by the node that makes the answer).

        A turn answer's `message` is cleared: the items are its content now. `stopReason`
        becomes `end_turn` when it is not set yet.

        Args:
            items: Item models, or their dicts (a media value's `file` is kept; a string `file` is refused).

        Raises:
            ValueError: If an item is malformed.
        """
        self.answer = [_caller_item(item) for item in items]
        self.message = None
        self._settle_stop_reason()

    def addItem(self, item: Union[Item, Dict[str, Any]]):
        """
        Append one item to the answer (used by the node that makes the answer).

        A turn answer's `message` becomes its items first, then is cleared, so the item follows
        the message's content. `stopReason` becomes `end_turn` when it is not set yet.

        Args:
            item: An item model, or its dict (a media value's `file` is kept; a string `file` is refused).

        Raises:
            ValueError: If the item is malformed (the answer is left as it was).
        """
        added = _caller_item(item)
        if self.message is not None:
            self.answer = _message_items(self.message)
            self.message = None
        self.answer.append(added)
        self._settle_stop_reason()

    def _settle_stop_reason(self):
        """Give an answer with content the stop reason of a complete reply, unless the node set one."""
        if self.stopReason is None:
            self.stopReason = 'end_turn'

    @classmethod
    def fromEntry(cls, entry: Any) -> 'Answer':
        """
        Read one entry under a result's `answers` key, in one of the two forms this release writes.

        The forms read:
            - the items form, an Answer's dump: `{"answer": [items], "expectJson", "tokens", "stopReason"?, "error"?}`;
            - the turn form, for a turn-mode Question: `{"message", "stopReason"?, "error"?, "tokens"?}`;
              `message` is set, and `items()` gives its content as items.

        An entry holding `answer` and `expectJson` is the items form, and its `answer` must be a list
        of `{type, ...}` items (a `message` beside them is read too); otherwise an entry holding a
        `message` object is the turn form, which reads `message`, `stopReason`, `error` and `tokens`
        alone. Anything else is refused, naming what it is: a string, a list, any other object (the
        answers an earlier version wrote or saved). A key this version does not know is ignored
        (inside `error` and a known content block too), and a value it does not know is kept as it
        came: an item or a content block of an unknown type (an UnknownItem, an UnknownBlock sent
        back with the message), and a `stopReason`, `error.code` or `error.reason`. A value of the
        wrong kind (a `stopReason` that is no string, a block that is no object with a string `type`,
        a block an assistant turn does not hold) and a `message` with no content are refused; a
        `message` with no `role` is the assistant's.

        Args:
            entry: One entry under a result's `answers` key.

        Returns:
            Answer: The answer.

        Raises:
            ValueError: If the entry is neither form, or an item or the message is malformed.
        """
        if isinstance(entry, dict):
            if 'answer' in entry and 'expectJson' in entry:
                if not _is_item_list(entry['answer']):
                    raise _not_an_answer(entry)
                if not isinstance(entry['expectJson'], bool):
                    raise ValueError('invalid expectJson: it must be true or false')
                _check_entry_fields(entry)
                return cls.model_validate(_entry_fields(entry, _ANSWER_KEYS))
            if isinstance(entry.get('message'), dict):
                # The turn form reads its four keys alone: an `answer` beside them is ignored
                _check_entry_fields(entry)
                return cls.model_validate(_entry_fields(entry, _TURN_KEYS))
        raise _not_an_answer(entry)

    @classmethod
    def fromResult(cls, result: Dict[str, Any], key: str = 'answers') -> 'Answer':
        """
        Read the answer a `client.chat()` call returned: the last entry under `key`.

        The entry is read with `fromEntry`, which reads the two forms this release writes.

        Args:
            result: The dict `client.chat()` returned.
            key: The result key the response node wrote to.

        Returns:
            Answer: The answer. A turn-mode entry gives `message` and `stopReason` set, or `error` set.

        Raises:
            ValueError: If `result` has no entry under `key` (a blocked guardrail, or a wrong key),
                or as `fromEntry` raises.
        """
        entries = result.get(key) or []
        if not entries:
            raise ValueError(f"no '{key}' entry in the result")
        return cls.fromEntry(entries[-1])

    def parsePython(self, value: str) -> Any:
        """
        Extract Python code from AI response.

        Removes code block markers and returns clean Python code.
        Used when AI returns Python code snippets in responses.

        Args:
            value: AI response containing Python code

        Returns:
            Clean Python code string
        """
        offset = value.find('```python')
        if offset >= 0:
            value = value[offset + 9 :]
            offset = value.rfind('```')
            if offset >= 0:
                value = value[:offset]
        return value

    def setAnswer(self, value: Union[str, dict, list]):
        """
        Set the AI response value (used internally by the system).

        The value becomes the answer's one item, replacing any it had. With `expectJson`,
        a dict or a list (or a string holding one) becomes a JSON item; otherwise a string
        becomes a text item, and a dict or a list a text item of its JSON. A turn answer's
        `message` is cleared. `stopReason` becomes `end_turn` when it is not set yet.

        Args:
            value: The response from the AI - text, dict, or list

        Raises:
            ValueError: With `expectJson`, if the value is not a dict or a list, or a string holding one.
        """
        if self.expectJson:
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except json.JSONDecodeError:
                    raise ValueError('Expected a JSON-compatible answer (dict or list).')
            if not isinstance(value, (dict, list)):
                raise ValueError('Expected a JSON-compatible answer (dict or list).')
            # Built without validation, so the value stays the caller's own object
            self.answer = [JsonItem.model_construct(value=value)]
        else:
            if isinstance(value, (dict, list)):
                value = json.dumps(value)
            elif not isinstance(value, str):
                raise ValueError('Answer must be text, dict, or list.')
            self.answer = [TextItem(value=value)]
        self.message = None
        self._settle_stop_reason()

    def getText(self) -> str:
        """
        Get the response as plain text.

        Returns:
            str: The text items joined. With no text item, the JSON item serialised. For a
            turn, the text of `message`. Media, tool calls and reasoning are not text.

        Example:
            response_text = answer.getText()
            print(f"AI said: {response_text}")
        """
        if self.message is not None:
            content = self.message.content
            if isinstance(content, str):
                return content
            return ''.join(block.text for block in content if isinstance(block, TextBlock))
        return _text_of(self.answer)

    def getJson(self) -> Optional[Dict]:
        """
        Get the response as structured JSON data.

        Returns:
            Dict or List: The JSON item's value; else the text parsed as JSON; None when
            the answer has neither.

        Raises:
            ValueError: If the answer's text is not valid JSON

        Example:
            if answer.isJson():
                data = answer.getJson()
                sales_data = data['quarterly_sales']
        """
        for item in self.answer:
            if isinstance(item, JsonItem):
                return item.value
        if not any(isinstance(item, TextItem) for item in self.answer):
            return None
        try:
            return json.loads(self.getText())
        except json.JSONDecodeError:
            raise ValueError('Answer is not in JSON format.')

    def isJson(self) -> bool:
        """
        Check if this answer contains JSON data.

        Returns:
            bool: True if the answer was made to be JSON (`expectJson`) or holds a JSON item
        """
        return self.expectJson or any(isinstance(item, JsonItem) for item in self.answer)


class QuestionHistory(BaseModel):
    """
    Represents a single message in a chat conversation history.

    Used to maintain conversation context across multiple exchanges
    with the AI. Each message has a role (user, system, assistant)
    and content.

    Attributes:
        role: Who sent this message ('user', 'system', or 'assistant')
        content: The message content: a string, or a list of items (text, media, tool
            calls and results, reasoning). A string is written into the prompt as text.

    Example:
        # Building conversation history
        history = [
            QuestionHistory(role="user", content="What is machine learning?"),
            QuestionHistory(role="assistant", content="Machine learning is..."),
            QuestionHistory(role="user", content="Give me examples")
        ]

        # An answer's items as the assistant's entry
        question.addHistory(QuestionHistory(role="assistant", content=answer.items()))
    """

    role: str  # 'user', 'system', or 'assistant'
    content: Union[str, List[Item]]  # The message content: a string, or items


class QuestionInstruction(BaseModel):
    """
    Provides specific instructions to guide the AI's response.

    Instructions help you get better, more focused answers by telling
    the AI exactly how you want it to respond, what to focus on,
    and what format to use.

    Attributes:
        subtitle: Brief description of what this instruction is about
        instructions: Detailed guidance for the AI

    Example:
        instruction = QuestionInstruction(
            subtitle="Response Format",
            instructions="Provide a concise summary followed by bullet points"
        )
    """

    subtitle: str  # Brief title for this instruction
    instructions: str  # Detailed instruction text


class QuestionExample(BaseModel):
    """
    Shows the AI an example of the kind of response you want.

    Examples are powerful for getting consistent, well-formatted responses.
    The AI will try to match the style and format of your examples.

    Attributes:
        given: Example question or input
        result: Example response you want for that input

    Example:
        example = QuestionExample(
            given="What was Q1 revenue?",
            result='{"Q1_revenue": 1250000, "currency": "USD"}'
        )
    """

    given: str  # Example input/question
    result: str  # Example output/response


class QuestionText(BaseModel):
    """
    Represents a single question with optional AI embeddings.

    Used internally to store questions along with their vector
    representations for semantic search and processing.

    Attributes:
        text: The actual question text
        embedding_model: AI model used for creating embeddings (if any)
        embedding: Vector representation of the question (if any)
    """

    text: str  # The question text
    embedding_model: Optional[str] = None  # Model name for embeddings
    embedding: Optional[List[float]] = None  # Vector representation


class QuestionType(str, Enum):
    """
    Defines different types of questions and queries you can ask.

    Different question types use different processing approaches
    for optimal results.

    Values:
        QUESTION: Basic question-answering
        SEMANTIC: Uses meaning-based search and understanding
        KEYWORD: Uses keyword matching and text search
        GET: Retrieves specific information or data
        PROMPT: Raw prompt without additional processing
    """

    QUESTION = 'question'  # Basic question-answering
    SEMANTIC = 'semantic'  # Semantic search and understanding
    KEYWORD = 'keyword'  # Keyword-based search
    GET = 'get'  # Information retrieval
    PROMPT = 'prompt'  # Raw prompt processing


class Question(BaseModel):
    """
    Main class for asking questions to RocketRide's AI system.

    Use Question to ask the AI about your documents, get analysis,
    extract information, and have conversations. Supports both simple
    text questions and complex queries with examples, context, and
    structured JSON responses.

    The Question class is your primary interface for AI interactions,
    supporting everything from simple queries to sophisticated analysis
    with custom instructions and response formats.

    Basic Usage:
        # Simple question
        q = Question()
        q.addQuestion("What are the main themes in these documents?")

        # Question with JSON response
        q = Question(expectJson=True)
        q.addQuestion("Extract all email addresses")
        q.addExample("Find contacts", ["john@company.com", "mary@corp.org"])

        # Question with context and instructions
        q = Question()
        q.addInstruction("Focus", "Look only at financial data")
        q.addContext("These are quarterly reports from 2024")
        q.addQuestion("What were the revenue trends?")

    Advanced Features:
        - Conversation history for multi-turn chat
        - Custom instructions for response style
        - Examples for consistent formatting
        - Document filtering and search controls
        - JSON schema validation for structured responses

    Attributes:
        type: The type of question/query (semantic, keyword, etc.)
        filter: Controls which documents to search and how
        expectJson: Whether to return structured JSON data
        cachePrefix: Whether the unchanging start of the prompt may be cached
        role: AI role/persona for the conversation
        instructions: List of custom instructions for the AI
        history: Previous conversation messages
        examples: Example question/answer pairs for consistency
        context: Additional context information
        documents: Specific documents to reference
        questions: List of questions to ask
        items: The question's own content as items, in order (text with an image, audio or video)
        messages: The conversation; non-empty switches the Question to turn mode
        tools: Tools the model may call, with the conversation in messages or in history
        mediaReturn: How generated media comes back: 'download' (the default when unset) or 'inline'

    Turn mode:
        A non-empty `messages` sends the conversation as real provider turns with
        native tool calling. The system prompt is role + instructions + examples
        (getSystemPrompt); context, documents and goals are added to the last user
        message. history, questions and expectJson are not allowed in this mode.
    """

    type: QuestionType = Field(
        QuestionType.QUESTION,
        description='Type of question - question uses basic Q&A, semantic uses AI understanding, keyword uses text matching.',
    )
    filter: Optional[DocFilter] = Field(
        default_factory=DocFilter, description='Controls which documents to search and how to process results.'
    )
    expectJson: Optional[bool] = Field(
        False, description='Set to True to get structured JSON responses instead of text.'
    )
    cachePrefix: Optional[bool] = Field(
        False,
        description=(
            'Set to True when this prompt will be sent again with only its context, documents, goals or '
            'questions changed (an agent loop). Providers that support prompt caching may then cache the '
            'unchanging start of the prompt. Providers without it ignore this.'
        ),
    )
    role: Optional[str] = Field(
        '', description='AI role or persona for the conversation (e.g., "You are a financial analyst").'
    )
    instructions: Optional[List[QuestionInstruction]] = Field(
        default_factory=list, description='Custom instructions to guide the AI response.'
    )
    history: Optional[List[QuestionHistory]] = Field(
        default_factory=list, description='Previous messages in this conversation for context.'
    )
    examples: Optional[List[QuestionExample]] = Field(
        default_factory=list, description='Example question/answer pairs to show desired response format.'
    )
    context: Optional[List[str]] = Field(
        default_factory=list, description='Additional context information to help the AI understand your question.'
    )
    goals: Optional[List[str]] = Field(
        default_factory=list,
        description='High-level objectives the AI should work towards (rendered as ### Goal before the prompt).',
    )
    documents: Optional[List[Doc]] = Field(
        default_factory=list, description='Specific documents to reference when answering.'
    )
    questions: Optional[List[QuestionText]] = Field(
        default_factory=list, description='List of questions to ask (usually just one).'
    )
    items: List[Item] = Field(
        default_factory=list,
        description="The question's own content as items, in order: text with an image, audio or video.",
    )
    messages: List[Message] = Field(
        default_factory=list,
        description='The conversation, sent as real provider turns. Non-empty switches the Question to turn mode.',
    )
    tools: List[Tool] = Field(
        default_factory=list,
        description='Tools the model may call, with the conversation in messages or in history.',
    )
    mediaReturn: Optional[MediaReturn] = Field(
        None,
        description=(
            'How generated media comes back: download (stored in your file storage; the default when unset) '
            'or inline (base64 in the answer, honoured only under 16 MiB).'
        ),
    )

    @model_serializer(mode='wrap')
    def _omit_empty_turn_fields(self, handler):
        """Leave empty items, messages and tools, and an unset mediaReturn, out of the dump, so a legacy Question's JSON stays as it was."""
        data = handler(self)
        for key in ('items', 'messages', 'tools', 'mediaReturn'):
            if not data.get(key):
                data.pop(key, None)
        return data

    @model_validator(mode='after')
    def _check_turn_on_parse(self) -> 'Question':
        self.checkTurn()
        return self

    def isTurn(self) -> bool:
        """Return True when this Question is in turn mode (non-empty `messages`)."""
        return bool(self.messages)

    def hasStructuredContent(self) -> bool:
        """
        Return True when the question's items or a history entry hold something that is not text.

        That is an image, audio, video, tool call, tool result or reasoning item. `getPrompt()`
        writes only text, so such a question must be sent to the model as structured messages,
        not as the prompt text. Text and JSON items, string history entries and items of a type
        this version does not know do not count. `messages` (turn mode) and `tools` are not
        looked at: a caller checks `isTurn()` and `tools` for those.

        Returns:
            bool: True when the prompt text would leave content out.
        """
        # `history` is Optional: None is no history
        history = self.history or []
        lists = [self.items, *(entry.content for entry in history if not isinstance(entry.content, str))]
        return any(isinstance(item, _STRUCTURED_ITEMS) for items in lists for item in items)

    def _tools_repeat(self) -> bool:
        """Return True when two tools share a name."""
        names = [tool.name for tool in self.tools]
        return len(names) != len(set(names))

    def _turn_conflict(self) -> Optional[str]:
        # Without messages, tools go with the conversation in history (items); only their names are checked
        if not self.messages:
            return 'tool names must be unique' if self._tools_repeat() else None
        for name in ('history', 'questions', 'expectJson', 'items'):
            if getattr(self, name):
                return f'{name} cannot be used with messages'
        if self._tools_repeat():
            return 'tool names must be unique'
        for i, msg in enumerate(self.messages):
            if msg.role != 'user' or isinstance(msg.content, str):
                continue
            results = [block for block in msg.content if block.type == 'tool_result']
            if not results:
                continue
            prev = self.messages[i - 1] if i > 0 else None
            calls = (
                {block.id for block in prev.content if block.type == 'tool_call'}
                if prev is not None and prev.role == 'assistant' and not isinstance(prev.content, str)
                else set()
            )
            seen: set[str] = set()
            for block in results:
                if block.callId not in calls:
                    return f'tool result {block.callId!r} has no matching tool call in the preceding assistant message'
                if block.callId in seen:
                    return f'tool call {block.callId!r} already has a result'
                seen.add(block.callId)
        return None

    def checkTurn(self):
        """
        Check the turn-mode rules. Parsing runs this; call it after editing fields by hand.

        Raises:
            ValueError: Naming the broken rule.
        """
        problem = self._turn_conflict()
        if problem is None and self.messages and self.messages[-1].role != 'user':
            problem = 'the last message must be a user message'
        if problem:
            raise ValueError(problem)

    def addMessage(self, message: Union[UserMessage, AssistantMessage, Dict[str, Any]]):
        """
        Append a message to the conversation, switching the Question to turn mode.

        Args:
            message: A UserMessage, an AssistantMessage (such as `answer.message`), or the dict form of one.

        Raises:
            ValueError: If the message is malformed or the Question uses a field turn mode does not allow.
        """
        self.messages.append(_MESSAGE.validate_python(message))
        problem = self._turn_conflict()
        if problem:
            self.messages.pop()
            raise ValueError(problem)

    def addToolResult(self, callId: str, content: str, isError: bool = False):
        """
        Add the result of a tool call to the user message that answers it.

        Opens that user message after an assistant turn, or adds to it if open.

        Args:
            callId: The `id` of the ToolCallBlock this answers.
            content: The result, as text.
            isError: True when the tool failed; the model sees it as an error.

        Raises:
            ValueError: If no assistant turn before it made a call with this id.
        """
        tail = self.messages[-1] if self.messages else None
        asked = self.messages[-2] if tail is not None and tail.role == 'user' and len(self.messages) > 1 else tail
        calls = asked.content if asked is not None and asked.role == 'assistant' else []
        if isinstance(calls, str) or not any(getattr(block, 'id', None) == callId for block in calls):
            raise ValueError(f'no tool call {callId!r} in the last assistant message')
        if (
            tail is not asked
            and not isinstance(tail.content, str)
            and any(
                getattr(block, 'type', None) == 'tool_result' and getattr(block, 'callId', None) == callId
                for block in tail.content
            )
        ):
            raise ValueError(f'tool call {callId!r} already has a result')
        result = ToolResultBlock(callId=callId, content=content, isError=isError)
        if tail is asked:
            self.messages.append(UserMessage(content=[result]))
        elif isinstance(tail.content, str):
            tail.content = [TextBlock(text=tail.content), result]
        else:
            tail.content.append(result)

    def addInstruction(self, title: str, instruction: str):
        """
        Add a custom instruction to guide the AI's response.

        Instructions help you get better answers by telling the AI
        exactly what you want, how to format the response, what to
        focus on, etc.

        Args:
            title: Brief title for this instruction
            instruction: Detailed instruction text

        Example:
            question.addInstruction("Format", "Use bullet points for key findings")
            question.addInstruction("Focus", "Emphasize financial metrics")
        """
        self.instructions.append(QuestionInstruction(subtitle=title, instructions=instruction))

    def addExample(self, given: str, result: Union[dict, list, str]):
        """
        Add an example to show the AI the kind of response you want.

        Examples are very effective for getting consistent, well-formatted
        responses. The AI will try to match your examples.

        Args:
            given: Example question or input
            result: Example response (can be text, dict, or list)

        Example:
            question.addExample("What is the revenue?", "Total revenue was $1.2M")
            question.addExample("Show sales by region", {"North": 500000, "South": 700000})
        """
        if isinstance(result, (dict, list)):
            result = json.dumps(result)
        self.examples.append(QuestionExample(given=given, result=result))

    def addContext(self, context: Union[str, dict, List[str], List[dict]]):
        """
        Add context information to help the AI understand your question better.

        Context helps the AI understand the background, domain, time period,
        or other important information about your question.

        Args:
            context: Context information - can be strings, dicts, or lists

        Example:
            question.addContext("This data is from Q4 2024 financial reports")
            question.addContext({"company": "TechCorp", "year": 2024, "department": "Sales"})
        """
        if not isinstance(context, list):
            context = [context]

        for item in context:
            if isinstance(item, str):
                self.context.append(item)
            elif isinstance(item, (dict, list)):
                self.context.append(str(item))
            else:
                raise Exception(f'Context item must be string, dict, or list, not {type(item).__name__}')

    def addHistory(self, item: QuestionHistory):
        """
        Add a conversation history item for multi-turn chat.

        Use this to maintain context across multiple questions
        in a conversation.

        Args:
            item: A QuestionHistory object with role and content

        Example:
            question.addHistory(QuestionHistory(role="user", content="What is ML?"))
            question.addHistory(QuestionHistory(role="assistant", content="Machine learning is..."))
        """
        self.history.append(item)

    def addGoal(self, goal: str):
        """
        Add a high-level goal or objective for the AI to work towards.

        Goals describe what the user ultimately wants to achieve and are
        rendered in the prompt as a dedicated ### Goal section, separate
        from the step-specific prompt instructions.

        Args:
            goal: The goal or objective text

        Example:
            question.addGoal("Find all revenue trends in the quarterly reports")
        """
        self.goals.append(goal)

    def addQuestion(self, question: str):
        """
        Add a question to ask the AI.

        This is the main question you want answered. Most Question
        objects have just one question.

        Args:
            question: The question text to ask

        Example:
            question.addQuestion("What are the key findings in these reports?")
        """
        self.questions.append(QuestionText(text=question))

    def addItem(self, item: Union[Item, Dict[str, Any]]):
        """
        Add an item to the question's own content: text, or an image, audio or video.

        Items are sent in the order they were added. Text items are written into the
        prompt after the questions; media is sent to the model beside the prompt.

        Args:
            item: An item model, or its dict (a media value's `file` is kept, to be uploaded by `chat()`;
                a string `file` is refused, never read as a local path).

        Raises:
            ValueError: If the item is malformed, or the Question is in turn mode.

        Example:
            question.addItem(TextItem(value='What is in this picture?'))
            question.addItem(ImageItem(value=MediaValue(mimeType='image/png', path='photos/cat.png')))
        """
        self.items.append(_caller_item(item))
        problem = self._turn_conflict()
        if problem:
            self.items.pop()
            raise ValueError(problem)

    def addDocuments(self, documents: Union[Doc, List[Doc]]):
        """
        Add specific documents for the AI to reference.

        Use this when you want the AI to focus on particular documents
        rather than searching all available content.

        Args:
            documents: Document or list of documents to include

        Example:
            question.addDocuments(search_results[:5])  # Use top 5 results
        """
        if not isinstance(documents, list):
            documents = [documents]

        for item in documents:
            if isinstance(item, str):
                self.documents.append(Doc(chunkId=0, objectId='', page_content=item))
            elif isinstance(item, Doc):
                self.documents.append(item)
            else:
                raise Exception(f'Documents must be Doc objects or strings, not {type(item).__name__}')

    def getPrompt(self, has_previous_json_failed: bool = False) -> str:
        """
        Generate the complete prompt text for the AI.

        Combines all instructions, examples, context, and questions into
        a formatted prompt that guides the AI to provide the best response.

        Args:
            has_previous_json_failed: Whether a previous JSON parse failed

        Returns:
            str: Complete formatted prompt text
        """
        crlf = '\r\n'
        system = self.getSystemPrompt(has_previous_json_failed)
        parts = [system] if system else []

        # --- Conversation history ---
        # An entry whose content is items is written as its text; its media is not text
        if self.history:
            lines = ['### Conversation History:']
            for item in self.history:
                content = item.content if isinstance(item.content, str) else _text_of(item.content)
                lines.append(f'    {item.role}: {content}')
            lines.append('')  # blank line after
            parts.append(crlf.join(lines))

        material = self.getMaterialPrompt()
        if material:
            parts.append(material)

        # --- Questions ---
        # The question's own text items follow the questions, as one line
        items_text = _text_of(self.items)
        if self.questions or items_text:
            lines = ['### Current Task:']
            # None as no questions: a question may hold items alone
            for q in self.questions or []:
                lines.append(f'    {q.text}')
            if items_text:
                lines.append(f'    {items_text}')
            lines.append('')  # blank line after
            parts.append(crlf.join(lines))

        parts.append('')  # blank line after
        return crlf.join(parts)

    def getTurnMessages(self) -> List[Union[UserMessage, AssistantMessage]]:
        """
        Return the conversation to send for a turn.

        `messages`, with context, documents and goals added to the last user message
        as one more text block, so the cacheable start of the conversation stays the same.

        Returns:
            List: The messages to send.
        """
        material = self.getMaterialPrompt().strip()
        if not material:
            return list(self.messages)
        last = self.messages[-1]
        content = [TextBlock(text=last.content)] if isinstance(last.content, str) else list(last.content)
        return [*self.messages[:-1], UserMessage(content=[*content, TextBlock(text=material)])]

    def getSystemPrompt(self, has_previous_json_failed: bool = False) -> str:
        """
        Return the system prompt: role, instructions and examples.

        Rendered exactly as the start of getPrompt(), which is built from it. With
        expectJson the instructions start with the JSON response format, and with
        has_previous_json_failed they add the repair instruction a reply that was not
        valid JSON is sent again with.

        Args:
            has_previous_json_failed: Whether a previous reply failed to parse as JSON.

        Returns:
            str: The system prompt, or '' when the Question has none of the three.
        """
        crlf = '\r\n'
        parts: List[str] = []

        # Role
        if self.role:
            parts.append(f'{self.role}{crlf}')

        # --- Instructions ---
        all_instructions: List[QuestionInstruction] = []

        # JSON formatting
        if self.expectJson:
            all_instructions.append(
                QuestionInstruction(
                    subtitle='JSON Response Format',
                    instructions=(
                        '- Respond **only** with a fenced, valid JSON structure.\r\n'
                        '- Properly escape all quotes within content strings.\r\n'
                        '- No additional text, comments, or explanations.\r\n'
                        '- Ensure your answer is strictly valid JSON format.\r\n'
                        '- Double check the JSON response to ensure it is valid.\r\n'
                        '- Enclose the json with ```json and ``` tags.'
                    ),
                )
            )
            if has_previous_json_failed:
                all_instructions.append(
                    QuestionInstruction(
                        subtitle='CRITICAL',
                        instructions=(
                            '- Your previous response returned invalid JSON.\r\n- Examine your JSON and ensure it is complete and follows the JSON standards.'
                        ),
                    )
                )

        # User-provided instructions
        all_instructions.extend(self.instructions)

        if all_instructions:
            lines = ['### System Instructions:']
            for i, inst in enumerate(all_instructions, 1):
                lines.append(f'    {i}) **{inst.subtitle.strip()}**:')
                # Keep each line's indentation relative to its block, so a code example
                # keeps its nesting. dedent removes only the indentation every non-blank
                # line shares. It knows only \n as a line break, so every ending that
                # splitlines() accepts (\r\n, a lone \r) is made \n first.
                text = '\n'.join(inst.instructions.splitlines())
                for line in textwrap.dedent(text).splitlines():
                    if line.strip():
                        lines.append(f'        {line.rstrip()}')
                lines.append('')  # blank line after each instruction
            parts.append(crlf.join(lines))

        # --- Examples ---
        if self.examples:
            json_begin = '```json' + crlf if self.expectJson else ''
            json_end = crlf + '```' if self.expectJson else ''
            lines = ['### Examples:']
            for i, ex in enumerate(self.examples, 1):
                lines.append(f'    Example {i}')
                lines.append(f'        **Given**: {ex.given.strip()}')
                lines.append(f'        **Expected output**: {json_begin}{ex.result.strip()}{json_end}')
            lines.append('')  # blank line after
            parts.append(crlf.join(lines))
        return crlf.join(parts)

    def getMaterialPrompt(self) -> str:
        """
        Return the material the question is asked about: its context, documents and goals.

        Rendered exactly as getPrompt() writes them, which is built from it. A turn adds it
        to its last user message (getTurnMessages), and a structured question to its own.

        Returns:
            str: The material, or '' when the Question has none of the three.
        """
        crlf = '\r\n'
        parts: List[str] = []

        # --- Context ---
        if self.context:
            lines = ['### Context:']
            for i, ctx in enumerate(self.context, 1):
                lines.append(f'    {i}) {ctx.strip()}')
                lines.append('')
            lines.append('')  # blank line after
            parts.append(crlf.join(lines))

        # --- Documents ---
        if self.documents:
            lines = ['### Documents:']
            for i, doc in enumerate(self.documents, 1):
                content = str(doc.toDict()['page_content'])
                lines.append(f'    Document {i}) Content: {content.strip()}')
            lines.append('')  # blank line after
            parts.append(crlf.join(lines))

        # --- Goals ---
        if self.goals:
            lines = ['### Ultimate Goal:']
            for i, goal in enumerate(self.goals, 1):
                lines.append(f'    {i}) {goal.strip()}')
            lines.append('')  # blank line after
            parts.append(crlf.join(lines))
        return crlf.join(parts)
