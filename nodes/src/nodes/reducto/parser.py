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

from typing import Any, Dict, Mapping, Optional, List

import httpx
from rocketlib import debug

from ai.egress.client import PLACEHOLDER_KEY, proxy_refusal

#: Each request's timeout: reductoai 0.27's own default (DEFAULT_TIMEOUT), one hour with five seconds to connect.
REQUEST_TIMEOUT = httpx.Timeout(timeout=3600, connect=5.0)


def failure_reason(error: BaseException) -> str:
    """
    Why a parse failed, in words a person reads: the egress proxy's own reason, Reducto's status, or the failure's kind.

    Never the error's own text: an SDK error can quote the request it was
    sent with (the proxy's address among it), and a person can act on none of that.

    Args:
        error: What the SDK (or the upload) raised. The SDK's errors carry
            ``response`` and ``status_code`` (``reducto.APIStatusError``);
            its timeouts and connection errors are named by their class.

    Returns:
        A short phrase.
    """
    response = getattr(error, 'response', None)
    refused = proxy_refusal(response)
    if refused:
        return f'the egress proxy refused it: {refused}'
    status = getattr(error, 'status_code', None) or getattr(response, 'status_code', None)
    if isinstance(status, int):
        return f'Reducto answered HTTP {status}'
    name = type(error).__name__
    if 'Timeout' in name:
        return 'Reducto did not answer in time'
    if 'Connection' in name:
        return 'Reducto could not be reached'
    return name


class Parser:
    """Parser class for Reducto document processing.

    This class handles the core interaction with Reducto's API endpoints for:
    - Document uploading
    - OCR and text extraction
    - Table detection and parsing
    """

    def __init__(self, provider: str, bag: Dict[str, Any], credential: Any, http_client: Any):
        """Initialize the Reducto parser on the control's connection at the egress proxy.

        The mode and its options are each call's: ``parse`` takes the call's
        settings, so one parser (one connection) serves every call.

        Args:
            provider: The provider identifier
            bag: Shared resource bag from the endpoint
            credential: The node's connection at the proxy (``self.server.credential()``)
            http_client: The control's httpx client carrying the proxy's hooks
                (``ai.egress.sdk.sdk_http_client``), shared by every parse's client
        """
        # Store the bag explicitly
        self.bag = bag

        # The connection's URL at the proxy and the client the SDK sends through; no key is in either
        self._credential = credential
        self._http_client = http_client

        debug('Reducto Parser initialized on its connection')

    def _client(self) -> Any:
        """A Reducto client on the connection: its proxy URL, a placeholder key, the proxy's httpx client.

        The explicit base URL beats REDUCTO_BASE_URL in the engine's environment
        (reducto/_client.py), and the explicit key beats REDUCTO_API_KEY and the
        REDUCTO_IDENTITY_* variables. The timeout is the SDK's own default, one
        hour with five seconds to connect (reducto/_constants.py DEFAULT_TIMEOUT),
        passed explicitly; the SDK sends it with each request
        (_base_client.py _build_request: timeout=self.timeout).
        """
        from reducto import Reducto

        return Reducto(
            api_key=PLACEHOLDER_KEY,
            base_url=self._credential.url,
            timeout=REQUEST_TIMEOUT,
            http_client=self._http_client,
        )

    def read(self, file_data: bytes, settings: Mapping) -> str:
        """Read and parse document data using Reducto.

        The reader hook the node calls.

        Args:
            file_data: Document data in bytes
            settings: The call's settings (parse_mode and the mode's options)

        Returns:
            str: Parsed text content
        """
        debug(f'Reducto read method called with file size: {len(file_data)} bytes')
        text, _tables = self.parse(file_data, settings)
        return text

    def parse(self, file_data: bytes, settings: Mapping, file_name: Optional[str] = None) -> tuple[str, List[str]]:
        """Parse document data using Reducto API.

        Args:
            file_data: Document data in bytes
            settings: The call's settings: parse_mode (False = Simple, True = Advanced)
                and the mode's switches or option dictionaries
            file_name: Optional file name for better parsing

        Returns:
            Tuple containing (text, tables)
        """
        debug(f'Reducto Parser: parse() called with file_size={len(file_data)} bytes, file_name={file_name}')
        try:
            # Create a new Reducto client per parse to enable safe concurrency (all share one httpx client)
            reducto = self._client()
            upload = reducto.upload(file=(file_name, file_data))
            debug(f'Reducto Parser: Upload successful, upload object: {type(upload)}')

            # The node sends 'input' and 'enhance' only (reductoai 0.27's parse.run takes both as keywords).
            # All advanced behavior must be expressed via the 'enhance' dictionary.
            enhance_options = {}

            if settings.get('parse_mode'):
                debug('Reducto Parser: Using Advanced mode configuration')
                import ast

                # In Advanced mode, user provides raw Python dictionaries which we
                # merge directly into the enhance_options bag.
                if settings.get('options'):
                    user_options = ast.literal_eval(settings.get('options'))
                    if isinstance(user_options, dict):
                        enhance_options.update(user_options)

                if settings.get('advanced_options'):
                    user_advanced_options = ast.literal_eval(settings.get('advanced_options'))
                    if isinstance(user_advanced_options, dict):
                        enhance_options.update(user_advanced_options)

                if settings.get('experimental_options'):
                    user_experimental_options = ast.literal_eval(settings.get('experimental_options'))
                    if isinstance(user_experimental_options, dict):
                        enhance_options.update(user_experimental_options)

            else:
                debug('Reducto Parser: Using Simple mode configuration')

                # 1. OCR settings
                if settings.get('Contains_Handwritten_Text'):
                    enhance_options['ocr_mode'] = 'agentic'
                    debug('Reducto Parser: Enabled agentic OCR mode for handwritten text')

                if settings.get('Contains_Non_English_Text'):
                    enhance_options['ocr_system'] = 'multilingual'
                    debug('Reducto Parser: Enabled multilingual OCR system')

                # 2. AI Figure/Image summarization
                summarize_text = bool(settings.get('Summarize_Text'))
                enhance_options['summarize_figures'] = summarize_text
                # SDK 0.13.0 doesn't support table summaries effectively, disable it
                enhance_options['summarize_tables'] = False

                if summarize_text:
                    debug('Reducto Parser: Enabled AI figure/image summarization')

            # What we decided, for extract_content() (this call's, never shared state)
            summarize_figures = bool(enhance_options.get('summarize_figures', False))

            # Build the API call parameters
            debug('Reducto Parser: Calling reducto.parse.run()...')

            # Get file_id from upload object
            file_id = getattr(upload, 'file_id', upload) if hasattr(upload, 'file_id') else upload

            # Build parse_kwargs with only 'input' and 'enhance' (if enabled)
            parse_kwargs = {
                'input': file_id,
            }

            # Add enhance parameter if we have any options
            if enhance_options:
                parse_kwargs['enhance'] = enhance_options
                debug(f'Reducto Parser: Including enhance parameter: {enhance_options}')

            debug(
                f'Reducto Parser: API call parameters: input={file_id}, enhance={enhance_options if enhance_options else "None"}'
            )

            try:
                parse_result = reducto.parse.run(**parse_kwargs)
                debug('Reducto Parser: parse.run() completed successfully!')
            except Exception as e:
                debug(f'Reducto Parser: Error calling parse.run(): {e}')
                import traceback

                debug(f'Reducto Parser: Exception traceback: {traceback.format_exc()}')
                raise

            debug('Reducto Parser: Extracting content from API response...')
            text_content, table_content = self.extract_content(parse_result, summarize_figures)
            debug(
                f'Reducto Parser: extract_content() completed. Text length: {len(text_content)}, Tables: {len(table_content)}'
            )
            return text_content, table_content

        except Exception as e:
            # Never swallowed (R344): an empty parse used to hide a refusal, a
            # timeout or a wrong key as a document with no text. The object
            # fails, naming why (IInstance marks its completion code with it)
            debug(f'Reducto Parser: the parse failed ({type(e).__name__})')
            raise RuntimeError(f'Reducto could not parse {file_name or "the document"}: {failure_reason(e)}') from None

    def extract_content(self, parse_response: Any, summarize_figures: bool = False) -> tuple[str, List[str]]:
        """Extract text and table content from parse result.

        Args:
            parse_response: ParseResponse object from Reducto API
            summarize_figures: The call asked for figure summaries, which are labelled as such

        Returns:
            Tuple containing:
            - str: Full markdown text including all content
            - List[str]: List of just the table blocks
        """
        debug('Extracting content from parse result')

        try:
            if hasattr(parse_response, 'result'):
                result = parse_response.result

                if hasattr(result, 'chunks'):
                    chunks = result.chunks
                    debug(f'Reducto Parser: Processing {len(chunks) if chunks else 0} chunk(s)')

                    text_parts = []  # For full text content (including summaries)
                    tables = []  # For just tables

                    for i, chunk in enumerate(chunks):
                        if hasattr(chunk, 'blocks') and chunk.blocks:
                            # Log block types for this chunk (useful for debugging)
                            block_types_in_chunk = [
                                getattr(b, 'type', 'unknown') for b in chunk.blocks if hasattr(b, 'type')
                            ]
                            debug(f'Reducto Parser: Chunk {i} block types: {block_types_in_chunk}')
                            block_texts = []

                            for j, block in enumerate(chunk.blocks):
                                # Require both type and content to be present
                                if not hasattr(block, 'type') or not hasattr(block, 'content'):
                                    continue

                                block_type_raw = getattr(block, 'type', None)
                                block_type = (block_type_raw or '').lower() if block_type_raw else ''
                                content = (getattr(block, 'content', '') or '').strip()

                                if not content:
                                    continue

                                # Handle different block types with appropriate spacing
                                if block_type == 'table':
                                    # Tables are both collected separately and included in the text stream
                                    tables.append(content)
                                    block_texts.append(f'\n{content}\n')
                                # Figure / image summaries provided by Reducto's AI
                                elif block_type == 'figure' or block_type_raw == 'Figure':
                                    if summarize_figures:
                                        block_texts.append(f'\n[DIAGRAM/IMAGE SUMMARY]: {content}\n')
                                    else:
                                        block_texts.append(f'{content}\n')
                                elif block_type == 'title':
                                    block_texts.append(f'# {content}\n')
                                elif block_type == 'section_header':
                                    block_texts.append(f'\n## {content}\n')
                                elif block_type == 'list_item':
                                    block_texts.append(f'- {content}')
                                else:
                                    block_texts.append(f'{content}\n')

                            if block_texts:
                                # Join blocks with appropriate spacing
                                text = ''.join(block_texts).strip()
                                text_parts.append(text)

                    # Combine chunks with clear separation
                    if text_parts:
                        combined = '\n\n'.join(text_parts)
                        # Clean up any excessive newlines
                        import re

                        combined = re.sub(r'\n{3,}', '\n\n', combined)
                        debug(f'Combined text: {combined}')
                    else:
                        combined = ''
                        debug('No text content found')

                    for i, table in enumerate(tables, 1):
                        debug(f'\n--- Table {i} ---\n{table}')

                    debug(f'Reducto Parser: Extracted {len(combined)} chars of text, {len(tables)} table(s)')
                    return combined, tables
                else:
                    debug('No chunks attribute found in result')
            else:
                debug('No result attribute found')
        except Exception as e:
            debug(f'Error extracting content: {str(e)}')
            import traceback

            debug(f'Full traceback: {traceback.format_exc()}')

        return '', []
