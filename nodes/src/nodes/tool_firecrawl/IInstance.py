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
Firecrawl tool node instance.

Exposes ``scrape_url`` and ``map_url`` tools for web scraping via Firecrawl,
through the control's connection at the egress proxy.
"""

from __future__ import annotations

import json

from rocketlib import IInstanceBase, tool_function

from ai.common.utils import normalize_tool_input

from . import firecrawl_api
from .utils import firecrawl_wrapper
from .IGlobal import IGlobal


class IInstance(IInstanceBase):
    IGlobal: IGlobal

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['url'],
            'properties': {
                'url': {'type': 'string', 'description': 'The URL of the web page to scrape.'},
                'format': {
                    'type': 'string',
                    'enum': ['markdown', 'html'],
                    'description': 'Output format (default: "markdown").',
                    'default': 'markdown',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'content': {'type': 'string'},
                'metadata': {'type': 'object'},
            },
        },
        description='Scrape a single web page and return its content.',
    )
    def scrape_url(self, args):
        """Scrape a single web page."""
        args = normalize_tool_input(args, tool_name='firecrawl')
        url = args.get('url')
        if not url:
            raise ValueError('scrape_url requires a `url` parameter')

        document = firecrawl_wrapper(lambda: firecrawl_api.scrape(self.IGlobal.client, url))

        fmt = args.get('format', 'markdown')
        content = document.get(fmt) or document.get('markdown') or ''
        if not isinstance(content, str):
            content = json.dumps(content)

        return {'success': True, 'content': content, 'metadata': document['metadata']}

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['url'],
            'properties': {
                'url': {'type': 'string', 'description': 'The root URL of the website to map.'},
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'links': {'type': 'array', 'items': {'type': 'string'}},
            },
        },
        description="Map a website's structure and return all discovered URLs.",
    )
    def map_url(self, args):
        """Map a website's URL structure."""
        args = normalize_tool_input(args, tool_name='firecrawl')
        url = args.get('url')
        if not url:
            raise ValueError('map_url requires a `url` parameter')

        links = firecrawl_wrapper(lambda: firecrawl_api.map_links(self.IGlobal.client, url))

        return {'success': True, 'links': links}
