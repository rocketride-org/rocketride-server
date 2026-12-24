import base64
import json
from rocketlib import IInstanceBase, AVI_ACTION

TEXT = ('text-', 'token-', 'summarization', 'translation')
MAX_BYTES = 32 * 1024 * 1024  # the most of one image or audio file held in memory


class IInstance(IInstanceBase):
    buf = None

    def _answer(self, inputs):
        try:
            if inputs is None:
                raise ValueError('the file is over 32 MB')
            # raw audio bytes cannot be sent to a model server: only a model the engine loads itself takes them
            if isinstance(inputs, bytes) and hasattr(self.IGlobal.pipe, '_client'):
                raise ValueError('audio is not supported when a model server runs the model')
            out = self.IGlobal.pipe(inputs)
        except Exception as e:
            out = {'error': str(e)[:300]}
        self.instance.writeText(json.dumps(out, default=str))

    def writeText(self, text):
        # an image or audio model would fetch text as a URL
        if self.settings.task.startswith(TEXT):
            self._answer(text)
        self.preventDefault()

    def _media(self, action, buffer, encode):
        if action == AVI_ACTION.BEGIN:
            self.buf = bytearray()
        elif action == AVI_ACTION.WRITE:
            if len(self.buf) <= MAX_BYTES:  # past the limit the rest is dropped, and END says so
                self.buf += buffer
        elif action == AVI_ACTION.END:
            self._answer(None if len(self.buf) > MAX_BYTES else encode(bytes(self.buf)))
            self.buf = None
            return self.preventDefault()

    def writeImage(self, action, mimeType, buffer):
        return self._media(action, buffer, lambda b: base64.b64encode(b).decode())

    def writeAudio(self, action, mimeType, buffer):
        return self._media(action, buffer, bytes)
