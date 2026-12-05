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

import json
import traceback
from typing import Any, Dict, Optional

from rocketlib import debug, warning, error

from ai.common.egress_chat import sanitize_provider_message

from ..landing_ai_base import build_client, first_use_failure, load_schema_from_data_url


class Extractor:
    """Wraps the ADE ``extract`` API: parsed Markdown + JSON Schema -> structured fields."""

    def __init__(self, provider: str, connConfig: Dict[str, Any], credential: Any, http_client: Any):
        """
        Build the extractor on the control's connection; a bad/missing schema is deferred to ``extract()``.

        ``strict`` is a per-call parameter: ``extract()`` takes it from the caller.
        The key and the region are the connection's, so the config holds neither.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved config (the uploaded schema).
            credential: The node's connection at the proxy (``self.server.credential()``).
            http_client: The control's httpx client carrying the proxy's hooks
                (``ai.egress.sdk.sdk_http_client``), shared by every extraction's client.
        """
        # The connection's URL at the proxy and the client the SDK sends through; no key is in either
        self._credential = credential
        self._http_client = http_client

        # The control's config: the upload
        config = connConfig

        # Capture (don't raise) a schema error here so beginGlobal doesn't crash the
        # whole pipeline on a bad upload; extract() raises it at run time instead.
        self._schema: Dict[str, Any] = {}
        self._schema_error: Optional[str] = None
        try:
            self._schema = load_schema_from_data_url(config.get('schema_file') or '')
        except ValueError as e:
            self._schema_error = str(e)

        debug(
            f'Landing.ai Extract: initialized on its connection '
            f'(schema_error={self._schema_error}, schema_keys={list(self._schema.keys())})'
        )

    def extract(self, markdown: str, strict: bool) -> Any:
        """Run ADE Extract over ``markdown`` -> extracted data.

        Returns ``{}`` when the markdown is empty; a bad schema or a failed API
        call is logged and re-raised.

        Args:
            markdown: The parsed Markdown to extract from.
            strict: This call's ``strict`` setting: fail when the document does not
                match the schema instead of returning partial results.

        Returns:
            The extracted data, or ``{}`` when there was nothing to extract.

        Raises:
            ValueError: The uploaded schema is unusable, or the egress proxy
                refused the call, or ADE refused the connection's key, could not
                be reached, or answered with any other HTTP error (one sentence
                naming the connection as the place to fix it, or the status; the
                SDK's error is its cause).
            Exception: Any other failure, as the SDK raised it.
        """
        if self._schema_error:
            raise ValueError(f'Landing.ai Extract: {self._schema_error}')
        if not markdown or not markdown.strip():
            debug('Landing.ai Extract: empty markdown, nothing to extract')
            return {}

        try:
            # A fresh ADE client per extraction (safe concurrency); every one sends through the one httpx client
            client = build_client(self._credential, self._http_client)
            debug(f'Landing.ai Extract: calling client.extract() ({len(markdown)} chars of markdown)')
            # schema must be a JSON string — a dict gets flattened to multipart keys and 422s.
            response = client.extract(markdown=markdown, schema=json.dumps(self._schema), strict=bool(strict))
            return self._map_response(response)
        except Exception as e:  # noqa: BLE001 — log, then re-raise so the failure isn't silently empty
            # The proxy's refusal and every ADE answer and connection failure is said
            # in one sentence naming the connection or the status; the error log line
            # names only the classification, the SDK's own text goes to the debug log
            # sanitized (its type named) and stays on the raised error's cause
            failure = first_use_failure('Landing.ai Extract', e)
            error(f'Landing.ai Extract: extraction failed ({failure[0] if failure else type(e).__name__})')
            debug(f'Landing.ai Extract: extraction failed ({type(e).__name__}): {sanitize_provider_message(str(e))}')
            debug(f'Landing.ai Extract: traceback (frames only): {"".join(traceback.format_tb(e.__traceback__))}')
            if failure is not None:
                raise ValueError(failure[1]) from e
            raise

    def _map_response(self, response: Any) -> Any:
        """Pull ``response.extraction`` off an ADE ExtractResponse."""
        extraction = getattr(response, 'extraction', None)

        metadata = getattr(response, 'metadata', None)
        if metadata is not None:
            credit_usage = getattr(metadata, 'credit_usage', None)
            if credit_usage is not None:
                debug(f'Landing.ai Extract: credit usage {credit_usage}')
            warnings = getattr(metadata, 'warnings', None)
            if warnings:
                warning(f'Landing.ai Extract: partial extraction: {warnings}')

        return extraction if extraction is not None else {}
