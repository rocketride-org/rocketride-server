# =============================================================================
# RocketRide Engine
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
Bright Data tool node instance.

Exposes ``brightdata_search`` (parsed Google or Bing results) and
``brightdata_fetch`` (a page that blocks plain fetches, as markdown or HTML)
as @tool_function methods. Both call the one Bright Data REST endpoint; see
brightdata_client.py for the request shape and the credit rules.
"""

from __future__ import annotations

from typing import Any, Callable, Dict

from rocketlib import IInstanceBase, tool_function

from ai.common.utils import normalize_tool_input

from . import brightdata_client as bd
from .IGlobal import IGlobal

_ERROR_SCHEMA = {'error': {'type': 'string'}}


def _run(op: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    """Adapt a BrightDataAPIError into the standard {success, error} envelope."""
    try:
        return {'success': True, **op()}
    except bd.BrightDataAPIError as exc:
        return {'success': False, 'error': str(exc)}


class IInstance(IInstanceBase):
    """Node instance exposing Bright Data search and unblocked fetch as agent tools."""

    IGlobal: IGlobal

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['query'],
            'properties': {
                'query': {'type': 'string', 'description': 'The search query.'},
                'engine': {
                    'type': 'string',
                    'enum': sorted(bd.SEARCH_ENGINES),
                    'description': 'Search engine (default "google").',
                },
                'country': {'type': 'string', 'description': 'Two-letter country code to search from, e.g. "us".'},
                'language': {'type': 'string', 'description': 'Interface language tag, e.g. "en" or "pt-br".'},
                'num': {
                    'type': 'integer',
                    'description': 'Number of results (1-20). Defaults to the node config value.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'query': {'type': 'string'},
                'engine': {'type': 'string'},
                'num_results': {'type': 'integer'},
                'results': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'position': {'type': 'integer'},
                            'title': {'type': 'string'},
                            'url': {'type': 'string'},
                            'description': {'type': 'string'},
                        },
                    },
                },
                **_ERROR_SCHEMA,
            },
        },
        description=(
            'Search the web with Bright Data and get parsed results (position, title, url, description) from '
            'Google or Bing. Each call uses one Bright Data credit.'
        ),
    )
    def brightdata_search(self, args):
        """Search Google or Bing through Bright Data's SERP API."""
        args = normalize_tool_input(args, tool_name='brightdata_search')
        query = (args.get('query') or '').strip()
        if not query:
            return {'success': False, 'error': 'brightdata_search: "query" is required'}
        engine = str(args.get('engine') or 'google').strip().lower()
        if engine not in bd.SEARCH_ENGINES:
            return {'success': False, 'error': f'brightdata_search: engine must be one of {sorted(bd.SEARCH_ENGINES)}'}
        cfg = self.IGlobal
        if not cfg.serp_zone:
            return {'success': False, 'error': 'brightdata_search: serpZone is not configured'}

        num = args.get('num')
        if isinstance(num, bool) or not isinstance(num, int):
            num = cfg.max_results
        num = max(1, min(20, num))
        country = bd.clean_country(args.get('country')) or bd.clean_country(cfg.default_country)
        language = bd.clean_language(args.get('language'))

        def op():
            url = bd.build_search_url(engine, query, num=num, country=country, language=language)
            resp = bd.request(
                session=cfg.session,
                api_key=cfg.apikey,
                zone=cfg.serp_zone,
                url=url,
                response_format='json',
                data_format='parsed',
                country=country or None,
            )
            results = bd.map_results(bd.parse_search_body(resp.text), num)
            return {'query': query, 'engine': engine, 'num_results': len(results), 'results': results}

        return _run(op)

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['url'],
            'properties': {
                'url': {'type': 'string', 'description': 'The http(s) URL of the page to fetch.'},
                'format': {
                    'type': 'string',
                    'enum': ['markdown', 'html'],
                    'description': 'Content format (default "markdown").',
                },
                'country': {'type': 'string', 'description': 'Two-letter country code to fetch from, e.g. "us".'},
                'render': {
                    'type': 'boolean',
                    'description': 'Render JavaScript before returning the page. Only works when the node allows it.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'url': {'type': 'string'},
                'status': {'type': 'integer'},
                'content': {'type': 'string'},
                'truncated': {'type': 'boolean'},
                **_ERROR_SCHEMA,
            },
        },
        description=(
            'Fetch a web page through Bright Data Web Unlocker, which gets past sites that block plain fetches. '
            'Returns the page as markdown (default) or HTML, cut to a size cap with "truncated" set when it was cut. '
            'Each call uses one Bright Data credit.'
        ),
    )
    def brightdata_fetch(self, args):
        """Fetch one page through Bright Data Web Unlocker."""
        args = normalize_tool_input(args, tool_name='brightdata_fetch')
        url = (args.get('url') or '').strip()
        if not url:
            return {'success': False, 'error': 'brightdata_fetch: "url" is required'}
        fmt = str(args.get('format') or 'markdown').strip().lower()
        if fmt not in ('markdown', 'html'):
            return {'success': False, 'error': 'brightdata_fetch: format must be "markdown" or "html"'}
        cfg = self.IGlobal
        if not cfg.unlocker_zone:
            return {'success': False, 'error': 'brightdata_fetch: unlockerZone is not configured'}
        render = args.get('render') is True
        if render and not cfg.allow_render:
            return {'success': False, 'error': 'brightdata_fetch: render is turned off for this node (allowRender)'}
        country = bd.clean_country(args.get('country')) or bd.clean_country(cfg.default_country)

        def op():
            bd.check_target(url, cfg.allowed_domains)
            resp = bd.request(
                session=cfg.session,
                api_key=cfg.apikey,
                zone=cfg.unlocker_zone,
                url=url,
                data_format='markdown' if fmt == 'markdown' else None,
                country=country or None,
                render=render,
            )
            # The request asks for a raw body, so the page is returned exactly as
            # it came: a page that happens to be JSON is never unwrapped.
            content, truncated = bd.clip_content(resp.text, cfg.max_content_bytes)
            return {'url': url, 'status': resp.status_code, 'content': content, 'truncated': truncated}

        return _run(op)
