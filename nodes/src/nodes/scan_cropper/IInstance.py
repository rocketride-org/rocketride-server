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

import json

from typing import Callable

from rocketlib import AVI_ACTION, Entry, IInstanceBase, error


from ai.common.avi.descriptor import (
    current_object_path,
    derived_name,
    description_from_payload,
    forward_enriched_image,
    description_to_payload,
    nested_source,
    next_stream_index,
)

from .IGlobal import IGlobal

# Crops are always re-encoded, so the output type is fixed regardless of what came in.
_OUTPUT_MIME = 'image/jpeg'


class IInstance(IInstanceBase):
    """
    Per-object plumbing: accumulate an image stream, split it, emit one stream per photo.

    Deliberately free of cv2 and numpy — every pixel touched by this node is touched behind
    ``split_scan``, which ``beginInstance`` binds to this call's settings. That keeps this class
    unit-testable in an environment with no imaging libraries, and confines the 143 MP array to
    one stack frame.
    """

    IGlobal: IGlobal

    # split_scan(image_bytes, want_images) -> (crops, regions) | None, bound to this call's settings
    split_scan: Callable = None

    # Raw bytes of the inbound image, accumulated across WRITE chunks.
    image_data: bytearray = None

    # Stream descriptor parsed on the image BEGIN (source provenance).
    _source_descriptor = None

    # Emission counter for output names. Counts files actually emitted, not regions detected,
    # so names never gain a gap that would read as lost data. Per *object*, not per stream: one
    # object can carry several image streams (an upstream fan-out, or a multi-page document),
    # and derived_name() builds every stem from the source object, so restarting at 0 for each
    # stream would emit the same filename twice.
    _crop_index: int = 0

    def beginInstance(self):
        """
        Bind this call's tunables (the scan type's detection values, deskew, quality) into ``split_scan``.

        Imported here, not at module scope: ``process`` imports cv2, which the IGlobal installed.
        """
        from .process import build_split_scan

        # The call's settings: defaults applied, the selected scan type's values flat
        self.split_scan = build_split_scan(self.settings)

    def endInstance(self):
        """Release the bound callable."""
        self.split_scan = None

    def open(self, obj: Entry):
        """
        Reset per-object state.

        Args:
            obj: The object entering the node.
        """
        self._crop_index = 0

    def writeImage(self, action: int, mimeType: str, buffer: bytes):
        """
        Accumulate an inbound scan and, on END, emit one image stream per photo found.

        Args:
            action: AVI stream action (BEGIN/WRITE/END).
            mimeType: MIME type of the image chunk.
            buffer: Raw bytes on WRITE; the source stream descriptor on BEGIN.

        Returns:
            preventDefault() to suppress the engine's default forwarding — this node replaces
            its input with the crops, so nothing should pass through untouched.
        """
        if action == AVI_ACTION.BEGIN:
            # BEGIN carries the source stream descriptor, not image bytes.
            self._source_descriptor = description_from_payload(buffer)
            self.image_data = bytearray()

        elif action == AVI_ACTION.WRITE:
            self.image_data += buffer

        elif action == AVI_ACTION.END:
            self._finish(mimeType)

        # We are re-writing the image, so don't do the default
        return self.preventDefault()

    def _finish(self, mimeType: str) -> None:
        """
        Do the work for one completed inbound scan, then release its buffers.

        Ordered so that each gate comes before the work it guards: with nothing listening there
        is no reason to decode 430 MB, and with only the text lane listening there is no reason
        to encode crops nobody will read.

        Args:
            mimeType: MIME type the scan arrived as, used when forwarding it unchanged.
        """
        source = bytes(self.image_data) if self.image_data else b''
        self.image_data = None

        wants_image = self.instance.hasListener('image')
        wants_text = self.instance.hasListener('text')
        if not wants_image and not wants_text:
            return

        result = self.split_scan(source, wants_image)

        if result is None:
            error('scan_cropper: could not decode the image; forwarding it unchanged')
            self._emit_original(source, mimeType, wants_image)
            self._emit_report(False, [], wants_text)
            return

        crops, regions = result
        for crop in crops:
            self._emit_crop(crop, regions)

        # On what was emitted, not on what was detected: every region can fail to cut.
        if not crops:
            self._emit_original(source, mimeType, wants_image)

        self._emit_report(True, regions, wants_text)

    def _emit_crop(self, crop: dict, regions: list) -> None:
        """
        Emit one cropped photo as its own image stream.

        One BEGIN/WRITE/END triplet is one downstream object; repeating it is the only way a
        node fans out. The emitted name is stamped back onto its region so the audit output on
        the text lane maps each filename to the geometry it came from.

        Args:
            crop: One entry from ``split_scan``'s crops list.
            regions: The regions list, mutated in place to record the name.
        """
        # The stem comes from the scan's own name when it has one, else from the object
        # this node is reading, which is where `parent` came from before the engine
        # stopped describing streams
        name = derived_name(
            self._source_descriptor,
            index=self._crop_index,
            marker='crop',
            ext='jpg',
            fallback_path=current_object_path(self),
        )
        payload = description_to_payload(
            size=len(crop['data']),
            source_mime=_OUTPUT_MIME,
            origin='extracted',
            # The scan this crop came from, nested: the chain goes as deep as the pipeline
            source=nested_source(self._source_descriptor) or None,
            # The LANE's count, not the crop's: this node also forwards the untouched
            # scan on this same lane (_emit_original), so a crop ordinal would number
            # two different streams the same
            stream_index=next_stream_index(self, 'image'),
            width=crop['width'],
            height=crop['height'],
            name=name,
        )
        self.instance.writeImage(AVI_ACTION.BEGIN, _OUTPUT_MIME, payload)
        self.instance.writeImage(AVI_ACTION.WRITE, _OUTPUT_MIME, crop['data'])
        self.instance.writeImage(AVI_ACTION.END, _OUTPUT_MIME)

        if name:
            regions[crop['region']]['name'] = name
        self._crop_index += 1

    def _emit_original(self, source: bytes, mimeType: str, wants_image: bool) -> None:
        """
        Forward the untouched scan, so a page we could not split does not vanish.

        Args:
            source: The scan exactly as it arrived.
            mimeType: The MIME type it arrived as.
            wants_image: False when nothing consumes the image lane, in which case there is
                nowhere to forward it to.
        """
        if not wants_image or not source:
            return
        forward_enriched_image(
            self.instance,
            self._source_descriptor,
            mimeType,
            source,
            stream_index=next_stream_index(self, 'image'),
        )

    def _emit_report(self, decoded: bool, regions: list, wants_text: bool) -> None:
        """
        Emit the detection record on the text lane.

        Sent on every path, including both failure paths. ``decoded`` is what separates "this is
        not an image I can read" from "I read it and found nothing" — without it both report
        zero regions and are indistinguishable when auditing a folder of scans.

        Args:
            decoded: Whether the input could be decoded at all.
            regions: Everything detection found, in reading order.
            wants_text: False when nothing consumes the text lane.
        """
        if not wants_text:
            return
        self.instance.writeText(json.dumps({'decoded': decoded, 'count': len(regions), 'regions': regions}))
