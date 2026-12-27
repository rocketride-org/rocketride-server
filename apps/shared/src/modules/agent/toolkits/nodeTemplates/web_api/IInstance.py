import json
import urllib.parse
import urllib.request

from rocketlib import IInstanceBase
from ai.common.utils.outbound import urllib_opener

MAX_BYTES = 10 * 1024 * 1024  # the most of an answer read: an API can send any amount


class IInstance(IInstanceBase):
    def _call(self, text: str):
        # CHANGE: build your request. self.settings.<name> reads a property of services.json.
        if not self.settings.url:
            raise ValueError('set the URL prefix setting to the API address')
        url = self.settings.url + urllib.parse.quote(text.strip())
        request = urllib.request.Request(url, headers={'accept': 'application/json'})
        with urllib_opener().open(request, timeout=self.settings.timeout) as response:
            raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError('the API answered with more than 10 MB')
        return json.loads(raw.decode('utf-8'))

    def writeText(self, text: str) -> None:
        try:
            out = self._call(text)
        except Exception as e:  # an error that leaves this method fails the whole run
            out = {'error': f'{type(e).__name__}: {e}'[:300]}
        self.instance.writeText(json.dumps(out, default=str))
        # Last line, outside any try: it works by raising. Without it the input text goes out too.
        self.preventDefault()
