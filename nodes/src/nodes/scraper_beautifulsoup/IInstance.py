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
scraper_beautifulsoup instance.

Tool variant (``rocketride.scraper_beautifulsoup://``) exposes four agent tools:

* ``fetch_page``  — a page as clean markdown, plain text, raw HTML, or its links;
* ``extract``     — repeated items from a page via CSS selectors;
* ``fetch_feed``  — items from an RSS / Atom feed;
* ``fetch_json``  — a JSON API response, optionally mapped to items.

Every request goes through the guarded fetcher (public hosts only, redirects
re-validated, size cap, pacing, optional allow-list), built from the call's
settings: the network fields, ``maxBodyChars`` and ``maxToolChars`` are
per-call parameters that an agent cannot set. The URL allow-list is the
node's configuration, held by the control, so a call cannot widen it.

Source variant: ``renderObject`` delegates to
:meth:`IEndpoint.renderSourceObject` (the engine's DIRECT pipeline mode).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

from ai.common.utils import config_int, int_arg, normalize_tool_input, register_debugger_thread
from rocketlib import IInstanceBase, tool_function

if TYPE_CHECKING:
    # Annotation-only: keeps minimal test stubs of ``rocketlib`` importable.
    from rocketlib import Entry

from .IGlobal import DEFAULT_MAX_BODY_CHARS, DEFAULT_MAX_TOOL_CHARS, MAX_TOOL_CHARS, MIN_TOOL_CHARS, IGlobal
from .scrape_extract import (
    MAX_LINKS,
    extract_html_items,
    extract_json_items,
    get_path,
    page_links,
    page_to_markdown,
    page_to_text,
    parse_feed,
)
from .scrape_fetch import FetchError, redact_url
from .scrape_sources import normalize_row

# Content types fetch_page and extract parse as a page ('' = the server sent none).
PAGE_CONTENT_TYPES = frozenset({'text/html', 'application/xhtml+xml', 'text/plain', ''})

DEFAULT_MAX_CHARS = 20000
DEFAULT_LIMIT = 50
MAX_ITEMS = 500


def _json_chars(value: Any) -> int:
    """Characters of ``value`` as JSON; non-ASCII text counts once, not as a ``\\uXXXX`` escape."""
    return len(json.dumps(value, ensure_ascii=False))


def _fit_items(items: List[Any], max_chars: int) -> Tuple[List[Any], bool]:
    """The longest prefix of ``items`` whose JSON fits in ``max_chars``; True when anything was cut.

    When not even the first item fits, it is kept with its longest string
    shortened (see :func:`_shrink_item`), so one long entry is never lost.
    """
    kept: List[Any] = []
    size = 2  # the enclosing []
    for item in items:
        size += _json_chars(item) + (2 if kept else 0)  # ", " between items
        if size > max_chars:
            if not kept:
                first = _shrink_item(item, max_chars - 2)
                return ([first] if first is not None else []), True
            return kept, True
        kept.append(item)
    return kept, False


def _shrink_item(item: Any, max_chars: int) -> Any:
    """``item`` with its longest string shortened until its JSON fits ``max_chars``; None when it cannot fit.

    For a string item that is the item itself; for an object (a feed entry,
    an extracted row) its longest top-level string value, such as ``body``.
    """
    if isinstance(item, str):
        key, text = None, item
    elif isinstance(item, dict):
        strings = [(k, v) for k, v in item.items() if isinstance(v, str) and k != 'url']
        if not strings:
            return None
        key, text = max(strings, key=lambda kv: len(kv[1]))
    else:
        return None

    def with_text(value: str) -> Any:
        return value if key is None else {**item, key: value}

    if _json_chars(with_text('')) > max_chars:
        return None
    # Trim by the overflow; escapes (quotes, newlines) can make a second pass necessary.
    while _json_chars(with_text(text)) > max_chars:
        text = text[: len(text) - max(1, _json_chars(with_text(text)) - max_chars)]
    return with_text(text)


def _clip(text: str, max_chars: int) -> Tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars], True


class IInstance(IInstanceBase):
    IGlobal: IGlobal

    # -- source variant ---------------------------------------------------

    def renderObject(self, object: Entry):
        """Deliver one configured source for the ``rocketride.scraper_beautifulsoup_source://`` variant.

        The tool variant never receives ``renderObject`` (it is only invoked on
        pipeline-source pipes), but guard anyway so a non-source endpoint falls
        through to the engine default.
        """
        register_debugger_thread()
        render = getattr(self.IEndpoint, 'renderSourceObject', None)
        if render is None:
            return
        render(object, self.instance)
        return self.preventDefault()

    # -- tools --------------------------------------------------------------

    def _max_body_chars(self) -> int:
        """The call's ``maxBodyChars``: feed item bodies are trimmed to it."""
        return config_int(self.settings, 'maxBodyChars', DEFAULT_MAX_BODY_CHARS, min_value=200)

    def _max_chars(self, args: Dict[str, Any]) -> int:
        """The agent's ``max_chars``, bounded by the call's ``maxToolChars`` ceiling."""
        # Ceiling on the characters one tool call returns; the agent's max_chars can only lower it.
        ceiling = config_int(
            self.settings, 'maxToolChars', DEFAULT_MAX_TOOL_CHARS, min_value=MIN_TOOL_CHARS, max_value=MAX_TOOL_CHARS
        )
        return int_arg(
            args, 'max_chars', default=min(DEFAULT_MAX_CHARS, ceiling), lo=1, hi=ceiling, tool_name='scraper'
        )

    def _fetch(self, url: Any, **kwargs):
        if not isinstance(url, str) or not url.strip():
            raise ValueError('`url` is required')
        # Raises RuntimeError when the control is not initialised, ValueError for a bad allow-list
        fetcher = self.IGlobal.fetcher(self.settings)
        try:
            return fetcher.fetch(url.strip(), **kwargs)
        except FetchError as e:
            raise ValueError(str(e)) from e

    def _fetch_page(self, url: Any):
        """Fetch a URL that will be parsed as a page; binary types fail instead of becoming garbage text."""
        result = self._fetch(url)
        if result.content_type not in PAGE_CONTENT_TYPES:
            raise ValueError(f'{redact_url(result.url)}: unsupported content type {result.content_type}')
        return result

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['url'],
            'properties': {
                'url': {'type': 'string', 'description': 'Absolute http(s) URL of the page.'},
                'format': {
                    'type': 'string',
                    'enum': ['markdown', 'text', 'html', 'links'],
                    'description': 'markdown (default): readable page with links; text: plain text; html: raw HTML; links: list of outgoing links.',
                },
                'selector': {
                    'type': 'string',
                    'description': 'Optional CSS selector for the region to keep (defaults to <main>, <article>, or <body>).',
                },
                'max_chars': {
                    'type': 'integer',
                    'description': 'Maximum characters of content (or of the links list) to return (default 20000, capped by the node setting).',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'url': {'type': 'string'},
                'status': {'type': 'integer'},
                'title': {'type': 'string'},
                'description': {'type': 'string'},
                'content': {'type': 'string'},
                'links': {'type': 'array', 'items': {'type': 'object'}},
                'truncated': {'type': 'boolean'},
            },
        },
        description='Fetch a public web page and return it as markdown, plain text, raw HTML, or its list of links.',
    )
    def fetch_page(self, args):
        args = normalize_tool_input(args, tool_name='scraper')
        fmt = str(args.get('format') or 'markdown').lower()
        if fmt not in ('markdown', 'text', 'html', 'links'):
            raise ValueError('`format` must be markdown, text, html or links')
        max_chars = self._max_chars(args)
        result = self._fetch_page(args.get('url'))
        out: Dict[str, Any] = {'url': result.url, 'status': result.status, 'truncated': result.truncated}

        if fmt == 'links':
            # One link past the extractor's limit shows whether it dropped any.
            found = page_links(result.content, result.url, MAX_LINKS + 1, encoding=result.charset)
            links, cut = _fit_items(found[:MAX_LINKS], max_chars)
            out.update(links=links, truncated=result.truncated or cut or len(found) > MAX_LINKS)
            return out
        if fmt == 'html':
            content, clipped = _clip(result.text(), max_chars)
            out.update(content=content, truncated=result.truncated or clipped)
            return out

        selector = args.get('selector') or None
        view = (
            page_to_text(result.content, selector, encoding=result.charset)
            if fmt == 'text'
            else page_to_markdown(result.content, result.url, selector, encoding=result.charset)
        )
        # A page's <title> and description meta can be as long as its body: each gets the same bound.
        title, title_clipped = _clip(view['title'] or '', max_chars)
        description, description_clipped = _clip(view['description'] or '', max_chars)
        content, clipped = _clip(view['content'], max_chars)
        out.update(
            title=title,
            description=description,
            content=content,
            truncated=result.truncated or clipped or title_clipped or description_clipped,
        )
        return out

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['url', 'fields'],
            'properties': {
                'url': {'type': 'string', 'description': 'Absolute http(s) URL of the page.'},
                'item_selector': {
                    'type': 'string',
                    'description': 'CSS selector matching each repeated item (e.g. "article.post"). Omit to treat the whole page as one item.',
                },
                'fields': {
                    'type': 'object',
                    'description': 'Map of output field -> "css selector" (element text) or "css selector@attr" (attribute). "@href" alone reads the item element itself. Example: {"title": "h2", "url": "h2 a@href"}.',
                    'additionalProperties': {'type': 'string'},
                },
                'limit': {'type': 'integer', 'description': 'Maximum items to return (default 50).'},
                'max_chars': {
                    'type': 'integer',
                    'description': 'Maximum characters of items to return (default 20000, capped by the node setting). Items past it are dropped and the result is marked truncated.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'url': {'type': 'string'},
                'items': {'type': 'array', 'items': {'type': 'object'}},
                'truncated': {'type': 'boolean'},
            },
        },
        description='Extract repeated items (listings, search results, link lists) from a web page using CSS selectors.',
    )
    def extract(self, args):
        args = normalize_tool_input(args, tool_name='scraper')
        fields = args.get('fields')
        if not isinstance(fields, dict) or not fields:
            raise ValueError('`fields` must be a non-empty object of name -> selector')
        limit = int_arg(args, 'limit', default=DEFAULT_LIMIT, lo=1, hi=MAX_ITEMS, tool_name='scraper')
        max_chars = self._max_chars(args)
        result = self._fetch_page(args.get('url'))
        items = extract_html_items(
            result.content, result.url, str(args.get('item_selector') or ''), fields, encoding=result.charset
        )
        items, cut = _fit_items(items[:limit], max_chars)
        return {'url': result.url, 'items': items, 'truncated': cut or result.truncated}

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['url'],
            'properties': {
                'url': {'type': 'string', 'description': 'Absolute http(s) URL of an RSS or Atom feed.'},
                'limit': {'type': 'integer', 'description': 'Maximum items to return (default 50).'},
                'max_chars': {
                    'type': 'integer',
                    'description': 'Maximum characters of items to return (default 20000, capped by the node setting). Items past it are dropped and the result is marked truncated.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'url': {'type': 'string'},
                'items': {'type': 'array', 'items': {'type': 'object'}},
                'truncated': {'type': 'boolean'},
            },
        },
        description='Read an RSS or Atom feed and return its items (title, url, author, published_at, body).',
    )
    def fetch_feed(self, args):
        args = normalize_tool_input(args, tool_name='scraper')
        limit = int_arg(args, 'limit', default=DEFAULT_LIMIT, lo=1, hi=MAX_ITEMS, tool_name='scraper')
        max_chars = self._max_chars(args)
        max_body_chars = self._max_body_chars()
        result = self._fetch(args.get('url'))
        try:
            raw_items = parse_feed(result.content, result.url)
        except ValueError as e:
            raise ValueError(f'{redact_url(result.url)}: {e}') from e
        items = []
        for raw in raw_items:
            row = normalize_row(
                raw,
                source=result.url,
                platform='feed',
                base_url=result.url,
                fetched_at='',
                extra={},
                max_body_chars=max_body_chars,
                strip_html=False,
            )
            if row:
                items.append({k: row[k] for k in ('title', 'url', 'author', 'published_at', 'body')})
            if len(items) >= limit:
                break
        items, cut = _fit_items(items, max_chars)
        return {'url': result.url, 'items': items, 'truncated': cut or result.truncated}

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['url'],
            'properties': {
                'url': {'type': 'string', 'description': 'Absolute http(s) URL of a public JSON API.'},
                'method': {'type': 'string', 'enum': ['GET', 'POST'], 'description': 'HTTP method (default GET).'},
                'body_json': {'description': 'JSON body for POST (e.g. a GraphQL {"query": "..."}).'},
                'headers': {'type': 'object', 'additionalProperties': {'type': 'string'}},
                'items_path': {
                    'type': 'string',
                    'description': 'Dot path to the item list, e.g. "hits" or "data.children". Omit to return the raw JSON.',
                },
                'fields': {
                    'type': 'object',
                    'description': 'Map of output field -> dot path inside each item, e.g. {"title": "data.title"}. Used with items_path.',
                    'additionalProperties': {'type': 'string'},
                },
                'limit': {'type': 'integer', 'description': 'Maximum items to return (default 50).'},
                'max_chars': {
                    'type': 'integer',
                    'description': 'Maximum characters returned: the raw JSON when items_path is omitted, else the items (default 20000, capped by the node setting).',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'url': {'type': 'string'},
                'items': {'type': 'array', 'items': {'type': 'object'}},
                'data': {},
                'truncated': {'type': 'boolean'},
            },
        },
        description='Call a public JSON API (GET or POST) and return the response, or a list of items mapped by dot paths.',
    )
    def fetch_json(self, args):
        args = normalize_tool_input(args, tool_name='scraper')
        method = str(args.get('method') or 'GET').upper()
        limit = int_arg(args, 'limit', default=DEFAULT_LIMIT, lo=1, hi=MAX_ITEMS, tool_name='scraper')
        max_chars = self._max_chars(args)
        headers = args.get('headers') if isinstance(args.get('headers'), dict) else {}
        headers = {'Accept': 'application/json', **headers}
        result = self._fetch(args.get('url'), method=method, headers=headers, json_body=args.get('body_json'))
        try:
            data = result.json()
        except ValueError as e:
            raise ValueError(f'{redact_url(result.url)} did not return JSON: {e}') from e

        items_path = args.get('items_path')
        if items_path:
            fields = args.get('fields')
            if isinstance(fields, dict) and fields:
                items = extract_json_items(data, items_path, fields)
            else:
                found = get_path(data, items_path)
                items = found if isinstance(found, list) else ([found] if found is not None else [])
            items, cut = _fit_items(items[:limit], max_chars)
            return {'url': result.url, 'items': items, 'truncated': cut or result.truncated}

        text = json.dumps(data, ensure_ascii=False)
        if len(text) <= max_chars:
            return {'url': result.url, 'data': data, 'truncated': result.truncated}
        return {'url': result.url, 'data': text[:max_chars], 'truncated': True}
