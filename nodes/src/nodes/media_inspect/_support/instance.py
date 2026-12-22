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

"""Bounded stream input and object-local processing for a media node."""

from __future__ import annotations
import copy
import json
from pathlib import Path
import time
from rocketlib import AVI_ACTION, IInstanceBase, debug, warning
from ai.common.schema import Answer
from .workspace import Workspace
from .media import probe

LEGACY_DESTINATIONS = {'write_to', 'probe_to', 'status_to', 'report_to'}


class MediaInstance(IInstanceBase):
    """Own temporary files until the object closes; downstream nodes own persistence."""

    node = 'media'
    modes = ()

    # True while the object holds input no flush has processed. open() sets it, so an
    # object's first flush looks at what came; a later flush with nothing new returns quietly.
    _unflushed = False

    # True once a stream action reached this object, a refused one included: only an object
    # that brought no stream at all is left alone by flush
    _arrived = False

    def _max_input_bytes(self) -> int:
        """The largest input this call's object may carry, in bytes (its ``max_input_mb``)."""
        return int(self.settings.max_input_mb) * 1024 * 1024

    def open(self, obj):
        """Initialize temporary input state for the incoming object."""
        # Release whatever the previous object left, then give this one its own workspace
        self.close()
        self._workspace = Workspace()
        self._active = {}
        self._inputs = {}
        self._input_bytes = 0
        self._input_limit = self._max_input_bytes()
        self._assets = []

        # Streams an earlier flush of this object processed: their scratch files stay
        # until close, so their names stay taken. The object's first flush is owed.
        self._processed = {}
        self._unflushed = True
        self._arrived = False
        self._t0 = time.time()
        self._entry_name = Path(str(getattr(obj, 'name', '') or 'source.media')).name
        self._ctx = {}
        self._question = ''
        self._spec = None

    def _request(self):
        raw = self.settings['request'] or '{}'
        request = json.loads(raw) if isinstance(raw, str) else copy.deepcopy(raw)
        if not isinstance(request, dict):
            raise ValueError('request must be a JSON object')
        if LEGACY_DESTINATIONS.intersection(request):
            raise ValueError('Storage destinations are unsupported; connect a downstream sink')
        mode = request.get('mode', self.modes[0])
        if mode not in self.modes:
            raise ValueError('mode must be one of: ' + ', '.join(self.modes))
        return request, mode

    def writeVideo(self, action, mime, data):
        """Consume a video BEGIN, WRITE or END action and its MIME/data payload."""
        self._receive('video', action, mime, data)
        return self.preventDefault()

    def writeAudio(self, action, mime, data):
        """Consume an audio BEGIN, WRITE or END action and its MIME/data payload."""
        self._receive('audio', action, mime, data)
        return self.preventDefault()

    def writeImage(self, action, mime, data):
        """Consume an image BEGIN, WRITE or END action and its MIME/data payload."""
        self._receive('image', action, mime, data)
        return self.preventDefault()

    def _receive(self, lane, action, mime, data):
        """Spool one stream action to the object's workspace: BEGIN opens a scratch file, WRITE fills it, END completes it.

        Every limit is checked before anything is written: a bad descriptor, a
        duplicate or reserved name, too many streams, or more bytes than the
        object's budget or the stream's declared size fail the stream.
        """
        # Any stream action is input the next flush answers, a stream refused below included
        self._unflushed = True
        self._arrived = True
        if action == AVI_ACTION.BEGIN:
            # A lane carries one stream at a time: a second BEGIN means the first was cut off
            if lane in self._active:
                self._active.pop(lane)['file'].close()
                raise ValueError('Previous media stream did not finish')

            # The descriptor names the stream; without one it is the object's own name
            descriptor = json.loads(bytes(data).decode('utf-8')) if data else {}
            if not isinstance(descriptor, dict):
                raise ValueError('Media descriptor must be an object')
            name = descriptor.get('name') or descriptor.get('resource_name') or self._entry_name

            # A name is taken while its scratch file exists: pending, in flight, or
            # processed by an earlier flush (its file stays until close)
            taken = name in self._inputs or name in self._processed
            if taken or any(item['name'] == name for item in self._active.values()):
                raise ValueError('Duplicate input stream name: ' + str(name))
            if len(self._inputs) + len(self._processed) + len(self._active) >= 128:
                raise ValueError('At most 128 input streams are supported per object')
            if isinstance(name, str) and name.split('/')[0] == 'outputs':
                raise ValueError('Input name uses the reserved outputs directory')

            # A declared size must fit what is left of the object's byte budget
            path = self._workspace.resolve(name)
            expected = descriptor.get('size')
            if expected is not None and (type(expected) is not int or expected < 0):
                raise ValueError('Declared stream size must be a non-negative integer')
            if expected is not None and expected > self._input_limit - self._input_bytes:
                raise ValueError('Media input exceeds the configured max_input_mb limit')

            # Open the scratch file exclusively, so nothing already there is overwritten
            path.parent.mkdir(parents=True, exist_ok=True)
            self._active[lane] = {
                'file': path.open('xb'),
                'name': name,
                'size': expected,
                'received': 0,
                'lane': lane,
                'mime': mime,
            }
        elif action in (AVI_ACTION.WRITE, AVI_ACTION.END):
            # Bytes and END belong to the stream the lane's BEGIN opened
            if lane not in self._active:
                raise ValueError('Media bytes/end received without BEGIN')
            item = self._active[lane]
            if action == AVI_ACTION.WRITE:
                # Check both budgets before the chunk touches the disk
                if len(data) > self._input_limit - self._input_bytes:
                    raise ValueError('Media input exceeds the configured max_input_mb limit')
                if item['size'] is not None and item['received'] + len(data) > item['size']:
                    raise ValueError('Media stream exceeded its declared byte count')
                item['file'].write(data)
                item['received'] += len(data)
                self._input_bytes += len(data)
            else:
                # The stream is complete only when it carried bytes, all it declared
                item['file'].close()
                del self._active[lane]
                if not item['received'] or (item['size'] is not None and item['received'] != item['size']):
                    raise ValueError('Empty or truncated media stream')
                self._inputs[item['name']] = item

    def flush(self):
        """Process the input streams completed since the last flush; their scratch files stay until close.

        An object that brought no stream is not this node's: it gets no output and
        no error, since an error here stops the object's other branches, and its
        caller's first one leaves a warning (``_no_media``). An object's first flush
        reports a stream still arriving, one that was refused or a missing
        consumer. A flush may run more than once per object: one with nothing new
        since the previous flush returns without output or error, and each completed
        stream is processed by exactly one flush. A flush while a stream is still
        arriving fails: the
        node processes whole recordings only. ``close`` releases the workspace.
        """
        # Nothing arrived since the last flush: its streams were already processed
        if not self._unflushed:
            return
        self._unflushed = False
        # No stream ever reached this object (a text file beside the media ones)
        if not self._arrived:
            self._no_media()
            return
        try:
            # Only whole recordings are processed, for a request a consumer reads
            if self._active:
                raise ValueError('An input media stream did not finish')
            request, mode = self._request()
            if not (self.instance.hasListener('answers') or self.instance.hasListener('text')):
                raise ValueError('Connect a text or answers consumer for the result manifest')
            if not self._inputs:
                raise ValueError('No media stream received')

            # The source is the one the request names, else the only audio/video stream
            requested = request.get('input_name')
            requested = self._source_name(request, requested)
            sources = [name for name, item in self._inputs.items() if item['lane'] in ('video', 'audio')]
            if requested:
                source = requested
            elif len(sources) == 1:
                source = sources[0]
            else:
                raise ValueError('Multiple media streams require input_name or spec.source')
            if source not in sources:
                raise ValueError('Requested source was not received as an audio/video stream')

            # The request's values, as text, are the context every result carries
            self._ctx = {
                k: json.dumps(v) if isinstance(v, (dict, list)) else str(v) for k, v in request.items() if v is not None
            }
            self._ctx.update(mode=mode, source=source)
            self._process(request, mode, source)
        except Exception as exc:
            # Progress listeners hear of the failure; the object fails with it
            self._status('error', message=str(exc))
            raise
        finally:
            # The streams this flush took are done with, processed or failed: a later
            # flush answers only newer ones. Their names stay taken while their
            # scratch files remain, which close releases.
            self._processed.update(self._inputs)
            self._inputs = {}

    def _no_media(self):
        """Say, once for each caller, that an object brought no audio or video.

        The object is not named: a warning can show in another run that shares the engine.
        """
        if self.IGlobal.first_without_media():
            warning(f'{self.node}: a file brought it no audio or video, so there was nothing to inspect')

    def _source_name(self, request, requested):
        return requested

    def _process(self, request, mode, source):
        if len(self._inputs) != 1:
            raise ValueError('This processor accepts one media stream per object')
        if mode == 'stills':
            self._ctx['stream'] = 'yes'
        local = self._workspace.resolve(source)
        result = self._measure(mode, self._ctx, source, local, probe(local, process=self.process))
        self._answer(result)

    def _status_to(self, spec=None):
        return None

    def _status(self, stage, **data):
        if getattr(self, 'instance', None) is not None:
            try:
                self.instance.sendSSE(
                    self.settings['event_type'], schema_version=1, node=self.node, stage=stage, **data
                )
            except Exception as exc:  # noqa: BLE001 — progress cannot invalidate media output
                debug(f'{self.node}: progress delivery failed: {exc}')

    def _answer(self, payload):
        if self.instance.hasListener('answers'):
            answer = Answer(expectJson=True)
            answer.setAnswer(payload)
            self.instance.writeAnswers(answer)

    def _emit_text(self, payload):
        if self.instance.hasListener('text'):
            self.instance.writeText(json.dumps(payload))

    def _emit_text_line(self, line):
        if self.instance.hasListener('text'):
            self.instance.writeText(line)

    def _emit(self, payload):
        self._answer(payload)
        self._emit_text(payload)

    def close(self):
        """Close active streams and release temporary files; safe to call repeatedly.

        Runs for every object, completed, failed or cancelled alike, and never
        raises: a release that fails is logged and the rest still run, since an
        exception here would stop the close pass of every node after this one.
        """
        # Close every scratch file a stream still holds open, each on its own
        for item in getattr(self, '_active', {}).values():
            try:
                item['file'].close()
            except Exception as exc:  # noqa: BLE001 — one handle must not keep the rest open
                warning(f'{self.node}: could not close the scratch file of {item["name"]}: {exc}')
        self._active = {}

        # A subclass that keeps assets of its own releases them here
        if hasattr(self, '_release_assets') and hasattr(self, '_assets'):
            try:
                self._release_assets()
            except Exception as exc:  # noqa: BLE001 — the workspace below is released regardless
                warning(f'{self.node}: could not release its assets: {exc}')

        # Delete the object's workspace and everything in it; forget it either way,
        # so a second close does not try again
        workspace = getattr(self, '_workspace', None)
        self._workspace = None
        if workspace is not None:
            try:
                workspace.close()
            except Exception as exc:  # noqa: BLE001 — a close must not raise past this node
                warning(f'{self.node}: could not delete its scratch workspace {workspace.root}: {exc}')
