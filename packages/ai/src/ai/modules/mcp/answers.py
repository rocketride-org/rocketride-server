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

An answer with an ``error`` is a failed call (``answered``). ``handlers._result`` cuts a result over
its cap at an item boundary (``cut_items``) and adds a ``resource_link`` block for each media item
that has an http or https link (``media_links``).
"""

import json
import posixpath
import re
import urllib.parse
from typing import Any, Dict, List, Optional

import mcp.types as types

from ai.common.schema import Answer, is_json_item, is_media_item, is_text_item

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

# The functions whose result is a pipeline's result, with its answers.
ANSWERING = frozenset({'send', 'chat', 'submit'})

_UNREADABLE = 'This answer entry is not in a form this server can read.'


def linked_result(result: Any) -> Any:
    """``result`` with each entry under ``answers`` as its items, media by link; anything else as it is.

    Args:
        result: A pipeline's result, as ``send``, ``chat`` or a pipe's close answers it.

    Returns:
        A copy of the result whose ``answers`` entries are ``linked_answer`` dicts, or ``result``
        itself when it holds no ``answers`` list.
    """
    if not isinstance(result, dict) or not isinstance(result.get(ANSWERS), list):
        return result
    return {**result, ANSWERS: [linked_answer(entry) for entry in result[ANSWERS]]}


def linked_answer(entry: Any) -> Dict[str, Any]:
    """One ``answers`` entry, read through ``Answer.fromEntry``, as ``{answer: [items], stopReason, error, tokens}``.

    The keys that are unset are left out. An entry the reader refuses becomes an answer with no
    items that says so, without echoing the entry.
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
    """An item as a tool result carries it, or None for one it leaves out (tool calls, reasoning, unknown types)."""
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


def answered(result: Any) -> Dict[str, Any]:
    """The payload for a function that returned a pipeline's result: ``{ok: true, result}``, or a failure.

    An answer with an ``error`` fails the call the way every failure here does: ``{ok: false,
    error_type: 'PipelineFailed', message, hint}``, with the result beside it.
    """
    linked = linked_result(result)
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
    """Whether ``url`` is a link a stored file can have: http or https, with a host."""
    if not isinstance(url, str):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return parts.scheme.lower() in _LINK_SCHEMES and bool(parts.netloc)


def _store_form(text: Any, form: re.Pattern) -> Optional[str]:
    """``text`` when it is a string wholly in ``form``, else None: a link block's words never repeat anything else."""
    return text if isinstance(text, str) and form.fullmatch(text) else None


def media_links(payload: Any) -> List[types.ResourceLink]:
    """A ``resource_link`` block for each media item in ``payload`` whose ``url`` is a web link (``_web_link``), in order.

    The block's name and description repeat the item's path, MIME type and expiry only in the forms the store writes
    them, so an item a node or a tool made up cannot speak in this server's words.
    """
    links: List[types.ResourceLink] = []
    for items in _item_lists(payload, []):
        for item in items:
            value = item.get('value')
            if item.get('type') not in ('image', 'audio', 'video') or not isinstance(value, dict):
                continue
            url = value.get('url')
            if not _web_link(url):
                continue
            path = _store_form(value.get('path'), _STORE_PATH)
            name = posixpath.basename(path or '') or posixpath.basename(urllib.parse.urlsplit(url).path) or item['type']
            mime_type = _store_form(value.get('mimeType'), _MIME_TYPE)
            about = f'{item["type"]} ({mime_type})' if mime_type else item['type']
            if path:
                about += f', in your store at {path}'
            expires = _store_form(value.get('urlExpires'), _EXPIRY)
            if expires:
                about += f'; the link expires {expires}'
            links.append(
                types.ResourceLink(name=name, uri=url, mime_type=value.get('mimeType'), description=about + '.')
            )
    return links


def dumped(payload: Dict[str, Any]) -> str:
    """``payload`` as the JSON text the first content block carries."""
    return json.dumps(payload, default=str)
