# Copyright 2026 Aparavi Software AG. MIT License.
"""A pipeline's answers as a tool result carries them: items in order, media by link, never by bytes.

Every entry under a pipeline result's ``answers`` key is read through the SDK's one reader,
``Answer.fromEntry``, whatever form the engine wrote it in (the items form, a string or a JSON value
from an older engine, the turn form), and becomes ``{answer: [items], stopReason, error, tokens}``
holding only what a tool result may carry (``linked_result``):

- a ``text`` item as its text, a ``json`` item as its value;
- an ``image``, ``audio`` or ``video`` item as its ``mimeType``, its store ``path`` and its ``url``
  with ``urlExpires``. Its ``data`` is never sent: an item returned only inline is described by its
  ``mimeType`` and ``size`` with ``inline: true``, and no bytes;
- tool calls, tool results, reasoning and item types this version does not know are left out.

A Return Image, Audio or Video lane's entry that holds its bytes is described the same way, without
them. ``store_held`` then stores each media that came by value in the caller's ``.tmp`` and links it
from there, so every media in the result goes by link.

An answer with an ``error`` is a failed call (``answered``). ``handlers._result`` cuts a result over
its cap at an item boundary (``cut_items``) and adds a ``resource_link`` block for each media item
and each Return lane entry that has an http or https link (``media_links``).
"""

import base64
import json
import logging
import posixpath
import re
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import mcp.types as types
from rocketride.mixins.chat import ATTACHMENT_FOLDER, tmp_file_name

from ai.common.media import LINK_EXPIRES_IN
from ai.common.media.router import link_expiry
from ai.common.schema import Answer, is_json_item, is_media_item, is_text_item

logger = logging.getLogger(__name__)

ANSWERS = 'answers'

# The media kinds, each also the name of its Return lane and the key its by-value bytes are under in a lane entry.
_MEDIA = ('image', 'audio', 'video')

# Media that came by value, held for ``store_held``: the value dict in the result (described, no bytes) and its base64.
Held = List[Tuple[Dict[str, Any], str]]

_UNLINKED = 'This media came by value and could not be stored in your .tmp, so it is described here without its bytes.'

# The most media one result stores in the caller's .tmp, by count and by decoded bytes: past either, the rest is
# described as unlinked, never sent. The client MCP (rocketride_mcp.answers) names the same two, with the same values.
STORE_MAX_FILES = 100
STORE_MAX_BYTES = 64 * 1024 * 1024

_PAST_BOUND = (
    f'This media came by value past what one result stores in your .tmp ({STORE_MAX_FILES} files, '
    f'{STORE_MAX_BYTES // (1024 * 1024)} MiB), so it is described here without its bytes.'
)

# What a Return lane entry's metadata (its producer's description) keeps in a tool result: numbers, booleans and
# strings of at most METADATA_TEXT_MAX characters (no data: url), in nested objects and lists, and none of it when that comes to
# more than METADATA_CHARS characters of JSON. A description's own detail (type, size, dimensions, duration, codec,
# names, its source chain) fits; a payload of bytes does not. The client MCP names the same two, with the same values.
METADATA_TEXT_MAX = 256
METADATA_CHARS = 4096

# A data: url's payload, when it is base64: bytes by value, stored and linked as any other.
_DATA_URL = re.compile(r'data:[^,]*;base64,(.*)', re.DOTALL)

# The functions whose result is a trace, whose answers and questions steps hold each media item as the step had it.
TRACING = frozenset({'log_trace'})

# The schemes a stored file's link has: a store's /task/fetch link or a presigned object URL.
_LINK_SCHEMES = ('https', 'http')

# What a link block's words may repeat of an item, each only in the form the store writes it: a client path in a
# .tmp (the caller's, a scope word's or a team's), a MIME type, and an expiry in ISO 8601 UTC.
_STORE_PATH = re.compile(
    r'(?:@[A-Za-z0-9_-][A-Za-z0-9._-]*/|=team/[A-Za-z0-9_-][A-Za-z0-9._-]*/)?\.tmp(?:/[A-Za-z0-9_-][A-Za-z0-9._-]*)+'
)
_MIME_TYPE = re.compile(r'[A-Za-z0-9][A-Za-z0-9.+_-]*/[A-Za-z0-9][A-Za-z0-9.+_-]*')
_EXPIRY = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z')
# A link block's name, when it is the url's last segment: in the form of one segment of a store path.
_NAME = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9._-]*')
# The longest MIME type (RFC 6838: a type and a subtype of up to 127 characters each) and store path a media value
# keeps. The client MCP (rocketride_mcp.answers) names the same two, with the same values.
MIME_TYPE_MAX = 255
PATH_MAX = 1024

# The functions whose result is a pipeline's result, with its answers.
ANSWERING = frozenset({'send', 'chat', 'submit'})

_UNREADABLE = 'This answer entry is not in a form this server can read.'


def linked_result(result: Any, held: Optional[Held] = None) -> Any:
    """``result`` with each entry under ``answers`` as its items, media by link, and no media bytes anywhere.

    A Return Image, Audio or Video lane's entry (a key ``result_types`` names as one of those lanes) that
    holds its bytes is described by its ``mimeType``, ``size`` and ``metadata`` with ``inline: true``, as an
    answer item returned only inline is.

    Args:
        result: A pipeline's result, as ``send``, ``chat`` or a pipe's close answers it.
        held: When given, each media described without its bytes is added to it with its base64, for
            ``store_held`` to store and link in place.

    Returns:
        A copy of the result, or ``result`` itself when it is not a dict.
    """
    if not isinstance(result, dict):
        return result
    linked = dict(result)
    lanes = dict(_lanes(result))
    if isinstance(result.get(ANSWERS), list) and ANSWERS not in lanes:
        linked[ANSWERS] = [linked_answer(entry, held) for entry in result[ANSWERS]]
    for key, kind in lanes.items():
        linked[key] = [_linked_lane_entry(kind, entry, held) for entry in result[key]]
    return linked


def _lanes(result: Dict[str, Any]) -> List[Tuple[str, str]]:
    """The ``(result key, kind)`` of each Return Image, Audio and Video lane in ``result``, as ``result_types`` names them.

    A media lane named ``answers`` (its ``laneName``) is a lane: its entries are media, not answers.
    """
    lanes = result.get('result_types')
    if not isinstance(lanes, dict):
        return []
    return [(key, kind) for key, kind in lanes.items() if kind in _MEDIA and isinstance(result.get(key), list)]


def _linked_lane_entry(kind: str, entry: Any, held: Optional[Held]) -> Any:
    """A Return lane's media entry as a tool result carries it (``_linked_media``), with its ``metadata`` bounded.

    Its bytes are under the lane's own key. An entry that is not an object is no media entry, and stays as it is.
    """
    if not isinstance(entry, dict):
        return entry
    value = _linked_media({**entry, 'data': entry.get(kind)}, held)
    metadata = _described(entry.get('metadata'))
    if metadata:
        value['metadata'] = metadata
    return value


def _linked_media(media: Dict[str, Any], held: Optional[Held]) -> Dict[str, Any]:
    """A media value (an item's, a lane entry's) with no bytes: its ``mimeType``, its ``path``, and its ``url`` when a web link.

    ``mimeType``, ``path`` and ``urlExpires`` are kept only in the forms the store writes them (``_MIME_TYPE`` within
    ``MIME_TYPE_MAX``, ``_STORE_PATH`` within ``PATH_MAX``, ``_EXPIRY``), and left out otherwise. A ``url`` that is
    not a web link (``_web_link``) is left out, ``urlExpires`` with it. A value with no path and no web link that
    holds bytes, as ``data`` or as a base64 ``data:`` url, is described by its ``mimeType`` and ``size`` with
    ``inline: true``, and held for ``store_held`` to store and link.
    """
    value: Dict[str, Any] = {}
    for key, form, limit in (('mimeType', _MIME_TYPE, MIME_TYPE_MAX), ('path', _STORE_PATH, PATH_MAX)):
        kept = _store_form(media.get(key), form, limit)
        if kept:
            value[key] = kept
    url = media.get('url')
    if _web_link(url):
        value['url'] = url
        expires = _store_form(media.get('urlExpires'), _EXPIRY)
        if expires:
            value['urlExpires'] = expires
    if 'path' in value or 'url' in value:
        return value
    data = media.get('data')
    if not isinstance(data, str):
        found = _DATA_URL.fullmatch(url) if isinstance(url, str) else None
        data = found.group(1) if found else None
    if data is not None:
        # Returned only by value: described, never sent. MCP results carry links only.
        value.update({'size': _decoded_size(data), 'inline': True})
        if held is not None:
            held.append((value, data))
    return value


def _described(metadata: Any) -> Optional[Dict[str, Any]]:
    """A lane entry's ``metadata`` as a tool result keeps it (``METADATA_TEXT_MAX``, ``METADATA_CHARS``), or None."""

    def kept(node: Any) -> Any:
        if isinstance(node, dict):
            return {key: shown for key, field in node.items() if (shown := kept(field)) is not None}
        if isinstance(node, list):
            return [shown for field in node if (shown := kept(field)) is not None]
        if isinstance(node, str):
            return node if len(node) <= METADATA_TEXT_MAX and not node.startswith('data:') else None
        return node if node is None or isinstance(node, (bool, int, float)) else None

    if not isinstance(metadata, dict):
        return None
    shown = kept(metadata)
    return shown if len(json.dumps(shown, default=str)) <= METADATA_CHARS else None


def traced(value: Any, held: Optional[Held] = None) -> Any:
    """A trace (``log_trace``) with each media item in it as a tool result carries it (``_linked_media``): no bytes.

    An answers or questions step at the ``full`` level holds the step's whole answer or question, its media
    items with their ``data``; an image, audio or video step holds only its ``mimeType`` and ``bufferSize``.
    """
    if isinstance(value, list):
        return [traced(field, held) for field in value]
    if not isinstance(value, dict):
        return value
    if value.get('type') in _MEDIA and isinstance(value.get('value'), dict):
        return {**value, 'value': _linked_media(value['value'], held)}
    return {key: traced(field, held) for key, field in value.items()}


async def store_held(sdk: Any, held: Held) -> List[str]:
    """Store each media in ``held`` in the caller's ``.tmp`` and put its path and link in its value, in place.

    Each is written with the caller's own ``fs_upload`` under ``.tmp``'s one layout (``tmp_file_name``),
    and its link minted with ``fs_get_url`` for ``LINK_EXPIRES_IN``, as the media nodes store an item. A
    store that cannot mint a link leaves the path alone. One the store refuses keeps its description,
    with ``unlinked`` saying so, and so does each past ``STORE_MAX_FILES`` or ``STORE_MAX_BYTES``: its
    bytes are never sent.

    Returns:
        The path of each file stored, in order (``Outcome.stored``).
    """
    paths: List[str] = []
    files, total = 0, 0
    for value, data in held:
        size = _decoded_size(data)
        if files >= STORE_MAX_FILES or total + size > STORE_MAX_BYTES:
            value['unlinked'] = _PAST_BOUND
            continue
        files, total = files + 1, total + size
        mime_type = value.get('mimeType')
        path = f'{ATTACHMENT_FOLDER}/{tmp_file_name(mime_type if isinstance(mime_type, str) else None)}'
        try:
            await sdk.fs_upload(path, base64.b64decode(''.join(data.split()), validate=True))
        except Exception as exc:
            # Any refusal (no .tmp, the store's own error): the media is described without its bytes, saying so
            logger.warning('mcp: media by value not stored in .tmp: %s', type(exc).__name__)
            value['unlinked'] = _UNLINKED
            continue
        paths.append(path)
        stored: Dict[str, Any] = {'path': path} if mime_type is None else {'mimeType': mime_type, 'path': path}
        # The time is taken before asking, so the link expires no earlier than it says
        expires = link_expiry(LINK_EXPIRES_IN)
        try:
            url = await sdk.fs_get_url(path, expires_in=LINK_EXPIRES_IN)
        except Exception as exc:
            # The stored path stands without a link, as the media nodes leave it
            logger.warning('mcp: no link for %s: %s', path, type(exc).__name__)
            url = ''
        if url:
            stored.update({'url': url, 'urlExpires': expires})
        if 'metadata' in value:
            stored['metadata'] = value['metadata']
        value.clear()
        value.update(stored)
    return paths


def linked_answer(entry: Any, held: Optional[Held] = None) -> Dict[str, Any]:
    """One ``answers`` entry, read through ``Answer.fromEntry``, as ``{answer: [items], stopReason, error, tokens}``.

    The keys that are unset are left out. An entry the reader refuses becomes an answer with no
    items that says so, without echoing the entry.
    """
    try:
        answer = Answer.fromEntry(entry)
    except ValueError:
        return {'answer': [], 'unreadable': _UNREADABLE}
    linked: Dict[str, Any] = {
        'answer': [shown for item in answer.items() if (shown := _linked_item(item, held)) is not None]
    }
    if answer.stopReason is not None:
        linked['stopReason'] = answer.stopReason
    if answer.error is not None:
        linked['error'] = answer.error.model_dump(exclude_none=True)
    if answer.tokens is not None:
        linked['tokens'] = answer.tokens
    return linked


def _linked_item(item: Any, held: Optional[Held] = None) -> Optional[Dict[str, Any]]:
    """An item as a tool result carries it, or None for one it leaves out (tool calls, reasoning, unknown types)."""
    if is_text_item(item):
        return {'type': 'text', 'value': item.value}
    if is_json_item(item):
        return {'type': 'json', 'value': item.value}
    if is_media_item(item):
        media = item.value
        fields = {key: getattr(media, key) for key in ('mimeType', 'path', 'url', 'urlExpires', 'data')}
        return {'type': item.type, 'value': _linked_media(fields, held)}
    return None


def _decoded_size(data: str) -> int:
    """The size in bytes of the base64 text ``data``, without decoding it."""
    text = ''.join(data.split())
    return max(len(text) * 3 // 4 - (len(text) - len(text.rstrip('='))), 0)


def answer_failure(result: Any) -> Optional[Dict[str, Any]]:
    """The ``error`` of the first answer in a ``linked_result`` that has one, or None."""
    if not isinstance(result, dict):
        return None
    for answer in result.get(ANSWERS) or []:
        if isinstance(answer, dict) and isinstance(answer.get('error'), dict):
            return answer['error']
    return None


def failure_text(error: Dict[str, Any]) -> str:
    """An answer's ``error`` in words: its code and its message."""
    return f'{error.get("code") or "error"}: {error.get("message") or "no reason given"}'


def answered(result: Any, held: Optional[Held] = None) -> Dict[str, Any]:
    """The payload for a function that returned a pipeline's result: ``{ok: true, result}``, or a failure.

    An answer with an ``error`` fails the call the way every failure here does: ``{ok: false,
    error_type: 'PipelineFailed', message, hint}``, with the result beside it. ``held`` is as
    ``linked_result`` takes it.
    """
    linked = linked_result(result, held)
    error = answer_failure(linked)
    if error is None:
        return {'ok': True, 'result': linked}
    return {
        'ok': False,
        'error_type': 'PipelineFailed',
        'message': f'The pipeline answered with an error: {failure_text(error)}',
        'hint': 'The answer is in result.answers. execute_read log_traces shows the node that raised it when '
        'the run was traced.',
        'result': linked,
    }


# ==== The cap ======================================================================================


def _item_lists(node: Any, found: List[List[Dict[str, Any]]]) -> List[List[Dict[str, Any]]]:
    """Every answer's item list in ``node``, in document order (``linked_result``'s form).

    A list holding anything but dicts is a tool's own value, not items, and is not collected. The
    list itself is collected, never a filtered copy: ``_copied`` finds it again by its ``id``.
    """
    if isinstance(node, dict):
        entries = node.get(ANSWERS)
        if isinstance(entries, list):
            for entry in entries:
                items = entry.get('answer') if isinstance(entry, dict) else None
                if isinstance(items, list) and all(isinstance(item, dict) for item in items):
                    found.append(items)
        for key, value in node.items():
            if key != ANSWERS:
                _item_lists(value, found)
    elif isinstance(node, list):
        for value in node:
            _item_lists(value, found)
    return found


def _copied(node: Any, cuts: Dict[int, List[Any]]) -> Any:
    """A copy of ``node`` in which each list whose id is in ``cuts`` is replaced by its cut."""
    if isinstance(node, list):
        if id(node) in cuts:
            return cuts[id(node)]
        return [_copied(value, cuts) for value in node]
    if isinstance(node, dict):
        return {key: _copied(value, cuts) for key, value in node.items()}
    return node


def cut_items(payload: Dict[str, Any], cap: int, more: str) -> Optional[Dict[str, Any]]:
    """``payload`` with as many of its answers' items as fit in ``cap`` characters, cut at an item boundary.

    Items are kept in order across every answer in the payload. When the first item left out is a
    text item, as much of its text as fits is kept, cut at a character boundary. The cut payload says
    what was left out: ``truncated``, ``items_shown``, ``items_total`` and a ``hint`` ending with
    ``more``. Returns None when the payload holds no items. When it does not fit even with none, the
    payload with none is returned, and the caller cuts its text as it cuts any other result.
    """
    lists = _item_lists(payload, [])
    flat = [(index, item) for index, items in enumerate(lists) for item in items]
    if not flat:
        return None

    def fits(candidate: Dict[str, Any]) -> bool:
        return len(dumped(candidate)) <= cap

    def kept(count: int, chars: int = 0) -> Dict[str, Any]:
        cuts: Dict[int, List[Any]] = {id(items): [] for items in lists}
        for index, item in flat[:count]:
            cuts[id(lists[index])].append(item)
        if chars:
            index, item = flat[count]
            cuts[id(lists[index])].append({'type': 'text', 'value': item['value'][:chars]})
        cut = _copied(payload, cuts)
        note = f'This result was cut at an item boundary: {count} of {len(flat)} answer items are shown.'
        if chars:
            note += f' The last text item shown is cut at {chars} of {len(flat[count][1]["value"])} characters.'
        hint = f'{payload["hint"]} {note}' if isinstance(payload.get('hint'), str) else note
        return {**cut, 'truncated': True, 'items_shown': count, 'items_total': len(flat), 'hint': f'{hint} {more}'}

    if not fits(kept(0)):
        return kept(0)
    # No prefix whose items alone are longer than the cap can fit, so no candidate is dumped far past it.
    low, high, total = 0, 0, 0
    for _, item in flat:
        total += len(dumped(item)) + 2
        if total > cap:
            break
        high += 1
    while low < high:
        middle = (low + high + 1) // 2
        if fits(kept(middle)):
            low = middle
        else:
            high = middle - 1
    best = kept(low)
    if low < len(flat) and flat[low][1].get('type') == 'text' and isinstance(flat[low][1].get('value'), str):
        short, long = 0, min(len(flat[low][1]['value']) - 1, cap)
        while short < long:
            middle = (short + long + 1) // 2
            if fits(kept(low, middle)):
                short = middle
            else:
                long = middle - 1
        if short:
            best = kept(low, short)
    return best


# ==== Media links ==================================================================================


def _web_link(url: Any) -> bool:
    """Whether ``url`` is a link a stored file can have: http or https, with a host and no login.

    A url holding whitespace or a control character is refused before it is read: ``urlsplit``
    drops a tab, CR or LF (and on newer Pythons leading spaces) before it parses, so the url
    checked would not be the url sent. A port that is not a number in range and a zoned IPv6
    address are refused too; a store's link never has any of these.
    """
    if not isinstance(url, str) or any(char.isspace() or not char.isprintable() for char in url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        # The host itself, not the authority: 'https://:443/x' and 'https://user@/x' have one and no host
        host = parts.hostname
        parts.port  # raises ValueError for a port out of range or not a number
    except ValueError:
        return False
    # Any '@' is a login, even an empty one ('https://@host/x'); a '%' in the host is a zone or an escape
    return parts.scheme.lower() in _LINK_SCHEMES and bool(host) and '@' not in parts.netloc and '%' not in host


def _store_form(text: Any, form: re.Pattern, limit: Optional[int] = None) -> Optional[str]:
    """``text`` when it is a string wholly in ``form`` (and of at most ``limit`` characters), else None.

    A link block's words, and a media value's ``mimeType``, ``path`` and ``urlExpires``, never repeat anything else.
    """
    if not isinstance(text, str) or (limit is not None and len(text) > limit):
        return None
    return text if form.fullmatch(text) else None


def media_links(payload: Any) -> List[types.ResourceLink]:
    """A ``resource_link`` block for each media in ``payload`` whose ``url`` is a web link (``_web_link``), in order.

    The media are its image, audio and video items wherever they are (an answer's, a traced step's) and its
    Return lanes' entries (``_media_values``). The block's name, MIME type and description repeat the item's
    path, MIME type and expiry only in the forms the store writes them, so an item a node or a tool made up
    cannot speak in this server's words. The link type's ``mime_type`` is optional: a type not in the store's
    form is left out.
    """
    links: List[types.ResourceLink] = []
    for kind, value in _media_values(payload, []):
        url = value.get('url')
        if not _web_link(url):
            continue
        path = _store_form(value.get('path'), _STORE_PATH)
        named = _store_form(posixpath.basename(urllib.parse.urlsplit(url).path), _NAME)
        name = posixpath.basename(path or '') or named or kind
        mime_type = _store_form(value.get('mimeType'), _MIME_TYPE)
        about = f'{kind} ({mime_type})' if mime_type else kind
        if path:
            about += f', in your store at {path}'
        expires = _store_form(value.get('urlExpires'), _EXPIRY)
        if expires:
            about += f'; the link expires {expires}'
        links.append(types.ResourceLink(name=name, uri=url, mime_type=mime_type, description=about + '.'))
    return links


def _media_values(node: Any, found: List[Tuple[str, Dict[str, Any]]]) -> List[Tuple[str, Dict[str, Any]]]:
    """Every media value in ``node`` as ``(kind, value)``, in document order: each media item's, each Return lane entry."""
    if isinstance(node, list):
        for value in node:
            _media_values(value, found)
    elif isinstance(node, dict):
        if node.get('type') in _MEDIA and isinstance(node.get('value'), dict):
            found.append((node['type'], node['value']))
            return found
        lanes = dict(_lanes(node))
        for key, value in node.items():
            if key in lanes:
                found.extend((lanes[key], entry) for entry in value if isinstance(entry, dict))
            else:
                _media_values(value, found)
    return found


def dumped(payload: Dict[str, Any]) -> str:
    """``payload`` as the JSON text the first content block carries."""
    return json.dumps(payload, default=str)
