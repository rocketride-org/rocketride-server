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
- `makes_files`: whether a wired tool declares media in its output schema.
- `ANSWER_FORMAT`: the instruction every agent run gets: answer normally, and
  give the list of items only to hand over a file.
- `read_items`: read the model's final reply. A reply is a list only when the
  whole reply is the list of our items: a valid one gives the Answer's items, in
  the list's order; a broken one is refused with the reason, for the model to be
  asked again. Any other reply is prose (None), whatever it holds.
- `meant_as_items` / `items_of`: the two halves of that, for a caller that
  holds the JSON value already (the wave agent's plan).
- `Refused` / `files_hint`: the reason a list is refused, safe to log, and the
  files the model may list, for the model alone.
- `items_reply`: a reply that is a well-formed list, or None, with no reason
  (the CrewAI manager joins its delegates' lists with it).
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

#: The instruction the base adds to the question of every agent run that is not a JSON question.
ANSWER_FORMAT = """\
Answer the person normally, in plain text. Only when you give them a file a tool made, write your
whole answer as a JSON array of items instead, in the order they should see them:
  {"type": "text", "text": "<what you say>"}
  {"type": "image", "path": "<the exact path the tool returned>"}  (also "audio", "video")
  {"type": "json", "value": <JSON data to hand over>}
List a file only if the person should receive it, and never paste a file's link or content into
text. A web address is ordinary text."""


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


#: A reply that opens as an array of objects (CrewAI's task text doubles the brace, which this matches too).
_LIST_OPEN = re.compile(r'\A\[\s*\{')

#: An item's type as a model writes it in a list: ``"type": "text"``.
_ITEM_TYPE = re.compile(r'"type"\s*:\s*"(?:' + '|'.join(ENTRY_TYPES) + r')"')

#: A web address, which a model may give where a file's path belongs.
_WEB_ADDRESS = re.compile(r'\Ahttps?://', re.I)


class Refused(ValueError):
    """
    A list of items that cannot be the answer. Its message is the reason, and holds nothing of the run's data.

    The reason names entries by their place and quotes neither what the model wrote nor a file's name,
    so it can go to the engine log and into the Answer's error. What the model needs beside it to mend
    a file it named wrongly, the files it may list, is ``files_hint``: for the model alone.

    Args:
        reason: Why, in words the model can act on.
        unknown_file: An entry names a file no tool of the run returned.
    """

    def __init__(self, reason: str, unknown_file: bool = False) -> None:
        super().__init__(reason)
        self.unknown_file = unknown_file


def files_hint(registry: MediaRegistry) -> str:
    """
    The files a run's answer may list, as a sentence for the run's model (see ``Refused``).

    Args:
        registry: The run's produced files.
    """
    made = registry.paths()
    if made:
        return 'The files the tools of this run returned: ' + ', '.join(made)
    return 'No tool of this run returned a file, so the answer lists none'


def is_items_value(value: Any) -> bool:
    """
    Whether a JSON value is the list of items, well formed or not.

    It is, when it is an array with an entry of ours in it: an object whose ``type`` is an item type
    (``ENTRY_TYPES``). Any other JSON is data the model answered with, and is the answer as written:
    an array of numbers, an empty one, an array of objects of the model's own
    (``{"type": "file", "path": "/docs/a.md"}``, ``{"company": "Acme", "type": "supplier"}``), and
    any object, one item outside a list among them.

    Args:
        value: A JSON value.
    """
    return isinstance(value, list) and any(
        isinstance(entry, dict) and entry.get('type') in ENTRY_TYPES for entry in value
    )


def meant_as_items(text: Any) -> Any:
    """
    The JSON value a final reply gives as its list of items, or None for a reply that is not that list.

    A reply is a list only when the whole reply is the list: nothing around it but white space, a
    leading reasoning block, or one enclosing markdown fence. No list is ever read out of other
    words. So:

    - The whole reply is the list (``is_items_value``): the value is returned as the model wrote it,
      well formed or not (an entry with no type, a file no tool made), and ``items_of`` says what is
      wrong with it. A whole reply written as a list of items that is not valid JSON is refused here.
    - Anything else is prose, the answer as written, whatever it holds: a list with words before or
      after it, a file item among words, JSON shown as a sample, data.

    Args:
        text: The model's final reply.

    Returns:
        The list, or None.

    Raises:
        Refused: The whole reply is written as a list of items and is not valid JSON.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    body = _THINK.sub('', text).strip()
    fenced = _ENCLOSING_FENCE.match(body)
    if fenced:
        body = fenced.group(1).strip()

    # CrewAI's task text doubles every brace, and a model may copy that
    for spelling in [body, body.replace('{{', '{').replace('}}', '}')] if '{{' in body else [body]:
        try:
            value = json.loads(spelling)
        except ValueError:
            continue
        return value if is_items_value(value) else None

    # Written as a list of items from its first character on, and not one that parses with words
    # after it (those words make it prose): a list that is broken
    if _LIST_OPEN.match(body) and _ITEM_TYPE.search(body):
        try:
            json.JSONDecoder().raw_decode(body)
        except ValueError as exc:
            raise Refused(f'it is a list of items that is not valid JSON ({exc})') from exc
    return None


def items_of(value: Any, registry: Optional[MediaRegistry]) -> List[Dict[str, Any]]:
    """
    The item dicts of a list of items, in the list's order, or the reason the list cannot be the answer.

    A text entry gives a text item (``text``, or ``value`` when that is a string); a json entry a json
    item (``value`` an object or an array). A media entry gives the item of the file this run produced
    under that path, its type and MIME type from what the tool reported (the url is added by the
    caller). Nothing is dropped: a list with any entry that cannot be used is refused whole, and the
    reason names every such entry by its place, in words the model can act on. It quotes nothing the
    model wrote and names no file (``Refused``).

    Args:
        value: What ``meant_as_items`` returned (or a list a caller holds that ``is_items_value``).
        registry: The run's produced files. None leaves the files unchecked (the wave agent, for a
            reply whose own calls have not run yet): the list is then only validated, and a media
            entry gives no item.

    Returns:
        Wire-form item dicts; a media item's value is the registry entry without ``type``.

    Raises:
        Refused: An entry cannot be used; the message is the reason.
    """
    items: List[Dict[str, Any]] = []
    problems: List[str] = []
    unknown_file = False
    for index, entry in enumerate(value):
        kind = entry.get('type') if isinstance(entry, dict) else None
        if not isinstance(entry, dict):
            problems.append(f'entry {index} is not an object')
        elif not isinstance(kind, str) or not kind:
            problems.append(f'entry {index} has no type')
        elif kind not in ENTRY_TYPES:
            problems.append(f'entry {index} has an unknown type (the types are text, image, audio, video and json)')
        elif kind == 'text':
            text = entry.get('text', entry.get('value'))
            if isinstance(text, str) and text:
                items.append({'type': 'text', 'value': text})
            else:
                problems.append(f'entry {index} is a text entry with no text')
        elif kind == 'json':
            data = entry.get('value', entry.get('json'))
            if isinstance(data, (dict, list)):
                items.append({'type': 'json', 'value': data})
            else:
                problems.append(f'entry {index} is a json entry whose value is not an object or an array')
        else:
            ref = _entry_ref(entry)
            if not isinstance(ref, str) or not ref.strip():
                problems.append(f'entry {index} names no path')
            elif registry is None:
                continue
            else:
                found = registry.find(ref)
                if found is not None:
                    items.append({'type': found.pop('type'), 'value': found})
                elif _WEB_ADDRESS.match(ref.strip()):
                    problems.append(
                        f'entry {index} gives a web address as a file: write a web address in the text of a text entry'
                    )
                else:
                    unknown_file = True
                    problems.append(f'entry {index} names a file no tool of this run returned')
    if not problems:
        return items
    raise Refused('; '.join(problems), unknown_file)


def read_items(text: Any, registry: MediaRegistry) -> Optional[List[Dict[str, Any]]]:
    """
    Read a final reply: None for prose, the item dicts for a valid list of items.

    Args:
        text: The model's final reply.
        registry: The run's produced files.

    Returns:
        None when the reply is not a list of items (it is the answer as written); else the list's
        items (``items_of``).

    Raises:
        Refused: The reply is meant as the list and cannot be the answer; the message is the reason.
    """
    value = meant_as_items(text)
    return None if value is None else items_of(value, registry)
