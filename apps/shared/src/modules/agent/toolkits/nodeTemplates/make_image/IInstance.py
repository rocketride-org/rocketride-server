import io
import textwrap

from rocketlib import IInstanceBase
from ai.common.avi.descriptor import forward_enriched_image


class IInstance(IInstanceBase):
    def _make(self, text: str) -> bytes:
        # CHANGE: build your file and return its bytes (here: a PNG drawn with Pillow).
        from PIL import Image, ImageDraw  # installed from requirements.txt

        s = self.settings
        image = Image.new('RGB', (s.width, s.height), s.background)
        ImageDraw.Draw(image).multiline_text((24, 24), textwrap.fill(text.strip(), 60), fill='#111111')
        out = io.BytesIO()
        image.save(out, format='PNG')
        return out.getvalue()

    def writeText(self, text: str) -> None:
        # No try here: with no image to send, an error should fail the run and show in the log.
        data = self._make(text)
        # Sends BEGIN (with the byte count), WRITE and END on the image lane for you.
        # For audio use forward_enriched_audio(self.instance, None, 'audio/wav', data).
        forward_enriched_image(self.instance, None, 'image/png', data, origin='generated')
        # Last line, outside any try: it works by raising. It keeps the text off the next node.
        self.preventDefault()
