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
Instance handler for the Frame Grabber node.

Every key the node reads is this call's (``self.settings``): the mode, its
interval, change percentage, scene gap, frame cap or frame list, the
extraction window and the watermark may differ from one call to the next on
one control. The instance turns them into the extractor's configuration as
the binding begins; the extractor starts one ffmpeg process per video stream.
"""

from typing import TYPE_CHECKING, Any, Dict, Mapping, Optional
import base64
from rocketlib import IInstanceBase, AVI_ACTION, Entry, error, warning
from .IGlobal import IGlobal
from ai.common.schema import DocMetadata, Doc
from ai.common.avi.descriptor import (
    description_from_payload,
    attach_source,
    attach_name,
    current_object_path,
    derived_name,
    description_to_payload,
    nested_source,
    next_stream_index,
    image_dims,
)
from ai.common.table import Table

if TYPE_CHECKING:
    from ai.common.avi.frame import VideoFrameExtractor


def extractor_config(settings: Mapping[str, Any]) -> Dict[str, Any]:
    """
    Build the VideoFrameExtractor configuration from a call's settings.

    The resolver flattened the call's mode to its own leaves beside the shared
    ones, applied every default and enforced every bound, so a key is present
    exactly when the mode uses it.

    Args:
        settings: The call's settings (``self.settings``).

    Returns:
        dict: ``type`` (the mode), ``start_time``, ``duration``, and the mode's
        own ``fps``, ``percent``, ``frames`` or ``max_frames``.
    """
    # Step 1: every mode carries the window; the extractor reads the mode as 'type'
    config: Dict[str, Any] = {
        'type': settings['profile'],
        'start_time': settings['start_time'],
        'duration': settings['duration'],
    }

    # Step 2: the mode's own leaves. The extractor reads a rate, not an interval
    if 'interval' in settings:
        config['fps'] = 1.0 / settings['interval']
    if 'percent' in settings:
        config['percent'] = settings['percent']
    if 'list' in settings:
        config['frames'] = list(settings['list'])

    # Step 3: ffmpeg's own cap counts frames before the scene-gap check drops
    # any, so with a gap the instance applies the cap itself (_frame_callback)
    if settings.get('max_frames') and not settings.get('min_scene_gap'):
        config['max_frames'] = settings['max_frames']
    return config


class IInstance(IInstanceBase):
    """Instance handler for the Frame Grabber node: one binding, its settings, its extractor."""

    IGlobal: IGlobal

    _has_document_listener = False
    _has_image_listener = False

    _reader: 'VideoFrameExtractor' = None

    _watermark: bool = False
    _wm_location: str = ''
    _wm_filename: bool = False
    _wm_timestamp: bool = False
    _source_descriptor = None  # full stream descriptor parsed on the video BEGIN

    # Frames emitted for the current object, across all its video streams. Names and
    # chunk ids come from this rather than from a frame's position in its own video.
    _frame_ordinal: int = 0

    # The scene gap (seconds) and the frame cap of this call; 0 disables either
    _min_gap: float = 0.0
    _max_frames: int = 0

    # Per video stream, as ffmpeg's own cap counts: the frames emitted from the
    # current stream and the timestamp of the last of them
    _stream_frames: int = 0
    _last_time: Optional[float] = None

    _start_times: list

    def beginInstance(self):  # pylint: disable=C0103
        """
        Initialize the frame grabber instance.

        Reads this call's settings: the watermark, the scene gap and frame cap
        the instance applies itself, and the extractor's configuration.
        """
        from ai.common.avi.frame import VideoFrameExtractor

        # Step 1: this call's settings. A key outside the call's mode or watermark
        # branch is absent, so each read falls back to the disabled value
        settings = self.settings
        self._watermark = settings['watermark'] == 'yes'
        self._wm_location = settings.get('watermark_location', 'bottom_right')
        self._wm_filename = settings.get('watermark_filename', 'yes') == 'yes'
        self._wm_timestamp = settings.get('watermark_timestamp', 'yes') == 'yes'
        self._min_gap = settings.get('min_scene_gap', 0) or 0
        self._max_frames = settings.get('max_frames', 0) or 0

        # Step 2: a frames-mode call with no frame numbers extracts nothing; say so
        # once rather than leave an empty output unexplained
        if settings['profile'] == 'frames' and not settings['list']:
            warning('frame_grabber: specific-frames mode with no frame numbers extracts no frames')

        # Full source-video descriptor, parsed from the stream descriptor on BEGIN.
        # Drives both the watermark label and the per-frame source provenance.
        self._source_descriptor = None

        # This binding's frame start times; open() resets them per object
        self._start_times = []

        # Step 3: the extractor; it starts ffmpeg per video stream, as the stream arrives
        self._reader = VideoFrameExtractor(
            frame_callback=self._frame_callback, name='FrameGrabber', config=extractor_config(settings)
        )

    def endInstance(self):  # pylint: disable=C0103
        """
        End the instance: its decoder stops, and a frame it still delivers is dropped.

        A stream that never got its END leaves ffmpeg running on the reader's
        data thread. Its frames would arrive after the call's pipe was put
        back, when the instance acts for no caller (R325), so they are dropped
        here and ffmpeg is ended (end_decoding never waits).
        """
        reader, self._reader = self._reader, None
        self._ended = True
        if reader is not None:
            reader.end_decoding()

    def open(self, obj: Entry):
        """Open the video stream for frame extraction.

        Args:
            obj (Entry): The input entry containing the video stream.
        """
        self._start_times = []
        self._frame_ordinal = 0

    def flush(self):
        """Write a markdown table of the frames extracted since the previous flush, for a table listener.

        May run more than once per object: each run takes the rows gathered
        since the previous one and starts gathering again, so a flush with no
        new frame writes nothing. The frame numbers keep counting across the
        flushes of one object.
        """
        # Step 1: the rows since the previous flush, taken whether or not a table goes out
        rows, self._start_times = self._start_times, []

        # Step 2: one table of them, for a table listener; nothing when no frame arrived
        if rows and self.instance.hasListener('table'):
            table = Table.generate_markdown_table(headers=['Frame', 'Seconds', 'Time Stamp'], data=rows)
            self.instance.writeTable(table)

    def close(self):
        """Release the object's table rows; output went in flush().

        The base ends a video stream the producer never ended before each
        flush once it holds every byte it declared, so its frames are in that
        flush's table. A row still here came from a stream that became
        complete only after the last flush: the base ended it as the object
        closed, its frames went out on the other lanes, and the table had gone
        already. Such rows are reported, not written: close writes nothing.
        """
        # Report the rows no flush took, then let them go
        if self._start_times:
            warning(
                f'frame_grabber: {len(self._start_times)} frame(s) were extracted after the last flush (their video '
                'stream became complete only after it and was ended as the object closed); the table leaves them out'
            )
        self._start_times = []

    def writeVideo(self, action: AVI_ACTION, mimeType: str, buffer: bytes):  # pylint: disable=C0103
        """Write video data to the frame extractor.

        Args:
            action (AVI_ACTION): The AVI action indicating the stream state.
            mimeType (str): The MIME type of the video data.
            buffer (bytes): The video data buffer to process.
        """
        # On BEGIN the buffer holds the stream descriptor (not media). Store the
        # whole descriptor (source-video identity + media detail) for the watermark
        # and per-frame provenance, then hand the reader the buffer unchanged
        # (writeAVI ignores the BEGIN payload, so descriptor bytes never reach ffmpeg).
        if action == AVI_ACTION.BEGIN:
            self._source_descriptor = description_from_payload(buffer)

            # A new video stream: its timestamps start again from 0, and the frame cap
            # counts per stream as ffmpeg's own does
            self._stream_frames = 0
            self._last_time = None

        # We will use the easy writer which will handler the starting, locking,
        # writing, stopping and unlocking for us based on the action
        self._reader.writeAVI(action, mimeType, buffer)

    @staticmethod
    def _source_label(description: dict, container_path: str) -> str:
        """Build the watermark source label from what the video's producer said.

        For media extracted from a container it reads 'file @ container' (e.g. the
        file inside a zip); for a standalone file it is just the file name.

        Every key is read with a default, because a producer need not say any of them:
        a video described with nothing at all leaves the label to the container's own
        name, and a video described with nothing and no container leaves no label.

        THE CONTAINER IS THE CALLER'S TO SUPPLY. This used to read `parent` off the
        description - the object's path, which a description has no business carrying.
        The object is where that is true, and only the caller has it.

        Args:
            description (dict): What the video's producer said about its stream, or {}.
            container_path (str): The current object's path, or None.

        Returns:
            str: The source label, or None if nothing names it.
        """

        def base(path):
            """The last segment of a slash- or backslash-separated path; '' for none."""
            return str(path).replace('\\', '/').rsplit('/', 1)[-1] if path else ''

        inner = base(description.get('resource_name'))
        container = base(container_path)
        if inner and container and description.get('origin') == 'extracted':
            return f'{inner} @ {container}'
        return inner or container or None

    def _frame_description(self, frame_ordinal: int, image_size: int, width=None, height=None) -> bytes:
        """Build the BEGIN description for an extracted frame.

        Mirrors the documents lane: top level describes the image stream itself
        (`size` = the frame's own byte length, `source_mime`, `origin`, per-frame `name`
        and the stream's number), while the source video's media detail is nested under
        `source`. THE NUMBER IS THIS NODE'S NOW: the engine used to assign it from a
        counter of its own, and the frame ordinal below is not the same thing - it names
        the frame, and it would number a stream wrongly the moment this node emitted
        anything else on the image lane. So the number comes from the lane's own count.

        Args:
            frame_ordinal (int): The frame's ordinal within the object, used for the name.
                Not its position in the video — one object can carry several video streams,
                whose positions both start at 0 and whose stems match when they share a parent.
            image_size (int): The frame's PNG byte size (the image stream's own size).
            width (int): The frame width in pixels (best-effort; omitted when unknown).
            height (int): The frame height in pixels (best-effort; omitted when unknown).

        Returns:
            bytes: UTF-8 JSON enrichment for the image BEGIN.
        """
        # One-to-many: per-frame name '<stem>.frame<N>.png'. The source video nests under
        # `source` (bringing any existing chain with it) and absent dims are left out.
        # The stem comes from the video's own name when it has one, else from the object
        # this node is reading - which is where the engine used to read it for the
        # descriptor's `parent`, and the only place it is true now
        name = derived_name(
            self._source_descriptor,
            index=frame_ordinal,
            marker='frame',
            ext='png',
            fallback_path=current_object_path(self),
        )
        return description_to_payload(
            size=image_size,
            source_mime='image/png',
            origin='extracted',
            stream_index=next_stream_index(self, 'image'),
            width=width,
            height=height,
            name=name,
            # The video this frame came from, nested under `source`
            source=nested_source(self._source_descriptor) or None,
        )

    def _frame_callback(self, image: bytes, frame_number: int, time_stamp: float):
        """Handle a frame from the video stream.

        Args:
            image (bytes): The raw image data.
            frame_number (int): The frame number in the sequence.
            time_stamp (float): The timestamp of the frame in seconds.

        Returns:
            None
        """
        # A frame decoded after the call ended goes nowhere (endInstance)
        if getattr(self, '_ended', False):
            return

        # Format seconds into a string
        def format_seconds(seconds: float) -> str:
            """Seconds as HH:MM:SS.ss."""
            hours = int(seconds // 3600)
            minutes = int((seconds % 3600) // 60)
            secs = seconds % 60
            return f'{hours:02}:{minutes:02}:{secs:05.2f}'

        # If this is the end of sequence, ignore it
        if image is None:
            return

        # The frame cap and the scene gap, per video stream: a frame past the cap, or
        # closer than the gap to the last frame emitted, is dropped before any output
        # sees it, and advances nothing
        if self._max_frames and self._stream_frames >= self._max_frames:
            return
        if self._min_gap and self._last_time is not None and time_stamp - self._last_time < self._min_gap:
            return
        self._stream_frames += 1
        self._last_time = time_stamp

        # The last frame the cap allows: nothing after it is wanted, so ffmpeg stops
        # decoding now instead of running to the end of the video (with a scene gap
        # ffmpeg is not capped itself). end_decoding never waits, so it is safe here
        # on the reader's data thread
        if self._max_frames and self._stream_frames >= self._max_frames:
            # Read once: endInstance may drop the reader meanwhile
            reader = self._reader
            if reader is not None:
                reader.end_decoding()

        # Burn the watermark onto the frame before it is emitted anywhere.
        if self._watermark:
            image = self._apply_watermark(image, format_seconds(time_stamp))

        # Counted per frame, not per listener: every lane below names the frame by this
        # ordinal, so it advances once for the frame regardless of who is listening. It
        # advances before any lane runs, so a frame that a downstream node fails still
        # uses up its ordinal and the next frame does not reuse its chunk id and name.
        ordinal = self._frame_ordinal
        self._frame_ordinal += 1

        if self.instance.hasListener('table'):
            # One table covers the whole object, so the Frame column carries the ordinal
            # rather than the position in the video: several videos would otherwise each
            # contribute a row 0, a row 1, and so on, with nothing to tell them apart.
            self._start_times.append([ordinal, time_stamp, format_seconds(time_stamp)])

        if self.instance.hasListener('documents'):
            # Create the default metadata for the document
            metadata = DocMetadata(self)

            # chunkId is the frame's ordinal within the object, not its position in the
            # video: one object can carry several video streams, whose positions both
            # start at 0. `frame_number` keeps the true position.
            metadata.chunkId = ordinal
            metadata.frame_number = frame_number
            metadata.time_stamp = time_stamp

            # Provenance: the source video's media detail under `source` + a per-frame
            # name '<video-stem>.frame<N>.png' (identity/backlink is already on this
            # frame's own metadata). Both no-op when no descriptor was received.
            attach_source(metadata, self._source_descriptor)
            attach_name(metadata, self._source_descriptor, index=ordinal, marker='frame', ext='png')

            # Create the document object and save the base64 encoded image
            doc = Doc(type='Image', page_content=base64.b64encode(image).decode('utf-8'), metadata=metadata)

            # Save it
            self.instance.writeDocuments([doc])

        if self.instance.hasListener('image'):
            # The BEGIN buffer carries this frame's whole description - one flat JSON
            # object: the frame's own detail, its mime, its number on this lane, origin
            # and name, with the source video nested under `source`. Sent as it is built
            width, height = image_dims(image)
            self.instance.writeImage(
                AVI_ACTION.BEGIN,
                'image/png',
                self._frame_description(ordinal, len(image), width, height),
            )
            self.instance.writeImage(AVI_ACTION.WRITE, 'image/png', image)
            self.instance.writeImage(AVI_ACTION.END, 'image/png')

    def _apply_watermark(self, image: bytes, timestamp_text: str) -> bytes:
        """Apply a watermark to the image.

        Args:
            image (bytes): The raw image data.
            timestamp_text (str): The timestamp text to include in the watermark.

        Returns:
            bytes: The watermarked image data.
        """
        # Compose the label from the enabled parts (source label + timestamp).
        # The source label is derived from the stored descriptor (single source of truth).
        parts = []
        source_label = self._source_label(self._source_descriptor or {}, current_object_path(self))
        if self._wm_filename and source_label:
            parts.append(source_label)
        if self._wm_timestamp:
            parts.append(timestamp_text)
        if not parts:
            return image

        text = ' · '.join(parts)
        try:
            import io
            from PIL import Image, ImageDraw, ImageFont

            img = Image.open(io.BytesIO(image)).convert('RGB')
            draw = ImageDraw.Draw(img)
            width, height = img.size

            # Font scales with resolution; white text + black stroke reads on any
            # background without inspecting the pixels (v1).
            font_size = max(14, round(height * 0.03))

            def load_font(size):
                """DejaVu Sans at ``size``, else Pillow's built-in font at that size."""
                try:
                    return ImageFont.truetype('DejaVuSans.ttf', size)
                except Exception:
                    return ImageFont.load_default(size=size)

            def measure(font, stroke):
                """The label's (width, height) in pixels with ``font`` and ``stroke``."""
                left, top, right, bottom = draw.textbbox((0, 0), text, font=font, stroke_width=stroke)
                return right - left, bottom - top

            font = load_font(font_size)
            stroke = max(1, font_size // 10)
            text_w, text_h = measure(font, stroke)
            margin = font_size

            # Shrink the label (down to a floor) so long source names / small frames
            # don't push it off-frame; margin scales with the font.
            while font_size > 10 and (text_w + 2 * margin > width or text_h + 2 * margin > height):
                font_size = max(10, int(font_size * 0.85))
                font = load_font(font_size)
                stroke = max(1, font_size // 10)
                margin = font_size
                text_w, text_h = measure(font, stroke)

            x = margin if 'left' in self._wm_location else width - text_w - margin
            y = margin if 'top' in self._wm_location else height - text_h - margin
            # Clamp so the label always starts on-frame even at the size floor.
            x = max(0, min(x, width - text_w))
            y = max(0, min(y, height - text_h))

            draw.text((x, y), text, font=font, fill='white', stroke_width=stroke, stroke_fill='black')

            out = io.BytesIO()
            img.save(out, format='PNG')
            return out.getvalue()
        except Exception as e:
            # Best-effort: never drop the frame if watermarking fails.
            error(f'frame_grabber watermark failed: {e}')
            return image
