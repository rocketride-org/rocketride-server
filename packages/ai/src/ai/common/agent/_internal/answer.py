# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The structured answer of an agent run: the same Answer an LLM node gives, its items the ones the model lists.

Framework-agnostic pieces the shared base (`AgentBase.run_agent`, `call_tool`)
builds an agent's Answer from:

- `MediaRegistry`: the files tools produced during one run, filled at the
  `call_tool` choke point from tool results that carry media values.
- `makes_files`: whether a wired tool declares media in its output schema,
  which is when the base asks the model for the structured reply.
- `ANSWER_FORMAT`: the instruction that asks for it.
- `items_reply` / `reply_items`: read the model's final reply as that list and
  turn it into Answer items, in the list's order.
- `json_reply`: read the final reply of a JSON question.

A framework only ever carries text: a tool's result on the way in, and the
model's final reply (the JSON array) on the way out. Nothing here depends on a
framework's own tool calling.
"""

from __future__ import annotations

import json
import re
import threading
from typing import Any, Dict, Iterator, List, Optional, Tuple

from rocketride.mixins.chat import ATTACHMENT_FOLDER, MEDIA_ITEM_TYPES as MEDIA_TYPES

from ai.common.llm_tools import client_path, tmp_location

#: The entry types a final reply's list may hold. ``media`` is accepted for a file of any kind.
ENTRY_TYPES = ('text', 'json', *MEDIA_TYPES, 'media')

#: How deep the scan of one tool result goes, and how many values it looks at, before it stops.
_SCAN_DEPTH = 8
_SCAN_BUDGET = 20000

#: The longest tool result text that is parsed as JSON to look for media values in it.
_SCAN_TEXT_MAX = 1 << 20

#: The instruction the base adds to the agent's question when a media tool is wired.
ANSWER_FORMAT = """\
Your final answer is a JSON array of items, in the order the person should see them.
Give the array wherever you are told to give your final answer: it is the whole answer.
Each item is one of:
  {"type": "text", "text": "<what you say to the person>"}
  {"type": "image", "path": "<the path a tool returned for the image>"}
  {"type": "audio", "path": "<the path a tool returned for the audio>"}
  {"type": "video", "path": "<the path a tool returned for the video>"}
  {"type": "json", "value": <a JSON object or array>}
- List a file only when the person should receive it, by the exact path a tool returned during this task.
  A file you only passed on to another tool stays out of the list.
- Never invent a path, and never put a file's content, base64 data or a link in a text item.
- Text before and after a file are two text items.
Example: [{"type": "text", "text": "Here is the chart."}, {"type": "image", "path": ".tmp/3f9c2a.png"}]"""


# ---------------------------------------------------------------------------
# The files one run's tools produced (paths under a caller's .tmp: ``tmp_location``)
# ---------------------------------------------------------------------------


def _media_value(value: Any) -> Optional[Dict[str, str]]:
    """A media value dict (`{mimeType, path, url?, urlExpires?}`) whose path is under a `.tmp`, else None."""
    if not isinstance(value, dict):
        return None
    mime, path = value.get('mimeType'), value.get('path')
    if not isinstance(mime, str) or not mime.strip() or tmp_location(path) is None:
        return None
    entry = {'mimeType': mime.strip(), 'path': client_path(path)}
    for key in ('url', 'urlExpires'):
        if isinstance(value.get(key), str) and value[key]:
            entry[key] = value[key]
    return entry


def _kind_of(mime: str) -> Optional[str]:
    """The media kind a MIME type names (`image/png` is an image), or None."""
    kind = mime.split('/', 1)[0].strip().lower()
    return kind if kind in MEDIA_TYPES else None


def media_values(result: Any) -> Iterator[Tuple[str, Dict[str, str]]]:
    """
    Yield ``(kind, media value)`` for every media value in a tool result.

    Found anywhere in the result: in dicts and lists, in a pydantic model
    (an Answer, an item), and in text that holds JSON. A media value is either
    an item, ``{"type": "image" | "audio" | "video", "value": {"mimeType", "path", ...}}``,
    or a bare value whose MIME type names the kind, ``{"mimeType": "image/png", "path": ...}``.
    Only a path under a caller's `.tmp` counts. The scan is bounded in depth and size.

    Args:
        result: What the tool returned.
    """
    budget = [_SCAN_BUDGET]

    def walk(value: Any, depth: int) -> Iterator[Tuple[str, Dict[str, str]]]:
        budget[0] -= 1
        if budget[0] < 0 or depth > _SCAN_DEPTH:
            return
        if hasattr(value, 'model_dump') and callable(getattr(value, 'model_dump')):
            try:
                value = value.model_dump()
            except Exception:
                # A model that cannot be dumped holds no media value this scan can read
                return
        if isinstance(value, str):
            text = value.strip()
            if text[:1] in ('{', '[') and len(text) <= _SCAN_TEXT_MAX:
                try:
                    value = json.loads(text)
                except ValueError:
                    return
            else:
                return
        if isinstance(value, dict):
            kind = value.get('type')
            if isinstance(kind, str) and kind in MEDIA_TYPES:
                entry = _media_value(value.get('value'))
                if entry is not None:
                    yield kind, entry
                    return
            entry = _media_value(value)
            if entry is not None and _kind_of(entry['mimeType']):
                yield _kind_of(entry['mimeType']), entry
                return
            for child in value.values():
                yield from walk(child, depth + 1)
        elif isinstance(value, (list, tuple)):
            for child in value:
                yield from walk(child, depth + 1)

    yield from walk(result, 0)


class MediaRegistry:
    """
    The files the tools of one run produced: path under the caller's `.tmp`, kind and MIME type.

    Filled by `AgentBase.call_tool` from every tool result; read when the
    answer is built, to check each file the model lists. Shared by a run and
    its sub-agents (the CrewAI manager's delegates, DeepAgent sub-agents), and
    safe to fill from parallel tool calls. It deletes nothing: a file produced
    and not listed stays in `.tmp`.
    """

    def __init__(self) -> None:
        """Create an empty registry."""
        self._lock = threading.Lock()
        self._files: Dict[str, Dict[str, str]] = {}
        self._by_url: Dict[str, str] = {}

    def __len__(self) -> int:
        """How many files are registered."""
        with self._lock:
            return len(self._files)

    def add(self, kind: str, value: Dict[str, str]) -> None:
        """
        Register one produced file.

        Args:
            kind: ``image``, ``audio`` or ``video``.
            value: The media value, ``{mimeType, path, url?, urlExpires?}``, its path under a `.tmp`.
        """
        entry = {'type': kind, **value}
        with self._lock:
            self._files[entry['path']] = entry
            if entry.get('url'):
                self._by_url[entry['url']] = entry['path']

    def add_from(self, result: Any) -> int:
        """
        Register every media value in a tool result.

        Args:
            result: What the tool returned.

        Returns:
            How many media values were found.
        """
        found = 0
        for kind, value in media_values(result):
            self.add(kind, value)
            found += 1
        return found

    def at(self, path: str) -> Optional[Dict[str, str]]:
        """
        The registered file at exactly this path, with no other way to name it.

        Args:
            path: The path a tool returned for the file.

        Returns:
            A copy of the entry, ``{type, mimeType, path, url?, urlExpires?}``; None when this
            run produced no file at that path.
        """
        with self._lock:
            entry = self._files.get(path) if isinstance(path, str) else None
            return dict(entry) if entry else None

    def paths(self) -> List[str]:
        """The paths of the registered files, in the order they were produced."""
        with self._lock:
            return list(self._files)

    def find(self, ref: Any) -> Optional[Dict[str, str]]:
        """
        The registered file a final reply names, by its path (or the link a tool gave for it).

        Args:
            ref: The path (or link) the model wrote.

        Returns:
            A copy of the entry, ``{type, mimeType, path, url?, urlExpires?}``; None
            when this run produced no such file.
        """
        if not isinstance(ref, str) or not ref.strip():
            return None
        path = client_path(ref)
        with self._lock:
            entry = (
                self._files.get(path)
                or self._files.get(f'{ATTACHMENT_FOLDER}/{path}')
                or self._files.get(self._by_url.get(ref.strip(), ''))
            )
            return dict(entry) if entry else None


# ---------------------------------------------------------------------------
# Which tools make media
# ---------------------------------------------------------------------------


def _declares_media(schema: Any, depth: int = 0) -> bool:
    """Whether a JSON schema declares a ``mimeType`` property anywhere in it."""
    if depth > _SCAN_DEPTH:
        return False
    if isinstance(schema, dict):
        props = schema.get('properties')
        if isinstance(props, dict) and 'mimeType' in props:
            return True
        return any(_declares_media(child, depth + 1) for child in schema.values())
    if isinstance(schema, list):
        return any(_declares_media(child, depth + 1) for child in schema)
    return False


def makes_files(tools: Any) -> bool:
    """
    Whether a tool that makes files is wired: one whose ``outputSchema`` declares a ``mimeType`` property.

    A run with such a tool can come to hold a file its model has to look at again, so the agent
    offers its own ``get_file`` there (``RunTools``).

    Args:
        tools: The run's tools channel (its ``list`` of descriptors).
    """
    for descriptor in getattr(tools, 'list', None) or []:
        schema = descriptor.get('outputSchema') if isinstance(descriptor, dict) else None
        if _declares_media(schema):
            return True
    return False


# ---------------------------------------------------------------------------
# Reading the final reply
# ---------------------------------------------------------------------------

#: The reasoning blocks some models write before the reply. Only leading ones: the same tags later on are the
#: reply's own text (a JSON string, a text item).
_THINK = re.compile(r'\A\s*(?:<think>.*?</think>\s*)+', re.S)

#: A markdown fence that encloses all of a text. Group 1 is what is inside it.
_ENCLOSING_FENCE = re.compile(r'\A```[A-Za-z]*[ \t]*\r?\n?(.*?)\r?\n?```\Z', re.S)

#: The opening of a ```json block inside a text.
_JSON_FENCE = re.compile(r'```json[ \t]*\r?\n?', re.I)


def _decode(text: str) -> Any:
    """
    The JSON value a reply holds: whole, inside one enclosing fence, or in its first ```json block.

    Raises:
        ValueError: The reply holds no JSON value.
    """
    text = _THINK.sub('', text or '').strip()
    fenced = _ENCLOSING_FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except ValueError as first:
        block = _JSON_FENCE.search(text)
        if block:
            try:
                value, _end = json.JSONDecoder().raw_decode(text, block.end())
                return value
            except ValueError:
                pass
        if '{{' in text:
            # CrewAI's task text doubles every brace, and a model may copy that
            try:
                return json.loads(text.replace('{{', '{').replace('}}', '}'))
            except ValueError:
                pass
        raise first


def json_reply(text: str) -> Any:
    """
    The JSON value of a JSON question's final reply.

    Args:
        text: The model's final reply.

    Returns:
        The object or array.

    Raises:
        ValueError: The reply is not a JSON object or array.
    """
    try:
        value = _decode(text)
    except ValueError as exc:
        raise ValueError(f"the agent's final reply is not valid JSON: {exc}") from exc
    if not isinstance(value, (dict, list)):
        raise ValueError(f"the agent's final reply is a JSON {type(value).__name__}, not an object or an array")
    return value


def items_reply(text: Any) -> Optional[List[Dict[str, Any]]]:
    """
    The final reply as the list of items the base asked for, or None when it is not that list.

    A reply is that list when it is a non-empty JSON array (whole, or in a
    markdown fence) whose every entry is an object with a ``type`` of
    ``text``, ``json``, ``image``, ``audio``, ``video`` or ``media``. Any other
    reply, JSON or prose, is not.

    Args:
        text: The model's final reply.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        value = _decode(text)
    except ValueError:
        return None
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(entry, dict) and entry.get('type') in ENTRY_TYPES for entry in value):
        return None
    return value


def _entry_ref(entry: Dict[str, Any]) -> Any:
    """The path (or link) a media entry names: ``path``, or its ``value`` as a path or a media value, or ``url``."""
    if entry.get('path'):
        return entry['path']
    value = entry.get('value')
    if isinstance(value, str) and value:
        return value
    if isinstance(value, dict) and (value.get('path') or value.get('url')):
        return value.get('path') or value.get('url')
    return entry.get('url')


def reply_items(entries: List[Dict[str, Any]], registry: MediaRegistry) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    Turn the entries of a final reply into item dicts, in the list's order.

    A text entry gives a text item (``text``, or ``value`` when that is a
    string); a json entry a json item (``value`` an object or an array). A
    media entry gives the item of the file this run produced under that path,
    its type and MIME type from what the tool reported (the url is added by the
    caller). An entry naming a file this run did not produce, and an entry with
    nothing usable in it, is dropped.

    Args:
        entries: The list `items_reply` returned.
        registry: The run's produced files.

    Returns:
        ``(items, dropped)``: wire-form item dicts (a media item's value is the
        registry entry without ``type``), and a short reason per dropped entry.
    """
    items: List[Dict[str, Any]] = []
    dropped: List[str] = []
    for index, entry in enumerate(entries):
        kind = entry['type']
        if kind == 'text':
            text = entry.get('text', entry.get('value'))
            if isinstance(text, str) and text:
                items.append({'type': 'text', 'value': text})
            else:
                dropped.append(f'entry {index}: a text entry with no text')
        elif kind == 'json':
            value = entry.get('value', entry.get('json'))
            if isinstance(value, (dict, list)):
                items.append({'type': 'json', 'value': value})
            else:
                dropped.append(f'entry {index}: a json entry whose value is not an object or an array')
        else:
            found = registry.find(_entry_ref(entry))
            if found is None:
                dropped.append(f'entry {index}: names a file this run did not produce')
                continue
            media_type = found.pop('type')
            items.append({'type': media_type, 'value': found})
    return items, dropped
