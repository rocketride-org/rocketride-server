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

# NOTE: Frames are buffered in memory (self._frames). Peak RAM is roughly
# frame_count × frame_size. Acceptable for <500 frames at typical resolutions.
# For larger workloads, revisit with PyAV (Option 2) or object store (Option 3).

import base64
import subprocess
from typing import ClassVar

from hosting import bundled_ffmpeg, media_ffmpeg
from rocketlib import IInstanceBase, AVI_ACTION, Entry, debug, warning

from .IGlobal import IGlobal


def _ffmpeg_exe() -> str:
    """
    Return the FFmpeg executable: the server's RR_MEDIA_FFMPEG (``--media-ffmpeg``), else the bundled one, else ``ffmpeg``.

    ``IMAGEIO_FFMPEG_EXE`` is never read: only the server's own setting chooses another binary. With no
    bundled binary the bare name is resolved on PATH when the process starts.
    """
    return media_ffmpeg() or bundled_ffmpeg() or 'ffmpeg'


# Maps MIME type to the FFmpeg image2pipe input codec name
_MIME_CODEC: dict[str, str] = {
    'image/png': 'png',
    'image/jpeg': 'mjpeg',
    'image/jpg': 'mjpeg',
    'image/webp': 'webp',
    'image/bmp': 'bmp',
    'image/tiff': 'tiff',
}


class IInstance(IInstanceBase):
    """Pipeline instance for the video composer node.

    Accumulates incoming image frames in memory and encodes them into an
    MP4 video via FFmpeg when the object is flushed. The encoded video is
    streamed to downstream nodes via AVI and to the UI client via SSE chunks.

    Attributes:
        IGlobal: Shared global state providing FFmpeg encoding configuration.
    """

    IGlobal: IGlobal

    def beginInstance(self):
        """Initialise per-instance state and load encoding settings from IGlobal.config."""
        self._frames: list[bytes] = []
        self._image_buf = bytearray()
        self._image_mime = 'image/png'
        self._filename = 'output.mp4'

        cfg = self.settings
        # Normalize numeric types up front so the range checks in _encode_video
        # can't blow up with TypeError/ValueError on non-numeric config values.
        try:
            self._fps = float(cfg.get('fps', 1.0))
            self._crf = int(cfg.get('crf', 23))
        except (TypeError, ValueError) as e:
            raise RuntimeError(f'Invalid video composer config values: {e}') from e
        self._codec = str(cfg.get('codec', 'libx264'))

    def endInstance(self):
        """Release per-instance resources."""
        self._cleanup()

    def open(self, obj: Entry):
        """Reset the frame buffers and capture the output filename from the entry.

        The partial-frame buffer is reset here too (stream-reset convention): a
        stream that ended without its END action must not leak into the next object.
        """
        self._frames = []
        self._image_buf = bytearray()
        self._filename = (obj.name if obj.hasName else None) or 'output.mp4'
        debug(f'video_composer open: filename={self._filename!r} obj.hasName={obj.hasName}')

    def flush(self):
        """Encode the frames that arrived since the previous flush to MP4 and stream the result; nothing when none did.

        May run more than once per object: each run encodes only the frames
        gathered since the previous one, as one video, and starts gathering
        again. A cancelled request skips the flush pass, so nothing is encoded
        for it.
        """
        # Step 1: the frames since the previous flush; gathering starts again whatever the encode does
        frames, self._frames = self._frames, []
        debug(f'video_composer flush: frame_count={len(frames)} filename={self._filename!r}')
        if not frames:
            debug('video_composer flush: no frames, skipping encode')
            return

        # Step 2: one video of them, streamed downstream and to the client; a failed encode fails the object
        mp4_bytes = self._encode_video(frames)
        if not mp4_bytes:
            raise RuntimeError(f'video_composer: encoding {len(frames)} frame(s) into {self._filename!r} gave no video')
        debug(f'video_composer flush: encoded ok size={len(mp4_bytes)} bytes, streaming')
        self._output_video(mp4_bytes)

    def close(self):
        """Release the object's frame buffers; output went in flush().

        The base ends an image stream the producer never ended before each
        flush once it holds every byte it declared, so its frame is in that
        flush's video. A frame still buffered here came from a stream that
        became complete only after the last flush: the base ended it as the
        object closed, after the video was encoded, so it is reported and
        dropped. close writes nothing.
        """
        # Report the frames no flush took, then let every buffer go
        if self._frames:
            warning(
                f'video_composer: {len(self._frames)} frame(s) completed after the last flush (their image stream '
                'became complete only after it and was ended as the object closed) and are not in the video'
            )
        self._cleanup()

    # ------------------------------------------------------------------
    # Image stream handling -- accumulate each frame in memory
    # ------------------------------------------------------------------

    def writeImage(self, action: AVI_ACTION, mimeType: str, buffer: bytes):
        """Accumulate image data into a frame buffer; append completed frames on END."""
        if action == AVI_ACTION.BEGIN:
            self._image_buf = bytearray()
            self._image_mime = mimeType

        elif action == AVI_ACTION.WRITE:
            if buffer:
                self._image_buf.extend(buffer)

        elif action == AVI_ACTION.END:
            if self._image_buf:
                self._frames.append(bytes(self._image_buf))
            self._image_buf = bytearray()

    # ------------------------------------------------------------------
    # FFmpeg encoding via stdin/stdout pipe -- no temp files
    # ------------------------------------------------------------------

    _ALLOWED_CODECS: ClassVar[frozenset[str]] = frozenset(
        {
            'libx264',
            'libx265',
            'libvpx',
            'libvpx-vp9',
            'libaom-av1',
            'h264_nvenc',
            'hevc_nvenc',
            'h264_videotoolbox',
            'hevc_videotoolbox',
        }
    )

    def _encode_video(self, frames: list[bytes]) -> bytes:
        """Encode ``frames`` to MP4 with ffmpeg.

        Raises:
            RuntimeError: invalid settings, a missing ffmpeg, a failed run or a
                timeout, with the cause; flush lets it fail the object.
        """
        # Validate config values before building the subprocess command.
        if self._codec not in self._ALLOWED_CODECS:
            raise RuntimeError(f'video_composer: unsupported codec {self._codec!r}')
        if not (0 <= self._crf <= 51):
            raise RuntimeError(f'video_composer: crf {self._crf} is out of range [0, 51]')
        if not (0 < self._fps <= 240):
            raise RuntimeError(f'video_composer: fps {self._fps} is out of range (0, 240]')

        # The server's RR_MEDIA_FFMPEG, else the bundled ffmpeg, else the one on PATH
        ffmpeg = _ffmpeg_exe()

        # Frames go in on stdin in their own image codec; MP4 comes out on stdout
        input_codec = _MIME_CODEC.get(self._image_mime, 'png')

        cmd = [
            ffmpeg,
            '-y',
            '-f',
            'image2pipe',
            '-framerate',
            str(self._fps),
            '-vcodec',
            input_codec,
            '-i',
            'pipe:0',
            '-c:v',
            self._codec,
            '-crf',
            str(self._crf),
            '-pix_fmt',
            'yuv420p',
            # frag_keyframe+empty_moov allows MP4 to be written to a
            # non-seekable stdout without needing to rewrite the moov atom.
            '-movflags',
            'frag_keyframe+empty_moov',
            '-f',
            'mp4',
            'pipe:1',
        ]

        # Run ffmpeg over every frame at once, bounded by a timeout
        stdin_data = b''.join(frames)
        debug(f'video_composer _encode_video: frame_count={len(frames)} input_codec={input_codec} cmd={" ".join(cmd)}')
        try:
            proc = self.process.popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            stdout, stderr = proc.communicate(input=stdin_data, timeout=300)
            debug(f'video_composer _encode_video: returncode={proc.returncode}')
            if proc.returncode != 0:
                raise RuntimeError(
                    f'video_composer: ffmpeg exited with {proc.returncode}: {stderr.decode(errors="replace")[-500:]}'
                )
            return stdout
        except subprocess.TimeoutExpired as e:
            # Stop the stuck encoder this call started; a failure to stop it is
            # logged, so the timeout is the error raised
            debug(f'video_composer _encode_video: timed out: {e}')
            try:
                proc.kill()  # flush-release-ok: the timed-out encoder this flush itself started
                proc.wait()
            except OSError as kill_error:
                debug(f'video_composer _encode_video: could not stop ffmpeg: {kill_error}')
            raise RuntimeError(f'video_composer: encoding {len(frames)} frame(s) timed out: {e}') from e
        except OSError as e:
            raise RuntimeError(f'video_composer: ffmpeg {ffmpeg!r} not found or not executable: {e}') from e
        except subprocess.SubprocessError as e:
            raise RuntimeError(f'video_composer: ffmpeg failed: {e}') from e

    # ------------------------------------------------------------------
    # Write the encoded video to downstream nodes via the engine AVI mechanism
    # ------------------------------------------------------------------

    def _output_video(self, video_data: bytes) -> None:
        # Imported here, not at module scope: `ai.common.avi` pulls its frame extractor
        # in its package __init__, which imports rocketlib's own names, and this node is
        # loaded against a stubbed rocketlib by its tests. discord and media_inspect
        # import these helpers inside their methods for the same reason
        from ai.common.avi.descriptor import next_stream_index, video_begin_payload

        chunk_size = 48 * 1024
        total_chunks = (len(video_data) + chunk_size - 1) // chunk_size

        # THE WHOLE DESCRIPTOR, because this node knows all of it before the first byte
        # goes out: it holds the encoded video. It sent `b''` while the engine built a
        # descriptor from the object being read, and with that injection gone an empty
        # BEGIN reaches a receiver as no metadata at all (`descriptor_from_payload`
        # answers None), so a composed video arrived in the response describing nothing.
        # `origin` is `generated`: this video is made here, not extracted from anything
        self.instance.writeVideo(
            AVI_ACTION.BEGIN,
            'video/mp4',
            video_begin_payload(
                None,
                size=len(video_data),
                source_mime='video/mp4',
                origin='generated',
                stream_index=next_stream_index(self, 'video'),
                name=self._filename,
            ),
        )
        offset = 0
        chunk_index = 0
        while offset < len(video_data):
            chunk = video_data[offset : offset + chunk_size]
            self.instance.writeVideo(AVI_ACTION.WRITE, 'video/mp4', chunk)
            try:
                self.instance.sendSSE(
                    'video_chunk',
                    filename=self._filename,
                    chunk_index=chunk_index,
                    total_chunks=total_chunks,
                    mime_type='video/mp4',
                    data=base64.b64encode(chunk).decode('ascii'),
                )
            except Exception as e:
                # A transport hiccup on one SSE send shouldn't abort the whole stream.
                debug(f'video_composer _output_video: sendSSE failed at chunk {chunk_index}: {e}')
            offset += chunk_size
            chunk_index += 1
        self.instance.writeVideo(AVI_ACTION.END, 'video/mp4', b'')
        self.instance.sendSSE('video_complete', filename=self._filename)
        debug(f'video_composer output_video: done, sent {total_chunks} SSE chunks filename={self._filename!r}')

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    def _cleanup(self) -> None:
        self._frames = []
        self._filename = 'output.mp4'
