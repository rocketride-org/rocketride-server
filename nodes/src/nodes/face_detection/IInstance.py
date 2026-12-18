# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

import json

from rocketlib import IInstanceBase, AVI_ACTION
from ai.common.image import ImageProcessor
from ai.common.avi.descriptor import description_from_payload, forward_enriched_image, index_after_forwarded

from .IGlobal import IGlobal


class IInstance(IInstanceBase):
    """
    IInstance for the Face Detection node.

    Accepts image lane (AVI stream). Emits per frame:
      - text lane: JSON array of face detections
      - image lane: annotated frame with boxes + optional landmark dots
    """

    IGlobal: IGlobal

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._chunk_id = 0
        self._image_data = None
        self._source_descriptor = None  # stream descriptor parsed on the image BEGIN

    def open(self, object):
        """Reset the per-object buffers and counters so nothing from a previous object carries over.

        Args:
            object: The entry being opened (unused; the reset is the point).
        """
        self._chunk_id = 0
        self._image_data = None
        self._source_descriptor = None

    def _annotate(self, image, faces):
        """Draw bounding boxes and optional landmark dots onto a copy."""
        from PIL import ImageDraw

        annotated = image.copy()
        draw = ImageDraw.Draw(annotated)

        for face in faces:
            b = face['box']
            draw.rectangle(
                [b['x1'], b['y1'], b['x2'], b['y2']],
                outline='cyan',
                width=2,
            )
            label_text = f'{face["label"]} {face["score"]:.2f}'
            draw.text((b['x1'], b['y1'] - 10), label_text, fill='cyan')

            for kp in face.get('landmarks', []) or []:
                x, y = kp['x'], kp['y']
                r = 2
                draw.ellipse([x - r, y - r, x + r, y + r], outline='cyan', fill='cyan')

        return annotated

    def _emit(self, image, faces, chunk_id):
        annotated = self._annotate(image, faces)

        if self.instance.hasListener('text'):
            self.instance.writeText(json.dumps(faces))

        if self.instance.hasListener('image'):
            image_bytes = ImageProcessor.get_bytes(annotated, fmt='JPEG')
            forward_enriched_image(
                self.instance,
                self._source_descriptor,
                'image/jpeg',
                image_bytes,
                # The engine forwards the inbound stream on (only END is suppressed), so
                # this one is the stream AFTER it on this lane, not the lane's first
                stream_index=index_after_forwarded(self, 'image', self._source_descriptor),
            )

    def writeImage(self, action: int, mimeType: str, buffer: bytes):
        """Accumulate an inbound image stream and run face detection on END.

        Args:
            action: AVI stream action (BEGIN/WRITE/END).
            mimeType: MIME type of the image chunk.
            buffer: Raw bytes on WRITE; the source stream descriptor on BEGIN.

        Returns:
            preventDefault() on END to suppress default forwarding; None otherwise.

        Raises:
            RuntimeError: On END, the frame could not be decoded, processed or written;
                the message names the cause.
            Exception: An engine error raised through a lane write, for example by a
                downstream node, re-raised unchanged with its own code, text and location.
        """
        if action == AVI_ACTION.BEGIN:
            # BEGIN carries the source stream descriptor (provenance), not image bytes.
            self._source_descriptor = description_from_payload(buffer)
            self._image_data = bytearray()

        elif action == AVI_ACTION.WRITE:
            self._image_data += buffer

        elif action == AVI_ACTION.END:
            try:
                image = ImageProcessor.load_image_from_bytes(self._image_data)
                # The threshold picks the control's cached detector; the landmark flag shapes the output
                settings = self.settings
                with self.IGlobal.device_lock:
                    detector = self.IGlobal.detector_for(settings.threshold)
                    faces = detector.detect(image, settings.emit_landmarks)
                self._emit(image, faces, self._chunk_id)
            except Exception as exc:
                # A downstream node's engine error: keep its own code, text and location
                if hasattr(exc, '__formatted'):
                    raise
                cause = str(exc) or type(exc).__name__
                raise RuntimeError(f'face_detection failed to process the input frame: {cause}') from exc
            finally:
                self._image_data = None
                self._chunk_id += 1
            return self.preventDefault()
