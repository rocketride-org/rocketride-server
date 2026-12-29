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
Pipeline Execution Management for RocketRide Client.

This module provides pipeline execution capabilities including starting, monitoring,
and terminating RocketRide processing pipelines. Pipelines are the core processing
units in RocketRide that handle data transformation, analysis, and AI operations.

Key Features:
- Start pipelines from configuration files or objects
- Monitor pipeline execution status and progress
- Terminate running pipelines when needed
- Support for various pipeline configurations
- Custom arguments and threading options

Usage:
    # Start a pipeline from a configuration file
    token = await client.use(filepath="text_processor.json")

    # Start with custom parameters
    result = await client.use(
        filepath="data_analyzer.json",
        threads=4,
        args=["--verbose", "--output-format=json"]
    )

    # Monitor pipeline status
    status = await client.get_task_status(token)
    print(f"Pipeline state: {status['state']}")

    # Terminate if needed
    await client.terminate(token)
"""

import asyncio
import json
import copy
import os
import sys
import warnings
from typing import Dict, Any, List, Optional, Union
from .._json_numbers import (
    parse_finite_float,
    refuse_nonfinite,
    refuse_underflowing_literals,
    reject_json_constant,
)
from ..core import CommandException, DAPClient
from ..core.constants import FEATURE_ONE_FRAME, SUBMIT_INLINE_MAX
from ..core.exceptions import PipeException
from .data import cancelled_error
from ..types.pipeline import SUBMIT_RESULT, AppPipeRef, PipelineConfig, PipelineTraceLevel
from ..types.task import TASK_STATUS

try:
    import json5
except ImportError:
    json5 = None


def _app_argument(app: AppPipeRef) -> Dict[str, Any]:
    """
    The wire form of an app's own pipe, named by reference: ``{appId, pipe, version}``, all three.

    Args:
        app: The call's ``app``.

    Returns:
        The ``app`` argument the server takes.

    Raises:
        ValueError: ``app`` is not a dict, ``pipe`` is empty, or ``appId`` or ``version`` is missing.
    """
    if not isinstance(app, dict):
        raise ValueError("app is {'appId', 'pipe', 'version'}")
    pipe, app_id, version = app.get('pipe'), app.get('appId'), app.get('version')
    if not isinstance(pipe, str) or not pipe:
        raise ValueError("app['pipe'] is required: the path of one of the app's .pipe files")
    if not isinstance(app_id, str) or not app_id or isinstance(version, bool) or not isinstance(version, int):
        # The same text as the TypeScript client: what to pass, and no claim about who fills it
        raise ValueError(
            "app needs 'appId' and 'version' (an integer): pass the app's registry name (developerId.slug) "
            'and a deployed version the server serves you; a dev preview has no version unless the app names one'
        )
    return {'appId': app_id, 'pipe': pipe, 'version': version}


def _refuse_beside_app(**options: Any) -> None:
    """
    Refuse what never rides beside ``app``: the pipe is the app's version's, so neither renamed (``token``) nor named for another app (``app_id``).

    Args:
        options: The call's ``token`` and ``app_id``.

    Raises:
        ValueError: Naming the first one set.
    """
    for name, value in options.items():
        if value is not None:
            raise ValueError(
                f"An app's own pipe (app) takes no {name}: the server loads it from the app's version, under the app named in app"
            )


def _refuse_beside_token(**options: Any) -> None:
    """
    Refuse what never rides beside a ``token`` on ``submit()``: the token names a pipeline already running, so nothing that names, starts or attributes one applies to it.

    Args:
        options: The call's ``source``, ``threads``, ``args``, ``ttl``, ``app_id`` and ``sent_from``.

    Raises:
        ValueError: Naming the first one set.
    """
    for name, value in options.items():
        if value is not None:
            raise ValueError(
                f"submit() with a token sends to a pipeline already running, so it takes no {name}: pass the pipeline's name instead"
            )


class ExecutionMixin(DAPClient):
    """
    Provides pipeline execution capabilities for the RocketRide client.

    This mixin adds the ability to start, monitor, and control RocketRide pipelines.
    Pipelines are processing workflows that can handle data transformation,
    analysis, AI operations, and other tasks defined in configuration files.

    Pipeline execution follows this pattern:
    1. Start a pipeline with use() - returns a token
    2. Send data to the pipeline using the token
    3. Monitor progress with get_task_status()
    4. Terminate if needed with terminate()

    This is automatically included when you use RocketRideClient, so you can
    call methods like client.use() and client.get_task_status() directly.
    """

    def __init__(self, **kwargs):
        """Initialize pipeline execution capabilities."""
        super().__init__(**kwargs)

    async def _read_pipeline_file(self, filepath: str) -> Dict[str, Any]:
        """
        Load a ``.pipe`` / JSON / JSON5 pipeline file, unwrapping ``{"pipeline": {...}}``.

        Raises:
            FileNotFoundError: The file does not exist.
        """

        def _load_pipeline_config(path: str):
            with open(path, 'r', encoding='utf-8') as file:
                if json5:
                    # json5 reads NaN and Infinity as its own syntax and takes no parse hooks, so
                    # the numbers are judged after the parse: refuse_nonfinite on the document for
                    # the non-finite ones, and the file's own TEXT for an underflow, which the
                    # document cannot show (1e-400 is 0.0 by then, and so is a plain 0). The text is
                    # read here rather than handed to json5.load so the scan has it; json5.load does
                    # the same read.
                    content = file.read()
                    parsed = json5.loads(content)
                    refuse_nonfinite(parsed)
                    refuse_underflowing_literals(content)
                else:
                    # The same policy every other reader of a .pipe takes, at the parse.
                    parsed = json.load(file, parse_float=parse_finite_float, parse_constant=reject_json_constant)
            return parsed.get('pipeline', parsed) if isinstance(parsed, dict) else parsed

        try:
            if hasattr(asyncio, 'to_thread'):
                return await asyncio.to_thread(_load_pipeline_config, filepath)
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(None, _load_pipeline_config, filepath)
        except FileNotFoundError as err:
            raise FileNotFoundError(
                f"Pipeline file not found: '{filepath}'. Please provide a valid file path or use inline pipeline configuration."
            ) from err
        except ValueError as err:
            # A number the policy refuses, or a syntax error: the file is the subject either way, as
            # it is for a missing one, and neither the walk nor the parser knows which file it was
            # handed. The CLI's reader says it the same way.
            raise ValueError(f'Invalid pipeline file {filepath!r}: {err}') from err

    async def submit(
        self,
        *,
        token: str = None,
        name: str = None,
        pipeline: Optional[PipelineConfig] = None,
        filepath: str = None,
        source: str = None,
        params: Dict[str, Any] = None,
        data: Union[str, bytes] = None,
        objinfo: Dict[str, Any] = None,
        mimetype: str = None,
        on_sse=None,
        threads: int = None,
        args: List[str] = None,
        ttl: float = None,
        pipeline_trace_level: Optional[PipelineTraceLevel] = None,
        app_id: str = None,
        app: Optional[AppPipeRef] = None,
        sent_from: str = None,
        signal: Optional[asyncio.Event] = None,
    ) -> SUBMIT_RESULT:
        """
        Run ONE request through a named or inline pipeline: ``use()`` plus one ``send()``.

        Exactly one of ``name``, ``pipeline`` or ``filepath``. A ``name`` is
        the address ``[<root>/]developerId.pipelineId[.source]``. A name call
        is resolved rung by rung: ``@me``, the teams in your team order,
        ``@org``, then ``@public``. On each rung your run there (on ``@me``,
        one you sent included) answers as it is, else that rung's
        publication starts one, before any later rung is looked at. A name
        with a ``:<version>`` (``acme.docBrain:2``) is always answered by a
        run of that published version, never by a run you sent or your Play
        run, which are left as they are and keep answering your calls that
        name no version. Different versions can be live at once, each on a
        run of its own. A rooted name walks only the rung its root names and never falls
        through: ``@me/``, ``@public/``, ``@<team>/`` or ``=team/<tid>/``
        (one of your teams).

        A ``pipeline``/``filepath`` runs as your own run, on ``@me``, by the
        same rules as ``use()``: nothing serves the pipe for you, and a new
        run starts (``converged: 'started'``); your run of it runs the same
        pipeline, and it answers as it is; it runs another pipeline, and it
        is restarted in place with the one you sent, keeping its ``token``,
        except your Play run, which answers as it runs (both
        ``converged: 'none'``). A run you reached by name from a
        published pipe becomes your own run of the pipeline you sent. Only
        your own run is ever changed by what you send. ``project_id`` is
        REQUIRED on a spec call (``invalid_argument`` naming the field).

        The pipeline stays up after the call and expires on its idle ttl.
        ``ttl`` and ``app_id`` apply to spec calls only; a name call ignores
        them and lists them in ``ignored``. Runs of the same pipeline shape
        and node versions share one engine on standard settings: on a shared
        engine ``threads`` and ``args`` are not applied and are listed in
        ``ignored``. The builder's Play runs on an engine of its own, where
        they apply. Credit and your
        organization's limit on active runs are checked as on ``use()``.
        ``app_id`` names the app a spec is run for, exactly as on ``use()``:
        attribution only, the server runs the spec in the app's namespace
        and stamps the usage with it; a named pipeline's usage is attributed
        to its own publication, whoever calls it. An ``app`` (an app's own
        pipe, by reference, as on ``use()``) is a spec call the server loads
        from the app's version.

        Data up to ``SUBMIT_INLINE_MAX`` bytes travels inline in the one
        request; larger data streams through a pipe on the control the
        server answered with (same result). A call with ``on_sse`` goes
        inline to a server that names one-frame requests among its login
        answer's ``serverFeatures`` (it stamps the request's events with the
        request's number); to any other it streams.

        A ``token`` (the control id of a pipeline already running, or an
        address the open resolves, as ``send()`` and ``chat()`` take it) sends
        the data to that pipeline exactly as ``send()`` does: in one request
        to a server that names one-frame requests among its features and when
        it fits in ``SUBMIT_INLINE_MAX``, else through a pipe. Nothing is
        resolved or started, so the result is the close body alone, with no
        stamps, and ``data`` is required; ``source``, ``threads``, ``args``,
        ``ttl``, ``app_id`` and ``sent_from`` do not apply and are refused.

        A ``signal`` cancels the request when it is set, on every form (token, name, pipeline,
        filepath, app) and whichever way the data went: the one request (``rrext_submit``, or a
        token's ``process``) is cancelled by its number (one cancel frame, never resent), whether
        the server is still resolving or starting the pipeline or already running it; a pipe by
        its own ``cancel()``. The call then waits for that cancel's answer, not the request's:
        landed, or not answered within the client's ``request_timeout`` (30 s,
        ``CANCEL_ANSWER_MS``, without one; the error then says the server did not confirm
        the cancel), it raises
        ``PipeException`` code ``TASK_CANCELLED`` at once, and the request's own answer is
        dropped; refused, because the request had gone too far to stop, the request's answer is
        what it returns. The caller's task cancelled (an ``asyncio.wait_for`` running out) is a
        cancel too: its cancellation is raised at once, and the same one cancel goes on its own.
        A pipeline the call started stays, as it does when a call fails: it expires on its own
        idle ttl. A signal already set sends nothing and raises the same ``PipeException``.

        Args:
            token: The control id of a running pipeline, or its address (XOR
                with name/pipeline/filepath/app).
            name: The pipeline's address (XOR with pipeline/filepath).
            pipeline: An inline flat PipelineConfig (XOR; ``project_id`` required).
            filepath: A ``.pipe``/JSON file, loaded here (XOR).
            source: The entry component; overrides the address's third segment.
            params: Per-call parameter values by public name.
            data: The payload (str is sent as UTF-8).
            objinfo: Object metadata for the payload.
            mimetype: The payload's MIME type. Omitted, a string payload is sent as
                ``text/plain`` and bytes as ``application/octet-stream``, whether the payload
                travels inline or through a pipe.
            on_sse: async ``callback(type, data)`` for the request's SSE events.
            threads: Engine threads (not applied on a shared engine, where
                they are listed in ``ignored``; the builder's Play runs on an
                engine of its own, where they apply).
            args: Engine arguments (not applied on a shared engine, where
                they are listed in ``ignored``; the builder's Play runs on an
                engine of its own, where they apply).
            ttl: Idle ttl in seconds (spec calls only).
            pipeline_trace_level: Trace level for this pipeline's requests
                (``'none'``, ``'metadata'``, ``'summary'``, ``'full'``).
            app_id: The app the spec is run for, ``developerId.slug`` (spec
                calls only; sent as ``appId``).
            app: An app's own pipe, by reference (XOR):
                ``{'appId', 'pipe', 'version'}``.
            sent_from: The app whose code sent this run, ``developerId.slug``
                (spec and ``app`` calls only; sent as ``sentFrom``), exactly
                as on ``use()``. Leave it unset outside the shell.
            signal: An ``asyncio.Event`` that cancels the request when it is set.

        Returns:
            SUBMIT_RESULT: the pipe close body plus ``token`` (the control
            id: opaque, transient, valid for the life of the control; never
            persist it), ``address``, ``resolved``, ``team`` (on ``@team``),
            ``version`` (not on a pipeline you sent), ``engineKey``,
            ``converged``, ``ignored`` and, for a spec run started for an
            app, ``appId``. By ``token``: the close body alone, as ``send()``
            returns it.

        Raises:
            ValueError: Not exactly one of name/pipeline/filepath/app/token, an
                ``app`` that lacks a member or comes with ``app_id``, a
                ``token`` without ``data`` or with an option that does not
                apply to it, data that is neither str nor bytes, or a pipeline holding NaN,
                inf or -inf (named by its path, before anything is sent).
            PipeException: Code ``TASK_CANCELLED`` when ``signal`` was already
                set or cancelled the request (its cancel landed or went unanswered).
            RuntimeError: The server refused (not found, missing
                ``project_id``, permission ...), or does not support
                ``submit``.

        ``submit()`` adds no deadline of its own and neither does the
        server: the request runs until the pipeline answers or fails. A
        ``request_timeout`` configured on the client still applies, as the
        caller's own bound. To stop a request, pass a ``signal`` and set it.

        Example:
            result = await client.submit(name='acme.docBrain', data='What is in this file?')
            print(result['resolved'], result['answers'])

            # The same request to the run that answered, by its token
            again = await client.submit(token=result['token'], data='And this one?')
        """
        # Step 1: exactly one of name / pipeline / filepath / app / token
        if sum(value is not None for value in (name, pipeline, filepath, app, token)) != 1:
            raise ValueError('Pass exactly one of name, pipeline, filepath or app (or the token of a running pipeline)')
        if app is not None:
            _refuse_beside_app(app_id=app_id)
        if token is not None:
            _refuse_beside_token(source=source, threads=threads, args=args, ttl=ttl, app_id=app_id, sent_from=sent_from)
        # A signal already set: nothing is read, resolved or sent
        if signal is not None and signal.is_set():
            raise cancelled_error()
        # Read before the encode re-binds ``data``: the type below is decided by what the CALLER
        # passed, and after this line a string payload is indistinguishable from bytes
        sent_text = isinstance(data, str)
        if isinstance(data, str):
            data = data.encode('utf-8')
        elif data is not None and not isinstance(data, bytes):
            raise ValueError('data must be either a string or bytes')

        # Step 1b: a token names a pipeline already running, so nothing is resolved: the data goes
        # to it as send() sends it, in one request to a server that names the one-frame request
        # among its features and when it fits, else through a pipe of its own. The type follows
        # the rule below: a string with none is text
        if token is not None:
            if data is None:
                raise ValueError(
                    'submit() with a token needs data: the pipeline is already running, so there is nothing to start'
                )
            token_type = mimetype if mimetype is not None else ('text/plain' if sent_text else None)
            if len(data) <= SUBMIT_INLINE_MAX and self._one_frame():
                return await self._process(
                    token,
                    self._objinfo_with_size(objinfo, len(data)),
                    token_type,
                    data,
                    params,
                    on_sse,
                    pipeline_trace_level=pipeline_trace_level,
                    signal=signal,
                )
            return await self._send_through_pipe(
                token,
                data,
                objinfo,
                token_type,
                on_sse,
                params,
                pipeline_trace_level=pipeline_trace_level,
                signal=signal,
            )

        # Step 2: the request arguments
        arguments: Dict[str, Any] = {}
        if name is not None:
            arguments['name'] = name
        elif app is not None:
            arguments['app'] = _app_argument(app)
        else:
            spec = await self._read_pipeline_file(filepath) if filepath is not None else pipeline
            spec = spec.get('pipeline', spec) if isinstance(spec, dict) else spec
            # json.dumps would send a non-finite setting as a NaN/Infinity literal the server accepts:
            # refused, by where it is, before anything is sent
            refuse_nonfinite(spec, subject='the pipeline')
            arguments['pipeline'] = copy.deepcopy(spec)
        # A string payload with no type is text on EVERY path. ``send()`` applies that rule in the
        # branch that encodes a string, which covers the streaming path below; the inline path
        # never reached it -- a ``mimetype`` of None is dropped from the arguments and the server
        # fills ``application/octet-stream``, so the same call meant text or binary depending on
        # whether the payload happened to fit inline. Bytes keep the server's default, because
        # there nothing can be detected without reading the payload, and an explicit ``mimetype``
        # still wins.
        sent_type = mimetype if mimetype is not None else ('text/plain' if sent_text else None)
        optional = {
            'source': source,
            'params': params,
            'objinfo': objinfo,
            'mimetype': sent_type,
            'threads': threads,
            'args': args,
            'ttl': ttl,
            'pipelineTraceLevel': pipeline_trace_level,
            'appId': app_id,
            'sentFrom': sent_from,
        }
        arguments.update({key: value for key, value in optional.items() if value is not None})

        # Step 3: inline in one request, unless the SDK must stream. No
        # deadline on either side: the request runs until the pipeline
        # answers or fails. A call with an SSE callback goes inline only to a
        # server that stamps a one-frame request's events with the request's
        # number (it names the feature in its login answer); to any other it
        # streams, as it always did
        connected = getattr(self, '_connect_result', None) or {}
        sse_inline = on_sse is None or FEATURE_ONE_FRAME in (connected.get('serverFeatures') or ())
        inline = data is not None and sse_inline and len(data) <= SUBMIT_INLINE_MAX
        if inline:
            arguments['data'] = data
        # Set while a filepath was read: nothing is sent
        if signal is not None and signal.is_set():
            raise cancelled_error()
        message = self.build_request(command='rrext_submit', arguments=arguments)
        if self._on_trace:
            self._on_trace(self.TRACE_REQUEST, message)
        # The inline request's SSE events reach on_sse by the request's own
        # number, registered before the request goes out
        seq = message.get('seq')
        listening = inline and on_sse is not None and isinstance(seq, int)
        if listening:
            self._register_sse_request(seq, on_sse)
        try:
            # A signal set while the submit is out cancels it by its number, whatever the server is doing
            # with it (resolving, starting the pipeline, running it); that cancel's answer decides
            response = await self._request_cancellable(message, None, signal)
        finally:
            if listening:
                self._unregister_sse_request(seq)
        if self.did_fail(response):
            if self._on_trace:
                self._on_trace(self.TRACE_ERROR, response)
            reason = response.get('message', 'process failed')
            if reason.startswith('Unsupported command: rrext_submit'):
                raise RuntimeError('This server does not support submit(); upgrade the server')
            # A PipeException (a RuntimeError) carries the server's code:
            # SUBSCRIPTION_REQUIRED, OUT_OF_CREDITS, TASK_*
            raise PipeException({**response, 'message': reason})
        if self._on_trace:
            self._on_trace(self.TRACE_SUCCESS, response)
        stamps = response.get('body') or {}
        if inline or data is None:
            return stamps

        # Step 4: stream on the control the server answered with: its id
        # rides the token slot, so the data path lands on that control
        # without a second resolution. The call's trace level rides the
        # pipe's open, as it rode the inline request: a named control's own
        # level is the publication's, so the open is where the caller's binds
        # The signal cancels the pipe from here, as on a token call (set since the answer: nothing is opened)
        result = await self._send_through_pipe(
            stamps['token'],
            data,
            objinfo,
            sent_type,
            on_sse,
            params,
            pipeline_trace_level=pipeline_trace_level,
            signal=signal,
        )
        return {**(result or {}), **stamps}

    async def use(
        self,
        *,
        token: str = None,
        filepath: str = None,
        pipeline: Optional[PipelineConfig] = None,
        source: str = None,
        threads: int = None,
        use_existing: bool = None,
        args: List[str] = None,
        ttl: float = None,
        pipelineTraceLevel: Optional[PipelineTraceLevel] = None,
        name: str = None,
        env: Dict[str, str] = None,
        app_id: str = None,
        app: Optional[AppPipeRef] = None,
        sent_from: str = None,
    ) -> Dict[str, Any]:
        """
        Start an RocketRide pipeline for processing data.

        This is your main method for starting pipelines. Pipelines define how your
        data will be processed - they can analyze text, extract information, perform
        AI operations, transform data formats, and more.

        You can start pipelines from:
        - Configuration files (JSON or JSON5 format, including ``.pipe`` files)
        - Pipeline configuration objects (dictionaries)
        - Both with custom parameters and arguments

        When loading from a file via ``filepath``, the client automatically unwraps
        ``.pipe`` files that use the ``{ "pipeline": { ... } }`` wrapper format. If the
        file contains a top-level ``pipeline`` key, the inner object is extracted;
        otherwise the file content is used as-is.

        When passing a ``pipeline`` dict directly, provide a flat PipelineConfig with
        ``components``, ``source``, and ``project_id`` at the top level — do NOT wrap
        it in ``{ "pipeline": { ... } }``. ``project_id`` is REQUIRED: a spec
        without one is refused with ``invalid_argument`` naming the field.

        No environment values go with the pipeline: nothing fills a ``${...}``
        in a pipeline, which is text like any other in its setting.

        A pipeline you send runs as your own run, on ``@me``. The server
        answers the call with what already serves that pipe for you:

        - Nothing serves it: a new run of yours starts (``converged:
          'started'``, ``reused: False``).
        - Your run of the pipe runs the same pipeline: it answers as it is,
          and the same ``token`` comes back.
        - Your run of the pipe runs another pipeline: it is restarted in
          place with the one you sent, with this call's ``ttl`` and
          ``pipelineTraceLevel``. It keeps its ``token`` and your monitors;
          requests already open finish on what they opened on. A run you
          reached by name from a published pipe becomes your own run of the
          pipeline you sent.

        In the last two cases the reply has ``converged: 'none'`` and
        ``reused: True``. Only your own run is ever changed by what you send:
        other people's runs of the same pipe are never touched.

        "The same pipeline" compares the resolved configuration, the roots,
        the parameters, the pipeline's shape and the version of every node.
        The name, description, layout, notes, ``ttl`` and
        ``pipelineTraceLevel`` are not compared.

        Runs of the same pipeline shape and node versions share one engine,
        whoever started them. A shared engine runs on standard settings: the
        ``threads`` and ``args`` you pass are not applied, and the reply
        lists them in ``ignored``. The builder's Play runs on an engine of
        its own, where they apply. While your Play run of a pipe is live, it
        answers your other calls for that pipe as it is, except a call by name
        that names a version, with ``pipeline`` in ``ignored`` when the
        pipeline differs. A pipeline whose source drives
        itself (a scan or a listener) keeps an engine of its own, paid by its
        owner.

        Every start and restart checks your organization's credit, and is
        refused with ``OUT_OF_CREDITS`` when it has none left. A call that
        would start a new run is refused with ``TASK_ENGINE_UNAVAILABLE``
        when your organization already has as many active runs as its plan
        allows; the message names the limit. An idle run counts until its
        ttl ends. Open source sets no such limit.

        An app that runs its own pipeline passes its ``app_id`` (its registry
        name, ``developerId.slug``). It is attribution only: the server
        checks its grammar, runs the spec in the APP's developer namespace
        (so ``address`` reads ``<app developerId>.pipelineId.source``, and an
        organization that has claimed no developer id can still run a store
        app's pipeline) and stamps the usage with the app. You pay for the
        run exactly as without it. A control started for an app is that
        app's alone: the same spec without ``app_id``, or with another one,
        is another control.

        This client never adds ``app_id`` itself: pass it on every spec call
        made for an app. (In a browser app on the shell, the TypeScript client
        the app gets from ``useShellConnection()`` adds it; a Python client has
        no app to take it from.)

        An app runs its OWN pipe by reference with ``app`` in place of
        ``pipeline``/``filepath``:
        ``use(app={'appId': 'store.viewer', 'pipe': 'pipelines/summarize.pipe', 'version': 3})``.
        The server loads the pipe from that version of the app, which must be
        one it serves you, and runs it only when it is one of the ``.pipe``
        files the version shipped, unchanged since deploy. A body-sent run of
        the same app never shares its control. A version deployed before apps
        recorded their pipes is refused until it is redeployed. No ``token``
        or ``app_id`` goes with ``app``; this client fills nothing, so pass
        all three members.

        Each node that takes a connection uses the one its config names
        (``"connection": "<name>"``), found as your own, else your home
        team's, else the organization's. A node that names none, a name that
        finds no connection, and a connection that is disabled or does not
        allow what the node asks for refuse the start with
        ``TASK_AUTH_REQUIRED``, every such node listed in the exception's
        ``missing``.

        Args:
            token: Overrides the pipeline-id segment of the task address (the
                ``project_id`` of the spec): the run is addressed
                ``developerId.<token>.source``. One segment of letters, digits,
                ``_`` and ``-``. Not a credential, and NOT the value the
                result's ``token`` carries: the developer id and the owner
                come from the account
            filepath: Path to a ``.pipe`` or JSON/JSON5 pipeline configuration file
            pipeline: Flat PipelineConfig dict (components, source, project_id at top level)
            source: Override the source specified in the pipeline config
            threads: Number of processing threads to use. Not applied on a
                shared engine, where it is listed in ``ignored``; the
                builder's Play runs on an engine of its own, where it applies
            use_existing: Validate and resolve the submitted pipeline, then
                attach to your run already live for this ``(project_id, source)``
                as it runs, whatever its pipeline (the result's ``reused`` flag
                says it happened; ``ignored`` lists ``pipeline`` when it runs
                another one)
            args: Command-line style arguments to pass to the pipeline. Not
                applied on a shared engine, where they are listed in
                ``ignored``; the builder's Play runs on an engine of its own,
                where they apply
            ttl: Time-to-live in seconds for idle pipelines (optional, server default
                if not provided; use 0 for no timeout)
            pipelineTraceLevel: Pipeline trace level ('none', 'metadata', 'summary',
                'full'). When set to anything but 'none', the run emits flow events
                and records per-object traces ('none' produces neither); read them with a 'flow' monitor subscription or the run-log
                trace calls. The result has no '_trace' field.
            env: Deprecated and ignored, never sent: a pipeline reads no
                environment, so a value is typed into the node or comes from
                an Agent Connection. Passing one warns (``FutureWarning``)
                and is named in the result's ``ignored``.
            app_id: The app this pipeline is run for: its registry name
                ``developerId.slug`` (sent as ``appId``). Omit it outside an app
            app: An app's own pipe, by reference, in place of ``pipeline``/
                ``filepath``: ``{'appId', 'pipe', 'version'}`` (see above)
            sent_from: The app whose code sent this run, ``developerId.slug``
                (sent as ``sentFrom``). The shell sets it on every run an
                app's client sends; the server keeps it on the run, and a run
                sent from an app published outside your organization asks for
                consent before it uses your connections. The mark is a
                convention, not a boundary: an app's code runs in the shell's
                own page and can send a run without it, which is then yours,
                so it labels the runs of honest apps and cannot stop a hostile
                one. Leave it unset outside the shell

        Returns:
            Dict containing:
            - token: The CONTROL ID (str): an opaque transient handle, valid
              for the life of the control, that send/pipe/terminate/
              get_task_status and the monitor verbs take. Never persist it:
              it dies with the control (a terminate, its idle ttl); a
              restart keeps the control and its id
            - address: The task address ``developerId.pipelineId[.source]``,
              the stable identity, beside the id
            - appId: The app the run was started for, when ``app_id`` was passed
            - reused, converged: whether a run of yours answered (``True``,
              ``'none'``) or this call started one (``False``, ``'started'``)
            - ignored: what of the call was not applied
            - credentials: the connection each node uses, by node id
              (a ``NodeConnection``: ``{id, name, level}``)
            - Additional pipeline startup information

        Raises:
            ValueError: If not exactly one of filepath, pipeline or app is
                provided, ``app`` lacks a member, ``token`` or ``app_id``
                rides beside it, API key missing, or the pipeline holds
                NaN, inf or -inf (named by its path, before anything is sent)
            RuntimeError: If pipeline execution fails to start. An
                ``app_id`` that is not ``developerId.slug`` is refused with
                the server's code ``TASK_INVALID_ARGUMENT``; a node that
                cannot run on the connection it names, with
                ``TASK_AUTH_REQUIRED`` (a ``CommandException``, each such
                node in ``missing``)
            FileNotFoundError: If filepath doesn't exist
            json.JSONDecodeError: If configuration file has invalid JSON

        Example:
            # Start from a .pipe file (wrapper is automatically unwrapped)
            result = await client.use(filepath='chat.pipe')
            token = result['token']

            # Send data to the pipeline
            response = await client.send(token, "Analyze this text")

            # Start with custom parameters
            result = await client.use(
                filepath='data_processor.pipe',
                threads=8,                    # Use 8 processing threads
                args=['--verbose'],           # Enable verbose logging
                source='custom_input'         # Override input source
            )

            # Reuse an existing pipeline
            result = await client.use(filepath='chat.pipe', use_existing=True)

            # Start from a flat Python configuration
            config: PipelineConfig = {
                'schema': 2,
                'project_id': 'e30fee74-0f71-4af2-8dab-5d89deee8f84',
                'source': 'webhook_1',
                'components': [
                    {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}},
                    {'id': 'llm_openai_1', 'provider': 'rocketride.llm_openai', 'config': {'model': 'gpt-4o'},
                     'input': [{'from': 'webhook_1', 'lane': 'questions'}]},
                    {'id': 'response_answers_1', 'provider': 'rocketride.response_answers', 'config': {'laneName': 'answers'},
                     'input': [{'from': 'llm_openai_1', 'lane': 'answers'}]}
                ]
            }
            result = await client.use(pipeline=config)

            # This pipeline takes questions, so ask through chat(); a string
            # given to send() is plain text, which nothing here listens for
            question = Question()
            question.addQuestion('Summarize the quarterly report')
            response = await client.chat(token=result['token'], question=question)

        Pipeline Configuration Format (PipelineConfig):
            {
                "schema": 2,
                "source": "entry_component_id",
                "project_id": "unique-guid",
                "components": [
                    {"id": "comp_1", "provider": "rocketride.webhook", "config": {...}},
                    {"id": "comp_2", "provider": "rocketride.llm_openai", "config": {...},
                     "input": [{"from": "comp_1", "lane": "questions"}]}
                ]
            }

        Tips:
            - JSON5 files support comments and trailing commas for easier editing
            - Use threads parameter for CPU-intensive operations
            - Custom args are passed to pipeline steps that support them
            - The returned token (the control id) is needed for all data operations with this pipeline
        """
        # Validate required parameters
        if app is not None:
            if pipeline is not None or filepath is not None:
                raise ValueError('Pass exactly one of pipeline, filepath or app')
            _refuse_beside_app(token=token, app_id=app_id)
        elif pipeline is not None and filepath is not None:
            # Both given: one of them would be run and the other ignored without a word
            raise ValueError('Pass exactly one of pipeline, filepath or app')
        elif pipeline is None and not filepath:
            raise ValueError('Pipeline configuration or file path is required and must be specified')

        # Asked once: the caller may change the dictionary while the call is awaited
        env_ignored = bool(env)
        if env_ignored:
            # FutureWarning, which Python shows by default: a DeprecationWarning raised
            # for an imported file is hidden. The message names the caller's line, and the
            # warning is not raised at it (stacklevel): Python then prints the text of that
            # line, which may hold the env itself. No name or value of env is printed
            caller = sys._getframe(1)
            warnings.warn(
                f'{caller.f_code.co_filename}:{caller.f_lineno}: use(env=...) is ignored: a pipeline reads no '
                'environment. Type the value into the node, or use an Agent Connection.',
                FutureWarning,
            )

        # Build execution request with all parameters: the pipeline (a deep
        # copy, its source overridden when one is passed), or the app pipe the
        # server loads, whose source override rides as an argument
        arguments: Dict[str, Any] = {'args': args or []}
        if app is not None:
            arguments['app'] = _app_argument(app)
            if source is not None:
                arguments['source'] = source
        else:
            # Load pipeline configuration from file if needed
            if pipeline is None:
                pipeline_config = await self._read_pipeline_file(filepath)
            else:
                # Keep behavior consistent with filepath-based loading
                pipeline_config = pipeline.get('pipeline', pipeline) if isinstance(pipeline, dict) else pipeline

            # json.dumps would send a non-finite setting as a NaN/Infinity literal the server accepts:
            # refused, by where it is, before anything is sent
            refuse_nonfinite(pipeline_config, subject='the pipeline')

            # Create a deep copy to avoid modifying the original
            processed_config = copy.deepcopy(pipeline_config)

            # Override source if specified
            if source is not None:
                processed_config['source'] = source
            arguments['pipeline'] = processed_config

        # Add TTL if provided (server uses its default if not specified)
        if ttl is not None:
            arguments['ttl'] = ttl

        # Add optional parameters if specified
        if token is not None:
            arguments['token'] = token
        if threads is not None:
            arguments['threads'] = threads
        if use_existing is not None:
            arguments['useExisting'] = use_existing
        if pipelineTraceLevel is not None:
            arguments['pipelineTraceLevel'] = pipelineTraceLevel
        # The app the spec is run for: the server stamps the run with it
        if app_id is not None:
            arguments['appId'] = app_id
        # The app whose code sent the run: the server keeps it on the run
        if sent_from is not None:
            arguments['sentFrom'] = sent_from

        # Derive display name from filepath if not explicitly provided
        effective_name = name
        name_source = filepath or (app or {}).get('pipe')
        if effective_name is None and name_source:
            base = os.path.basename(name_source)
            if base.endswith('.pipe'):
                base = base[: -len('.pipe')]
            effective_name = base
        if effective_name is not None:
            arguments['name'] = effective_name

        # Send execution request to server
        response_body = await self.call('execute', **arguments)

        # Extract and validate response: the token slot carries the control id
        control_id = response_body.get('token', '')

        if not control_id:
            raise RuntimeError('Server did not return a control id in successful response')

        self.debug_message(f'Pipeline execution started successfully, control id: {control_id}')
        if env_ignored:
            # It is never sent, so the server cannot name it
            response_body = {**response_body, 'ignored': [*(response_body.get('ignored') or []), 'env']}
        return response_body

    async def terminate(self, token: str) -> None:
        """
        Terminate a running pipeline.

        Stops the execution of a pipeline gracefully. The pipeline will complete
        any currently processing items but won't accept new data. Use this when
        you need to stop a long-running or problematic pipeline.

        Args:
            token: The control id of the pipeline to terminate (a ``use()``/
                ``submit()`` result's ``token``). The control is removed at
                once; its id is dead afterwards

        Raises:
            RuntimeError: If termination fails
            ValueError: If token is invalid

        Example:
            # Start a pipeline
            result = await client.use(filepath="long_processor.json")
            token = result['token']

            # Send some data
            await client.send(token, "Process this")

            # Terminate if needed (perhaps user cancelled)
            try:
                await client.terminate(token)
                print("Pipeline terminated successfully")
            except RuntimeError as e:
                print(f"Failed to terminate pipeline: {e}")

        Notes:
            - Termination is graceful - current operations complete
            - The pipeline becomes unusable after termination
            - You'll need to start a new pipeline for further processing
            - Termination is final - pipelines cannot be restarted
        """
        # Send termination request
        await self.call('terminate', token=token)

    async def get_tasks(self) -> List[Dict[str, Any]]:
        """
        List the caller's active tasks.

        Returns the tasks visible to the authenticated user (running and
        recently completed pipeline executions), as reported by the server.

        Returns:
            List of task descriptor dictionaries. Each row carries the
            control id (``controlId``) beside its ``address``, plus display
            fields such as name, state, and timing; the exact field set is
            server-defined.

        Raises:
            RuntimeError: If the server signals failure.

        Example:
            tasks = await client.get_tasks()
            for task in tasks:
                print(task.get('token'), task.get('name'))
        """
        # Fetch the task list and unwrap the rows
        body = await self.call('rrext_get_tasks')
        return body.get('tasks', [])

    async def restart(
        self,
        *,
        project_id: str,
        source: str,
        pipeline: PipelineConfig,
        token: Optional[str] = None,
        team_id: str = '',
        sent_from: Optional[str] = None,
    ) -> None:
        """
        Restart a running pipeline with a new configuration.

        The new pipeline goes on the control ``token`` names IN PLACE, in one
        server round-trip: the control and its id stay, so keep sending to
        the id you hold and keep your monitors. Nothing is started by the
        restart: when the new pipeline needs another engine, the control's
        next request starts it (the control reads stopped until then).
        Requests already open finish on what they opened on. The IDEs'
        Restart action is this call (Play is ``use()``).

        No environment values go with a restart: the pipeline carries its
        own settings, and the client's environment is read only for its own
        connection.

        The scope IS the kind: pass ``team_id`` to address the team's
        DEPLOYED run; omit it to address your own run of a pipeline you sent.

        Args:
            project_id: The project identifier.
            source: The source component identifier.
            pipeline: The pipeline configuration to restart with.
            token: The existing control id. Optional in the signature, as it
                was in SDK 1.x, where the server looked the run up; a
                restart now needs it, so a call without one raises before
                anything is sent. Resolve it with :meth:`get_task_token`
                first when you hold only project/source.
            team_id: Address the team's deploy run; empty for your own run of
                a pipeline you sent.
            sent_from: The app whose code sends the new pipeline,
                ``developerId.slug`` (sent as ``sentFrom``), as on ``use()``.
                A run is restarted only from where it was sent from. Leave it
                unset outside the shell.

        Raises:
            ValueError: If ``token`` is missing or empty, or the pipeline
                holds NaN, inf or -inf (named by its path, before anything
                is sent).
            RuntimeError: If the restart fails (a foreign ``token`` is
                ``permission_denied``; a run sent from another app, or from
                none, is ``invalid_argument`` naming ``sentFrom``); the
                control is then left as it was.
        """
        # Step 1: the signature keeps ``token`` optional so code written for
        # SDK 1.x still calls; the server no longer resolves the run from
        # project/source, so a missing id is refused here with the way to
        # get one
        if not token:
            raise ValueError(
                'restart() needs the control id in token: read it with get_task_token(project_id, source) first'
            )

        # Step 2: json.dumps would send a non-finite setting as a NaN/Infinity literal the server
        # accepts, so the control would restart with it: refused, by where it is, before the call
        refuse_nonfinite(pipeline, subject='the pipeline')

        # Step 3: the control to restart and the configuration it takes
        arguments: Dict[str, Any] = {
            'token': token,
            'projectId': project_id,
            'source': source,
            'pipeline': pipeline,
        }
        if team_id:
            arguments['teamId'] = team_id
        if sent_from is not None:
            arguments['sentFrom'] = sent_from

        # Step 4: one round-trip; a refusal keeps the server's code. The
        # control keeps its id, so there is nothing to return
        request = self.build_request(
            command='restart',
            arguments=arguments,
        )
        response = await self.request(request)
        if self.did_fail(response):
            raise CommandException({**response, 'message': response.get('message') or 'Restart failed'})

    async def get_task_status(self, token: str) -> TASK_STATUS:
        """
        Get the current status of a running pipeline.

        Retrieves detailed information about a pipeline's execution state,
        progress, performance metrics, and any errors. Use this to monitor
        long-running pipelines and provide user feedback.

        Args:
            token: The control id of the pipeline to check (a ``use()``/
                ``submit()`` result's ``token``); the body carries
                ``controlId`` beside the status fields

        Returns:
            Dict containing status information:
            - state: Current execution state ('starting', 'running', 'completed', 'failed', etc.)
            - progress: Progress information if available (items processed, percentage, etc.)
            - error: Error message if pipeline failed
            - started_at: When execution started (timestamp)
            - completed_at: When execution finished (timestamp, if completed)
            - performance: Processing speed and resource usage metrics
            - Additional pipeline-specific status data

        Raises:
            RuntimeError: If status retrieval fails
            ValueError: If token is invalid

        Example:
            # Start pipeline and monitor status
            result = await client.use(filepath="data_processor.json")
            token = result['token']

            # Send data to process
            await client.send(token, large_dataset)

            # Monitor until completion
            while True:
                status = await client.get_task_status(token)
                state = status.get('state')

                if state == 'running':
                    progress = status.get('progress', {})
                    print(f"Processing: {progress.get('percentage', 0):.1f}%")
                elif state == 'completed':
                    print("Pipeline completed successfully!")
                    break
                elif state == 'failed':
                    error = status.get('error', 'Unknown error')
                    print(f"Pipeline failed: {error}")
                    break

                await asyncio.sleep(1)  # Check every second

        Status States:
            - 'starting': Pipeline is initializing
            - 'running': Pipeline is actively processing data
            - 'waiting': Pipeline is waiting for more data
            - 'completed': Pipeline finished successfully
            - 'failed': Pipeline encountered an error
            - 'terminated': Pipeline was stopped by user

        Tips:
            - Poll status regularly for long-running operations
            - Check 'progress' field for completion percentage
            - Use 'error' field for detailed error information
            - Performance metrics help optimize pipeline configurations
        """
        # Send status request
        return await self.call('rrext_get_task_status', token=token)
