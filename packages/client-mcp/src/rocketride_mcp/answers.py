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

"""
A pipeline's answers as a tool result carries them: items in order, media by link, never by bytes.

Every entry under a pipeline result's ``answers`` key is read through the SDK's one reader,
``Answer.fromEntry``, whatever form the server wrote it in (the items form, a string or a JSON
value from an older server, the turn form):

- ``linked_result`` gives the result with each answer as ``{answer: [items], stopReason, error,
  tokens}``: a ``text`` item as its text, a ``json`` item as its value, an ``image``, ``audio`` or
  ``video`` item as its ``mimeType``, ``path`` and ``url`` with ``urlExpires``. Its ``data`` is
  never sent: an item returned only inline is described by its ``mimeType`` and ``size`` with
  ``inline: true``, and so is a Return Image, Audio or Video lane's entry that holds its bytes.
  Tool calls, tool results, reasoning and unknown item types are left out.
- ``store_held`` stores each media that came by value in the caller's ``.tmp`` and links it from
  there, so every media in the result goes by link.
- ``answer_blocks`` gives the tool result's content blocks for those items, in order: a text
  block for a text item and for a JSON item (its JSON), a ``resource_link`` block for a media item
  with an http or https link, and a text block describing one without; then a ``resource_link``
  block for each Return lane entry with such a link.
- ``answer_failure`` names the error of the first answer that has one.
"""

from __future__ import annotations

import base64
import datetime
import json
import logging
import posixpath
import re
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from rocketride.mixins.chat import ATTACHMENT_FOLDER, tmp_file_name
from rocketride.schema import Answer, is_json_item, is_media_item, is_text_item

logger = logging.getLogger(__name__)

ANSWERS = 'answers'

# The media kinds, each also the name of its Return lane and the key its by-value bytes are under in a lane entry.
_MEDIA = ('image', 'audio', 'video')

# Media that came by value, held for ``store_held``: the value dict in the result (described, no bytes) and its base64.
Held = List[Tuple[Dict[str, Any], str]]

_UNLINKED = 'This media came by value and could not be stored in your .tmp, so it is described here without its bytes.'

# How long a link to media stored here lives, in seconds: what the server's media nodes ask for, the server's cap
# (the server's ai.common.media.LINK_EXPIRES_IN, which this package cannot import).
LINK_EXPIRES_IN = 3600

# The most media one result stores in the caller's .tmp, by count and by decoded bytes: past either, the rest is
# described as unlinked, never sent. The server MCP (ai.modules.mcp.answers) names the same two, with the same values.
STORE_MAX_FILES = 100
STORE_MAX_BYTES = 64 * 1024 * 1024

_PAST_BOUND = (
    f'This media came by value past what one result stores in your .tmp ({STORE_MAX_FILES} files, '
    f'{STORE_MAX_BYTES // (1024 * 1024)} MiB), so it is described here without its bytes.'
)

# What a Return lane entry's metadata (its producer's description) keeps in a tool result: numbers, booleans and
# strings of at most METADATA_TEXT_MAX characters (no data: url), in nested objects and lists, and none of it when that comes to
# more than METADATA_CHARS characters of JSON. A description's own detail (type, size, dimensions, duration, codec,
# names, its source chain) fits; a payload of bytes does not. The server MCP names the same two, with the same values.
METADATA_TEXT_MAX = 256
METADATA_CHARS = 4096

# A data: url's payload, when it is base64: bytes by value, stored and linked as any other.
_DATA_URL = re.compile(r'data:[^,]*;base64,(.*)', re.DOTALL)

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
# keeps. The server MCP (ai.modules.mcp.answers) names the same two, with the same values.
MIME_TYPE_MAX = 255
PATH_MAX = 1024

_UNREADABLE = 'This answer entry is not in a form this server can read.'

# The protocol revisions before resource_link content blocks (2025-06-18 added them).
_BEFORE_LINKS = ('2024-11-05', '2025-03-26')


def linked_result(result: Any, held: Optional[Held] = None) -> Any:
    """
    Return ``result`` with each entry under ``answers`` as its items, media by link, and no media bytes anywhere.

    A Return Image, Audio or Video lane's entry (a key ``result_types`` names as one of those lanes) that
    holds its bytes is described by its ``mimeType``, ``size`` and ``metadata`` with ``inline: true``, as an
    answer item returned only inline is.

    Args:
        result: A pipeline's result, as ``client.send()`` returns it.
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
    """
    Return the ``(result key, kind)`` of each Return Image, Audio and Video lane in ``result``, as ``result_types`` names them.

    A media lane named ``answers`` (its ``laneName``) is a lane: its entries are media, not answers.
    """
    lanes = result.get('result_types')
    if not isinstance(lanes, dict):
        return []
    return [(key, kind) for key, kind in lanes.items() if kind in _MEDIA and isinstance(result.get(key), list)]


def _linked_lane_entry(kind: str, entry: Any, held: Optional[Held]) -> Any:
    """
    Return a Return lane's media entry as a tool result carries it (``_linked_media``), with its ``metadata`` bounded.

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
    """
    Return a media value (an item's, a lane entry's) with no bytes: its ``mimeType``, its ``path``, and its ``url`` when a web link.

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
    """Return a lane entry's ``metadata`` as a tool result keeps it (``METADATA_TEXT_MAX``, ``METADATA_CHARS``), or None."""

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


async def store_held(client: Any, held: Held) -> List[str]:
    """
    Store each media in ``held`` in the caller's ``.tmp`` and put its path and link in its value, in place.

    Each is written with the client's ``fs_upload`` under ``.tmp``'s one layout (``tmp_file_name``),
    and its link minted with ``fs_get_url`` for ``LINK_EXPIRES_IN``, as the server's media nodes
    store an item. A store that cannot mint a link leaves the path alone. One the store refuses
    keeps its description, with ``unlinked`` saying so, and so does each past ``STORE_MAX_FILES``
    or ``STORE_MAX_BYTES``: its bytes are never sent.

    Args:
        client: The connected ``RocketRideClient``.
        held: What ``linked_result`` held.

    Returns:
        The path of each file stored, in order.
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
            await client.fs_upload(path, base64.b64decode(''.join(data.split()), validate=True))
        except Exception as exc:
            # Any refusal (no .tmp, the store's own error): the media is described without its bytes, saying so
            logger.warning('rocketride-mcp: media by value not stored in .tmp: %s', type(exc).__name__)
            value['unlinked'] = _UNLINKED
            continue
        paths.append(path)
        stored: Dict[str, Any] = {'path': path} if mime_type is None else {'mimeType': mime_type, 'path': path}
        # The time is taken before asking, so the link expires no earlier than it says
        moment = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=LINK_EXPIRES_IN)
        try:
            url = await client.fs_get_url(path, expires_in=LINK_EXPIRES_IN)
        except Exception as exc:
            # The stored path stands without a link, as the server's media nodes leave it
            logger.warning('rocketride-mcp: no link for %s: %s', path, type(exc).__name__)
            url = ''
        if url:
            stored.update({'url': url, 'urlExpires': moment.strftime('%Y-%m-%dT%H:%M:%SZ')})
        if 'metadata' in value:
            stored['metadata'] = value['metadata']
        value.clear()
        value.update(stored)
    return paths


def linked_answer(entry: Any, held: Optional[Held] = None) -> Dict[str, Any]:
    """
    Read one ``answers`` entry through ``Answer.fromEntry`` as ``{answer: [items], stopReason, error, tokens}``.

    Keys that are unset are left out. An entry the reader refuses becomes an answer with no items
    that says so, without echoing the entry.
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
    """Return an item as a tool result carries it, or None for one it leaves out."""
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
    """Return the size in bytes of the base64 text ``data``, without decoding it."""
    text = ''.join(data.split())
    return max(len(text) * 3 // 4 - (len(text) - len(text.rstrip('='))), 0)


def answer_failure(result: Any) -> Optional[str]:
    """Return the error of the first answer in a ``linked_result`` that has one, in words, or None."""
    if not isinstance(result, dict):
        return None
    for answer in result.get(ANSWERS) or []:
        error = answer.get('error') if isinstance(answer, dict) else None
        if isinstance(error, dict):
            return f'{error.get("code") or "error"}: {error.get("message") or "no reason given"}'
    return None


def takes_links(ctx: Any) -> bool:
    """Return whether the app on this request reads ``resource_link`` blocks: every protocol revision since 2025-06-18."""
    return getattr(ctx, 'protocol_version', None) not in _BEFORE_LINKS


def answer_blocks(result: Any, links: bool = True, lanes_shown: bool = True) -> List[Dict[str, Any]]:
    """
    Return the content blocks for the answers in a ``linked_result``, every item in order, then its lanes' links.

    Args:
        result: A ``linked_result``.
        links: False for an app that predates ``resource_link`` blocks: a media item is then
            described as text, its link included.
        lanes_shown: Whether the tool result carries the Return lanes' entries elsewhere: in the
            first block's JSON, or in ``structuredContent``. False (a text output on a path with no
            ``structuredContent``): each lane entry that gets no ``resource_link`` block (``links``
            False, no web link, its store refused) is described as text, as a media item is.

    Returns:
        Wire-form MCP content blocks: ``{"type": "text", ...}`` and ``{"type": "resource_link", ...}``.
    """
    blocks: List[Dict[str, Any]] = []
    if not isinstance(result, dict):
        return blocks
    for answer in result.get(ANSWERS) or []:
        for item in (answer.get('answer') if isinstance(answer, dict) else None) or []:
            blocks.append(_block(item, links))
    for key, kind in _lanes(result):
        for entry in result[key]:
            if not isinstance(entry, dict):
                continue
            if links and _web_link(entry.get('url')):
                blocks.append(_link_block(kind, entry))
            elif not lanes_shown:
                blocks.append({'type': 'text', 'text': json.dumps({'type': kind, 'value': entry}, ensure_ascii=False)})
    return blocks


def _block(item: Dict[str, Any], links: bool) -> Dict[str, Any]:
    """Return the content block for one linked item."""
    if item['type'] == 'text':
        return {'type': 'text', 'text': item['value']}
    if item['type'] == 'json':
        return {'type': 'text', 'text': json.dumps(item['value'], ensure_ascii=False)}
    if not _web_link(item['value'].get('url')) or not links:
        # No link block to give: the item is described as text, by its path and link or as returned inline.
        return {'type': 'text', 'text': json.dumps(item, ensure_ascii=False)}
    return _link_block(item['type'], item['value'])


def _link_block(kind: str, value: Dict[str, Any]) -> Dict[str, Any]:
    """Return the ``resource_link`` block for a media value whose ``url`` is a web link (``_web_link``)."""
    url = value['url']
    # The block's name, type and words repeat the item's path, type and expiry only in the forms the store writes them
    path = _store_form(value.get('path'), _STORE_PATH)
    mime_type = _store_form(value.get('mimeType'), _MIME_TYPE)
    about = f'{kind} ({mime_type})' if mime_type else kind
    if path:
        about += f', in your store at {path}'
    expires = _store_form(value.get('urlExpires'), _EXPIRY)
    if expires:
        about += f'; the link expires {expires}'
    named = _store_form(posixpath.basename(urllib.parse.urlsplit(url).path), _NAME)
    block = {'type': 'resource_link', 'uri': url, 'name': posixpath.basename(path or '') or named or kind}
    if mime_type:
        # The link type's mimeType is optional: a type not in the store's form is left out
        block['mimeType'] = mime_type
    return {**block, 'description': about + '.'}


def _web_link(url: Any) -> bool:
    """
    Return whether ``url`` is a link a stored file can have: http or https, with a host and no login.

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
    """
    Return ``text`` when it is a string wholly in ``form`` (and of at most ``limit`` characters), else None.

    A link block's words, and a media value's ``mimeType``, ``path`` and ``urlExpires``, repeat nothing else.
    """
    if not isinstance(text, str) or (limit is not None and len(text) > limit):
        return None
    return text if form.fullmatch(text) else None
