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
n8n tool node instance (dual: agent tool + pipeline filter).

Tool face: ``@tool_function`` methods let an agent trigger workflows and inspect
workflows/executions. Pipeline face: lane handlers POST accumulated input to a
configured workflow's webhook and emit the result downstream.

SSRF posture: the host is never agent-supplied — every request goes to the
instance's configured ``base_url``; ``workflow`` arguments are sanitised to a
plain webhook path so they can't smuggle a scheme or host.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict

from rocketlib import AVI_ACTION, Entry, IInstanceBase, tool_function

from ai.common.schema import Answer, Doc
from ai.common.utils import normalize_tool_input, require_str

from . import n8n_client
from .IGlobal import IGlobal

# n8n's default webhook payload limit (N8N_PAYLOAD_SIZE_MAX). Guard binary input
# against it with a clear error rather than a confusing 413 from n8n.
_MAX_BINARY_BYTES = 16 * 1024 * 1024


def _over_limit(subject: str) -> str:
    """
    Say that ``subject`` is over n8n's payload limit, and what to do about it.

    The cap is this node's own constant, so raising n8n's setting would not
    clear it: the only remedy named is smaller files.

    Args:
        subject: What is too large, e.g. ``'image input'``.

    Returns:
        The sentence, naming the limit in MB and the remedy.
    """
    return f'{subject} exceeds {_MAX_BINARY_BYTES // (1024 * 1024)} MB (n8n default payload limit). Send smaller files.'


def _doc_metadata(doc) -> Dict[str, Any]:
    """Best-effort, JSON-safe metadata dict from a Doc (drops private attrs)."""
    meta = getattr(doc, 'metadata', None)
    if meta is None:
        return {}
    if not isinstance(meta, dict):
        if hasattr(meta, 'model_dump'):
            meta = meta.model_dump()
        elif hasattr(meta, '__dict__'):
            meta = {k: v for k, v in vars(meta).items() if not k.startswith('_')}
        else:
            return {}
    try:
        return json.loads(json.dumps(meta, default=str))
    except (TypeError, ValueError):
        return {}


def _question_text(question) -> str:
    """Extract plain question text(s) from a Question without LLM prompt scaffolding."""
    if hasattr(question, 'questions'):
        parts = []
        for item in question.questions or ():
            text = item.get('text') if isinstance(item, dict) else getattr(item, 'text', None)
            if isinstance(text, str) and text:
                parts.append(text)
        return '\n'.join(parts)
    getter = getattr(question, 'getPrompt', None)
    if callable(getter):
        return getter() or ''
    return str(question) if question is not None else ''


class IInstance(IInstanceBase):
    """Dual node: exposes n8n as an agent tool and as a pipeline step."""

    IGlobal: IGlobal

    # This call's run options, read from its settings and the control on first use (see _run_options)
    _call_options: SimpleNamespace | None = None

    # True while the object holds lane input no flush has sent. open() sets it, so an
    # object's first flush triggers the workflow even when no input arrived, as the
    # node always did
    _unflushed: bool = True

    # Why input since the last flush was refused, or '' when none was. A refused file leaves the
    # workflow's input incomplete, so the next flush runs no workflow on what remains of it
    _refusal: str = ''

    def beginInstance(self) -> None:
        """Reset the preflight flag and create the lane input buffers."""
        self._preflight_done = False
        self._text_parts: list = []
        self._documents: list = []
        self._binary: list = []
        self._avi_buffers: dict = {}
        self._refusal = ''

    # =======================================================================
    # Shared helpers
    # =======================================================================

    def _run_options(self) -> SimpleNamespace:
        """
        This call's run options: the default workflow, the result mode and its timeouts,
        the payload mode, TLS verification and the read-only gate.

        The control holds the instance URL, the credentials and TLS verification
        (the n8n connection's, which neither the pipeline nor a call can turn off); the rest are each
        call's settings. Only the selected result mode's timeout is in the view;
        the other keeps its schema default.

        Returns:
            The options, read once per call from its settings and the control.
        """
        if self._call_options is None:
            settings = self.settings
            self._call_options = SimpleNamespace(
                default_workflow=str(settings.workflow or '').strip(),
                mode=settings.mode,
                payload_mode=settings.payloadMode,
                sync_timeout=settings.get('syncTimeout', 30),
                async_timeout=settings.get('asyncTimeout', 120),
                verify_tls=self.IGlobal.verify_tls,
                read_only=settings.readOnly,
            )
        return self._call_options

    def _preflight_once(self) -> None:
        """Probe reachability once per instance (deploy-aware error on failure)."""
        if not self._preflight_done:
            n8n_client.preflight(self.IGlobal.http, self.IGlobal.base_url, verify_tls=self._run_options().verify_tls)
            self._preflight_done = True

    def _require_write(self) -> None:
        """Raise ValueError when the node is configured read-only."""
        if self._run_options().read_only:
            raise ValueError('This operation is blocked: the node is in read-only mode.')

    @staticmethod
    def _safe_path(workflow: str) -> str:
        """Sanitise an agent-supplied workflow webhook path.

        Rejects anything that could redirect off the configured instance or
        smuggle extra request syntax — a URL scheme, an explicit host, whitespace,
        path traversal (``.``/``..`` segments), or query/fragment/backslash
        characters — so the agent can only choose a plain path on the configured
        ``base_url``.
        """
        path = (workflow or '').strip()
        if not path:
            raise ValueError('workflow (webhook path) is required')
        candidate = path.lstrip('/')
        if (
            not candidate
            or '://' in path
            or any(c.isspace() for c in path)
            or any(ch in candidate for ch in ('?', '#', '\\'))
            or candidate in ('.', '..')
            or '/./' in f'/{candidate}/'
            or '/../' in f'/{candidate}/'
        ):
            raise ValueError(f'Invalid workflow path "{path}": provide a plain webhook path, not a URL.')
        return candidate

    @staticmethod
    def _jsonsafe_tool_result(value: Any) -> Any:
        """Coerce a webhook result to the tool's advertised ``result`` schema
        (object/array/string/null).

        ``parse_response`` can hand back a binary dict carrying raw ``bytes`` or a
        bare JSON scalar (``true``/``42``); neither matches the declared schema and
        the bytes aren't even JSON-serialisable. Binary becomes a JSON-safe
        descriptor (an agent can't consume raw bytes anyway); scalars are
        stringified. Objects/arrays/strings/None pass through untouched.
        """
        if isinstance(value, dict) and value.get('__rr_binary__'):
            data = value.get('data') or b''
            return {'binary': True, 'mime': value.get('mime') or 'application/octet-stream', 'bytes': len(data)}
        if isinstance(value, bool) or isinstance(value, (int, float)):
            return json.dumps(value)
        return value

    def _run_webhook(self, workflow: str, payload: Dict[str, Any], *, test_mode: bool, files=None) -> Dict[str, Any]:
        """Trigger a webhook and shape the result (shared by tool + pipeline faces)."""
        g = self.IGlobal
        path = self._safe_path(workflow)
        self._preflight_once()

        is_async = self._run_options().mode == 'async'
        correlation_id = ''
        started_after = ''
        if is_async:
            if not g.api_key:
                raise ValueError(
                    "Async mode polls executions via the n8n public API — set the n8n connection's "
                    'API Key (X-N8N-API-KEY), or switch Result mode to sync.'
                )
            # The correlation id rides in the payload, so the webhook node's recorded
            # input contains it — that's how we find OUR execution when polling.
            correlation_id = uuid.uuid4().hex
            payload = {**payload, '_rr_correlation_id': correlation_id}
            # Small grace for clock skew between this host and the n8n instance.
            started_after = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()

        body = n8n_client.trigger_webhook(
            g.http,
            g.base_url,
            path,
            payload,
            files=files,
            auth=g.webhook_auth,
            test_mode=test_mode,
            verify_tls=self._run_options().verify_tls,
            timeout=self._run_options().sync_timeout,
        )

        if not n8n_client.is_started_ack(body):
            # Real data came back synchronously (Respond-to-Webhook) — done either way.
            return {'success': True, 'started': True, 'result': body}

        if is_async:
            workflow_id = n8n_client.find_workflow_id_by_path(
                g.http, g.base_url, g.api_key, path, verify_tls=self._run_options().verify_tls
            )
            execution = n8n_client.wait_for_execution(
                g.http,
                g.base_url,
                g.api_key,
                workflow_id,
                correlation_id=correlation_id,
                started_after=started_after,
                timeout=self._run_options().async_timeout,
                verify_tls=self._run_options().verify_tls,
            )
            return {'success': True, 'started': True, 'result': execution}

        return {
            'success': True,
            'started': True,
            'result': None,
            'note': 'Workflow started but returned no data. Add a "Respond to Webhook" node '
            'to the workflow (or set the Webhook node to respond when the last node finishes) '
            'to return a result.',
        }

    # =======================================================================
    # Tool face
    # =======================================================================

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'workflow': {
                    'type': 'string',
                    'description': 'Webhook path of the workflow to trigger (the path set on its Webhook node). '
                    'Omit to use the workflow configured on the node.',
                },
                'payload': {
                    'type': 'object',
                    'description': 'JSON body sent to the webhook (available to the workflow).',
                },
                'test_mode': {
                    'type': 'boolean',
                    'description': 'Target the /webhook-test/ route (editor one-shot listener) instead of production.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'started': {'type': 'boolean'},
                'result': {'type': ['object', 'array', 'string', 'null']},
                'note': {'type': 'string'},
                'error': {'type': 'string'},
            },
        },
        description='Trigger an n8n workflow by its webhook path and return its response. The workflow must be '
        'active (or use test_mode) and should end in a "Respond to Webhook" node to return data.',
    )
    def trigger_workflow(self, args):
        """Trigger an n8n workflow via its webhook."""
        args = normalize_tool_input(args, tool_name='tool_n8n')
        workflow = (args.get('workflow') or self._run_options().default_workflow or '').strip()
        payload = args.get('payload') if isinstance(args.get('payload'), dict) else {}
        try:
            out = self._run_webhook(workflow, payload, test_mode=bool(args.get('test_mode')))
            out['result'] = self._jsonsafe_tool_result(out.get('result'))
            return out
        except ValueError as exc:
            return {'success': False, 'started': False, 'result': None, 'error': str(exc)}

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'active': {'type': 'boolean', 'description': 'Filter to active (true) or inactive (false) workflows.'},
                'name': {'type': 'string', 'description': 'Filter by workflow name.'},
                'limit': {'type': 'integer', 'description': 'Max workflows to return (default 50).'},
            },
        },
        description='List workflows on the configured n8n instance (id, name, active state, and webhook paths). '
        'Requires the n8n API key.',
    )
    def list_workflows(self, args):
        """List workflows via the n8n public API."""
        args = normalize_tool_input(args, tool_name='tool_n8n')
        g = self.IGlobal
        params = {
            'active': args.get('active'),
            'name': args.get('name'),
            'limit': max(1, min(int(args.get('limit') or 50), 250)),
        }
        try:
            data = n8n_client.call(
                g.http,
                g.base_url,
                g.api_key,
                'GET',
                '/workflows',
                params=params,
                verify_tls=self._run_options().verify_tls,
            )
        except ValueError as exc:
            return {'success': False, 'workflows': [], 'error': str(exc)}
        items = data.get('data', []) if isinstance(data, dict) else (data or [])
        return {'success': True, 'workflows': [n8n_client.clean_workflow(w) for w in items]}

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['id'],
            'properties': {'id': {'type': 'string', 'description': 'Workflow id.'}},
        },
        description='Get a single workflow by id, including its webhook paths. Requires the n8n API key.',
    )
    def get_workflow(self, args):
        """Get one workflow by id."""
        args = normalize_tool_input(args, tool_name='tool_n8n')
        g = self.IGlobal
        try:
            wid = require_str(args, 'id', tool_name='get_workflow')
            data = n8n_client.call(
                g.http, g.base_url, g.api_key, 'GET', f'/workflows/{wid}', verify_tls=self._run_options().verify_tls
            )
        except ValueError as exc:
            return {'success': False, 'workflow': None, 'error': str(exc)}
        return {'success': True, 'workflow': n8n_client.clean_workflow(data)}

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'workflowId': {'type': 'string', 'description': 'Filter by workflow id.'},
                'status': {
                    'type': 'string',
                    'enum': ['success', 'error', 'waiting'],
                    'description': 'Filter by execution status.',
                },
                'limit': {'type': 'integer', 'description': 'Max executions to return (default 20).'},
            },
        },
        description='List recent workflow executions (id, status, timestamps). Useful for checking async runs. '
        'Requires the n8n API key.',
    )
    def list_executions(self, args):
        """List recent executions via the n8n public API."""
        args = normalize_tool_input(args, tool_name='tool_n8n')
        g = self.IGlobal
        params = {
            'workflowId': args.get('workflowId'),
            'status': args.get('status'),
            'limit': max(1, min(int(args.get('limit') or 20), 250)),
        }
        try:
            data = n8n_client.call(
                g.http,
                g.base_url,
                g.api_key,
                'GET',
                '/executions',
                params=params,
                verify_tls=self._run_options().verify_tls,
            )
        except ValueError as exc:
            return {'success': False, 'executions': [], 'error': str(exc)}
        items = data.get('data', []) if isinstance(data, dict) else (data or [])
        return {'success': True, 'executions': [n8n_client.clean_execution(e, base_url=g.base_url) for e in items]}

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['id'],
            'properties': {
                'id': {'type': 'string', 'description': 'Execution id.'},
                'include_data': {'type': 'boolean', 'description': 'Include the full execution data (default true).'},
            },
        },
        description="Get a single execution by id, including its output data. Use to fetch an async run's result. "
        'Requires the n8n API key.',
    )
    def get_execution(self, args):
        """Get one execution by id (with data)."""
        args = normalize_tool_input(args, tool_name='tool_n8n')
        g = self.IGlobal
        include = args.get('include_data')
        include_data = 'true' if (include is None or include) else 'false'
        try:
            eid = require_str(args, 'id', tool_name='get_execution')
            data = n8n_client.call(
                g.http,
                g.base_url,
                g.api_key,
                'GET',
                f'/executions/{eid}',
                params={'includeData': include_data},
                verify_tls=self._run_options().verify_tls,
            )
        except ValueError as exc:
            return {'success': False, 'execution': None, 'error': str(exc)}
        return {'success': True, 'execution': n8n_client.clean_execution(data, base_url=g.base_url)}

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['id'],
            'properties': {'id': {'type': 'string', 'description': 'Workflow id to activate.'}},
        },
        description='Activate a workflow so its production webhook is live. Blocked in read-only mode; requires the API key.',
    )
    def activate_workflow(self, args):
        """Activate a workflow (write op)."""
        return self._set_active(args, active=True, tool_name='activate_workflow')

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['id'],
            'properties': {'id': {'type': 'string', 'description': 'Workflow id to deactivate.'}},
        },
        description='Deactivate a workflow. Blocked in read-only mode; requires the API key.',
    )
    def deactivate_workflow(self, args):
        """Deactivate a workflow (write op)."""
        return self._set_active(args, active=False, tool_name='deactivate_workflow')

    def _set_active(self, args, *, active: bool, tool_name: str) -> Dict[str, Any]:
        """Activate or deactivate a workflow through the n8n public API.

        Args:
            args: Tool input carrying the workflow ``id``.
            active: True to activate, False to deactivate.
            tool_name: Name of the calling tool, used in validation errors.

        Returns:
            ``{'success': True, 'id', 'active'}``, or ``{'success': False, 'error'}``.
        """
        args = normalize_tool_input(args, tool_name='tool_n8n')
        g = self.IGlobal
        verb = 'activate' if active else 'deactivate'
        try:
            self._require_write()
            wid = require_str(args, 'id', tool_name=tool_name)
            n8n_client.call(
                g.http,
                g.base_url,
                g.api_key,
                'POST',
                f'/workflows/{wid}/{verb}',
                verify_tls=self._run_options().verify_tls,
            )
        except ValueError as exc:
            return {'success': False, 'error': str(exc)}
        return {'success': True, 'id': wid, 'active': active}

    # =======================================================================
    # Pipeline face — accumulate input, trigger the configured workflow, emit
    # =======================================================================

    def open(self, object: Entry):
        """Reset the per-object input accumulators."""
        # Nothing collected or in flight yet for the new object
        self._text_parts = []
        self._documents = []
        self._binary = []
        self._avi_buffers = {}
        self._refusal = ''

        # The object's first flush is owed, even if no input arrives
        self._unflushed = True

    # The engine forwards a handler's raw input unless preventDefault() raises, so each handler ends with it.

    def writeText(self, text: str):
        """Accumulate inbound text; the raw text is not passed downstream.

        Args:
            text: A chunk of text from the text lane.
        """
        # Keep non-empty text for the next flush, which owes the workflow a run for it
        if text:
            self._text_parts.append(text)
            self._unflushed = True
        return self.preventDefault()

    def writeDocuments(self, documents):
        """Accumulate inbound documents as {content, metadata} items; the raw documents are not passed downstream.

        Args:
            documents: The documents from the documents lane.
        """
        # Every document is input, and owes a flush
        for doc in documents or []:
            self._documents.append({'content': getattr(doc, 'page_content', '') or '', 'metadata': _doc_metadata(doc)})
            self._unflushed = True
        return self.preventDefault()

    def writeQuestions(self, question):
        """Accumulate inbound question text (best-effort); the question is not passed downstream.

        Args:
            question: The question from the questions lane.
        """
        # Plain question text only — never the full LLM prompt rendering
        value = _question_text(question)
        if value:
            self._text_parts.append(value)
            self._unflushed = True
        return self.preventDefault()

    def writeImage(self, action, mimeType, buffer=b''):
        """Reassemble an inbound image stream; no chunk is passed downstream.

        Args:
            action: AVI_ACTION.BEGIN, WRITE or END.
            mimeType: MIME type of the stream.
            buffer: The chunk's bytes (WRITE only).
        """
        self._avi('image', action, mimeType, buffer)
        return self.preventDefault()

    def writeAudio(self, action, mimeType, buffer=b''):
        """Reassemble an inbound audio stream; no chunk is passed downstream.

        Args:
            action: AVI_ACTION.BEGIN, WRITE or END.
            mimeType: MIME type of the stream.
            buffer: The chunk's bytes (WRITE only).
        """
        self._avi('audio', action, mimeType, buffer)
        return self.preventDefault()

    def writeVideo(self, action, mimeType, buffer=b''):
        """Reassemble an inbound video stream; no chunk is passed downstream.

        Args:
            action: AVI_ACTION.BEGIN, WRITE or END.
            mimeType: MIME type of the stream.
            buffer: The chunk's bytes (WRITE only).
        """
        self._avi('video', action, mimeType, buffer)
        return self.preventDefault()

    def _avi(self, kind: str, action, mimeType: str, buffer: bytes) -> None:
        """
        Reassemble a chunked binary lane into one complete (mime, bytes) item.

        A stream that grows past n8n's payload limit is refused at the chunk
        that crosses it: its bytes are dropped and the slot keeps only the
        refusal's message (so the stream's later chunks gather nothing). Its
        END queues nothing and records the refusal for the batch the stream
        ends in, so the flush after that END runs no workflow (see ``flush``);
        a flush while the stream is still arriving is not affected by it.

        Args:
            kind: The media lane, ``'image'``, ``'audio'`` or ``'video'``.
            action: AVI_ACTION.BEGIN, WRITE or END.
            mimeType: MIME type of the stream.
            buffer: The chunk's bytes (WRITE only).

        Raises:
            ValueError: The chunk takes the stream past ``_MAX_BINARY_BYTES``.
        """
        if action == AVI_ACTION.BEGIN:
            # A new stream on the lane starts an empty buffer
            self._avi_buffers[kind] = {'mime': mimeType or 'application/octet-stream', 'buf': bytearray()}
        elif action == AVI_ACTION.WRITE:
            slot = self._avi_buffers.setdefault(
                kind, {'mime': mimeType or 'application/octet-stream', 'buf': bytearray()}
            )

            # A refused stream was answered at the chunk that crossed the limit: the rest of it is not kept
            if slot.get('refused') or not buffer:
                return

            # A chunk that takes the stream past what n8n accepts refuses the stream: its bytes are dropped
            # (memory never holds more than the limit) and the slot keeps the message. The batch is not
            # touched here: a stream still arriving belongs to the batch it ends in, which END marks
            if len(slot['buf']) + len(buffer) > _MAX_BINARY_BYTES:
                message = _over_limit(f'{kind} input')
                slot['buf'] = bytearray()
                slot['refused'] = message
                raise ValueError(f'tool_n8n: {message}')

            # Otherwise the chunk joins the stream
            slot['buf'] += buffer
        elif action == AVI_ACTION.END:
            slot = self._avi_buffers.pop(kind, None)
            if slot is None:
                return

            # A refused stream ends in this batch: the batch lacks a file it was sent, so its flush is owed
            # and refuses rather than running the workflow on what is left
            if slot.get('refused'):
                self._refusal = self._refusal or slot['refused']
                self._unflushed = True
                return

            # A completed stream is input, and owes a flush
            self._binary.append({'kind': kind, 'mime': slot['mime'], 'data': bytes(slot['buf'])})
            self._unflushed = True

    def _build_payload(self) -> Dict[str, Any]:
        """Assemble the n8n request body from accumulated lane input.

        ``structured`` mode preserves document boundaries + metadata as
        ``{text, documents:[{content, metadata}]}``; ``simple`` (default)
        flattens everything to ``{"data": "<text>"}`` for back-compat.
        """
        text = ''.join(self._text_parts)
        if self._run_options().payload_mode == 'structured':
            return {'text': text, 'documents': self._documents}
        return {'data': text + ''.join(d.get('content', '') for d in self._documents)}

    def _build_multipart(self):
        """Build (text fields, files) for a multipart POST when binary input is present."""
        fields: Dict[str, Any] = {}
        text = ''.join(self._text_parts)
        if text:
            fields['text'] = text
        if self._documents:
            fields['documents'] = json.dumps(self._documents, default=str)
        files: Dict[str, Any] = {}
        counters: Dict[str, int] = {}
        for item in self._binary:
            kind = item['kind']
            idx = counters.get(kind, 0)
            counters[kind] = idx + 1
            ext = item['mime'].split('/')[-1] if '/' in item['mime'] else 'bin'
            files[f'{kind}_{idx}'] = (f'{kind}_{idx}.{ext}', item['data'], item['mime'])
        return fields, files

    def _emit_binary(self, mime: str, data: bytes) -> None:
        """Emit binary returned by n8n onto the matching lane (or note it as text)."""
        lane = None
        for prefix, name in (('image/', 'image'), ('audio/', 'audio'), ('video/', 'video')):
            if mime.startswith(prefix):
                lane = name
                break
        if lane and self.instance.hasListener(lane):
            # Imported here, not at module scope: `ai.common.avi` pulls its frame
            # extractor in its package __init__, which imports rocketlib's own names, and
            # this node is loaded against a stubbed rocketlib by its tests
            from ai.common.avi.descriptor import description_to_payload, next_stream_index

            writer = getattr(self.instance, 'write' + lane.capitalize())
            # THE WHOLE DESCRIPTOR: this sent the BEGIN with no payload at all, and the
            # engine built one from the object being read. With that gone, a receiver got
            # no metadata for anything a workflow returned. Everything it needs is here
            # before the first byte - the bytes are complete in `data` - so the size is
            # declared rather than omitted, and `origin` is `generated`: these bytes come
            # out of a workflow run, they are not extracted from the object
            writer(
                AVI_ACTION.BEGIN,
                mime,
                description_to_payload(
                    size=len(data),
                    source_mime=mime,
                    origin='generated',
                    stream_index=next_stream_index(self, lane),
                ),
            )
            writer(AVI_ACTION.WRITE, mime, data)
            writer(AVI_ACTION.END, mime)
        elif self.instance.hasListener('text'):
            self.instance.writeText(f'[binary {mime or "application/octet-stream"}, {len(data)} bytes]')

    def flush(self):
        """Trigger the configured workflow with the input accumulated since the last flush and emit the result.

        A flush may run more than once per object: each one sends only what
        arrived after the previous one, and one with nothing new triggers
        nothing and emits nothing. A binary stream still arriving is not part of
        a flush: it completes into the next one.

        A batch that lost a file to the size limit, or whose files together
        exceed it, runs no workflow: the workflow would otherwise run on input
        missing a file it was sent, or n8n would refuse the request. The batch
        is dropped and the flush raises.

        Raises:
            ValueError: The batch had a refused file or its files exceed
                ``_MAX_BINARY_BYTES`` together; or no workflow is configured.
        """
        # Nothing arrived since the last flush: the workflow already ran on it
        if not self._unflushed:
            return

        # A refused file, or files over n8n's limit together, leave nothing this batch can send
        refusal = self._refusal
        if not refusal and sum(len(item['data']) for item in self._binary) > _MAX_BINARY_BYTES:
            refusal = _over_limit("one request's binary input")

        # Build the request from what was gathered, then start the next batch
        # empty, so the same input never triggers the workflow twice
        binary = bool(self._binary)
        request = None if refusal else (self._build_multipart() if binary else self._build_payload())
        self._text_parts, self._documents, self._binary = [], [], []
        self._refusal = ''
        self._unflushed = False

        # The dropped batch is reported, not sent in part
        if refusal:
            raise ValueError(f'tool_n8n: the workflow was not triggered: {refusal}')

        # A pipeline step without a workflow is misconfigured, input or not
        workflow = self._run_options().default_workflow
        if not workflow:
            raise ValueError('tool_n8n pipeline step: no workflow configured — set the Workflow (webhook path) field.')

        # Binary input goes as a multipart upload, everything else as one JSON body
        if binary:
            fields, files = request
            result = self._run_webhook(workflow, fields, test_mode=False, files=files)
        else:
            result = self._run_webhook(workflow, request, test_mode=False)

        # `result['result']` is the workflow's response (sync) or the polled
        # execution (async); None with a `note` when n8n only acked (no Respond-to-Webhook node).
        value = result.get('result')
        if value is None and result.get('note'):
            raise ValueError(f'tool_n8n: {result["note"]}')

        # Binary response → reassemble onto the matching image/audio/video lane.
        if isinstance(value, dict) and value.get('__rr_binary__'):
            self._emit_binary(value.get('mime') or '', value.get('data') or b'')
            return
        text = (
            value if isinstance(value, str) else json.dumps(value if value is not None else result, ensure_ascii=False)
        )

        # The result goes to each connected lane, in its shape
        if self.instance.hasListener('text'):
            self.instance.writeText(text)
        if self.instance.hasListener('answers'):
            answer = Answer()
            answer.setAnswer(text)
            self.instance.writeAnswers(answer)
        if self.instance.hasListener('documents'):
            self.instance.writeDocuments([Doc(page_content=text)])
        # A structured (dict/list) result also flows to a `table` lane for
        # downstream DB/ETL nodes, when one is connected.
        if isinstance(value, (dict, list)) and self.instance.hasListener('table'):
            self.instance.writeTable(json.dumps(value, ensure_ascii=False))
