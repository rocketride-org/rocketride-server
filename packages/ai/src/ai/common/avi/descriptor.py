"""Audio/video stream descriptor helper: what a producer says about the stream it sends.

A stream *descriptor* is a small JSON document delivered on the media ``BEGIN``
payload so a receiving node knows what stream it is about to consume — its size,
duration, fps, which stream of the object it is, ... — *before* the raw bytes arrive.
Without one a receiver gets an ``AVI_ACTION`` + mime + bytes and must buffer blindly.

THE PRODUCING NODE OWNS THIS METADATA. The node that calls ``BEGIN`` describes the
stream it is about to send - which stream of the object it is, and the detail only it
knows - and the engine forwards that buffer untouched. What the metadata never carries
is anything a receiver can already find out for itself: the object's name, id, path and
permissions come from the current object, not from here.

The engine used to build the descriptor instead, from the object's ``Entry``, merging
the producer's fields into an identity block of its own and numbering the stream from
its own counter. That is gone: there is one producer of a descriptor per stream, and it
is the node (or, for media extracted from a document, the parse node's Java extractor,
which sends the same shape). A receiver that reads identity keys off a descriptor finds
none and must read the current object, which is where they were always true.

Here :func:`descriptor_from_payload` parses the payload back into a :class:`Doc`.
Canonical keys are the module constants below, mirrored in the guardrail fixture
``testdata/contracts/descriptor_keys.json``, which is what holds this module and the
Java extractor to the same key set.

Wire contract (canonical keys mirrored in the guardrail fixture
``testdata/contracts/descriptor_keys.json``):

* The descriptor is a :class:`Doc` whose ``type`` is one of :data:`STREAM_TYPES` and
  whose ``page_content`` is ``None``. Its ``metadata`` is a :class:`DocMetadata`
  carrying the standard source backlink plus media fields (added dynamically via the
  model's ``extra='allow'``).
* The ``type`` marker alone identifies a payload as a descriptor. ``objectId`` and
  ``chunkId`` are required by :class:`DocMetadata` and neither is meaningful for a
  stream - identity belongs to the current object, and a stream is not a chunk - so the
  parser defaults both when they are absent and a producer need not emit either.
* ``model_dump(exclude_none=True)`` means unset optional fields are **omitted, not
  null**, so the per-stream key set varies. Consumers must read optionals defensively.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from rocketlib import AVI_ACTION
from ai.common.schema import Doc, DocMetadata

# Doc.type values that mark a payload as a stream descriptor.
STREAM_TYPES = ('VideoStream', 'AudioStream', 'ImageStream')

# Map a node-facing lane kind to the descriptor Doc type.
_KIND_TO_TYPE = {'video': 'VideoStream', 'audio': 'AudioStream', 'image': 'ImageStream'}

# origin values: how the media entered the pipeline.
ORIGINS = ('ingested', 'extracted', 'generated')

# The metadata keys a producer is expected to send for a stream it describes: which
# stream of the object this is, how many bytes it promises, and what the stream itself
# is. The five identity keys this tuple used to hold - objectId, parent, permissionId,
# signature, nodeId - went with the engine's builder: every one of them is true of the
# OBJECT, which a receiver reads from the current object, and repeating them in a
# stream's metadata invited a receiver to trust a copy. `origin` is not here because a
# producer that knows nothing else about its stream still sends a usable descriptor.
# `size` is omitted rather than sent as 0 by a producer that cannot know it before the
# first bytes go out, so a reader takes every one of these defensively. Synced to
# descriptor_keys.json, which the Java extractor is held to as well.
REQUIRED_METADATA_KEYS = (
    'source_mime',
    'size',
    'stream_index',
)

# Best-effort media keys (omitted when unknown).
OPTIONAL_COMMON_KEYS = ('start_offset', 'duration', 'container_mime', 'resource_name')
OPTIONAL_VIDEO_KEYS = ('fps', 'width', 'height')
OPTIONAL_AUDIO_KEYS = ('sample_rate', 'channels', 'format')

# Media-detail fields projected onto a derived document's `source` block: the stream
# fields a document does not already carry via its own DocMetadata (which supplies the
# identity/backlink objectId/parent/permissionId/signature/nodeId). Identity/security and
# `origin` are excluded; only media detail (mime/size/dims/timing/codec) is kept.
SOURCE_DETAIL_KEYS = (
    ('source_mime', 'size', 'stream_index') + OPTIONAL_COMMON_KEYS + OPTIONAL_VIDEO_KEYS + OPTIONAL_AUDIO_KEYS
)

# A provenance "hop layer" = the media detail above + the derived `name` that identifies
# this hop's output. Used to nest a source chain across multi-hop transforms.
SOURCE_LAYER_KEYS = SOURCE_DETAIL_KEYS + ('name',)

# Required by DocMetadata but NOT part of the stream contract; the parser supplies both.
# A stream is not a chunk, and its identity is the current object's - so a producer emits
# neither, and a payload is still a descriptor without them.
_PARSER_DEFAULTED = {'chunkId': 0, 'objectId': ''}


def descriptor_to_payload(doc: Doc) -> bytes:
    """Serialize a stream descriptor to UTF-8 JSON bytes for the ``BEGIN`` payload.

    The two keys :data:`_PARSER_DEFAULTED` names are dropped when they still hold the
    placeholder the model was given, so the wire carries only what is true of the
    stream. :class:`DocMetadata` demands an ``objectId`` and a ``chunkId``; a stream
    has neither - its identity is the current object's and it is not a chunk - so
    sending ``""`` and ``0`` would put two meaningless keys in front of every
    receiver, and an empty ``objectId`` in particular reads as "this stream belongs to
    nothing". The parser puts both back (also :data:`_PARSER_DEFAULTED`), which is why
    dropping them loses nothing. A descriptor that carries a REAL objectId - one
    forwarded from a hop that had one - keeps it: only the placeholder goes.

    Args:
        doc: The stream descriptor document (``type`` in :data:`STREAM_TYPES`).

    Returns:
        UTF-8 encoded JSON bytes. ``ensure_ascii=False`` keeps a non-ASCII name intact;
        both sides treat the payload as UTF-8.
    """
    data = doc.toDict()
    metadata = data.get('metadata')
    if isinstance(metadata, dict):
        for key, placeholder in _PARSER_DEFAULTED.items():
            if metadata.get(key) == placeholder:
                metadata.pop(key, None)
    return json.dumps(data, ensure_ascii=False).encode('utf-8')


def descriptor_from_payload(buffer: Optional[bytes]) -> Optional[Doc]:
    """Parse a media ``BEGIN`` payload into a stream descriptor.

    Args:
        buffer: The raw ``BEGIN`` byte slot. May be empty (no descriptor) or arbitrary
            non-descriptor bytes.

    Returns:
        The parsed :class:`Doc`, or ``None`` when the payload is empty, not valid UTF-8
        JSON, or not a stream descriptor. Returning ``None`` (never raising) keeps a
        raw-byte ``BEGIN`` safe and prevents a corrupt payload from killing the stream.

        A MISSING ``objectId`` IS NOT A REASON TO REJECT IT. The parser demanded one
        while the engine built every descriptor from an Entry, which is where that id
        came from; a producer describing its own stream has no business carrying the
        object's identity, so the ``type`` marker is what decides. rocketlib's own
        ``_avi_declared_size`` already read such payloads for their size, and this
        brings the two readers to the same rule.
    """
    if not buffer:
        return None
    try:
        data = json.loads(bytes(buffer).decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get('type') not in STREAM_TYPES:
        return None
    metadata = data.get('metadata')
    if not isinstance(metadata, dict):
        return None
    # Neither key means anything for a whole stream; the model wants both (_PARSER_DEFAULTED).
    for key, value in _PARSER_DEFAULTED.items():
        metadata.setdefault(key, value)
    try:
        return Doc.fromDict(data)
    except Exception:
        # Shape looked like a descriptor but failed model validation → treat as absent.
        return None


def build_stream_descriptor(pInstance: Any, kind: str, **media_fields: Any) -> Doc:
    """Build a stream descriptor from the media fields the producer knows.

    NO IDENTITY IS TAKEN FROM THE INSTANCE. This helper used to hand ``pInstance`` to
    :class:`DocMetadata`, which fills the object's id, path, permission, signature and
    node id from ``currentObject`` - exactly what a receiver can read off the current
    object itself, and what the stream's metadata must not repeat. One path now: the
    media fields, and the two keys the model demands left empty.

    Args:
        pInstance: Ignored, and kept only so the existing calls need no edit; every
            caller passes ``None`` already. It goes when the engine's own injection
            does, with the tests that simulate it.
        kind: The lane kind — ``'video'``, ``'audio'`` or ``'image'``.
        **media_fields: What the producer knows about its stream (``stream_index``,
            ``size``, ``duration``, ``fps``, ``source_mime``, ``origin``, ...). ``None``
            values are skipped so they are omitted from the payload. An ``objectId``
            passed here is still honoured, for the tests that stand in for the engine.

    Returns:
        A :class:`Doc` descriptor with ``page_content=None``.

    Raises:
        ValueError: If ``kind`` is not video/audio/image.
    """
    doc_type = _KIND_TO_TYPE.get(kind)
    if doc_type is None:
        raise ValueError(f'Unknown stream kind: {kind!r} (expected one of video|audio|image)')
    fields = dict(media_fields)
    metadata = DocMetadata(objectId=fields.pop('objectId', '') or '', chunkId=fields.pop('chunkId', 0) or 0)
    for key, value in fields.items():
        if value is not None:
            setattr(metadata, key, value)
    return Doc(type=doc_type, page_content=None, metadata=metadata)


# ---------------------------------------------------------------------------
# Derived-document provenance: stamp a media source's detail + a name onto a
# document produced from it (frame_grabber frames, transcript segments, ...).
# One implementation, consumed by every media -> document node.
# ---------------------------------------------------------------------------


def _source_stem(descriptor: Optional[Doc], fallback_path: Optional[str] = None) -> Optional[str]:
    """The source media's own file name without extension.

    THE OBJECT'S PATH IS THE CALLER'S TO SUPPLY. This used to read ``parent`` off the
    descriptor when the stream carried no name of its own - and ``parent`` was one of
    the five identity keys the ENGINE injected into every descriptor. With the engine
    out of the business of describing streams no descriptor carries it, so that
    fallback would always be absent and a derived document would quietly lose its name.
    The path is the same path it always was; what changes is where it is read, which is
    the current object, and only the caller has that.

    The stream's own ``name`` is deliberately NOT consulted here. A hop's name is what
    :func:`inherited_or_derived_name` is for, and reading it as the stem would rename
    every chained output - a crop of a frame would become ``BBC.frame0.crop0.jpg``
    instead of ``BBC.crop0.jpg``. The chain of stems stays rooted in the object, which
    is what it was rooted in when the engine supplied ``parent``.

    Args:
        descriptor: A parsed stream descriptor (:func:`descriptor_from_payload`), or None.
        fallback_path: The current object's own path, used when the stream names
            nothing. A receiver building a document already holds it on the metadata it
            is filling; a receiver naming a stream reads it off its current object.
            Omitted, a nameless stream yields no name, as it did.

    Returns:
        The basename of ``resource_name`` (else ``fallback_path``) with its extension
        dropped, or ``None`` when nothing names it.
    """
    base = None
    if descriptor is not None and descriptor.metadata is not None:
        base = getattr(descriptor.metadata, 'resource_name', None)
    base = base or fallback_path
    if not base:
        return None
    base = base.replace('\\', '/').rsplit('/', 1)[-1]  # basename
    return base.rsplit('.', 1)[0] or base  # drop extension (keep dotfiles)


def _project_source_layer(md) -> dict:
    """Build one provenance hop layer from a stream/document metadata.

    The layer is this hop's media detail + ``name`` (the fields in
    :data:`SOURCE_LAYER_KEYS` that are present) **plus** the prior hop's own ``source``
    preserved nested underneath — so chains nest to arbitrary depth by recursion of the
    data itself, with no per-hop bookkeeping.

    Args:
        md: A :class:`DocMetadata` (from a descriptor or a document), or None.

    Returns:
        dict: The hop layer, empty when ``md`` is None or carries nothing projectable.
    """
    if md is None:
        return {}
    layer = {k: getattr(md, k) for k in SOURCE_LAYER_KEYS if getattr(md, k, None) is not None}
    prior = getattr(md, 'source', None)  # the already-nested chain from the input
    if prior:
        layer['source'] = prior
    return layer


def source_media_detail(descriptor: Optional[Doc]) -> dict:
    """Project a source stream descriptor into one provenance hop layer.

    Media detail + ``name`` + the descriptor's own nested ``source`` (the prior chain).
    Empty when the descriptor is absent.

    Args:
        descriptor: A parsed stream descriptor, or None.

    Returns:
        dict: The hop layer (see :func:`_project_source_layer`).
    """
    if descriptor is None or descriptor.metadata is None:
        return {}
    return _project_source_layer(descriptor.metadata)


def image_source_layer(
    *,
    size: Optional[int] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    stream_index: Optional[int] = None,
    name: Optional[str] = None,
    prior_source: Optional[dict] = None,
) -> dict:
    """Synthesize a self-describing image-stream hop layer from known values.

    For a node that has the decoded image but no upstream descriptor to project (e.g.
    thumbnail's documents lane): builds ``{source_mime: 'image/png', ...present detail...,
    name, source: <prior chain>}``. Absent fields are omitted.

    Args:
        size: The image's byte length.
        width: The image width in pixels.
        height: The image height in pixels.
        stream_index: The per-stream index (e.g. the frame ordinal).
        name: The document's derived name.
        prior_source: The input's own ``source`` (the prior chain) to nest.

    Returns:
        dict: The hop layer.
    """
    layer = {'source_mime': 'image/png'}
    for k, v in (('size', size), ('width', width), ('height', height), ('stream_index', stream_index), ('name', name)):
        if v is not None:
            layer[k] = v
    if prior_source:
        layer['source'] = prior_source
    return layer


def image_dims(image_bytes: Optional[bytes]) -> tuple:
    """Best-effort ``(width, height)`` of an encoded image, or ``(None, None)`` on failure.

    Reads the image header via Pillow (no full pixel decode). Never raises, so a caller can
    always attempt it before emitting an image ``BEGIN`` enrichment.

    Args:
        image_bytes: The encoded image bytes.

    Returns:
        tuple: ``(width, height)``, or ``(None, None)`` when the bytes are not a readable image.
    """
    try:
        import io
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as img:
            return img.width, img.height
    except Exception:
        return None, None


# Image MIME -> file extension for a derived output name (default 'png').
_MIME_EXT = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/jpg': 'jpg', 'image/webp': 'webp', 'image/gif': 'gif'}


def _ext_for_mime(mime: Optional[str]) -> str:
    """Map an image MIME type to a file extension for a derived name (default ``'png'``)."""
    return _MIME_EXT.get((mime or '').lower(), 'png')


def inherited_or_derived_name(
    descriptor: Optional[Doc], *, ext: str, fallback_path: Optional[str] = None
) -> Optional[str]:
    """The one-to-one output name: keep the input's own ``name`` if present, else derive one.

    A one-to-one transform (thumbnail, background removal, an annotated frame, ...) represents
    the *same* logical image as its input, so it keeps the input's ``name``; a raw, un-named
    input falls back to ``<source-stem>.<ext>``.

    Args:
        descriptor: The input stream descriptor, or None.
        ext: Extension for the derived fallback (used only when the input carries no name).
        fallback_path: The current object's path, for the derived fallback when the
            input names nothing at all (:func:`_source_stem`). Without it an un-named
            raw input yields no name, where the engine's old descriptor always carried
            the object's ``parent`` to derive one from.

    Returns:
        The name, or None when neither an inherited nor a derivable name exists.
    """
    md = descriptor.metadata if (descriptor is not None and descriptor.metadata is not None) else None
    inherited = getattr(md, 'name', None) if md is not None else None
    return inherited or derived_name(descriptor, ext=ext, fallback_path=fallback_path)


def current_object_path(owner: Any) -> Optional[str]:
    """The path of the object a node is working on, read defensively.

    The one place that reads it, so a node naming a stream does not copy the walk.
    It is what a descriptor's ``parent`` used to carry: the engine put the object's
    path into every stream descriptor, and a receiver that wanted the object's name
    took it from there. The object is where it is true, and every instance has one;
    a run without a current object yields ``None`` rather than raising, which is
    what every other read of the instance in this module does.

    Either shape is accepted: a node (``self``, holding ``instance``) or the engine
    binding itself (``self.instance``, holding ``currentObject``), because the helpers
    here are handed one or the other depending on the call.

    Args:
        owner: The node instance (``self``) or its ``instance``.

    Returns:
        The object's path, or ``None`` when there is no current object.
    """
    for holder in (getattr(owner, 'instance', None), owner):
        path = getattr(getattr(holder, 'currentObject', None), 'path', None)
        if path:
            return path
    return None


def next_stream_index(owner: Any, lane: str) -> int:
    """The producer's own number for the stream it is about to begin, from 0 per object.

    THE RULE, which every producer of a media stream follows and which is stated here
    once: ``stream_index`` counts PER OBJECT and PER LANE, from 0, IN THE ORDER THE
    PRODUCER BEGINS THE STREAMS. A document's embedded media is counted as one sequence
    however deeply it was nested - a picture found inside an embedded package is the
    object's next picture, not another first one. That is what the engine's three
    per-object counters did, and a receiver reading "which stream of this object is this"
    is owed the same answer from the producer now that the producer says it.

    Two cases hold the rule, one per producer language:
    ``test_descriptor.py`` for this helper, and ``TestMediaDescriptorPayload`` for the
    parse node's Java extractor, including the nested-document case.

    WHOSE COUNT THIS IS. The engine could say nothing about these streams beyond the order
    they arrived in. The number belongs to the producer: it knows that this is the third
    clip it has made for this object, or the eighth frame, or the one and only stream it
    will send. A producer that emits exactly one stream per object still asks - the answer
    is 0, which is what the engine gave it - rather than writing a 0 of its own, because a
    node that later emits anything else on that lane would then number two streams alike.

    IT IS NOT A DOMAIN ORDINAL. A frame number or a crop number counts something else:
    scan_cropper emits its crops AND the untouched scan on the one image lane, so its crop
    ordinal and its stream numbers part company at the first scan it forwards.

    THE COUNT IS CLEARED AT THE OBJECT BOUNDARY. It lives on the caller under one private
    attribute, and ``rocketlib``'s ``_avi_reset_lanes`` empties it from the wrapped
    ``open()`` - the one place every object boundary passes through. It ALSO starts again
    here when the current object's id changes, and that is not a duplicate of the reset but
    a different owner's cover: the open hook is installed only on a node that CONSUMES a
    media lane, so a pure producer (the two TTS nodes) never sees it and has only the id to
    go by. An id alone would not do for the general case - a held pipe can close an object
    and reopen the same id on the same instance, where the id has not changed and the
    object has - which is why the boundary, not the id, is what the rule rests on. A run
    with no current object at all counts as one object for as long as the caller lives.

    Args:
        owner: The producer to keep the count on, normally the node instance (``self``).
            Its current object is read defensively through ``instance.currentObject``,
            so a producer running without one still counts.
        lane: ``'image'``, ``'audio'`` or ``'video'``; each lane counts separately, as
            the engine's three counters did.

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


def index_after_forwarded(owner: Any, lane: str, descriptor: Optional[Doc]) -> int:
    """The number for a stream emitted onto a lane whose inbound stream was forwarded on.

    FOR THE REPLACEMENT TRANSFORMS, which suppress the engine's default forwarding on END
    only: the inbound ``BEGIN`` and its ``WRITE``s are passed through (the dispatcher calls
    the parent whenever the node returns normally), so TWO streams leave on that lane - the
    one that went through and the one this node emits. The engine used to number both of
    them itself; with the producer numbering, this node's own count knows nothing of the
    stream it did not emit, and both would claim 0.

    So the emitted stream takes the number AFTER the forwarded one, read off the descriptor
    that went with it. That is exact rather than nearly right: it holds however the upstream
    producer numbered its stream, which is the number the receiver actually saw.

    A node that suppresses forwarding on every action emits the only stream on its lane and
    uses :func:`next_stream_index` instead.

    Args:
        owner: The producer, for the fallback count (normally ``self``).
        lane: ``'image'``, ``'audio'`` or ``'video'``.
        descriptor: The inbound stream's descriptor, as captured on this object's ``BEGIN``.

    Returns:
        int: One past the forwarded stream's number, or this lane's next count when the
        inbound stream declared no number (nothing in this repository omits it now, so
        that is the defensive path rather than the expected one).
    """
    metadata = getattr(descriptor, 'metadata', None)
    index = getattr(metadata, 'stream_index', None)
    if isinstance(index, int) and not isinstance(index, bool) and index >= 0:
        return index + 1
    return next_stream_index(owner, lane)


def _media_begin_payload(
    descriptor: Optional[Doc],
    *,
    kind: str,
    size: Optional[int],
    origin: str,
    name: Optional[str],
    **detail: Any,
) -> bytes:
    """Assemble a media ``BEGIN`` payload — the whole descriptor, the shape all three lanes send.

    THE PAYLOAD IS THE DESCRIPTOR NOW. This used to return the bare media fields, which the
    engine merged into a descriptor it built from the object's Entry; the engine is a pipe,
    so the producer sends ``{type, metadata:{...}}`` itself. Nothing was added to what a
    producer says — the same fields go out under one wrapper — and nothing of the object's
    identity goes with them: a receiver reads that off the current object.

    The metadata describes the stream being emitted, the input's provenance is projected and
    nested under ``source`` (so an existing chain nests to any depth), and ``name`` labels
    this hop's output. Absent fields are omitted.

    Args:
        descriptor: The input stream descriptor to project as ``source``, or None.
        kind: The lane — ``'image'``, ``'audio'`` or ``'video'``; it picks the ``type``
            marker (``ImageStream``/``AudioStream``/``VideoStream``) that tells a receiver
            these bytes are a descriptor and not the stream itself.
        size: The emitted stream's byte length. Omitted when None — a producer that streams
            its bytes cannot know the total before the first one goes out. A stream that
            declares no size is one whose delivery the media lane cannot check
            (``_avi_declared_size``), which is why it is omitted rather than sent as 0.
        origin: How the stream entered this hop.
        name: The output's name (omitted when None).
        **detail: Lane-specific media fields (``duration``, ``fps``, ``channels``, ...).
            None values are skipped.

    Returns:
        bytes: The descriptor as UTF-8 JSON, for the media ``BEGIN``.
    """
    fields: dict = {'origin': origin}
    if size is not None:
        fields['size'] = size
    for key, value in detail.items():
        if value is not None:
            fields[key] = value
    source = source_media_detail(descriptor)
    if source:
        fields['source'] = source
    if name:
        fields['name'] = name
    return descriptor_to_payload(build_stream_descriptor(None, kind, **fields))


def image_begin_payload(
    descriptor: Optional[Doc],
    *,
    size: Optional[int],
    source_mime: Optional[str] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    name: Optional[str] = None,
    origin: str = 'extracted',
    stream_index: Optional[int] = None,
) -> bytes:
    """Build the ImageStream ``BEGIN`` enrichment for an image produced from media.

    Top level describes the emitted image itself (``origin``, ``size``, optional dims); the
    input's provenance is projected and nested under ``source`` (via :func:`source_media_detail`,
    so an existing chain nests to any depth); ``name`` labels this hop's output. Absent optional
    fields are omitted so ``model_dump(exclude_none=True)`` stays clean.

    Single source of truth for the enrichment shape shared by ``frame_grabber`` (one-to-many,
    passes an indexed ``name``), ``thumbnail`` and the image->image transform nodes (one-to-one,
    via :func:`forward_enriched_image`).

    Args:
        descriptor: The input stream descriptor to project as ``source``, or None.
        size: The emitted image's byte length, or None when the producer does not know
            it. Omitted from the payload when None, as on the other two lanes: a stream
            that declares no size is one whose delivery the media lane cannot check, and
            saying 0 instead would declare an empty stream and fail that check outright.
        width: The emitted image width in pixels (omitted when None).
        height: The emitted image height in pixels (omitted when None).
        name: The output's derived name (omitted when None).
        origin: How the image entered this hop; defaults to ``'extracted'``.
        source_mime: The emitted stream's OWN mime, the one the producer passes to
            ``writeImage`` beside this payload. The engine used to fill this in from the
            ``BEGIN`` mime when the producer sent none, so a producer that knows its mime
            - which is every caller, since it must pass one to the writer - states it
            here instead. Omitted when None.
        stream_index: Which stream of this object, on this lane, from 0. A producer that
            emits more than one stream per object must pass it (``next_stream_index``
            counts for it); the engine's per-object counters used to.

    Returns:
        bytes: UTF-8 JSON enrichment for the image ``BEGIN``.
    """
    return _media_begin_payload(
        descriptor,
        kind='image',
        size=size,
        origin=origin,
        name=name,
        source_mime=source_mime,
        width=width,
        height=height,
        stream_index=stream_index,
    )


def forward_enriched_image(
    instance: Any,
    descriptor: Optional[Doc],
    mime: str,
    image_bytes: bytes,
    *,
    width: Optional[int] = None,
    height: Optional[int] = None,
    origin: str = 'extracted',
    stream_index: Optional[int] = None,
) -> None:
    """Emit a one-to-one transformed image with nested source provenance.

    Replaces the bare ``writeImage(BEGIN)/WRITE/END`` triplet in an image->image node: the
    ``BEGIN`` carries an enrichment payload (:func:`image_begin_payload`) that projects the input
    ``descriptor`` under ``source`` plus an inherited-or-derived ``name``, so the source chain
    nests across this hop. Dimensions are best-effort read from ``image_bytes`` when not supplied.

    Args:
        instance: The node's ``self.instance`` (exposes ``writeImage``).
        descriptor: The input stream descriptor captured on this object's ``BEGIN``, or None.
        mime: The output image MIME type (e.g. ``'image/png'``, ``'image/jpeg'``).
        image_bytes: The encoded output image.
        width: Output width in pixels; best-effort decoded from ``image_bytes`` when None.
        height: Output height in pixels; best-effort decoded from ``image_bytes`` when None.
        origin: How the image entered this hop; defaults to ``'extracted'``.
        stream_index: Which stream of this object, on this lane, from 0. Passed by a node
            that emits more than one image per object (``next_stream_index`` counts for
            it); omitted by a one-to-one transform, which emits exactly one.
    """
    if width is None or height is None:
        width, height = image_dims(image_bytes)
    name = inherited_or_derived_name(descriptor, ext=_ext_for_mime(mime), fallback_path=current_object_path(instance))
    # `source_mime` is filled in here rather than asked of the caller: this helper is
    # handed the output mime already, and the engine used to fill it in from exactly that
    payload = image_begin_payload(
        descriptor,
        size=len(image_bytes),
        source_mime=mime,
        width=width,
        height=height,
        name=name,
        origin=origin,
        stream_index=stream_index,
    )
    instance.writeImage(AVI_ACTION.BEGIN, mime, payload)
    instance.writeImage(AVI_ACTION.WRITE, mime, image_bytes)
    instance.writeImage(AVI_ACTION.END, mime)


# ---------------------------------------------------------------------------
# Audio / video producers
#
# The image lane has declared its stream size since frame_grabber shipped; the
# other two never had a helper, so their producers send a bare BEGIN and the C++
# fills `size` in from the *source object's* Entry.size. For a synthesized stream
# — text-to-speech, a composed video — that number describes the input, not the
# output, and a consumer comparing bytes against it concludes the stream was
# truncated. These give those producers the same way to state what they are
# about to send.
#
# `size` is optional here, unlike on the image lane: a producer that streams its
# bytes from a provider cannot know the total before the first one goes out, and
# omitting the key is honest where guessing is not. `origin` defaults to
# 'generated' rather than 'extracted' — these producers synthesize or ingest,
# they do not extract from a container.
# ---------------------------------------------------------------------------


def audio_begin_payload(
    descriptor: Optional[Doc],
    *,
    size: Optional[int] = None,
    source_mime: Optional[str] = None,
    duration: Optional[float] = None,
    sample_rate: Optional[int] = None,
    channels: Optional[int] = None,
    format: Optional[str] = None,
    name: Optional[str] = None,
    origin: str = 'generated',
    stream_index: Optional[int] = None,
) -> bytes:
    """Build the AudioStream ``BEGIN`` enrichment for an audio stream this node produces.

    Args:
        descriptor: The input stream descriptor to project as ``source``, or None.
        size: The emitted clip's byte length; omit when the bytes are still streaming.
        source_mime: The emitted stream's own mime, the one passed to ``writeAudio``
            beside this payload; the engine used to fill it in. Omitted when None.
        duration: Playing time in seconds (omitted when None).
        sample_rate: Samples per second (omitted when None).
        channels: Channel count (omitted when None).
        format: Container/codec short name, e.g. ``'wav'`` (omitted when None).
        name: The output's name (omitted when None).
        origin: How the audio entered this hop; defaults to ``'generated'``.

    Returns:
        bytes: UTF-8 JSON enrichment for the audio ``BEGIN``.
    """
    return _media_begin_payload(
        descriptor,
        kind='audio',
        size=size,
        origin=origin,
        name=name,
        source_mime=source_mime,
        duration=duration,
        sample_rate=sample_rate,
        channels=channels,
        format=format,
        stream_index=stream_index,
    )


def video_begin_payload(
    descriptor: Optional[Doc],
    *,
    size: Optional[int] = None,
    source_mime: Optional[str] = None,
    duration: Optional[float] = None,
    fps: Optional[float] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    name: Optional[str] = None,
    origin: str = 'generated',
    stream_index: Optional[int] = None,
) -> bytes:
    """Build the VideoStream ``BEGIN`` enrichment for a video stream this node produces.

    Args:
        descriptor: The input stream descriptor to project as ``source``, or None.
        size: The emitted video's byte length; omit when the bytes are still streaming.
        source_mime: The emitted stream's own mime, the one passed to ``writeVideo``
            beside this payload; the engine used to fill it in. Omitted when None.
        duration: Playing time in seconds (omitted when None).
        fps: Frames per second (omitted when None).
        width: Frame width in pixels (omitted when None).
        height: Frame height in pixels (omitted when None).
        name: The output's name (omitted when None).
        origin: How the video entered this hop; defaults to ``'generated'``.

    Returns:
        bytes: UTF-8 JSON enrichment for the video ``BEGIN``.
    """
    return _media_begin_payload(
        descriptor,
        kind='video',
        size=size,
        origin=origin,
        name=name,
        source_mime=source_mime,
        duration=duration,
        fps=fps,
        width=width,
        height=height,
        stream_index=stream_index,
    )


def forward_enriched_audio(
    instance: Any,
    descriptor: Optional[Doc],
    mime: str,
    audio_bytes: bytes,
    *,
    duration: Optional[float] = None,
    sample_rate: Optional[int] = None,
    channels: Optional[int] = None,
    format: Optional[str] = None,
    name: Optional[str] = None,
    origin: str = 'generated',
    stream_index: Optional[int] = None,
) -> None:
    """Emit a whole audio clip as one enriched stream.

    For a producer holding the complete clip in memory, which is every audio producer
    today. One that writes in chunks builds the payload with :func:`audio_begin_payload`
    and drives the triplet itself.

    Unlike the image equivalent this derives no ``name``: these producers have no inbound
    stream descriptor to derive one from, so a caller that wants a name passes it.

    Args:
        instance: Anything exposing ``writeAudio`` — a node's ``self.instance``, or a pipe.
        descriptor: The input stream descriptor to nest as ``source``, or None.
        mime: The audio MIME type, e.g. ``'audio/wav'``.
        audio_bytes: The complete encoded clip.
        duration: Playing time in seconds.
        sample_rate: Samples per second.
        channels: Channel count.
        format: Container/codec short name.
        name: The output's name.
        origin: How the audio entered this hop; defaults to ``'generated'``.
        stream_index: Which stream of this object, on this lane, from 0; omitted by a
            producer that emits exactly one clip per object.
    """
    # `source_mime` is filled in here, not asked of the caller: this helper already has
    # the output mime, and the engine used to fill the key in from exactly that
    payload = audio_begin_payload(
        descriptor,
        size=len(audio_bytes),
        source_mime=mime,
        stream_index=stream_index,
        duration=duration,
        sample_rate=sample_rate,
        channels=channels,
        format=format,
        name=name,
        origin=origin,
    )
    instance.writeAudio(AVI_ACTION.BEGIN, mime, payload)
    instance.writeAudio(AVI_ACTION.WRITE, mime, audio_bytes)
    instance.writeAudio(AVI_ACTION.END, mime)


def forward_enriched_video(
    instance: Any,
    descriptor: Optional[Doc],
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
    """Emit a whole video as one enriched stream.

    The counterpart to :func:`forward_enriched_audio`; a producer that writes the video in
    chunks uses :func:`video_begin_payload` and drives the triplet itself.

    Args:
        instance: Anything exposing ``writeVideo`` — a node's ``self.instance``, or a pipe.
        descriptor: The input stream descriptor to nest as ``source``, or None.
        mime: The video MIME type, e.g. ``'video/mp4'``.
        video_bytes: The complete encoded video.
        duration: Playing time in seconds.
        fps: Frames per second.
        width: Frame width in pixels.
        height: Frame height in pixels.
        name: The output's name.
        origin: How the video entered this hop; defaults to ``'generated'``.
        stream_index: Which stream of this object, on this lane, from 0; omitted by a
            producer that emits exactly one video per object.
    """
    # `source_mime` is filled in here, not asked of the caller: this helper already has
    # the output mime, and the engine used to fill the key in from exactly that
    payload = video_begin_payload(
        descriptor,
        size=len(video_bytes),
        source_mime=mime,
        stream_index=stream_index,
        duration=duration,
        fps=fps,
        width=width,
        height=height,
        name=name,
        origin=origin,
    )
    instance.writeVideo(AVI_ACTION.BEGIN, mime, payload)
    instance.writeVideo(AVI_ACTION.WRITE, mime, video_bytes)
    instance.writeVideo(AVI_ACTION.END, mime)


def attach_source(metadata: DocMetadata, descriptor: Optional[Doc]) -> DocMetadata:
    """Stamp the source stream's media detail onto ``metadata.source`` (in place).

    No-op when the descriptor is absent or carries no media detail, so
    ``model_dump(exclude_none=True)`` stays clean.

    Args:
        metadata: The output document's metadata to enrich.
        descriptor: The source stream descriptor, or None.

    Returns:
        The same ``metadata`` (for chaining).
    """
    detail = source_media_detail(descriptor)
    if detail:
        metadata.source = detail
    return metadata


def derived_name(
    descriptor: Optional[Doc],
    *,
    index: Optional[int] = None,
    marker: str = 'frame',
    ext: Optional[str] = None,
    fallback_path: Optional[str] = None,
) -> Optional[str]:
    """Build the derived-document name string from the source media.

    ``<stem>.<marker><index>.<ext>`` for one-to-many (``index`` given); ``<stem>.<ext>``
    for one-to-one. The extension is omitted when ``ext`` is None (e.g. embeddings).

    Args:
        descriptor: The source stream descriptor, or None.
        index: Per-item index for one-to-many outputs; omit for one-to-one.
        marker: Item marker for one-to-many names (e.g. ``'frame'``, ``'segment'``).
        ext: Output extension (e.g. ``'png'``, ``'txt'``); omit for extensionless outputs.
        fallback_path: The current object's path, used when the stream names nothing
            (see :func:`_source_stem`). A caller naming a STREAM passes it from its own
            current object; :func:`attach_name` takes it from the metadata it is given.

    Returns:
        The derived name, or ``None`` when neither the source nor ``fallback_path``
        names anything.
    """
    stem = _source_stem(descriptor, fallback_path)
    if not stem:
        return None
    name = stem if index is None else f'{stem}.{marker}{index}'
    return f'{name}.{ext}' if ext else name


def attach_name(
    metadata: DocMetadata,
    descriptor: Optional[Doc],
    *,
    index: Optional[int] = None,
    marker: str = 'frame',
    ext: Optional[str] = None,
) -> DocMetadata:
    """Stamp a human-readable ``metadata.name`` derived from the source media (in place).

    Thin wrapper over :func:`derived_name`; no-op when nothing names the source, so a
    bare ``.frame0.png`` is never emitted. The document's own ``parent`` is the
    fallback: it is the current object's path, which the caller has already filled in
    from the instance (``DocMetadata.defaultMetadata``), and it is what a descriptor's
    ``parent`` was before the engine stopped putting the object's identity into a
    stream's metadata. So a name derived from the object survives the removal without
    one caller changing.

    Args:
        metadata: The output document's metadata to enrich.
        descriptor: The source stream descriptor, or None.
        index: Per-item index for one-to-many nodes; omit for one-to-one.
        marker: Item marker for one-to-many names (e.g. ``'frame'``, ``'segment'``).
        ext: Output extension (e.g. ``'png'``, ``'txt'``); omit for extensionless outputs.

    Returns:
        The same ``metadata`` (for chaining).
    """
    # Only a descriptor that names nothing falls back to the object. With NO descriptor
    # there is no stream being described, and naming the output after the object would
    # invent provenance where none arrived - which is what the no-descriptor cases pin.
    name = derived_name(
        descriptor,
        index=index,
        marker=marker,
        ext=ext,
        fallback_path=getattr(metadata, 'parent', None) if descriptor is not None else None,
    )
    if name:
        metadata.name = name
    return metadata


def swap_ext(name: Optional[str], ext: str) -> Optional[str]:
    """Replace a derived name's trailing file extension: ``a.b.png`` -> ``a.b.<ext>``.

    Only swaps a real trailing extension (short alphanumeric after the last dot); when
    the name has none (e.g. an extensionless embedding name), the new extension is
    appended instead. ``None`` in -> ``None`` out.

    Args:
        name: The existing document name, or None.
        ext: The extension to set (without a leading dot).

    Returns:
        The renamed string, or None when ``name`` is falsy.
    """
    if not name:
        return None
    stem, dot, last = name.rpartition('.')
    if dot and last.isalnum() and len(last) <= 5:
        return f'{stem}.{ext}'
    return f'{name}.{ext}'


def rename_ext(metadata: Optional[DocMetadata], ext: str) -> Optional[DocMetadata]:
    """Return ``metadata`` with its ``name``'s extension swapped to ``ext``.

    For a node that changes a document's content type (e.g. image -> text): copies the
    metadata **before** mutating (so a shared/upstream metadata object is not altered)
    and swaps the name extension via :func:`swap_ext`. Returns the input unchanged when
    it is None or carries no name.

    Args:
        metadata: The document metadata to rename, or None.
        ext: The new extension (without a leading dot).

    Returns:
        A renamed copy, or the original ``metadata`` when there is nothing to rename.
    """
    if metadata is None or not getattr(metadata, 'name', None):
        return metadata
    renamed = metadata.model_copy()
    renamed.name = swap_ext(renamed.name, ext)
    return renamed
