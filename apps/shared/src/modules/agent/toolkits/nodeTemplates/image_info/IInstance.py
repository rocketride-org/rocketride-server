import io
import json

from rocketlib import IInstanceBase, AVI_ACTION


MAX_BYTES = 32 * 1024 * 1024  # the most of one image held in memory


class IInstance(IInstanceBase):
    buf = None

    def _process(self, data: bytes, mimeType: str) -> dict:
        # CHANGE: your logic. data is the whole image file (PNG, JPEG, ...).
        from PIL import Image  # installed from requirements.txt

        with Image.open(io.BytesIO(data)) as image:
            image.thumbnail((self.settings.max_side, self.settings.max_side))
            r, g, b = image.convert('RGB').resize((1, 1)).getpixel((0, 0))
            return {
                'mime': mimeType,
                'bytes': len(data),
                'format': image.format,
                'analysed_size': [image.width, image.height],
                'average_color': f'#{r:02x}{g:02x}{b:02x}',
            }

    def writeImage(self, action: int, mimeType: str, buffer: bytes) -> None:
        # One image arrives as BEGIN, then WRITE one or more times, then END.
        if action == AVI_ACTION.BEGIN:
            self.buf = bytearray()  # BEGIN's buffer describes the image; it is not image bytes
        elif action == AVI_ACTION.WRITE:
            if self.buf is not None and len(self.buf) <= MAX_BYTES:  # past the limit the rest is dropped
                self.buf += buffer
        elif action == AVI_ACTION.END and self.buf is not None:
            data, self.buf = bytes(self.buf), None
            try:
                if len(data) > MAX_BYTES:
                    raise ValueError('the file is over 32 MB')
                out = self._process(data, mimeType)
            except Exception as e:  # an error that leaves this method fails the whole run
                out = {'error': f'{type(e).__name__}: {e}'[:300]}
            self.instance.writeText(json.dumps(out, default=str))
        # Last line, outside any try, on every action: it works by raising.
        self.preventDefault()
