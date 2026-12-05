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

import os
import tempfile
from rocketlib import IInstanceBase, AVI_ACTION, debug
from .IGlobal import IGlobal


class IInstance(IInstanceBase):
    """
    Instance class for the TwelveLabs node.

    Streams incoming video chunks straight to a temporary file, submits the
    file to TwelveLabs with the configured instructions, and outputs the
    returned text. A stream that passes the driver's direct-upload limit is
    counted but no longer written, and is refused at its end.
    """

    IGlobal: IGlobal

    def beginInstance(self) -> None:
        """
        Initialize the instance.
        """
        self._tmp_path = None
        self._tmp_file = None
        self._mime_type = ''
        # The stream's bytes seen so far, written or not: past the upload limit only the count goes on
        self._size = 0

    def writeVideo(self, action: int, mimeType: str, buffer: bytes) -> None:
        """
        Write video data to the instance.

        Once the stream's byte count passes the driver's ``MAX_UPLOAD_BYTES``
        its chunks are counted but no longer written: such a video is refused
        at END anyway, and writing the rest would only fill the disk.

        Args:
            action: The action to perform.
            mimeType: The MIME type of the video.
            buffer: The video data.

        Raises:
            ValueError: At END, the stream was larger than a direct upload carries.
        """
        if action == AVI_ACTION.BEGIN:
            # A file still open here belongs to a stream the engine displaced
            # without an END (e.g. a prior stream that never declared a byte
            # count to settle against) - release it before starting the new one.
            self._discard_tmp_file()
            self._mime_type = mimeType
            self._size = 0
            suffix = self._suffix_for_mime(mimeType)
            fd, self._tmp_path = tempfile.mkstemp(suffix=suffix)
            self._tmp_file = os.fdopen(fd, 'wb')

        elif action == AVI_ACTION.WRITE:
            if self._tmp_file is not None and buffer:
                # Imported where used, as _submit_video does, so the limit is read off the driver at call time
                from . import twelvelabs_driver

                self._size += len(buffer)
                # Past the limit the count alone goes on, so the refusal can name the video's whole size
                if self._size <= twelvelabs_driver.MAX_UPLOAD_BYTES:
                    self._tmp_file.write(buffer)

        elif action == AVI_ACTION.END:
            self._submit_video()

    def close(self) -> None:
        """Release a stream its object left open without an END: close and delete its temp file.

        Runs for every object, completed, failed or cancelled alike. A stream that
        got its END was already released by its submission, so this finds nothing.
        """
        # The temp file of an unfinished stream is the only thing this node holds
        self._discard_tmp_file()

    def _discard_tmp_file(self) -> None:
        """Close and delete any temp file left over from an incomplete stream."""
        if self._tmp_file is not None:
            try:
                self._tmp_file.close()
            except OSError as e:
                debug(f'TwelveLabs: failed to close temp file: {e}')
            self._tmp_file = None
        if self._tmp_path and os.path.exists(self._tmp_path):
            try:
                os.unlink(self._tmp_path)
            except OSError as e:
                debug(f'TwelveLabs: failed to delete temp file: {e}')
        self._tmp_path = None

    def _submit_video(self) -> None:
        """Close the temp file, submit it to TwelveLabs, output text; the temp file is deleted in every case.

        Raises:
            ValueError: The stream was larger than a direct upload carries (it was not written past the limit).
        """
        from . import twelvelabs_driver

        if self._tmp_file is None:
            return

        try:
            self._tmp_file.close()
            self._tmp_file = None

            # The object's name only words a refusal (a video too large to upload); the temp file's means nothing
            current = self.instance.currentObject
            name = current.name if current.hasName else ''

            # A stream past the limit was cut short on disk: refuse it by the count, with the driver's sentence
            if self._size > twelvelabs_driver.MAX_UPLOAD_BYTES:
                raise ValueError(twelvelabs_driver.too_large_message(name, self._size))

            debug(f'TwelveLabs: submitting {self._tmp_path}')

            text = twelvelabs_driver.process_video(
                self.IGlobal.client,
                self._tmp_path,
                [str(instruction) for instruction in (self.settings.instructions or [])],  # this call's
                name=name,
            )

            if self.instance.hasListener('text'):
                self.instance.writeText(text if text else 'No data from TwelveLabs')

        finally:
            self._discard_tmp_file()

    @staticmethod
    def _suffix_for_mime(mime_type: str) -> str:
        """Return a file suffix appropriate for the given MIME type."""
        mime_map = {
            'video/mp4': '.mp4',
            'video/quicktime': '.mov',
            'video/x-msvideo': '.avi',
            'video/webm': '.webm',
            'video/x-matroska': '.mkv',
            'video/mpeg': '.mpg',
        }
        return mime_map.get(mime_type, '.mp4')
