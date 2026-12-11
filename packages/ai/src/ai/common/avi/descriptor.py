# =============================================================================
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
A media stream's description: whatever JSON the node that sends it chooses to send.

There is no fixed shape. A media lane's ``BEGIN`` buffer carries a JSON object if its
producer wants it to, holding whatever that producer has to say. No key is required - not a
type, a mime, a size or a stream number - none is forbidden, and a producer may send
nothing at all.

So receiving is one function, :func:`description_from_payload`, which gives back a plain
dict or None. Everything else here is optional: a node may build its own JSON instead.

A RECEIVER reads every key with a default, looks at the stream itself, or raises an error
naming what it needed and did not get.

THE KEYS A PRODUCER SENDS are written in that node's own README - what it puts in a
description, what each key means, and when it leaves one out. There is no schema and no
list of blessed keys, because the set belongs to the producer.

THE OBJECT'S IDENTITY IS NOT A STREAM'S. ``objectId``, ``chunkId``, ``parent``,
``permissionId``, ``signature`` and ``nodeId`` belong to the object a node is working on,
and a receiver reads them from its current object rather than from a stream. Nothing here
writes them and no producer in this repository sends them, which its tests assert on what
reaches the wire. Nothing filters them either: a list of keys that are taken out is as
fixed a contract as a list of keys that must be in, and a producer's own ``parent`` - the
frame or the page this stream came from - is its to send.

ONE CONVENTION: a description nested inside another sits under the key ``source``, which the
nesting helpers overwrite.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Optional

from rocketlib import AVI_ACTION
from ai.common.schema import DocMetadata

#: The extension a derived image name gets for a mime type, defaulting to png.
_MIME_EXT = {'image/jpeg': 'jpg', 'image/jpg': 'jpg', 'image/png': 'png', 'image/webp': 'webp'}

# ---------------------------------------------------------------------------
# The wire
# ---------------------------------------------------------------------------


def description_from_payload(buffer: Optional[bytes]) -> Optional[Dict[str, Any]]:
    """
    Read a media ``BEGIN`` buffer as the stream's description.

    Args:
        buffer (Optional[bytes]): The raw ``BEGIN`` byte slot, which may be empty and may
            hold anything at all.

    Returns:
        Optional[Dict[str, Any]]: The JSON object the producer sent, as a plain dict, or
        None when the buffer is empty, is not UTF-8, is not JSON, or is JSON that is not an
        object. None means this stream came with no description, which is allowed.
    """
    if not buffer:
        return None
    try:
        parsed = json.loads(bytes(buffer).decode('utf-8'))
    except (UnicodeDecodeError, ValueError, RecursionError):
        # RecursionError is NOT a ValueError - it is a RuntimeError - and json.loads raises
        # it for deeply nested input: b'[' * 100000 is enough. A receiver reads this slot
        # with whatever a producer put there, so the one thing it must never do is raise
        return None
    return parsed if isinstance(parsed, dict) else None


def description_to_payload(**fields: Any) -> bytes:
    """
    Encode a description for the ``BEGIN`` buffer, leaving out what the producer does not know.

    A key whose value is None is omitted rather than sent as null: an absent key says "I do
    not know this", a null says "I know it is nothing".

    Args:
        **fields: Whatever this producer has to say about the stream it is beginning.

    Returns:
        bytes: UTF-8 JSON, with ``ensure_ascii=False`` so a non-ASCII name survives.
    """
    return json.dumps({k: v for k, v in fields.items() if v is not None}, ensure_ascii=False).encode('utf-8')


def nested_source(description: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    An upstream description, ready to nest under ``source`` in this hop's own.

    Every key the upstream producer chose travels, as it sent it. One that already carries a
    ``source`` brings it along, so the chain goes as deep as the pipeline is long with no
    per-hop bookkeeping. A copy is returned, so a mutation downstream cannot travel back.

    Args:
        description (Optional[Dict[str, Any]]): The description this node received, or
            None, or anything else that arrived in that slot.

    Returns:
        Dict[str, Any]: A copy of it, or ``{}`` when there is nothing to nest.
    """
    if not isinstance(description, dict):
        return {}
    return dict(description)


# ---------------------------------------------------------------------------
# Counting the streams of one object
# ---------------------------------------------------------------------------


def next_stream_index(owner: Any, lane: str) -> int:
    """
    The producer's own number for the stream it is about to begin, from 0 per object.

    The rule, for a producer that wants to number its streams: per object, per lane, from 0,
    in the order the producer begins them, a document's embedded media counting as one
    sequence however deeply nested. Nothing requires a producer to number anything.

    The count lives on the caller and is cleared at each object's ``open()`` by
    ``rocketlib``'s ``_avi_reset_lanes``; it also restarts here when the current object's id
    changes, which covers a producer whose ``open`` is not wrapped.

    Args:
        owner (Any): The producer to keep the count on, normally the node instance. Its
            current object is read defensively, so a producer without one still counts.
        lane (str): ``'image'``, ``'audio'`` or ``'video'``; each counts separately.

    Returns:
        int: The stream's number, 0 for the first of this object on this lane.
    """
    object_id = getattr(getattr(getattr(owner, 'instance', None), 'currentObject', None), 'objectId', None)
    counts = getattr(owner, '_stream_counts', None)
    if counts is None or counts.get('object') != object_id:
        counts = {'object': object_id}
        setattr(owner, '_stream_counts', counts)
    index = int(counts.get(lane, 0))
    counts[lane] = index + 1
    return index


def index_after_forwarded(owner: Any, lane: str, description: Optional[Dict[str, Any]]) -> int:
    """
    The number for a stream emitted onto a lane whose inbound stream was forwarded on.

    For a node that suppresses the engine's default forwarding on END only: the inbound
    ``BEGIN`` and its writes are passed through, so two streams leave on that lane and this
    node's own count cannot see the first. The emitted one takes the number after it.

    Args:
        owner (Any): The producer, for the fallback count.
        lane (str): ``'image'``, ``'audio'`` or ``'video'``.
        description (Optional[Dict[str, Any]]): The inbound stream's description.

    Returns:
        int: One past the forwarded stream's number, or this lane's next count when the
        inbound stream named no number - which it need not.
    """
    index = description.get('stream_index') if isinstance(description, dict) else None
    if isinstance(index, int) and not isinstance(index, bool) and index >= 0:
        return index + 1
    return next_stream_index(owner, lane)


# ---------------------------------------------------------------------------
# Naming a derived output after the stream it came from
# ---------------------------------------------------------------------------


def image_dims(image_bytes: Optional[bytes]) -> tuple:
    """
    Best-effort ``(width, height)`` of an encoded image, or ``(None, None)``.

    Reads the header through Pillow, with no full decode, and never raises.

    Args:
        image_bytes (Optional[bytes]): The encoded image.

    Returns:
        tuple: ``(width, height)``, or ``(None, None)`` when they cannot be read.
    """
    if not image_bytes:
        return (None, None)
    try:
        from io import BytesIO

        from PIL import Image

        with Image.open(BytesIO(image_bytes)) as image:
            return image.size
    except Exception:  # noqa: BLE001 - dimensions are best-effort by contract
        return (None, None)


def current_object_path(owner: Any) -> Optional[str]:
    """
    The path of the object a node is working on, read defensively.

    Either shape is accepted: a node (holding ``instance``) or the binding itself (holding
    ``currentObject``).

    Args:
        owner (Any): The node instance or its ``instance``.

    Returns:
        Optional[str]: The object's path, or None when there is no current object.
    """
    for holder in (getattr(owner, 'instance', None), owner):
        path = getattr(getattr(holder, 'currentObject', None), 'path', None)
        if path:
            return path
    return None


def _source_stem(description: Optional[Dict[str, Any]], fallback_path: Optional[str] = None) -> Optional[str]:
    """
    The source media's own file name without its extension.

    Reads ``resource_name``, the name a stream had inside its container, and falls back to
    the object's path, which only the caller has. The stream's own ``name`` is not
    consulted: that is this hop's output name, and using it as the stem would rename every
    chained output (``clip.frame0.crop0.jpg`` rather than ``clip.crop0.jpg``).

    Args:
        description (Optional[Dict[str, Any]]): The inbound description, or None.
        fallback_path (Optional[str]): The current object's path.

    Returns:
        Optional[str]: The stem, or None when nothing names the source.
    """
    base = description.get('resource_name') if isinstance(description, dict) else None
    base = base or fallback_path
    if not base:
        return None
    base = str(base).replace('\\', '/').rsplit('/', 1)[-1]
    return base.rsplit('.', 1)[0] or base


def _ext_for_mime(mime: Optional[str]) -> str:
    """The extension a derived image name gets for a mime type, defaulting to ``'png'``."""
    return _MIME_EXT.get((mime or '').lower(), 'png')


def _swap_ext(name: Optional[str], ext: str) -> Optional[str]:
    """
    Set a name's extension: ``a.b.png`` to ``a.b.<ext>``, ``clip.frame0`` to
    ``clip.frame0.<ext>``.

    The test for whether the trailing dot-part IS an extension carries the weight here. A
    name derived for one of many outputs ends in its ordinal rather than its type -
    ``clip.frame0`` - and swapping that away collapses every frame of one video onto the
    same name. So a trailing part is replaced only where it looks like an extension, short
    and alphanumeric; otherwise it is kept and the new extension appended.

    Where that rule still cannot tell: a part of five characters or fewer that is a marker
    rather than a type - ``clip.crop0`` - is read as an extension and replaced. No caller
    produces such a name today (the crop names carry ``.jpg``), so the rule is left as it
    is rather than guessing at a longer list of markers.

    Args:
        name (Optional[str]): The existing name, or None.
        ext (str): The extension to set, with no leading dot.

    Returns:
        Optional[str]: The renamed string, or None when there was no name.
    """
    if not name:
        return name
    stem, dot, last = name.rpartition('.')
    if dot and last.isalnum() and len(last) <= 5:
        return f'{stem}.{ext}'
    return f'{name}.{ext}'


def derived_name(
    description: Optional[Dict[str, Any]],
    *,
    index: Optional[int] = None,
    marker: str = 'frame',
    ext: Optional[str] = None,
    fallback_path: Optional[str] = None,
) -> Optional[str]:
    """
    Build a derived output's name from the stream it came from.

    ``<stem>.<marker><index>.<ext>`` for one-to-many, ``<stem>.<ext>`` for one-to-one, and
    no extension at all when ``ext`` is None.

    Args:
        description (Optional[Dict[str, Any]]): The source stream's description, or None.
        index (Optional[int]): Per-item index for a one-to-many output.
        marker (str): The item marker for those names, such as ``'frame'``.
        ext (Optional[str]): The output's extension, without a dot.
        fallback_path (Optional[str]): The current object's path, for a stream that names
            nothing.

    Returns:
        Optional[str]: The name, or None when nothing names the source.
    """
    stem = _source_stem(description, fallback_path)
    if not stem:
        return None
    name = stem if index is None else f'{stem}.{marker}{index}'
    return f'{name}.{ext}' if ext else name


def inherited_or_derived_name(
    description: Optional[Dict[str, Any]], *, ext: str, fallback_path: Optional[str] = None
) -> Optional[str]:
    """
    A one-to-one output's name: the input's own ``name`` if it has one, else a derived one.

    A one-to-one transform emits the same logical image as its input, so it keeps that name;
    an input that names nothing falls back to ``<stem>.<ext>``.

    Args:
        description (Optional[Dict[str, Any]]): The input stream's description, or None.
        ext (str): The extension for the derived fallback.
        fallback_path (Optional[str]): The current object's path.

    Returns:
        Optional[str]: The name, or None when neither is available.
    """
    inherited = description.get('name') if isinstance(description, dict) else None
    return inherited or derived_name(description, ext=ext, fallback_path=fallback_path)


# ---------------------------------------------------------------------------
# A derived DOCUMENT's metadata: the documents lane, not a stream
# ---------------------------------------------------------------------------


def attach_source(metadata: DocMetadata, description: Optional[Dict[str, Any]]) -> DocMetadata:
    """
    Stamp the source stream's description onto a document's ``metadata.source``, in place.

    Args:
        metadata (DocMetadata): The output document's metadata.
        description (Optional[Dict[str, Any]]): The source stream's description, or None.

    Returns:
        DocMetadata: The same metadata, for chaining; unchanged when there is nothing to
        nest, so ``model_dump(exclude_none=True)`` stays clean.
    """
    detail = nested_source(description)
    if detail:
        metadata.source = detail
    return metadata


def attach_name(
    metadata: DocMetadata,
    description: Optional[Dict[str, Any]],
    *,
    index: Optional[int] = None,
    marker: str = 'frame',
    ext: Optional[str] = None,
) -> DocMetadata:
    """
    Stamp a derived ``metadata.name`` onto a document, in place.

    A no-op when nothing names the source, so a bare ``.frame0.png`` is never emitted. The
    document's own ``parent`` is the fallback, used only when a description arrived and
    named nothing: with no description there is no stream to name the output after.

    Args:
        metadata (DocMetadata): The output document's metadata.
        description (Optional[Dict[str, Any]]): The source stream's description, or None.
        index (Optional[int]): Per-item index for a one-to-many node.
        marker (str): The item marker for those names.
        ext (Optional[str]): The output's extension.

    Returns:
        DocMetadata: The same metadata, for chaining.
    """
    name = derived_name(
        description,
        index=index,
        marker=marker,
        ext=ext,
        fallback_path=getattr(metadata, 'parent', None) if description is not None else None,
    )
    if name:
        metadata.name = name
    return metadata


def rename_ext(metadata: Optional[DocMetadata], ext: str) -> Optional[DocMetadata]:
    """
    A copy of ``metadata`` whose ``name`` ends in ``ext`` instead of what it ended in.

    For a node that changes a document's content type. Copies before mutating, so a shared
    upstream metadata object is not altered.

    Args:
        metadata (Optional[DocMetadata]): The document metadata, or None.
        ext (str): The new extension, without a dot.

    Returns:
        Optional[DocMetadata]: The renamed copy, or the input when there is nothing to
        rename.
    """
    if metadata is None or not getattr(metadata, 'name', None):
        return metadata
    renamed = metadata.model_copy()
    renamed.name = _swap_ext(renamed.name, ext)
    return renamed


# ---------------------------------------------------------------------------
# Sending a whole stream, for a producer that holds all of it
# ---------------------------------------------------------------------------


def forward_enriched_image(
    instance: Any,
    description: Optional[Dict[str, Any]],
    mime: str,
    image_bytes: bytes,
    *,
    width: Optional[int] = None,
    height: Optional[int] = None,
    origin: str = 'extracted',
    stream_index: Optional[int] = None,
) -> None:
    """
    Send one complete image as a stream, describing it on the way.

    It says: the image's mime and byte length, its dimensions (read from the bytes when not
    given), ``origin``, this hop's name, the stream's number when given, and the input's
    description under ``source``. A producer wanting to say something else builds its own.

    Args:
        instance (Any): The node's ``self.instance``, or anything exposing ``writeImage``.
        description (Optional[Dict[str, Any]]): The input stream's description, to nest.
        mime (str): The emitted image's mime type.
        image_bytes (bytes): The encoded image.
        width (Optional[int]): Width in pixels; read from the bytes when None.
        height (Optional[int]): Height in pixels; read from the bytes when None.
        origin (str): How this image came about.
        stream_index (Optional[int]): Which stream of this object on this lane.
    """
    if width is None or height is None:
        width, height = image_dims(image_bytes)
    payload = description_to_payload(
        source_mime=mime,
        size=len(image_bytes),
        width=width,
        height=height,
        origin=origin,
        stream_index=stream_index,
        name=inherited_or_derived_name(
            description, ext=_ext_for_mime(mime), fallback_path=current_object_path(instance)
        ),
        source=nested_source(description) or None,
    )
    instance.writeImage(AVI_ACTION.BEGIN, mime, payload)
    instance.writeImage(AVI_ACTION.WRITE, mime, image_bytes)
    instance.writeImage(AVI_ACTION.END, mime)


def forward_enriched_audio(
    instance: Any,
    description: Optional[Dict[str, Any]],
    mime: str,
    audio_bytes: bytes,
    *,
    duration: Optional[float] = None,
    sample_rate: Optional[int] = None,
    channels: Optional[int] = None,
    format: Optional[str] = None,  # noqa: A002 - this is the key's name on the wire
    name: Optional[str] = None,
    origin: str = 'generated',
    stream_index: Optional[int] = None,
) -> None:
    """
    Send one complete audio clip as a stream, describing it on the way.

    Derives no name: a caller that wants one passes it.

    Args:
        instance (Any): Anything exposing ``writeAudio``.
        description (Optional[Dict[str, Any]]): The input's description, to nest.
        mime (str): The clip's mime type.
        audio_bytes (bytes): The complete encoded clip.
        duration (Optional[float]): Playing time in seconds.
        sample_rate (Optional[int]): Samples per second.
        channels (Optional[int]): Channel count.
        format (Optional[str]): Container or codec short name.
        name (Optional[str]): The output's name.
        origin (str): How this clip came about.
        stream_index (Optional[int]): Which stream of this object on this lane.
    """
    payload = description_to_payload(
        source_mime=mime,
        size=len(audio_bytes),
        duration=duration,
        sample_rate=sample_rate,
        channels=channels,
        format=format,
        name=name,
        origin=origin,
        stream_index=stream_index,
        source=nested_source(description) or None,
    )
    instance.writeAudio(AVI_ACTION.BEGIN, mime, payload)
    instance.writeAudio(AVI_ACTION.WRITE, mime, audio_bytes)
    instance.writeAudio(AVI_ACTION.END, mime)


def forward_enriched_video(
    instance: Any,
    description: Optional[Dict[str, Any]],
    mime: str,
    video_bytes: bytes,
    *,
    duration: Optional[float] = None,
    fps: Optional[float] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    name: Optional[str] = None,
    origin: str = 'generated',
    stream_index: Optional[int] = None,
) -> None:
    """
    Send one complete video as a stream, describing it on the way.

    Args:
        instance (Any): Anything exposing ``writeVideo``.
        description (Optional[Dict[str, Any]]): The input's description, to nest.
        mime (str): The video's mime type.
        video_bytes (bytes): The complete encoded video.
        duration (Optional[float]): Playing time in seconds.
        fps (Optional[float]): Frames per second.
        width (Optional[int]): Frame width in pixels.
        height (Optional[int]): Frame height in pixels.
        name (Optional[str]): The output's name.
        origin (str): How this video came about.
        stream_index (Optional[int]): Which stream of this object on this lane.
    """
    payload = description_to_payload(
        source_mime=mime,
        size=len(video_bytes),
        duration=duration,
        fps=fps,
        width=width,
        height=height,
        name=name,
        origin=origin,
        stream_index=stream_index,
        source=nested_source(description) or None,
    )
    instance.writeVideo(AVI_ACTION.BEGIN, mime, payload)
    instance.writeVideo(AVI_ACTION.WRITE, mime, video_bytes)
    instance.writeVideo(AVI_ACTION.END, mime)
