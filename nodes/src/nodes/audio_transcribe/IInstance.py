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

from typing import List, Tuple
from rocketlib import IInstanceBase, AVI_ACTION, Entry
from ai.common.schema import Doc, DocMetadata
from ai.common.avi.descriptor import description_from_payload, attach_source, attach_name
from .IGlobal import IGlobal


class IInstance(IInstanceBase):
    """
    Instance class responsible for handling audio input and delegating transcription.

    This class uses the `Transcribe` helper to buffer and process audio data,
    invoking the global transcription function when appropriate.
    """

    IGlobal: IGlobal  # Reference to the global object with configuration and transcribe method

    def _segment_callback(self, segments: List[Tuple[int, str]]):
        """
        Output transcribed text output.

        Args:
            segments (List[Tuple[float, str]]): A list of (timestamp, text) tuples
        """
        # Text transcribed after the call ended goes nowhere (endInstance)
        if getattr(self, '_ended', False):
            return

        outputDocs = False
        if self.instance.hasListener('documents'):
            outputDocs = True

        outputText = False
        if self.instance.hasListener('text'):
            outputText = True

        # Walk through the segments creating a document for each
        accum = ''
        docs = []

        for segment in segments:
            # Get the time stamp and text
            time_stamp, text = segment

            if outputDocs:
                # Create the default metadata for the document
                metadata = DocMetadata.defaultMetadata(self)

                # Save the frame and time stamp in the metadata
                metadata.chunkId = self.chunkId
                metadata.time_stamp = time_stamp

                # Source provenance + name (<audio-stem>.segment<N>.txt) from the descriptor.
                attach_source(metadata, self._source_descriptor)
                attach_name(metadata, self._source_descriptor, index=metadata.chunkId, marker='segment', ext='txt')

                # Create the document object and save the base64 encoded image
                doc = Doc(page_content=text, metadata=metadata)
                docs.append(doc)

                # One more chunk
                self.chunkId += 1

            if outputText:
                # If we are outputting text, just accumulate it
                accum += text + '\n'

        # Output the documents if we need to
        if outputDocs:
            self.instance.writeDocuments(docs)

        # Output the text if we need to
        if outputText:
            self.instance.writeText(accum)

    def beginInstance(self):
        """
        Initialize the instance-level transcription pipeline.

        Creates a `Transcribe` object buffering by this call's chunk duration and
        decoding through the control's model with this call's language and decode
        values, and sets up the callback for receiving transcribed text.
        """
        from .transcribe import Transcribe

        settings = self.settings
        self._transcribe = Transcribe(
            segment_callback=self._segment_callback,
            transcribe=lambda audio: self.IGlobal.transcribe(audio, settings),
            chunk_duration=settings.chunk_duration,
        )

    def endInstance(self):
        """
        End the instance: its decoder stops, and text it still transcribes is dropped.

        A stream that never got its END leaves ffmpeg running on the reader's
        data thread. Its segments would arrive after the call's pipe was put
        back, when the instance acts for no caller (R325), so they are dropped
        here and ffmpeg is ended (end_decoding never waits).
        """
        transcribe, self._transcribe = getattr(self, '_transcribe', None), None
        self._ended = True
        if transcribe is not None:
            transcribe.end_decoding()

    def open(self, object: Entry):
        """
        Open the instance with the provided object.

        Args:
            object (Entry): The object to be opened.
        """
        # New stream - reset the chunkId + source descriptor
        self.chunkId = 0
        self._source_descriptor = None

    def _consume_media(self, action: int, mimeType: str, buffer: bytes):
        """Parse the stream descriptor on BEGIN, then delegate to the transcriber.

        The descriptor is peeled off (empty BEGIN buffer) so its bytes never reach
        the transcriber's ffmpeg; media bytes on WRITE/END pass through unchanged.

        Args:
            action (int): The AVI action (BEGIN, WRITE, END).
            mimeType (str): The MIME type of the media data.
            buffer (bytes): The media/descriptor buffer for this action.
        """
        if action == AVI_ACTION.BEGIN:
            self._source_descriptor = description_from_payload(buffer)
            buffer = b''
        self._transcribe.writeAVI(action, mimeType, buffer)

    def writeAudio(self, action: int, mimeType: str, buffer: bytes):
        self._consume_media(action, mimeType, buffer)

    def writeVideo(self, action: int, mimeType: str, buffer: bytes):
        self._consume_media(action, mimeType, buffer)
