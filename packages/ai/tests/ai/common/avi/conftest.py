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

"""Helpers for the ``ai.common.avi`` tests that run a reader's data loop without ffmpeg."""

import io


class ChunkedStdout(io.RawIOBase):
    """Feeds fixed-size chunks regardless of the size _data_process asks for."""

    def __init__(self, chunks):
        """Keep the chunks to hand out, in order."""
        self._chunks = list(chunks)

    def read(self, _size=-1):
        """Return the next chunk, then an empty read for end of stream."""
        return self._chunks.pop(0) if self._chunks else b''


def drive(reader, chunks):
    """Run the reader's data thread loop over `chunks`.

    It does not call `start()`, which clears showinfo entries a test has queued.
    """
    reader.stdout = ChunkedStdout(chunks)
    reader._data_process()
