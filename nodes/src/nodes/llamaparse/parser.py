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

import asyncio
import copy
import threading
from typing import Any, Dict, List, Mapping, Optional
import httpx
from ai.common.egress_chat import sanitize_provider_message
from ai.web.metrics import metrics
from rocketlib import debug

from .options import option_problems, parse_advanced_block

#: A file larger than this many MiB is parsed with the longer timeouts below, for its own request only.
LARGE_FILE_MB = 50

#: The least job and poll timeout, in seconds, a large file's request runs with.
LARGE_FILE_TIMEOUT_SECONDS = 600

#: How long the node waits for the parse of a file of ``LARGE_FILE_MB`` or less, in seconds; a larger file
#: waits longer (:func:`parse_wait_seconds`). The SDK's own wait for the job is held to the node's.
PARSE_WAIT_SECONDS = 300

#: How long, in seconds, the node waits for a parse it stopped waiting for to end once it is told to stop.
STOP_GRACE_SECONDS = 10

#: What a parse fails with when LlamaParse refused the connection's key. Fixed: the node has no key of
#: its own, so the fix is the connection's, and the provider's own words stay in the log.
KEY_REFUSED = 'LlamaParse: LlamaParse refused the key: check the connection chosen for this node in Agent Connections'

#: Connect, read (idle), write and pool-wait limits of each request's httpx client, in seconds.
REQUEST_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=300.0, pool=30.0)

#: LlamaParse's API base in each region a ``llamaparse`` connection picks (its ``region`` field; the first is the
#: default), used when the connection names no custom endpoint.
REGIONS = {
    'na': 'https://api.cloud.llamaindex.ai',
    'eu': 'https://api.cloud.eu.llamaindex.ai',
}


def api_base(fields: Mapping[str, Any]) -> str:
    """
    LlamaParse's API base for a connection: its custom endpoint, else its region's.

    Args:
        fields: The connection's fields (``customEndpoint``, ``region``).

    Returns:
        The API base.

    Raises:
        ValueError: The region is not one LlamaParse serves.
    """
    custom = str(fields.get('customEndpoint') or '').strip().rstrip('/')
    if custom:
        return custom
    region = str(fields.get('region') or '').strip() or 'na'
    if region not in REGIONS:
        raise ValueError(f'LlamaParse has no region {region!r}: check the connection chosen for this node')
    return REGIONS[region]


def api_ca(fields: Mapping[str, Any]) -> str:
    """
    The connection's CA certificate for its custom endpoint, trusted beside the usual roots.

    Only a custom endpoint (a private or self-hosted deployment) may sit behind a private CA; with none the
    connection reaches LlamaParse's own region, whose certificate the usual roots verify, and the CA is not used.

    Args:
        fields: The connection's fields (``customEndpoint``, ``caCertificate``).

    Returns:
        The CA's PEM text; '' when the connection names no custom endpoint or no CA.
    """
    if not str(fields.get('customEndpoint') or '').strip():
        return ''
    return str(fields.get('caCertificate') or '').strip()


class LlamaParseRefused(RuntimeError):
    """
    A parse LlamaParse refused: the message names why and where to fix it.

    The SDK swallows a failed request (``ignore_errors``, on by default) and
    hands back no documents, so the node would write its empty-result note as
    though the document held no text. This error fails the object instead.
    """


class LlamaParseFailed(RuntimeError):
    """
    A parse that did not complete, by what the node itself saw: no answer within its wait, no document, no result.

    The pinned SDK's ``ignore_errors`` (on by default) turns a failed request
    (LlamaParse unreachable, an HTTP error) into an empty list of documents,
    while a parse that completed always hands back at least one document,
    its text empty for a blank one. So no document is a failed parse, never a
    blank document, and the object fails with this error's sentence.
    """


class RequestRefused(Exception):
    """
    Stops the SDK's work at the first refused request: ``RefusalWatch`` raises it from the request itself.

    It is neither an httpx error nor a ``RuntimeError``, so none of the pinned
    SDK's handlers takes it for a request to try again: the status loop retries
    only httpx's errors until ``max_timeout`` (llama-cloud-services 0.6.94
    parse/base.py ``_get_job_result``), the upload retries only those
    ``should_retry`` names (parse/utils.py ``make_api_request``), and
    ``asyncio_run`` (llama-index-core async_utils.py) runs the parse again on
    a ``RuntimeError``. ``_aload_data`` catches it with any other error, and
    the node then names the refusal as ``LlamaParseRefused``.
    """


class RefusalWatch:
    """
    Remembers the first refusal a parse's requests met, LlamaParse's of the key, and stops the parse.

    It is an httpx response hook on the request's own client, so it sees the
    answer before the SDK does anything with it. A refusal raises
    ``RequestRefused`` out of the request: the SDK would otherwise poll a
    refused job's status until ``max_timeout`` (2000 seconds by default),
    after the node had stopped waiting for it.
    """

    def __init__(self) -> None:
        """Start with nothing refused."""
        self.message: Optional[str] = None

    async def on_response(self, response: Any) -> None:
        """
        Note a refusal, a 401/403 from LlamaParse, and stop the parse.

        Args:
            response: The answer, its body not read yet.

        Raises:
            RequestRefused: The answer is a refusal; its message is the parse's first refusal.
        """
        # Step 1: an answer that is no refusal goes on to the SDK as it came
        if response.status_code not in (401, 403):
            return

        # Step 2: the first refusal is the one that names the cause; a later one
        # (another segment's request) repeats it
        if self.message is None:
            self.message = KEY_REFUSED

        # Step 3: stop the parse here: a refused request is refused again if retried
        raise RequestRefused(self.message)


class RequestStopped(Exception):
    """
    Stops a parse the node no longer waits for at its next request: ``RequestStop`` raises it from the request itself.

    Like ``RequestRefused`` it is neither an httpx error nor a ``RuntimeError``,
    so none of the pinned SDK's handlers sends the request again: nothing more
    leaves with the key or the caller's file.
    """


class RequestStop:
    """
    Ends one parse's work from the thread that waits for it, once that thread stops waiting.

    The parse runs on a worker thread with an event loop of its own, and Python
    cannot stop a thread, so the work is stopped instead. A request hook on
    the request's httpx client refuses to send anything once stopped, and the
    worker's loop is asked, thread-safely, to cancel its tasks, which ends the
    await the parse is in (an upload, a status poll, the sleep between polls).
    The worker then closes the request's client and its loop, as on any end.
    """

    def __init__(self) -> None:
        """Start running, with no loop: the worker attaches its own."""
        self._lock = threading.Lock()
        self._stopped = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    @property
    def stopped(self) -> bool:
        """Whether the node has stopped waiting for this parse."""
        return self._stopped

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        """
        Note the worker's event loop, whose tasks ``stop`` cancels.

        Args:
            loop: The loop the parse runs on.
        """
        with self._lock:
            self._loop = loop

    def detach(self) -> None:
        """Forget the loop: the worker is closing its client on it, and a cancel now would cancel that close."""
        with self._lock:
            self._loop = None

    def stop(self) -> None:
        """Stop the parse: no request leaves after this, and the worker's tasks are cancelled. Safe to call again."""
        with self._lock:
            self._stopped = True
            loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._cancel_tasks, loop)
        except RuntimeError:
            # The loop is closed: the worker has ended and closed its client
            pass

    def _cancel_tasks(self, loop: asyncio.AbstractEventLoop) -> None:
        """
        Cancel every task of the worker's loop, run on that loop; nothing once the worker has begun closing.

        Args:
            loop: The loop this call was queued on.
        """
        with self._lock:
            if self._loop is not loop:
                return
        for task in asyncio.all_tasks(loop):
            task.cancel()

    async def on_request(self, request: Any) -> None:
        """
        Refuse to send a request of a parse the node has stopped waiting for.

        Args:
            request: The request about to be sent.

        Raises:
            RequestStopped: The node stopped waiting for this parse.
        """
        if self._stopped:
            raise RequestStopped('LlamaParse: the node stopped waiting for this parse')


def sdk_print(*values: Any, **_options: Any) -> None:
    """
    The pinned SDK's ``print``: each line goes to the debug trail, never to the engine's output.

    llama-cloud-services 0.6.94 prints a failed parse whatever ``verbose`` is
    (parse/base.py ``_aload_data``: ``print(f"Error while parsing the file
    '{file_repr}':", e)``), and an upload's error carries LlamaParse's answer
    whole (``_create_job``), which may echo a value of the advanced block (a
    webhook URL, a key). Text the SDK wrote itself is kept, sanitized; any
    other value (the error) is named by its type alone.

    Args:
        values: What the SDK prints.
        _options: ``print``'s keywords (``end``, ``flush``); nothing is written, so none applies.
    """
    words = [sanitize_provider_message(value) if isinstance(value, str) else type(value).__name__ for value in values]
    line = ' '.join(word for word in words if word.strip('. '))
    # A progress dot (``verbose``) is no line
    if line:
        debug(f'LlamaParse SDK: {line}')


def quiet_sdk_output() -> None:
    """
    Send the pinned SDK's prints to ``sdk_print``, in the SDK's module alone.

    The SDK calls ``print`` by name, so a ``print`` in its module's namespace
    is the one it calls. ``sys.stdout`` is not touched: it is the whole
    process's, and the parse runs on a thread of its own while the engine's
    other threads write to it. Safe to call again; an engine without the SDK
    has nothing to quiet.
    """
    try:
        from llama_cloud_services.parse import base
    except ImportError:
        return
    base.print = sdk_print


def refused_values(error: BaseException) -> str:
    """
    Why ``LlamaParse(**args)`` refused its arguments, naming the options and never their values.

    The SDK is a pydantic model: its validation error quotes each refused
    value (``input_value=...``), and the advanced block may hold a secret
    (``options.SECRET_OPTIONS``), so the sentence is built from the error's
    locations alone.

    Args:
        error: What the constructor raised.

    Returns:
        One sentence, without the ``LlamaParse:`` prefix.
    """
    # A pydantic ValidationError lists its failures; each location starts with the option's name
    errors = getattr(error, 'errors', None)
    names: List[str] = []
    if callable(errors):
        try:
            for failure in errors():
                location = failure.get('loc') or ()
                if location and str(location[0]) not in names:
                    names.append(str(location[0]))
        except Exception:  # noqa: BLE001 - an error of another shape names no option, below
            names = []
    if names:
        return f'the advanced configuration gives {", ".join(names)} a value LlamaParse does not take; correct it'
    return f'the LlamaParse client could not be built ({type(error).__name__})'


def llama_parse_args(settings: Mapping[str, Any], apikey: str, base_url: str) -> Dict[str, Any]:
    """
    The ``LlamaParse`` constructor arguments for one call's parse configuration, on the node's connection.

    The base URL and the key are the connection's, both passed explicitly so
    the SDK reads neither ``LLAMA_CLOUD_BASE_URL`` nor ``LLAMA_CLOUD_API_KEY``
    (its defaults, parse/base.py ``_get_default_base_url`` and
    ``_get_default_api_key``). ``check_for_updates`` is off explicitly (the
    advanced block may not turn it on): it would call PyPI
    (utils.py ``check_for_updates``). The client the requests go
    through is each request's own (``Parser._safe_load_data``).

    Args:
        settings: The call's resolved settings; the mode selector decides which leaves are present.
        apikey: The key of the node's LlamaParse connection, fetched by the IGlobal.
        base_url: LlamaParse's API base for the connection (:func:`api_base`).

    Returns:
        The keyword arguments.

    Raises:
        RuntimeError: The advanced block is not a JSON object, or sets an
            option the node does not pass (``base_url``, the LlamaParse key,
            the SDK's client, or a name the pinned SDK does not have:
            ``options.option_problems``).
            The validator reports it at save time; here it stops the call so
            no tokens are spent on an unintended configuration.
    """
    parser_args: Dict[str, Any] = {
        'verbose': False,
        'api_key': apikey,
        'base_url': base_url,
        'check_for_updates': False,
    }
    if settings.get('configMode') == 'advanced':
        # The raw JSON block is read against the allow list; what it may set is merged into the arguments
        try:
            advanced_config = parse_advanced_block(settings.get('advanced_config'))
        except ValueError as e:
            raise RuntimeError(f'LlamaParse: {e}') from e
        problems = option_problems(advanced_config)
        if problems:
            raise RuntimeError('LlamaParse: ' + '; '.join(problems))
        parser_args.update(advanced_config)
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
    # Only the timeouts this client version defines are raised, and one already longer is kept. The
    # SDK leaves job_timeout_in_seconds None unless a pipeline sets it: None counts as no timeout yet
    return {
        name: max(LARGE_FILE_TIMEOUT_SECONDS, getattr(client, name) or 0)
        for name in ('job_timeout_in_seconds', 'max_timeout')
        if hasattr(client, name)
    }


def parse_wait_seconds(file_size_mb: float) -> int:
    """
    How long the node waits for one parse, in seconds, by the file's size.

    A file over ``LARGE_FILE_MB`` waits at least ``LARGE_FILE_TIMEOUT_SECONDS``,
    the least its request's SDK timeouts are raised to (:func:`large_file_timeouts`),
    so the node never stops waiting before the SDK would.

    Args:
        file_size_mb: The file's size in MiB.

    Returns:
        The wait.
    """
    if file_size_mb > 500:
        return 900
    if file_size_mb > 100:
        return 600
    if file_size_mb > LARGE_FILE_MB:
        return LARGE_FILE_TIMEOUT_SECONDS
    return PARSE_WAIT_SECONDS


class Parser:
    # Configuration variables
    _parse_mode: Optional[str] = None
    _lvm_model: Optional[str] = None
    _system_prompt_append: Optional[str] = None
    _spreadsheet_extract_sub_tables: bool = False

    # Instance variables
    _llama_parse: Any
    _process: Any
    _ca_pem: str
    _abandoned: List[Any]

    def __init__(self, provider: str, connConfig: Dict[str, Any], llama_parse: Any, process: Any, ca_pem: str = ''):
        """
        Initialize the LlamaParse parser with the given provider, connection configuration, and client.

        Args:
            provider (str): The node's provider word, for the debug trail.
            connConfig (Dict[str, Any]): The settings of the calls this parser serves (its client's configuration).
            llama_parse (Any): The ``LlamaParse`` client the IGlobal built for that configuration (key and base URL).
            process (Any): The IGlobal's ``self.process``, which starts the isolated parse thread and its event loop.
            ca_pem (str): The connection's CA for its custom endpoint (:func:`api_ca`), which each request's client
                trusts beside the usual roots and the server's outbound CA; '' for none.
        """
        # The control's client, owned and dropped by the IGlobal
        self._llama_parse = llama_parse

        # The connection's own CA, for the client each request is sent through
        self._ca_pem = ca_pem

        # The IGlobal's process API: each parse's thread and event loop are charged to its request
        self._process = process

        # The parses this parser stopped waiting for whose worker outlived the grace: (stop, thread) each
        self._abandoned = []

        # Log the provider and the chosen options below, never the raw config
        debug(f'LlamaParse Parser: Provider: {provider}')

        # The resolved node configuration; the simple-mode leaves are absent in advanced mode
        config = connConfig
        self._parse_mode = config.get('parse_mode')
        self._lvm_model = config.get('lvm_model')
        self._system_prompt_append = (config.get('system_prompt_append') or '').strip() or None
        self._spreadsheet_extract_sub_tables = bool(config.get('spreadsheet_extract_sub_tables'))

        # The prompt fragment is the caller's instructions: its length is logged, never its text
        debug('LlamaParse Parser initialized with:')
        debug(f'    parse_mode:                     {self._parse_mode}')
        debug(f'    lvm_model:                      {self._lvm_model}')
        # The call's own instructions: their size only, never their text
        debug(f'    system_prompt_append:           {len(self._system_prompt_append or "")} characters')
        debug(f'    spreadsheet_extract_sub_tables: {self._spreadsheet_extract_sub_tables}')

    def close(self) -> None:
        """
        Stop again each parse this parser stopped waiting for whose worker is still running.

        The IGlobal calls it when it drops the parser (at ``endGlobal``, or when
        its cache evicts it). Only parses already given up on are stopped, so a
        parse another call is still waiting for is never touched.
        """
        for stop, thread in self._abandoned:
            if thread.is_alive():
                stop.stop()
        self._abandoned = []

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
            dict: The parse's ``text``, ``structured_data``, ``page_count``, ``project_id``, ``file_id`` and
            ``parsing_metadata``. Only a parse that completed returns: a blank document's ``text`` is empty and
            its ``page_count`` is the pages LlamaParse read.

        Raises:
            LlamaParseRefused: LlamaParse refused the parse (``KEY_REFUSED``).
            LlamaParseFailed: The parse did not finish within the node's wait, ended without a result, or
                LlamaParse returned no document (the SDK's swallowed failure).
            Exception: Whatever else the parse raised (the SDK's error with ``ignore_errors`` off, an httpx
                transport or HTTP status error), as raised.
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
                debug('LlamaParse load_data completed successfully')
            except Exception as e:
                # The SDK's error carries LlamaParse's answer, which may echo a submitted value
                # (a key, a webhook URL): only its sanitized words are logged
                debug(f'LlamaParse load_data error: {sanitize_provider_message(str(e))}')
                # Try to get more info about the error
                if hasattr(e, 'response'):
                    debug(f'Error response: {sanitize_provider_message(str(e.response))}')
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
                    debug(f'First document metadata keys: {sorted(parsed_document[0].metadata or {})}')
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
                                debug(f'Could not record metrics from metadata: {type(e).__name__}')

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
                            debug(f'Could not record metrics from parsing output: {type(e).__name__}')

                        debug(
                            f'counter llamaparse pages: {page_count}, mode: {self._parse_mode}, model: {self._lvm_model}'
                        )

                # The text, the structured items and the metadata are the caller's document:
                # the log takes their sizes and the metadata's key names, never their content
                debug(f'Extracted text length: {len(text_content)} characters')
                debug(f'Extracted {len(structured_data)} structured items')
                debug(f'Parsed {page_count} pages')
                if project_id:
                    debug(f'Project ID: {project_id}')
                if file_id:
                    debug(f'File ID: {file_id}')

                # The document's own values are never logged: key names and counts only
                debug(
                    f'parsing_metadata keys: {sorted(parsing_metadata or {})}, structured_data: {len(structured_data)} items'
                )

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
                    debug(f'Scale-header annotation skipped: {type(e).__name__}')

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
                # No document at all is the SDK's swallowed failure (an unreachable host, an HTTP
                # error), its retry included: a blank document still comes back as one document
                debug('LlamaParse returned no document')
                raise LlamaParseFailed(
                    'LlamaParse returned no document: the request failed or LlamaParse could not be reached'
                )

        except LlamaParseRefused:
            # A refusal names its cause and fails the object; it is never an empty result
            raise
        except Exception as e:
            # Any other failure fails the object too: an empty result would be written as the
            # document's content. Only the error's sanitized words are logged
            debug(f'Error parsing document with LlamaParse: {sanitize_provider_message(str(e))}')
            raise

    def _safe_load_data(self, parser, file_data: bytes, extra_info: dict):
        """

        Safely call LlamaParse load_data with proper event loop management.

        Uses a completely isolated thread to avoid event loop conflicts. The
        request sends through an httpx client of its own,
        built for the thread's event
        loop and closed on it: a pooled connection must never outlive the loop
        it was opened on.

        The node waits ``parse_wait_seconds`` for the thread; the SDK's polling
        (``max_timeout``) and the job's own timeout are held to that wait, though
        neither bounds the parse by itself. A parse still
        running when the wait ends is stopped (``RequestStop``): no request
        leaves after it, its tasks are cancelled, and the worker closes its
        client and loop; the node waits ``STOP_GRACE_SECONDS`` more for it.

        Args:
            parser: LlamaParse parser instance
            file_data: File data in bytes
            extra_info: Extra info dict with file_name.

        Returns:
            The SDK's documents; an empty list when it swallowed a failure (``ignore_errors``) and its retry too.

        Raises:
            LlamaParseRefused: LlamaParse refused one of the
                parse's requests, whatever else came back.
            LlamaParseFailed: The parse did not finish within the node's wait, or the worker ended
                with neither a result nor an error.
            Exception: Whatever else the worker raised, as raised.
        """
        # The queues the isolated thread answers on
        import queue

        debug(f'Starting safe load_data for file size: {len(file_data)} bytes')

        # The SDK's own prints go to the debug trail, sanitized, never to the engine's output
        quiet_sdk_output()

        # Use a completely isolated thread to run LlamaParse
        # This prevents any event loop conflicts
        result_queue = queue.Queue()
        error_queue = queue.Queue()

        # How long the node waits, by the file's size, and the handle that stops the
        # parse when that wait ends, so the worker never runs on with the key and the file
        file_size_mb = len(file_data) / (1024 * 1024)
        timeout_seconds = parse_wait_seconds(file_size_mb)
        stop = RequestStop()

        def isolated_llamaparse_call():
            """
            Run LlamaParse in complete isolation.
            """
            # deferred: an engine-path import; a client one caller shares keeps no cookies
            from ai.common.utils import no_cookies
            from ai.common.utils.outbound import connection_httpx_kwargs

            try:
                debug('Running LlamaParse in isolated thread')

                # Create a completely new event loop in this thread
                # This ensures no conflicts with existing loops
                loop = self._process.new_event_loop()
                asyncio.set_event_loop(loop)
                stop.attach(loop)

                # This request's httpx client on the connection, watching for a refusal and
                # sending nothing once the node has stopped waiting
                watch = RefusalWatch()
                # No environment; the operator's outbound proxy and CA when the install names them, and the
                # connection's own CA beside certifi's roots, which httpx verified with before
                http = httpx.AsyncClient(
                    **connection_httpx_kwargs(self._ca_pem, base='certifi'),
                    cookies=no_cookies(),
                    timeout=REQUEST_TIMEOUT,
                    event_hooks={'request': [stop.on_request], 'response': [watch.on_response]},
                )

                def load(client):
                    """
                    One ``load_data``; a parse any of whose requests was refused is that refusal, named.

                    A refusal fails the object even when text came back: with
                    ``partition_pages`` each segment is a job of its own, and
                    a parse missing a refused segment's pages is not the
                    document.
                    """
                    try:
                        loaded = client.load_data(file_data, extra_info=extra_info)
                    except Exception as e:
                        if watch.message:
                            raise LlamaParseRefused(watch.message) from e
                        raise
                    if watch.message:
                        raise LlamaParseRefused(watch.message)
                    return loaded

                try:
                    # Debug parser configuration
                    debug(
                        f'Parser configuration: parse_mode={getattr(parser, "parse_mode", "default")}, max_pages={getattr(parser, "max_pages", "unlimited")}'
                    )
                    debug(f'File data type: {type(file_data)}, size: {len(file_data)} bytes')
                    debug(f'Extra info: {extra_info}')

                    # This request's client: a copy of the cached one carrying the
                    # request's httpx client, and for a large file timeouts of at
                    # least 10 minutes. The cached client is shared by every later
                    # call (and every caller of the IGlobal), so a value this
                    # request needs must never be set on it
                    overrides: Dict[str, Any] = {'custom_client': http}
                    if file_size_mb > LARGE_FILE_MB:
                        debug(f'Large file detected ({file_size_mb:.1f}MB), raising the timeouts for this request')
                        overrides.update(large_file_timeouts(parser))

                    # The SDK polls the job up to its own max_timeout (2000 seconds by default),
                    # held here to the node's wait. This does not bound the parse by itself: the
                    # SDK's clock starts only after the upload and is read only while the job is
                    # pending, so the stop (RequestStop) is what ends a parse at the node's wait
                    if hasattr(parser, 'max_timeout'):
                        sdk_wait = overrides.get('max_timeout', parser.max_timeout)
                        if sdk_wait is None or sdk_wait > timeout_seconds:
                            sdk_wait = timeout_seconds
                        overrides['max_timeout'] = sdk_wait

                    # LlamaParse has no call that cancels a job, so the job itself is told the
                    # node's wait: unless the pipeline set its own job timeout, LlamaParse ends
                    # the job when the node stops waiting, instead of after its 30 minutes
                    if (
                        hasattr(parser, 'job_timeout_in_seconds')
                        and 'job_timeout_in_seconds' not in overrides
                        and parser.job_timeout_in_seconds is None
                    ):
                        overrides['job_timeout_in_seconds'] = timeout_seconds
                    client = request_client(parser, overrides)

                    # Run the LlamaParse call
                    result = load(client)
                    debug(
                        f'LlamaParse returned: {type(result)}, length: {len(result) if hasattr(result, "__len__") else "N/A"}'
                    )

                    # A refused request already failed the parse in load(), so an
                    # empty result here was refused nothing, and is retried once,
                    # unless the node has stopped waiting for it
                    if hasattr(result, '__len__') and len(result) == 0 and not stop.stopped:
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
                            debug(f'Alternative parsing also failed: {sanitize_provider_message(str(alt_e))}')

                        # A request of the retry was refused: the parse is that refusal, named,
                        # whatever text the retry brought back
                        if watch.message:
                            raise LlamaParseRefused(watch.message)

                    result_queue.put(result)
                    debug('LlamaParse completed successfully in isolated thread')
                except asyncio.CancelledError:
                    # The node stopped waiting and cancelled the parse's tasks: no one is left to answer
                    debug('LlamaParse parse cancelled after the node stopped waiting for it')
                except RuntimeError as e:
                    if 'Event loop is closed' in str(e):
                        debug(f'Event loop closed error in isolated thread: {sanitize_provider_message(str(e))}')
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
                    # Close the request's httpx client on the loop its connections were
                    # opened on, then the loop. A close that fails leaves nothing to keep.
                    # A stop from here on must not cancel the close, so the loop is let go first
                    stop.detach()
                    try:
                        loop.run_until_complete(http.aclose())
                    except Exception as close_e:
                        debug(f"Could not close the request's HTTP client: {type(close_e).__name__}")
                    loop.close()
                    debug('Cleaned up isolated event loop')

            except Exception as e:
                error_queue.put(e)
                debug(f'Error in isolated LlamaParse call: {sanitize_provider_message(str(e))}')

        # Run in a separate thread with timeout
        thread = self._process.thread(isolated_llamaparse_call, daemon=True)

        debug(f'Starting thread with timeout: {timeout_seconds} seconds for {file_size_mb:.1f}MB file')

        # Wait for completion with timeout
        thread.join(timeout=timeout_seconds)

        if thread.is_alive():
            debug(f'LlamaParse call timed out after {timeout_seconds} seconds for {file_size_mb:.1f}MB file')

            # Python cannot stop a thread, so the parse is stopped instead: nothing is sent
            # after this, its tasks are cancelled, and the worker closes its client and loop
            stop.stop()
            thread.join(timeout=STOP_GRACE_SECONDS)
            if thread.is_alive():
                # Left as a daemon thread; the IGlobal stops it again when it drops this parser
                debug(f'LlamaParse worker still running {STOP_GRACE_SECONDS} seconds after it was stopped')
                self._abandoned.append((stop, thread))
            else:
                debug('LlamaParse worker stopped after the timeout')

            # A parse the node stopped waiting for has no result: the object fails, nothing is written for it
            raise LlamaParseFailed(f'LlamaParse did not finish the parse within {timeout_seconds} seconds')

        # Check for errors first
        if not error_queue.empty():
            error = error_queue.get()
            debug(f'LlamaParse error in isolated thread: {sanitize_provider_message(str(error))}')
            raise error

        # Get the result
        if not result_queue.empty():
            result = result_queue.get()
            debug('Successfully retrieved result from isolated thread')
            return result
        else:
            # The worker ended with neither a result nor an error (its event loop closed under it):
            # nothing was parsed, so the parse failed
            debug('No result available from isolated thread')
            raise LlamaParseFailed('the parse ended without a result')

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
