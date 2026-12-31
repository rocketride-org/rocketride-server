# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
Base Model Client: Shared client for model server proxies.

ModelClient subclasses RocketRideClient with ws_path='/models' so it
connects to the model server endpoint.  All URI normalisation, protocol
selection (ws vs wss), auth, and reconnection are handled by the SDK.

get_model_server_address() reads --modelserver=<addr> from sys.argv and
returns the raw string — no parsing or URL construction.
"""

import hashlib
import json
import asyncio
import contextvars
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, FrozenSet, Iterator, List, Mapping, Optional, Set, Tuple, Union

import hosting
from rocketride import RocketRideClient
from rocketride.core import DAPClient as _DAPClient, TransportWebSocket as _TransportWebSocket
from rocketride.core.transport import transport_is_draining as _transport_is_draining
from ai import node as ai_node
from ai.constants import CONST_MAX_READY_TIME


# =============================================================================
# A MODEL REPOSITORY'S OWN CODE
# =============================================================================

#: The operator's setting naming the models whose own repository code the sentence-transformers and transformers
#: loaders (the embedding and named-entity nodes) may run (``trust_remote_code``): a comma-separated list of exact
#: model ids, no wildcard and no prefix. Unset, none. A model needs it when its config's ``auto_map`` names classes of
#: its own; none of the models those nodes ship with does. A hosted or shared-host engine refuses the setting
#: (task_engine ``subprocess_env_refusals``). The vision loaders (caption, background removal) do not read it: they
#: run their pinned model's repository code on every engine.
CONST_TRUSTED_MODEL_CODE = 'RR_TRUSTED_MODEL_CODE'


def trusted_model_code(environ: Optional[Mapping[str, str]] = None) -> FrozenSet[str]:
    """
    The model ids the operator lets run their own repository code (``RR_TRUSTED_MODEL_CODE``).

    Args:
        environ: The environment to read (default: this process's).

    Returns:
        The exact ids named, empty when the setting is unset.
    """
    environ = os.environ if environ is None else environ
    return frozenset(
        part.strip() for part in str(environ.get(CONST_TRUSTED_MODEL_CODE) or '').split(',') if part.strip()
    )


def remote_code_allowed(model_name: Optional[str], environ: Optional[Mapping[str, str]] = None) -> bool:
    """
    Whether a loader may pass ``trust_remote_code=True`` for ``model_name``: only an id the operator names exactly.

    A caller's own ``trust_remote_code`` is never read: the loaders set it from this alone.

    Args:
        model_name: The model id as loaded.
        environ: The environment to read (default: this process's).

    Returns:
        True when the id is named in ``RR_TRUSTED_MODEL_CODE``.
    """
    return bool(model_name) and str(model_name) in trusted_model_code(environ)


@contextmanager
def refusing_remote_code(model_name: Optional[str]) -> Iterator[None]:
    """
    Turn the library's refusal of a model that needs its repository's code into the sentence a person acts on.

    transformers and sentence-transformers refuse such a model, with ``trust_remote_code`` off, with a
    ``ValueError`` that asks for the flag; any other error passes as it is.

    Args:
        model_name: The model id being loaded.

    Raises:
        ValueError: Naming the model, the node's Model setting and the operator's setting.
    """
    try:
        yield
    except ValueError as error:
        if 'trust_remote_code' not in str(error):
            raise
        raise ValueError(
            f'The model {model_name} needs to run code from its own repository, which is not allowed: choose '
            "another model in the node's Model setting. On a self-hosted engine, its operator can allow this "
            f'model by naming it in {CONST_TRUSTED_MODEL_CODE}'
        ) from None


# =============================================================================
# BASE LOADER
# =============================================================================


class BaseLoader:
    """
    Base class for all model loaders.

    Provides common functionality:
    - Dependency loading (via depends())
    - Model ID generation (hashing identity params)
    - Identity description (human-readable)

    Subclasses must define:
    - LOADER_TYPE: str - unique identifier for loader type
    - _REQUIREMENTS_FILE: str - path to requirements_*.txt file
    - _DEFAULTS: dict - default values for identity params (applied before hashing)
    - _SERVER_PARAMS: set - params to exclude from identity hash

    Subclasses may define:
    - MAX_BATCH_SIZE: int - the most items one inference() call may take on a model server

    Subclasses should implement:
    - load(): Load model and return (model, metadata, gpu_index)
    - preprocess(): Prepare inputs for inference
    - inference(): Run model inference
    - postprocess(): Extract and format outputs
    """

    LOADER_TYPE: str = 'base'
    _REQUIREMENTS_FILE: Optional[Union[str, List[str]]] = None
    _dependencies_loaded: bool = False
    _SERVER_PARAMS = {'allocate_gpu', 'exclude_gpus', 'device'}
    _DEFAULTS: dict = {}
    #: The most items one ``inference`` call may take on a model server; None means the server's default.
    MAX_BATCH_SIZE: Optional[int] = None

    @classmethod
    def _ensure_dependencies(cls) -> None:
        """
        Load pip dependencies for this loader (once only).

        This is called before importing external libraries. It uses the
        depends() function to ensure all required packages are installed.

        Only runs once per loader class - subsequent calls are no-ops.
        This is only needed for local mode; remote mode never imports
        the actual ML libraries.
        """
        if cls._dependencies_loaded or not cls._REQUIREMENTS_FILE:
            return

        import ai.common.torch  # noqa: F401
        from depends import depends

        # Accept a single file or an ordered list (e.g. shared base then extras).
        files = [cls._REQUIREMENTS_FILE] if isinstance(cls._REQUIREMENTS_FILE, str) else cls._REQUIREMENTS_FILE
        for req in files:
            depends(req)
        cls._dependencies_loaded = True

    @classmethod
    def generate_model_id(cls, model_name: str, **loader_options) -> str:
        """
        Generate unique model ID from model_name + all loader_options.

        Applies defaults so identical configurations produce the same hash.
        For example: Model('tiny') and Model('tiny', language='en') produce
        the same hash if 'en' is the default for language.

        Args:
            model_name: The model name/path
            **loader_options: All loader parameters

        Returns:
            String like 'model_a1b2c3d4e5'
        """
        identity = {
            'loader': cls.LOADER_TYPE,
            'model_name': model_name,
        }

        # Apply defaults first, then overlay provided options
        merged = {**cls._DEFAULTS, **loader_options}

        for k, v in sorted(merged.items()):
            if k not in cls._SERVER_PARAMS and v is not None:
                identity[k] = v if isinstance(v, (bool, int, float, str)) else str(v)

        identity_str = json.dumps(identity, sort_keys=True, separators=(',', ':'))
        hash_digest = hashlib.sha256(identity_str.encode()).hexdigest()[:10]

        return f'model_{hash_digest}'

    @classmethod
    def get_identity_description(cls, model_name: str, **loader_options) -> str:
        """
        Get human-readable description of model identity.

        Args:
            model_name: The model name/path
            **loader_options: All loader parameters

        Returns:
            String like 'model_name (param1=val1, param2=val2)'
        """
        merged = {**cls._DEFAULTS, **loader_options}

        parts = []
        for k, v in sorted(merged.items()):
            if k not in cls._SERVER_PARAMS and v is not None:
                if isinstance(v, bool):
                    parts.append(f'{k}={"yes" if v else "no"}')
                else:
                    parts.append(f'{k}={v}')

        return f'{model_name} ({", ".join(parts)})' if parts else model_name

    @staticmethod
    def load(
        model_name: str,
        device: Optional[str] = None,
        allocate_gpu: Optional[callable] = None,
        exclude_gpus: Optional[List[int]] = None,
        **kwargs,
    ) -> Tuple[Any, Dict[str, Any], int]:
        """Load model - must be implemented by subclasses."""
        raise NotImplementedError('Subclasses must implement load()')

    @staticmethod
    def preprocess(model: Any, inputs: List[Any], metadata: Optional[Dict] = None) -> Dict[str, Any]:
        """Preprocess inputs - must be implemented by subclasses."""
        raise NotImplementedError('Subclasses must implement preprocess()')

    @staticmethod
    def inference(
        model: Any,
        preprocessed: Dict[str, Any],
        metadata: Optional[Dict] = None,
        stream: Optional[Any] = None,
    ) -> Any:
        """Run inference - must be implemented by subclasses."""
        raise NotImplementedError('Subclasses must implement inference()')

    @staticmethod
    def postprocess(
        model: Any,
        raw_output: Any,
        batch_size: int,
        output_fields: List[str],
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """Postprocess outputs - must be implemented by subclasses."""
        raise NotImplementedError('Subclasses must implement postprocess()')

    @staticmethod
    def inference_cost_mb(preprocessed: Dict[str, Any]) -> Optional[float]:
        """Device memory one in-process ``inference`` call needs, for ``device_budget``.

        Args:
            preprocessed: The output of ``preprocess`` for the call.

        Returns:
            The cost in MB; ``None`` (not measured) makes the call run alone on its device.
        """
        return None


# =============================================================================
# LOAD STATUS
# =============================================================================

#: Seconds between status reports while a model loads; well under the engine's start wait (``CONST_MAX_READY_TIME``)
CONST_LOAD_STATUS_SECONDS = 30.0

#: Seconds a load is reported for; past it the engine's start wait runs again, so a load that never answers ends the start
CONST_LOAD_STATUS_MAX_SECONDS = float(CONST_MAX_READY_TIME)

#: The loads under way in this process, in the order they started; the status names the latest while one lasts
_active_loads: List[str] = []
_active_loads_lock = threading.Lock()


@contextmanager
def load_status(model_name: str) -> Iterator[None]:
    """
    Show a model load on the run's status, again every ``CONST_LOAD_STATUS_SECONDS`` until it ends.

    A first load downloads the weights and can take minutes. Each report is a subprocess event, so the engine's
    start wait, which ends a run after ``CONST_MAX_READY_TIME`` without one, keeps waiting. The reports stop after
    ``CONST_LOAD_STATUS_MAX_SECONDS``, so a load that never ends still ends the start, ``CONST_MAX_READY_TIME`` later.
    When loads overlap, one that ends shows the latest still under way; the last to end clears the status.

    Args:
        model_name: The model as the status names it.
    """
    import rocketlib

    started = time.monotonic()
    stop = threading.Event()

    def report() -> None:
        while not stop.wait(CONST_LOAD_STATUS_SECONDS):
            elapsed = time.monotonic() - started
            if elapsed > CONST_LOAD_STATUS_MAX_SECONDS:
                return
            rocketlib.monitorStatus(f'Loading model {model_name} ({int(elapsed)}s)')

    # Sent under the lock, so overlapping loads publish in the order they change the list
    with _active_loads_lock:
        _active_loads.append(model_name)
        rocketlib.monitorStatus(f'Loading model {model_name}')
    reporter = threading.Thread(
        target=contextvars.copy_context().run, args=(report,), name='rr-model-load-status', daemon=True
    )
    reporter.start()
    try:
        yield
    finally:
        stop.set()
        reporter.join()
        # Another load still under way keeps the status; it is cleared when the last one ends
        with _active_loads_lock:
            _active_loads.remove(model_name)
            still = _active_loads[-1] if _active_loads else None
            rocketlib.monitorStatus(f'Loading model {still}' if still else '')


# =============================================================================
# MODEL SERVER ADDRESS
# =============================================================================


def get_model_server_address() -> Optional[str]:
    """
    Extract --modelserver=<address> from command line arguments.

    Returns the raw address string exactly as provided — no parsing,
    no protocol prefixing.  The RocketRide client SDK handles URI
    normalisation (ws vs wss, default ports, etc.).

    Accepts any format the client SDK understands:
        --modelserver=5590
        --modelserver=localhost:5590
        --modelserver=model.rocketride.dev:443
        --modelserver=wss://model.rocketride.dev:443

    Returns:
        Address string if --modelserver is set, None otherwise.
    """
    return hosting.model_server_address()


def is_model_server_enabled() -> bool:
    """
    True when a model server is configured via ``--modelserver``.

    Reflects configuration only (the flag is set with a non-empty address); it does
    not verify the server is reachable or running.

    Returns:
        True if ``--modelserver=<address>`` is present, False otherwise.
    """
    return bool(get_model_server_address())


def _resolve_configured_model_server_uri() -> Optional[str]:
    """Normalize the startup ``--modelserver`` address to its ``/models`` WebSocket URI, or ``None``."""
    configured = hosting.model_server_address()
    if not configured:
        return None
    try:
        return RocketRideClient._get_websocket_uri(configured, '/models')
    except ValueError:
        return None


# Snapshot once at import (before node code runs) so mutating sys.argv later cannot redirect trust.
_CONFIGURED_MODEL_SERVER_URI: Optional[str] = _resolve_configured_model_server_uri()
_CURRENT_WIRE_PERF: ContextVar[Optional[List[Dict[Any, Any]]]] = ContextVar('_model_client_wire_perf', default=None)


def _is_configured_model_server(uri: str) -> bool:
    """True when ``uri`` matches the startup ``--modelserver`` WebSocket URI."""
    return _CONFIGURED_MODEL_SERVER_URI is not None and uri == _CONFIGURED_MODEL_SERVER_URI


# =============================================================================
# MODEL CLIENT
# =============================================================================


class ModelClient(RocketRideClient):
    """
    Client for communicating with the model server.

    Subclasses RocketRideClient with ws_path='/models' so all URI
    normalisation, protocol selection, auth, and transport management
    are inherited from the SDK.

    Adds model-specific functionality:
    - load_model / unload via rrext_ms_load_model / rrext_ms_unload_model
    - send_command with auto-reconnect and model reload on transport errors
    - Metrics recording from server-reported perf counters
    """

    def __init__(self, address: str):
        """
        Initialize the model client.

        Args:
            address: Model server address in any format the client SDK
                     understands (e.g. "5590", "localhost:5590",
                     "model.rocketride.dev:443", "wss://host:443").
        """
        self._command_seqs: Set[int] = set()
        self._wire_perf: Dict[int, Tuple[Dict[str, Any], Dict[Any, Any]]] = {}
        self._trusted_transport: Optional[Any] = None
        super().__init__(uri=address, module='MODEL_CLIENT', ws_path='/models')
        self.model_id: Optional[str] = None
        self.metadata: Dict = {}
        self._model_name: Optional[str] = None
        self._model_type: Optional[str] = None
        self._loader_options: Optional[dict] = None
        self._connect_lock = asyncio.Lock()

    async def _connect_a_transport(self, timeout: Optional[float] = None) -> None:
        """Open a transport and trust it only when created here for the configured model server."""
        if self.is_attached():
            return
        if self._transport is None or _transport_is_draining(self._transport):
            self._authenticated = False
            self._connect_result = None
            uri = self._uri
            transport = _TransportWebSocket(uri=uri)
            self._trusted_transport = transport if _is_configured_model_server(uri) else None
            self._transport = transport
            self._bind_transport(transport)
        await _DAPClient.connect(self, timeout)

    def _bind_transport(self, transport: Any) -> None:
        """Bind transport callbacks so only wire-delivered responses can record ``perf``."""
        if transport is not self._trusted_transport:
            self._trusted_transport = None
        super()._bind_transport(transport)

        async def received(message: Dict[str, Any]) -> None:
            await self._on_transport_receive(transport, message)

        transport.bind(on_receive=received)

    async def _on_transport_receive(self, transport: Any, message: Dict[str, Any]) -> None:
        """Snapshot wire-delivered ``perf`` for an in-flight command before dispatching to ``DAPClient``."""
        if (
            transport is not None
            and transport is self._transport
            and transport is self._trusted_transport
            and isinstance(message, dict)
            and message.get('type') == 'response'
        ):
            request_seq = message.get('request_seq')
            if isinstance(request_seq, int) and not isinstance(request_seq, bool) and request_seq in self._command_seqs:
                pending = self._pending_requests.get(request_seq)
                body = message.get('body')
                perf = body.get('perf') if isinstance(body, dict) else None
                if pending is not None and not pending.done() and isinstance(perf, dict) and perf:
                    self._wire_perf[request_seq] = (message, dict(perf))
        await super().on_receive(message)

    async def on_receive(self, message: Dict[str, Any]) -> None:
        """Refuse direct calls; responses are only accepted from the bound transport."""
        raise RuntimeError('ModelClient.on_receive cannot be called directly')

    def load_model(
        self,
        model_name: str,
        model_type: str,
        loader_options: dict = None,
    ) -> None:
        """
        Connect and load model on server.

        This method handles both connection and model loading in a single
        thread-safe operation. Should be called once during initialization.

        Note: output_fields is NOT passed here - it's a per-request parameter.

        Args:
            model_name: Model name/path
            model_type: Model type ('sentence_transformer', 'transformers', 'whisper', 'kokoro')
            loader_options: Options passed to the loader (identity + HF params)

        Raises:
            Exception: If connection or model loading fails (no retry)
        """
        # Store model info for reconnection
        self._model_name = model_name
        self._model_type = model_type
        self._loader_options = loader_options

        # Run async operation on global event loop (ai.node.server_loop)
        # This allows synchronous worker threads to safely call async WebSocket operations
        future = asyncio.run_coroutine_threadsafe(self._connect_and_load(), ai_node.server_loop)
        with load_status(model_name):
            future.result()  # Block until complete

    async def _connect_and_load(self) -> None:
        """
        Connect and load model with retry logic (internal use only).

        Thread-safe method that handles both initial connection and reconnection.
        Uses stored model info from load_model().
        Retries for up to 5 minutes with exponential backoff (max 5 seconds between retries).
        """
        async with self._connect_lock:
            # Double-check if already connected (prevents multiple
            # threads from reconnecting simultaneously)
            if self.is_connected():
                return

            # Retry parameters
            max_total_time = 300  # 5 minutes total
            max_retry_delay = 5.0  # 5 seconds max between retries
            base_delay = 0.5  # Start with 500ms
            start_time = time.time()
            attempt = 0

            while True:
                try:
                    # Disconnect old connection if any (reconnection scenario)
                    if self.is_connected():
                        print('[MODEL_CLIENT] Disconnecting old client')
                        try:
                            await super().disconnect()
                        except Exception:
                            pass  # Ignore errors during cleanup

                    # Clear model ID before reconnection
                    self.model_id = None

                    # Connect to server using RocketRideClient.connect()
                    print(f'[MODEL_CLIENT] Connecting to {self._uri} (attempt {attempt + 1})')
                    await super().connect()
                    print('[MODEL_CLIENT] Connected successfully')

                    # Load model on server (if model info is stored)
                    if self._model_name and self._model_type:
                        print(f'[MODEL_CLIENT] Loading {self._model_type} model: {self._model_name}')

                        # Build DAP request with clean structure
                        # Note: output_fields is NOT sent during load - it's per-request
                        arguments = {
                            'model_name': self._model_name,
                            'model_type': self._model_type,
                        }
                        if self._loader_options:
                            arguments['loader_options'] = self._loader_options

                        result = await super().request(self.build_request('rrext_ms_load_model', arguments=arguments))

                        # Check for errors in response
                        if not result.get('success', True):
                            error_msg = result.get('message', 'Unknown error')
                            raise Exception(f'Model load failed: {error_msg}')

                        # Extract response body
                        body = result.get('body', {})
                        if 'error' in body:
                            raise Exception(f'Model load failed: {body["error"]}')

                        self.model_id = body.get('model_id')
                        if not self.model_id:
                            raise Exception('Model load failed: No model_id returned')

                        self.metadata = body.get('metadata', {})
                        print(f'[MODEL_CLIENT] Model loaded: {self.model_id}')
                    return

                except Exception as e:
                    attempt += 1
                    elapsed = time.time() - start_time

                    # Check if we've exceeded total retry time
                    if elapsed >= max_total_time:
                        print(f'[MODEL_CLIENT] Failed to reconnect after {elapsed:.1f}s: {e}')
                        raise

                    # Calculate exponential backoff delay (capped at max_retry_delay)
                    delay = min(base_delay * (2 ** (attempt - 1)), max_retry_delay)

                    # Don't wait longer than remaining time
                    remaining = max_total_time - elapsed
                    delay = min(delay, remaining)

                    print(f'[MODEL_CLIENT] Connection attempt {attempt} failed: {e}')
                    print(f'[MODEL_CLIENT] Retrying in {delay:.1f}s (elapsed: {elapsed:.1f}s / {max_total_time}s)')

                    await asyncio.sleep(delay)

    async def _disconnect_async(self) -> None:
        """Disconnect from server, unloading the model first."""
        async with self._connect_lock:
            if self.is_connected() and self.model_id:
                # Unload model from server first
                try:
                    await super().request(
                        self.build_request('rrext_ms_unload_model', arguments={'model_id': self.model_id})
                    )
                except Exception:
                    pass  # Ignore errors during cleanup

                self.model_id = None

            await super().disconnect()

    def disconnect(self) -> None:
        """Disconnect from model server (synchronous).

        Overrides the async RocketRideClient.disconnect() because ModelClient
        callers (model wrappers, tests, OCR cleanup) call disconnect()
        synchronously from worker threads.
        """
        future = asyncio.run_coroutine_threadsafe(self._disconnect_async(), ai_node.server_loop)
        future.result()

    def send_command(self, command: str, arguments: Dict[str, Any], retry_on_error: bool = True) -> Any:
        """
        Send a DAP command to the model server with automatic reconnection.

        Used for inference and other commands (not model loading).
        If the response contains a ``perf`` dict (server-reported timing
        breakdown) and this client targets the engine's configured model
        server (``--modelserver``), it is automatically recorded into the
        metrics singleton via ``metrics._add_engine_time()``.

        Args:
            command: Command name
            arguments: Command arguments
            retry_on_error: Whether to attempt reconnection on error (default: True)

        Returns:
            Command response body

        Raises:
            Exception: If command fails and retry_on_error is False, or if retry fails
        """
        # Run async command on global event loop
        future = asyncio.run_coroutine_threadsafe(
            self._send_command_with_perf(command, arguments, retry_on_error), ai_node.server_loop
        )
        body, perf = future.result()  # Block until complete

        # Record server-reported perf counters (preprocess, gpu, postprocess,
        # queue_wait, latency) into the metrics singleton — one call covers
        # all model wrappers that go through ModelClient. Only trust replies
        # delivered over the bound transport from the operator-configured model
        # server; a node pointing ModelClient at its own address or injecting
        # frames into on_receive cannot book engine-only GPU metrics.
        if perf and _is_configured_model_server(self._uri):
            # The engine's own reference: rebinding the public name redirects nothing (R389)
            from ai.web.metrics import _metrics

            _metrics._add_engine_time(perf)

        return body

    async def _send_command_with_perf(
        self, command: str, arguments: Dict[str, Any], retry_on_error: bool
    ) -> Tuple[Any, Optional[Dict[Any, Any]]]:
        """Run ``_send_command_async`` and return its body with any verified wire ``perf`` snapshot."""
        slot: List[Dict[Any, Any]] = []
        token = _CURRENT_WIRE_PERF.set(slot)
        try:
            body = await self._send_command_async(command, arguments, retry_on_error)
        finally:
            _CURRENT_WIRE_PERF.reset(token)
        return body, (slot[0] if slot else None)

    async def _request_command(self, request: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[Dict[Any, Any]]]:
        """Send one command request and return ``(response, wire_perf)`` from the bound transport."""
        seq = request.get('seq') if isinstance(request, dict) else None
        tracked = isinstance(seq, int) and not isinstance(seq, bool)
        if tracked:
            self._command_seqs.add(seq)
        try:
            response = await super().request(request)
        finally:
            record = self._wire_perf.pop(seq, None) if tracked else None
            if tracked:
                self._command_seqs.discard(seq)
        wire_perf = record[1] if record is not None and record[0] is response else None
        return response, wire_perf

    async def _send_command_async(self, command: str, arguments: Dict[str, Any], retry_on_error: bool) -> Any:
        """
        Send command asynchronously with retry logic (internal use only).

        Distinguishes between transport errors (connection dropped, WebSocket
        failure) and server-reported errors (valid response with success=false).
        Only transport errors trigger reconnection and retry — server errors
        propagate immediately since retrying the same request won't help.
        """
        try:
            # Send the DAP request over WebSocket.  Transport-level failures
            # (connection dropped, WebSocket error) raise here and are caught
            # by the except below for retry.
            response, wire_perf = await self._request_command(
                self.build_request(command, arguments={**arguments, 'model_id': self.model_id})
            )
        except BaseException as e:
            # Transport-level failure — reconnect and retry once if allowed
            print(f'[MODEL_CLIENT] Transport error for "{command}": {e}')

            if not retry_on_error:
                raise

            # Reconnect to the model server and reload the model
            await self._connect_and_load()

            # Retry the command once after successful reconnection
            print(f'[MODEL_CLIENT] Retrying command "{command}" with model_id={self.model_id}')
            try:
                response, wire_perf = await self._request_command(
                    self.build_request(command, arguments={**arguments, 'model_id': self.model_id})
                )
            except BaseException as retry_error:
                print(f'[MODEL_CLIENT] Retry failed for "{command}": {retry_error}')
                raise

        # Check if the server returned an error in the response.
        if not response.get('success', True):
            error_msg = response.get('message', 'Unknown error')
            raise RuntimeError(f'Command failed: {error_msg}')

        if wire_perf is not None:
            slot = _CURRENT_WIRE_PERF.get()
            if slot is not None:
                slot.append(wire_perf)

        return response.get('body', {})
