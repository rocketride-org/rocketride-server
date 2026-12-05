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

import traceback
from typing import Any, Dict, List, Optional, Tuple

from ai.common.egress_chat import sanitize_provider_message
from ai.common.utils import guess_filename
from rocketlib import debug, warning, error

from ..landing_ai_base import build_client, first_use_failure


class Parser:
    """Wraps the ADE ``parse`` API: document bytes -> (Markdown text, tables)."""

    def __init__(self, provider: str, bag: Dict[str, Any], credential: Any, http_client: Any):
        """
        Build the parser on the control's connection at the egress proxy.

        ``model`` is a per-call parameter: ``parse()`` takes it from the caller.
        The key and the region are the connection's, so the config holds neither.

        Args:
            provider: The node's logical type.
            bag: The endpoint bag.
            credential: The node's connection at the proxy (``self.server.credential()``).
            http_client: The control's httpx client carrying the proxy's hooks
                (``ai.egress.sdk.sdk_http_client``), shared by every parse's client.
        """
        self.bag = bag

        # The connection's URL at the proxy and the client the SDK sends through; no key is in either
        self._credential = credential
        self._http_client = http_client

        debug('Landing.ai Parse: initialized on its connection')

    def parse(self, file_data: bytes, model: str, file_name: Optional[str] = None) -> Tuple[str, List[str]]:
        """Parse ``file_data`` with ADE -> (markdown, tables).

        Returns ("", []) when the document is empty; a parse failure is logged
        and re-raised. ADE infers the type from ``file_name``; a name is sniffed
        from the bytes when absent.

        Args:
            file_data: The document's bytes.
            model: This call's ADE parse model.
            file_name: The document's name, when the object carries one.

        Returns:
            The Markdown text and the Markdown of every table chunk.

        Raises:
            ValueError: The egress proxy refused the call, or ADE refused the
                connection's key, could not be reached, or answered with any
                other HTTP error (one sentence naming the connection as the place
                to fix it, or the status; the SDK's error is its cause).
            Exception: Any other failure, as the SDK raised it.
        """
        if not file_data:
            debug('Landing.ai Parse: empty document data; nothing to parse')
            return '', []

        # ADE infers the type from the filename; sniff one when absent.
        if not file_name:
            file_name = guess_filename(file_data, 'pdf')

        try:
            # A fresh ADE client per parse (safe concurrency); every one sends through the one httpx client
            client = build_client(self._credential, self._http_client)
            debug(f'Landing.ai Parse: calling client.parse() ({len(file_data)} bytes, name={file_name})')
            response = client.parse(document=(file_name, file_data), model=model)
            return self._map_response(response)
        except Exception as e:  # noqa: BLE001 — log, then re-raise so the failure isn't silently empty
            # The proxy's refusal and every ADE answer and connection failure is said
            # in one sentence naming the connection or the status; the error log line
            # names only the classification, the SDK's own text goes to the debug log
            # sanitized (its type named) and stays on the raised error's cause
            failure = first_use_failure('Landing.ai Parse', e)
            error(f'Landing.ai Parse: error parsing document ({failure[0] if failure else type(e).__name__})')
            debug(f'Landing.ai Parse: error parsing document ({type(e).__name__}): {sanitize_provider_message(str(e))}')
            debug(f'Landing.ai Parse: traceback (frames only): {"".join(traceback.format_tb(e.__traceback__))}')
            if failure is not None:
                raise ValueError(failure[1]) from e
            raise

    def _map_response(self, response: Any) -> Tuple[str, List[str]]:
        """Map an ADE ParseResponse to (markdown, [table blocks])."""
        text = getattr(response, 'markdown', '') or ''

        tables: List[str] = []
        for chunk in getattr(response, 'chunks', None) or []:
            chunk_type = (getattr(chunk, 'type', '') or '').lower()
            chunk_md = getattr(chunk, 'markdown', '') or ''
            if chunk_type == 'table' and chunk_md.strip():
                tables.append(chunk_md)

        metadata = getattr(response, 'metadata', None)
        if metadata is not None:
            credit_usage = getattr(metadata, 'credit_usage', None)
            if credit_usage is not None:
                debug(f'Landing.ai Parse: credit usage {credit_usage}')
            failed_pages = getattr(metadata, 'failed_pages', None)
            if failed_pages:
                warning(f'Landing.ai Parse: some pages failed to parse: {failed_pages}')

        debug(f'Landing.ai Parse: extracted {len(text)} chars of text, {len(tables)} table(s)')
        return text, tables
