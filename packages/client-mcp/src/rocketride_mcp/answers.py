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
  ``inline: true``. Tool calls, tool results, reasoning and unknown item types are left out.
- ``answer_blocks`` gives the tool result's content blocks for those items, in order: a text
  block for a text item and for a JSON item (its JSON), a ``resource_link`` block for a media item
  with an http or https link, and a text block describing one without.
- ``answer_failure`` names the error of the first answer that has one.
"""

from __future__ import annotations

import json
import posixpath
import re
import urllib.parse
from typing import Any, Dict, List, Optional

from rocketride.schema import Answer, is_json_item, is_media_item, is_text_item

ANSWERS = 'answers'

# The schemes a stored file's link has: a store's /task/fetch link or a presigned object URL.
_LINK_SCHEMES = ('https', 'http')

# What a link block's words may repeat of an item, each only in the form the store writes it: a client path in a
# .tmp (the caller's, a scope word's or a team's), a MIME type, and an expiry in ISO 8601 UTC.
_STORE_PATH = re.compile(
    r'(?:@[A-Za-z0-9_-][A-Za-z0-9._-]*/|=team/[A-Za-z0-9_-][A-Za-z0-9._-]*/)?\.tmp(?:/[A-Za-z0-9_-][A-Za-z0-9._-]*)+'
)
_MIME_TYPE = re.compile(r'[A-Za-z0-9][A-Za-z0-9.+_-]*/[A-Za-z0-9][A-Za-z0-9.+_-]*')
_EXPIRY = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z')

_UNREADABLE = 'This answer entry is not in a form this server can read.'

# The protocol revisions before resource_link content blocks (2025-06-18 added them).
_BEFORE_LINKS = ('2024-11-05', '2025-03-26')


def linked_result(result: Any) -> Any:
    """
    Return ``result`` with each entry under ``answers`` as its items, media by link.

    Args:
        result: A pipeline's result, as ``client.send()`` returns it.

    Returns:
        A copy of the result whose ``answers`` entries are ``linked_answer`` dicts, or ``result``
        itself when it holds no ``answers`` list.
    """
    if not isinstance(result, dict) or not isinstance(result.get(ANSWERS), list):
        return result
    return {**result, ANSWERS: [linked_answer(entry) for entry in result[ANSWERS]]}


def linked_answer(entry: Any) -> Dict[str, Any]:
    """
    Read one ``answers`` entry through ``Answer.fromEntry`` as ``{answer: [items], stopReason, error, tokens}``.

    Keys that are unset are left out. An entry the reader refuses becomes an answer with no items
    that says so, without echoing the entry.
    """
    try:
        answer = Answer.fromEntry(entry)
    except ValueError:
        return {'answer': [], 'unreadable': _UNREADABLE}
    linked: Dict[str, Any] = {'answer': [shown for item in answer.items() if (shown := _linked_item(item)) is not None]}
    if answer.stopReason is not None:
        linked['stopReason'] = answer.stopReason
    if answer.error is not None:
        linked['error'] = answer.error.model_dump(exclude_none=True)
    if answer.tokens is not None:
        linked['tokens'] = answer.tokens
    return linked


def _linked_item(item: Any) -> Optional[Dict[str, Any]]:
    """Return an item as a tool result carries it, or None for one it leaves out."""
    if is_text_item(item):
        return {'type': 'text', 'value': item.value}
    if is_json_item(item):
        return {'type': 'json', 'value': item.value}
    if is_media_item(item):
        media = item.value
        value: Dict[str, Any] = {'mimeType': media.mimeType}
        for key in ('path', 'url', 'urlExpires'):
            if getattr(media, key) is not None:
                value[key] = getattr(media, key)
        if media.path is None and media.url is None and media.data is not None:
            # Returned only inline: described, never sent. MCP results carry links only.
            value['size'] = _decoded_size(media.data)
            value['inline'] = True
        return {'type': item.type, 'value': value}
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


def answer_blocks(result: Any, links: bool = True) -> List[Dict[str, Any]]:
    """
    Return the content blocks for the answers in a ``linked_result``, every item in order.

    Args:
        result: A ``linked_result``.
        links: False for an app that predates ``resource_link`` blocks: a media item is then
            described as text, its link included.

    Returns:
        Wire-form MCP content blocks: ``{"type": "text", ...}`` and ``{"type": "resource_link", ...}``.
    """
    blocks: List[Dict[str, Any]] = []
    if not isinstance(result, dict):
        return blocks
    for answer in result.get(ANSWERS) or []:
        for item in (answer.get('answer') if isinstance(answer, dict) else None) or []:
            blocks.append(_block(item, links))
    return blocks


def _block(item: Dict[str, Any], links: bool) -> Dict[str, Any]:
    """Return the content block for one linked item."""
    if item['type'] == 'text':
        return {'type': 'text', 'text': item['value']}
    if item['type'] == 'json':
        return {'type': 'text', 'text': json.dumps(item['value'], ensure_ascii=False)}
    value = item['value']
    url = value.get('url')
    if not _web_link(url) or not links:
        # No link block to give: the item is described as text, by its path and link or as returned inline.
        return {'type': 'text', 'text': json.dumps(item, ensure_ascii=False)}
    # The block's words repeat the item's path, type and expiry only in the forms the store writes them
    path = _store_form(value.get('path'), _STORE_PATH)
    mime_type = _store_form(value['mimeType'], _MIME_TYPE)
    about = f'{item["type"]} ({mime_type})' if mime_type else item['type']
    if path:
        about += f', in your store at {path}'
    expires = _store_form(value.get('urlExpires'), _EXPIRY)
    if expires:
        about += f'; the link expires {expires}'
    return {
        'type': 'resource_link',
        'uri': url,
        'name': posixpath.basename(path or '') or posixpath.basename(urllib.parse.urlsplit(url).path) or item['type'],
        'mimeType': value['mimeType'],
        'description': about + '.',
    }


def _web_link(url: Any) -> bool:
    """Return whether ``url`` is a link a stored file can have: http or https, with a host."""
    if not isinstance(url, str):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return parts.scheme.lower() in _LINK_SCHEMES and bool(parts.netloc)


def _store_form(text: Any, form: re.Pattern) -> Optional[str]:
    """Return ``text`` when it is a string wholly in ``form``, else None: a link block's words repeat nothing else."""
    return text if isinstance(text, str) and form.fullmatch(text) else None
