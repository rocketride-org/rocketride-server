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


"""Configuration for media_inspect."""

import threading

from rocketlib import IGlobalBase


class IGlobal(IGlobalBase):
    """Node-wide configuration; input files live only in each instance.

    Every leaf (request, event_type, thresholds, chunk and input sizes) is a
    per-call parameter the instance reads from ``self.settings``.
    """

    def first_without_media(self) -> bool:
        """True for this caller's first object without audio or video, however many arrive together."""
        with self._without_media_lock:
            first = not self._without_media
            self._without_media = True
        return first

    def beginGlobal(self):
        """Install the dependencies; every key of the node is read per call from its settings."""
        from depends import load_depends

        load_depends(__file__)
        # Whether this caller was told that an object brought no audio or video
        self._without_media = False
        self._without_media_lock = threading.Lock()

    def endGlobal(self):
        """No persistent media or storage binding is retained by the global."""
        pass
