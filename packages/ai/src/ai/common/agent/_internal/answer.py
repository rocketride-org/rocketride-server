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
- `read_items`: read the model's final reply. Prose is not the list (None); a
  valid list gives the Answer's items, in the list's order; a list that is
  broken is refused with the reason, for the model to be asked again.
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


#: Where an array of objects starts (CrewAI's task text doubles the brace, which this matches too).
_ARRAY_START = re.compile(r'\[\s*\{')

#: How many array starts inside other text are tried as the list of items.
_STARTS_TRIED = 8

#: An item's type as a model writes it in a list, ``"type": "text"``; and a file's alone.
_ITEM_TYPE = re.compile(r'"type"\s*:\s*"(?:' + '|'.join(ENTRY_TYPES) + r')"')
_FILE_TYPE = re.compile(r'"type"\s*:\s*"(?:' + '|'.join((*MEDIA_TYPES, 'media')) + r')"')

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


def _item_shaped(entry: Any) -> bool:
    """Whether a list's entry is written as an item: its ``type`` is an item type, or it has a ``type`` and a ``path``."""
    if not isinstance(entry, dict):
        return False
    return entry.get('type') in ENTRY_TYPES or (isinstance(entry.get('type'), str) and 'path' in entry)


def _names_file(value: List[Any]) -> bool:
    """Whether a list hands over a file: an entry of a file's type that names one."""
    return any(
        isinstance(entry, dict) and entry.get('type') in (*MEDIA_TYPES, 'media') and bool(_entry_ref(entry))
        for entry in value
    )


def _spellings(text: str) -> List[str]:
    """A text as written, and with doubled braces single: CrewAI's task text doubles every brace, and a model may copy that."""
    return [text, text.replace('{{', '{').replace('}}', '}')] if '{{' in text else [text]


def is_items_value(value: Any) -> bool:
    """
    Whether a JSON value is meant as the list of items, well formed or not.

    An array is, when it is empty or any entry of it is written as an item (``_item_shaped``); an
    object is, when it is one item on its own (its ``type`` is an item type). Any other JSON is data
    the model answered with, and is the answer as written: an array of numbers, an array of objects
    that are not items (``{"company": "Acme", "type": "supplier"}``), an object of its own.

    Args:
        value: A JSON value.
    """
    if isinstance(value, list):
        return not value or any(_item_shaped(entry) for entry in value)
    return isinstance(value, dict) and value.get('type') in ENTRY_TYPES


def meant_as_items(text: Any) -> Any:
    """
    The JSON value a final reply gives as its list of items, or None for a reply that is not that list.

    A reply is prose, and is the answer as written, unless it holds JSON meant as the list
    (``is_items_value``):

    - as the whole reply, in a markdown fence or not;
    - inside other words (in a ```json block or not: where an array of objects starts), only when the
      list hands over a file. A list is how a file reaches the person, so the words around one do not
      make it text; an explanation that shows a list of text items as a code sample stays the
      explanation it is.

    The value is returned as the model wrote it, so a list that is malformed (one item outside a
    list, an entry with no type) is returned too: ``items_of`` says what is wrong with it.

    Args:
        text: The model's final reply.

    Returns:
        The JSON value, or None.

    Raises:
        Refused: The reply holds a list of items that is not valid JSON: it starts the reply and has
            an item's type in it, or it is inside other words and has a file's type in it.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    body = _THINK.sub('', text).strip()
    fenced = _ENCLOSING_FENCE.match(body)
    if fenced:
        body = fenced.group(1).strip()

    # The whole reply is JSON: the list, or data that is the answer as written
    for spelling in _spellings(body):
        try:
            value = json.loads(spelling)
        except ValueError:
            continue
        return value if is_items_value(value) else None

    # A list inside other words, in a ```json block or not: wherever an array of objects starts. The
    # arrays are taken in the reply's order, each whole: one that does not parse is judged as it
    # stands, and nothing inside it is read as an answer of its own
    read_to, tried = 0, 0
    for at in (found.start() for found in _ARRAY_START.finditer(body)):
        if at < read_to:
            continue
        if tried == _STARTS_TRIED:
            break
        tried += 1
        read_to = _array_end(body, at)
        fault: Optional[ValueError] = None
        for spelling in _spellings(body[at:]):
            try:
                value, _end = json.JSONDecoder().raw_decode(spelling)
            except ValueError as exc:
                fault = fault or exc
                continue
            if isinstance(value, list) and is_items_value(value) and _names_file(value):
                return value
            fault = None
            break
        # An array that does not parse: the reply itself when it is written as a list of items, or
        # one inside other words that hands over a file
        written_as = _ITEM_TYPE if at == 0 else _FILE_TYPE
        if fault is not None and written_as.search(body, at, read_to):
            raise Refused(f'the list of items in it is not valid JSON ({fault})')
    return None


def _array_end(text: str, at: int) -> int:
    """
    Where the array that opens at ``at`` ends in a text, by its brackets alone; the text's end when it never closes.

    Counted without parsing, so it holds for an array that is not valid JSON too: brackets and braces
    outside strings, a string ending at its closing quote. What lies before this place is the array's
    own, its nested arrays included.

    Args:
        text: The text.
        at: The place of the array's opening bracket.

    Returns:
        The place after the array's closing bracket.
    """
    depth, quoted, escaped = 0, False, False
    for place in range(at, len(text)):
        char = text[place]
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in '[{':
            depth += 1
        elif char in ']}':
            depth -= 1
            if depth <= 0:
                return place + 1
    return len(text)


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
        value: What ``meant_as_items`` returned (or the JSON value a caller holds).
        registry: The run's produced files. None leaves the files unchecked (the wave agent, for a
            reply whose own calls have not run yet): the list is then only validated, and a media
            entry gives no item.

    Returns:
        Wire-form item dicts; a media item's value is the registry entry without ``type``.

    Raises:
        Refused: The value is not a list, the list is empty, or an entry cannot be used; the
            message is the reason.
    """
    if not isinstance(value, list):
        raise Refused('it is one item, not a list: put the item inside [ ]')
    if not value:
        raise Refused('the list is empty: answer in plain text, or list at least one item')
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
