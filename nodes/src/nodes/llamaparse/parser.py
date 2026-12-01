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

import os
from depends import depends  # type: ignore

# Load the requirements
requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

import copy
import json
from typing import Any, Dict, Mapping, Optional
from ai.web.metrics import metrics
from rocketlib import debug

#: A file larger than this many MiB is parsed with the longer timeouts below, for its own request only.
LARGE_FILE_MB = 50

#: The least job and poll timeout, in seconds, a large file's request runs with.
LARGE_FILE_TIMEOUT_SECONDS = 600


def llama_parse_args(settings: Mapping[str, Any], api_key: str) -> Dict[str, Any]:
    """
    The ``LlamaParse`` constructor arguments for one call's parse configuration.

    Args:
        settings: The call's resolved settings; the mode selector decides which leaves are present.
        api_key: The control's account key.

    Returns:
        The keyword arguments, the key included.

    Raises:
        RuntimeError: The advanced block is not a JSON object. The validator reports
            it at save time; here it stops the call so no tokens are spent on an
            unintended configuration.
    """
    parser_args: Dict[str, Any] = {'verbose': False, 'api_key': api_key}
    if settings.get('configMode') == 'advanced':
        # The raw JSON block is merged into the constructor arguments
        try:
            advanced_config = json.loads((settings.get('advanced_config') or '').strip() or '{}')
        except json.JSONDecodeError as e:
            raise RuntimeError(f'LlamaParse: advanced configuration is not valid JSON: {e}') from e
        if not isinstance(advanced_config, dict):
            raise RuntimeError('LlamaParse: advanced configuration must be a JSON object')
        for key, value in advanced_config.items():
            if key != 'api_key':  # Don't override API key handling
                parser_args[key] = value
        return parser_args

    # Each parse mode branch declares only the leaves it sends, so a leaf is
    # read inside the branch that declares it
    parse_mode = settings.get('parse_mode')
    if parse_mode == 'cost_effective':
        parser_args['parse_mode'] = 'parse_page_with_llm'
    elif parse_mode in ('agentic', 'agentic_plus'):
        parser_args['parse_mode'] = 'parse_page_with_agent'
        parser_args['vendor_multimodal_model_name'] = settings.get('lvm_model')
    elif parse_mode == 'parse_page_with_lvm':
        # Legacy LVM mode with special parameters
        parser_args['parse_mode'] = parse_mode
        parser_args['vendor_multimodal_model_name'] = settings.get('lvm_model')
        system_prompt_append = (settings.get('system_prompt_append') or '').strip()
        if system_prompt_append:
            parser_args['system_prompt_append'] = system_prompt_append
        parser_args['page_error_tolerance'] = 0.05

    if settings.get('spreadsheet_extract_sub_tables'):
        parser_args['spreadsheet_extract_sub_tables'] = True
    return parser_args


def request_client(client: Any, overrides: Dict[str, Any]) -> Any:
    """
    The LlamaParse client one request runs with: the cached client, or a copy carrying the request's own values.

    The IGlobal's cached client serves every later call with the same parse
    configuration, and the IGlobal every caller with the same resolved
    configuration, so a value only one request needs (longer timeouts for its
    large file, no page limit for its retry) goes on a copy, never on it.

    Args:
        client: The client the request would otherwise run with.
        overrides: Attribute name to the value this request needs; empty for none.

    Returns:
        ``client`` itself when there is nothing to change, else a shallow copy with ``overrides`` set.
    """
    # Step 1: a request that changes nothing runs on the client as it is
    if not overrides:
        return client

    # Step 2: LlamaParse is a pydantic model: its own copy has a field dict of
    # its own with the request's values in it, and the cached client's fields
    # are left as they were. (A plain copy.copy of a pydantic v1 model would
    # share that dict, so setting a field on it would change the cached client.)
    model_copy = getattr(client, 'model_copy', None)
    if callable(model_copy):
        return model_copy(update=dict(overrides))

    # Step 3: any other client: a shallow copy shares its configuration and
    # connection objects but gets attributes of its own, so setting them
    # changes this request alone
    copied = copy.copy(client)
    for name, value in overrides.items():
        setattr(copied, name, value)
    return copied


def large_file_timeouts(client: Any) -> Dict[str, Any]:
    """
    The timeouts a large file's request raises: each one the client has, to at least ``LARGE_FILE_TIMEOUT_SECONDS``.

    Args:
        client: The client the request would otherwise run with.

    Returns:
        Attribute name to the raised value, for ``job_timeout_in_seconds`` and ``max_timeout`` where present.
    """
    # Only the timeouts this client version defines are raised, and one already longer is kept
    return {
        name: max(LARGE_FILE_TIMEOUT_SECONDS, getattr(client, name))
        for name in ('job_timeout_in_seconds', 'max_timeout')
        if hasattr(client, name)
    }


class Parser:
    # Configuration variables
    _parse_mode: Optional[str] = None
    _lvm_model: Optional[str] = None
    _system_prompt_append: Optional[str] = None
    _spreadsheet_extract_sub_tables: bool = False

    # Instance variables
    _llama_parse: Any
    _process: Any

    def __init__(self, provider: str, connConfig: Dict[str, Any], llama_parse: Any, process: Any):
        """
        Initialize the LlamaParse parser with the given provider, connection configuration, and client.

        Args:
            provider (str): The node's provider word, for the debug trail.
            connConfig (Dict[str, Any]): The settings of the calls this parser serves (its client's configuration).
            llama_parse (Any): The ``LlamaParse`` client the IGlobal built for that configuration.
            process (Any): The IGlobal's ``self.process``, which starts the isolated parse thread and its event loop.
        """
        # The control's client, owned and dropped by the IGlobal
        self._llama_parse = llama_parse

        # The IGlobal's process API: each parse's thread and event loop are charged to its request
        self._process = process

        # The config carries the API key: log the provider and the chosen
        # options below, never the raw config
        debug(f'LlamaParse Parser: Provider: {provider}')

        # The resolved node configuration; the simple-mode leaves are absent in advanced mode
        config = connConfig
        self._parse_mode = config.get('parse_mode')
        self._lvm_model = config.get('lvm_model')
        self._system_prompt_append = (config.get('system_prompt_append') or '').strip() or None
        self._spreadsheet_extract_sub_tables = bool(config.get('spreadsheet_extract_sub_tables'))

        debug('LlamaParse Parser initialized with:')
        debug(f'    parse_mode:                     {self._parse_mode}')
        debug(f'    lvm_model:                      {self._lvm_model}')
        debug(f'    system_prompt_append:           {self._system_prompt_append}')
        debug(f'    spreadsheet_extract_sub_tables: {self._spreadsheet_extract_sub_tables}')

    def read(self, file) -> str:
        """
        Read and parse document data using LlamaParse.

        The reader hook the node calls.

        Args:
            file: Document data in bytes

        Returns:
            str: Parsed text content
        """
        debug(f'LlamaParse read method called with file size: {len(file)} bytes')
        result = self.parse(file)
        if isinstance(result, dict):
            return result.get('text', '')
        return result

    def parse(self, file_data: bytes, file_name: Optional[str] = None) -> dict[str, Any]:
        """
        Parse document data using LlamaParse.

        Args:
            file_data: Document data in bytes
            file_name: Optional file name for better parsing

        Returns:
            str: Parsed text content
        """
        debug(f'Starting LlamaParse parsing for file: {file_name or "unknown"}')

        # Validate file_data
        if file_data is None:
            debug('Error: file_data is None, cannot proceed with parsing')
            return {
                'text': '',
                'structured_data': [],
                'page_count': 0,
                'project_id': None,
                'file_id': None,
                'parsing_metadata': {},
            }

        debug(f'File size: {len(file_data)} bytes')

        try:
            # Use the global LlamaParse instance from IGlobal
            debug('Using global LlamaParse instance...')

            # The control's LlamaParse client, handed over by the IGlobal
            parser = self._llama_parse
            debug('Using existing global LlamaParse instance')

            # Parse the document directly from bytes
            debug('Calling LlamaParse to parse document from bytes...')
            try:
                # Pass file_data (bytes) directly to LlamaParse
                # Include file_name in extra_info for proper file type detection
                # LlamaParse requires file_name when processing bytes
                if not file_name:
                    # Try to determine file type from bytes and provide a default name
                    file_name = self._detect_file_type_from_bytes(file_data)
                    debug(f'No file_name provided, using detected type: {file_name}')

                extra_info = {'file_name': file_name}

                # Use safe load data with proper async handling
                # LlamaParse uses asyncio internally and can cause "Event loop is closed" errors
                # when called from main thread - _safe_load_data isolates it in its own thread
                debug(f'Using safe_load_data for file_data: {len(file_data)} bytes, extra_info: {extra_info}')
                parsed_document = self._safe_load_data(parser, file_data, extra_info)

                # A worker that timed out or answered nothing returns its own empty
                # result, its error in parsing_metadata: that is this parse's result
                if isinstance(parsed_document, dict):
                    return parsed_document
                debug('LlamaParse load_data completed successfully')
            except Exception as e:
                debug(f'LlamaParse load_data error: {str(e)}')
                # Try to get more info about the error
                if hasattr(e, 'response'):
                    debug(f'Error response: {e.response}')
                raise

            # Check if parser has any project-related attributes
            debug(f'Parser attributes: {[attr for attr in dir(parser) if not attr.startswith("_")]}')
            if hasattr(parser, 'project_id'):
                debug(f'Parser project_id: {parser.project_id}')
            if hasattr(parser, 'file_id'):
                debug(f'Parser file_id: {parser.file_id}')
            debug(f'LlamaParse returned {len(parsed_document) if parsed_document else 0} document(s)')

            # Debug the parsed document structure
            if parsed_document:
                debug(f'First document type: {type(parsed_document[0])}')
                debug(f'First document attributes: {dir(parsed_document[0])}')
                if hasattr(parsed_document[0], 'metadata'):
                    debug(f'First document metadata: {parsed_document[0].metadata}')
                if hasattr(parsed_document[0], 'text'):
                    debug(f'First document text length: {len(parsed_document[0].text)}')

            # Extract text content and structured data
            text_content = ''
            structured_data = []
            page_count = 0
            project_id = None
            file_id = None
            parsing_metadata = {}

            if parsed_document and len(parsed_document) > 0:
                # monitorStatus(f'parsed_document: {parsed_document}')
                for doc in parsed_document:
                    # monitorStatus(f'doc: {doc}')
                    text_content += doc.text

                    # Extract structured data if available
                    if hasattr(doc, 'metadata') and doc.metadata:
                        debug(f'Document metadata keys: {list(doc.metadata.keys())}')
                        debug(f'Full document metadata: {doc.metadata}')

                        # Check if there's structured data in metadata
                        if 'structured_data' in doc.metadata:
                            structured_data.extend(doc.metadata['structured_data'])
                        elif 'items' in doc.metadata:
                            structured_data.extend(doc.metadata['items'])

                        # Try to get page count from metadata
                        if 'page_number' in doc.metadata:
                            page_count = max(page_count, doc.metadata['page_number'])
                        elif 'pages' in doc.metadata:
                            page_count = doc.metadata['pages']

                        # Track page count with metrics if we found it
                        if page_count > 0:
                            try:
                                metrics.event(
                                    {
                                        'llamaparse_pages': int(page_count),
                                        'llamaparse_mode': self._parse_mode,
                                        'llamaparse_model': self._lvm_model,
                                    }
                                )
                            except Exception as e:
                                debug(f'Could not record metrics from metadata: \n \n {str(e)}')

                            debug(
                                f'counter llamaparse pages: {page_count}, mode: {self._parse_mode}, model: {self._lvm_model}'
                            )

                        # Extract project and file IDs
                        if 'project_id' in doc.metadata:
                            project_id = doc.metadata['project_id']
                            debug(f'Found project_id: {project_id}')

                        if 'file_id' in doc.metadata:
                            file_id = doc.metadata['file_id']
                            debug(f'Found file_id: {file_id}')

                        # Store all metadata for potential use
                        parsing_metadata.update(doc.metadata)
                    else:
                        debug('No metadata found on document')

                # If we couldn't determine page count from metadata, estimate from document count
                if page_count == 0:
                    page_count = len(parsed_document)
                    debug(f'Estimated page count from document count: {page_count}')
                    # Track estimated page count with metrics
                    if page_count > 0:
                        try:
                            metrics.event(
                                {
                                    'llamaparse_pages': int(page_count),
                                    'llamaparse_mode': self._parse_mode,
                                    'llamaparse_model': self._lvm_model,
                                }
                            )
                        except Exception as e:
                            debug(f'Could not record metrics from parsing output: \n \n {str(e)}')

                        debug(
                            f'counter llamaparse pages: {page_count}, mode: {self._parse_mode}, model: {self._lvm_model}'
                        )

                # text_content = parsed_document[0].text
                debug(f'Extracted text length: {len(text_content)} characters')
                debug(f'Text preview: {text_content[:200]}{"..." if len(text_content) > 200 else ""}')
                debug(f'Extracted {len(structured_data)} structured items')
                debug(f'Parsed {page_count} pages')
                if project_id:
                    debug(f'Project ID: {project_id}')
                if file_id:
                    debug(f'File ID: {file_id}')

                debug(f'parsing_metadata: {parsing_metadata}, structured_data: {structured_data}')

                # Preserve financial scale headers. A caption like "(in millions)"
                # sets the magnitude of every figure in the table below it; if a
                # downstream chunker or LLM step separates the two, the figures
                # read as raw units and are silently 1e3/1e6/1e9 off. Weld a
                # normalized marker to each table and flag numeric tables that
                # have no scale in scope. Never let this break parsing: on any
                # failure, fall back to the untouched text_content.
                detected_scales: list = []
                scale_warnings: list = []
                try:
                    from .scale import annotate_scale, detect_scale_declarations

                    declarations = detect_scale_declarations(text_content)
                    text_content, scale_warnings = annotate_scale(text_content, declarations)
                    detected_scales = [
                        {
                            'phrase': d.phrase,
                            'unit': d.unit,
                            'factor': d.factor,
                            'currency': d.currency,
                        }
                        for d in declarations
                    ]
                    debug(
                        f'Scale headers: {len(detected_scales)} declaration(s), '
                        f'{len(scale_warnings)} table annotation(s)'
                    )
                except Exception as e:
                    debug(f'Scale-header annotation skipped: {str(e)}')

                parsing_metadata['detected_scales'] = detected_scales
                parsing_metadata['scale_warnings'] = scale_warnings

                # Return text, structured data, page count, and metadata
                return {
                    'text': text_content,
                    'structured_data': structured_data,
                    'page_count': page_count,
                    'project_id': project_id,
                    'file_id': file_id,
                    'parsing_metadata': parsing_metadata,
                }
            else:
                debug('No text content extracted from document')
                return {
                    'text': '',
                    'structured_data': [],
                    'page_count': 0,
                    'project_id': None,
                    'file_id': None,
                    'parsing_metadata': {},
                }

        except ImportError as e:
            debug(f'Import error: {str(e)}')
            debug('Please install llama-parse: pip install llama-parse==0.3.4')
            return {
                'text': '',
                'structured_data': [],
                'page_count': 0,
                'project_id': None,
                'file_id': None,
                'parsing_metadata': {},
            }
        except Exception as e:
            debug(f'Error parsing document with LlamaParse: {str(e)}')
            return {
                'text': '',
                'structured_data': [],
                'page_count': 0,
                'project_id': None,
                'file_id': None,
                'parsing_metadata': {},
            }

    def _safe_load_data(self, parser, file_data: bytes, extra_info: dict):
        """

        Safely call LlamaParse load_data with proper event loop management.

        Uses a completely isolated thread to avoid event loop conflicts.

        Args:
            parser: LlamaParse parser instance
            file_data: File data in bytes
            extra_info: Extra info dict with file_name.

        Returns:
            Parsed document result.
        """
        # The isolation's tools: its own event loop and the queues it answers on
        import asyncio
        import queue

        debug(f'Starting safe load_data for file size: {len(file_data)} bytes')

        # Use a completely isolated thread to run LlamaParse
        # This prevents any event loop conflicts
        result_queue = queue.Queue()
        error_queue = queue.Queue()

        def isolated_llamaparse_call():
            """
            Run LlamaParse in complete isolation.
            """
            try:
                debug('Running LlamaParse in isolated thread')

                # Create a completely new event loop in this thread
                # This ensures no conflicts with existing loops
                loop = self._process.new_event_loop()
                asyncio.set_event_loop(loop)

                try:
                    # Debug parser configuration
                    debug(
                        f'Parser configuration: parse_mode={getattr(parser, "parse_mode", "default")}, max_pages={getattr(parser, "max_pages", "unlimited")}'
                    )
                    debug(f'File data type: {type(file_data)}, size: {len(file_data)} bytes')
                    debug(f'Extra info: {extra_info}')

                    # This request's client: the cached one, or for a large file a copy
                    # with timeouts of at least 10 minutes. The cached client is shared
                    # by every later call (and every caller of the IGlobal), so a value
                    # this file needs must never be set on it
                    client = parser
                    file_size_mb = len(file_data) / (1024 * 1024)
                    if file_size_mb > LARGE_FILE_MB:
                        debug(f'Large file detected ({file_size_mb:.1f}MB), raising the timeouts for this request')
                        client = request_client(client, large_file_timeouts(client))

                    # Run the LlamaParse call
                    result = client.load_data(file_data, extra_info=extra_info)
                    debug(
                        f'LlamaParse returned: {type(result)}, length: {len(result) if hasattr(result, "__len__") else "N/A"}'
                    )

                    if hasattr(result, '__len__') and len(result) == 0:
                        debug('Warning: LlamaParse returned empty result - trying alternative approach')
                        # Try with different configuration
                        try:
                            debug('Attempting alternative parsing with different settings')
                            # Retry without the page limit, on this request's client only:
                            # one empty result must not lift the limit for later calls
                            if hasattr(client, 'max_pages') and client.max_pages is not None:
                                debug(f'Removing max_pages limit (was {client.max_pages}) for this request')
                                client = request_client(client, {'max_pages': None})

                            # Try parsing again
                            result = client.load_data(file_data, extra_info=extra_info)
                            debug(
                                f'Alternative parsing returned: {type(result)}, length: {len(result) if hasattr(result, "__len__") else "N/A"}'
                            )
                        except Exception as alt_e:
                            debug(f'Alternative parsing also failed: {str(alt_e)}')

                    result_queue.put(result)
                    debug('LlamaParse completed successfully in isolated thread')
                except RuntimeError as e:
                    if 'Event loop is closed' in str(e):
                        debug(f'Event loop closed error in isolated thread: {str(e)}')
                        debug('This error is expected and can be ignored if processing succeeded')
                        # Don't put this specific error in the error queue
                        # Check if we can still get a result
                        try:
                            # Try to get result again in case it was produced despite the error
                            if not result_queue.empty():
                                debug('Result available despite event loop error')
                            else:
                                debug('No result available, will handle in main thread')
                        except Exception as e:
                            pass
                    else:
                        # Re-raise other RuntimeErrors
                        raise
                finally:
                    # Clean up the event loop
                    loop.close()
                    debug('Cleaned up isolated event loop')

            except Exception as e:
                error_queue.put(e)
                debug(f'Error in isolated LlamaParse call: {str(e)}')

        # Run in a separate thread with timeout
        thread = self._process.thread(isolated_llamaparse_call, daemon=True)

        # Calculate timeout based on file size
        file_size_mb = len(file_data) / (1024 * 1024)
        if file_size_mb > 500:  # Very large files (>500MB)
            timeout_seconds = 900  # 15 minutes
        elif file_size_mb > 100:  # Medium-large files (>100MB)
            timeout_seconds = 600  # 10 minutes
        else:
            timeout_seconds = 300  # 5 minutes for smaller files

        debug(f'Starting thread with timeout: {timeout_seconds} seconds for {file_size_mb:.1f}MB file')

        # Wait for completion with timeout
        thread.join(timeout=timeout_seconds)

        if thread.is_alive():
            debug(f'LlamaParse call timed out after {timeout_seconds} seconds for {file_size_mb:.1f}MB file')
            debug('Thread is still alive - this may indicate LlamaParse is stuck or processing very slowly')

            # Note: We can't force-kill the thread safely in Python, but we can log the issue
            # The daemon=True ensures the thread won't prevent program exit
            debug('Thread marked as daemon - will not prevent program exit')

            return {
                'text': '',
                'structured_data': [],
                'page_count': 0,
                'project_id': None,
                'file_id': None,
                'parsing_metadata': {
                    'error': f'Processing timeout after {timeout_seconds} seconds for {file_size_mb:.1f}MB file'
                },
            }

        # Check for errors first
        if not error_queue.empty():
            error = error_queue.get()
            debug(f'LlamaParse error in isolated thread: {str(error)}')
            raise error

        # Get the result
        if not result_queue.empty():
            result = result_queue.get()
            debug('Successfully retrieved result from isolated thread')
            return result
        else:
            debug('No result available from isolated thread')
            return {
                'text': '',
                'structured_data': [],
                'page_count': 0,
                'project_id': None,
                'file_id': None,
                'parsing_metadata': {'error': 'No result from isolated processing'},
            }

    def _detect_file_type_from_bytes(self, file_data: bytes) -> str:
        """
        Detect file type from bytes and return an appropriate filename.

        Args:
            file_data: File data in bytes

        Returns:
            str: Filename with appropriate extension
        """
        if not file_data:
            return 'unknown.pdf'

        # Check file signatures (magic numbers)
        if file_data.startswith(b'%PDF'):
            return 'document.pdf'
        elif file_data.startswith(b'\x50\x4b\x03\x04'):  # ZIP signature (DOCX, XLSX, etc.)
            return 'document.docx'
        elif file_data.startswith(b'\xd0\xcf\x11\xe0'):  # OLE signature (DOC, XLS, etc.)
            return 'document.doc'
        elif file_data.startswith(b'\xff\xd8\xff'):  # JPEG signature
            return 'image.jpg'
        elif file_data.startswith(b'\x89PNG\r\n\x1a\n'):  # PNG signature
            return 'image.png'
        elif file_data.startswith(b'GIF87a') or file_data.startswith(b'GIF89a'):  # GIF signature
            return 'image.gif'
        elif file_data.startswith(b'RIFF') and b'WEBP' in file_data[:12]:  # WebP signature
            return 'image.webp'
        elif file_data.startswith(b'<html') or file_data.startswith(b'<!DOCTYPE html'):
            return 'document.html'
        elif file_data.startswith(b'<?xml'):
            return 'document.xml'
        else:
            # Default to PDF if we can't determine the type
            debug('Could not determine file type from bytes, defaulting to PDF')
            return 'document.pdf'
