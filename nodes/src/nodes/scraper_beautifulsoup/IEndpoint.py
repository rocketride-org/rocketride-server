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
Web Scraper source endpoint (``rocketride.scraper_beautifulsoup_source://``).

A finite, self-driving source: it needs no input, so it works as the entry
point of a scheduled deployment (a scheduled fire only starts the task).

Delivery follows the engine's DIRECT pipeline mode, like ``filestore_source``:
``scanObjects`` reports one object per enabled configured source through the
scan callback; the engine opens each on the target pipe and calls
``IInstance.renderObject``, which delegates to :meth:`renderSourceObject`.
That fetches the source and sends:

* ``answers`` — one JSON Answer holding every normalized row of the source
  (a list of dicts, all sources sharing one column set), ready for a ``rocketride_sql`` / ``db_postgres`` node's
  ``answers`` ingestion lane (auto-creates the table from the row shape);
* ``text`` — one plain-text document per item (title, URL, metadata, body).

A source whose every URL fails raises, so the engine marks that object
failed; partial failures are logged as warnings and the rows that did load
are still sent. The task completes when all sources are rendered.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List

from ai.common.schema import Answer
from ai.common.utils import config_int, refuse_url_login
from rocketlib import IEndpointBase, IJson, warning

from .IGlobal import DEFAULT_MAX_BODY_CHARS, build_fetcher
from .scrape_fetch import Fetcher
from .scrape_sources import (
    DEFAULT_MAX_ITEMS,
    SourceSpec,
    pad_rows,
    parse_sources,
    row_columns,
    rows_to_text,
    run_source,
)


#: What a person does with a source that needs a login: the scraper's sources are saved in the pipeline in clear
_USE_A_CONNECTION = (
    'remove it. The Web Scraper reads public sources; for one that needs a login, use the HTTP Request tool with '
    'an HTTP API connection, which keeps the login secret'
)

#: The usual names a credential travels under in a request header, lower-cased; not every name a server may use
_LOGIN_HEADERS = ('authorization', 'proxy-authorization', 'cookie', 'x-api-key', 'api-key', 'x-auth-token')


def _refuse_logins(spec: SourceSpec) -> None:
    """
    Refuse a source that carries a login, in a URL's host part or in a header named as a credential.

    A disabled source is refused too: it is saved in the pipeline as written all the same. A login in a query string
    or a POST body is not looked for.

    Raises:
        ValueError: The source carries a login; the message names the source and the header, never a value.
    """
    for entry in spec.urls:
        refuse_url_login(entry.url, f'Web Scraper source {spec.name!r}: a URL', _USE_A_CONNECTION)
    for name in spec.headers:
        if name.strip().lower() in _LOGIN_HEADERS:
            raise ValueError(
                f'Web Scraper source {spec.name!r}: the {name.strip()} header holds a login: {_USE_A_CONNECTION}'
            )


class IEndpoint(IEndpointBase):
    """Run-once web scraping source."""

    _specs: Dict[str, SourceSpec]
    _columns: List[str]
    # One fetcher for the whole scan, so request pacing holds per host across sources.
    _fetcher: Fetcher

    def _params(self) -> Dict[str, Any]:
        # The engine hands the parameters as IJson, arrays such as urlAllowList included. Plain
        # dicts and lists let the allow-list and sources parsers recognise a list.
        try:
            params = self.endpoint.serviceConfig['parameters']
        except Exception:
            return {}
        return IJson.toDict(params) or {}

    def _load_specs(self) -> List[SourceSpec]:
        params = self._params()
        default_max = config_int(params, 'maxItemsPerSource', DEFAULT_MAX_ITEMS, min_value=1, max_value=5000)
        parsed = parse_sources(params.get('sources'), default_max)
        for spec in parsed:
            _refuse_logins(spec)
        specs = [s for s in parsed if s.enabled]
        if not specs:
            raise ValueError('Web Scraper source: "sources" must define at least one enabled source')
        return specs

    def validateConfig(self, syntaxOnly: bool) -> None:
        self._load_specs()
        build_fetcher(self._params())  # rejects an invalid URL allow-list

    def scanObjects(self, path: str, scanCallback: Callable[[Dict[str, Any]], int]) -> None:
        """Report one object per enabled source; content is fetched at render time."""
        specs = self._load_specs()
        self._specs = {s.name: s for s in specs}
        self._columns = row_columns(specs)
        self._fetcher = build_fetcher(self._params(), process=self.process)
        for spec in specs:
            # A non-zero return means the engine wants the scan stopped.
            if scanCallback({'name': spec.name, 'size': len(spec.urls)}):
                break

    def renderSourceObject(self, entry, instance) -> None:
        """Fetch one source and send its rows on the answers and text lanes.

        Errors still propagate (the engine marks the object failed), but the
        object pipe is closed first: task-mode closes it itself, dev-mode
        leaves closure to the source (same contract as filestore_source /
        telegram), and an unclosed object stays PROCESSING forever.
        """
        try:
            specs = getattr(self, '_specs', None) or {s.name: s for s in self._load_specs()}
            columns = getattr(self, '_columns', None) or row_columns(list(specs.values()))
            name = str(entry.name)
            spec = specs.get(name)
            if spec is None:
                raise ValueError(f'Web Scraper source: unknown source {name!r}')

            params = self._params()
            fetcher = getattr(self, '_fetcher', None) or build_fetcher(params, process=self.process)
            max_body = config_int(params, 'maxBodyChars', DEFAULT_MAX_BODY_CHARS, min_value=200)
            result = run_source(spec, fetcher, max_body_chars=max_body)

            for err in result.errors:
                warning(f'Web Scraper [{spec.name}] {err}')
            # One error per failed URL; a URL that answered with no items has none.
            if result.errors and len(result.errors) >= len(spec.urls):
                raise RuntimeError(f'Web Scraper [{spec.name}]: every URL failed ({len(result.errors)} errors)')

            if result.rows:
                answer = Answer(expectJson=True)
                answer.setAnswer(pad_rows(result.rows, columns))
                instance.sendAnswers(answer)
                for text in rows_to_text(result.rows):
                    instance.sendText(text)
        finally:
            instance.sendClose()
