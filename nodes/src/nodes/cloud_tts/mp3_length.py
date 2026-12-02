# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The play length of an MP3 clip, from its frame headers.

The cloud vendors answer with MP3 and no length, and the node meters the
audio it produced (``audio_seconds``). Every MPEG audio frame holds a fixed
number of samples, so walking the frames gives the length exactly, for
constant and variable bitrates alike, with no decoder and no dependency.
"""

# Bitrates in kbps by bitrate index (index 0 is free format, 15 is invalid):
# MPEG-1 by layer, then MPEG-2/2.5 Layer I, then MPEG-2/2.5 Layers II and III
_BITRATES = {
    (1, 1): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (1, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (1, 3): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (2, 1): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (2, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (2, 3): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}

# Sample rates by the header's version bits (0 = MPEG-2.5, 2 = MPEG-2, 3 = MPEG-1)
_SAMPLE_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def _frame(header: bytes):
    """
    One frame header's length in bytes and its samples per channel.

    Args:
        header: The four header bytes.

    Returns:
        ``(frame_bytes, samples, sample_rate)``, or None when the bytes are not a usable header.
    """
    b1, b2 = header[1], header[2]
    if header[0] != 0xFF or (b1 & 0xE0) != 0xE0:
        return None
    version, layer_bits = (b1 >> 3) & 3, (b1 >> 1) & 3
    bitrate_index, rate_index, padding = b2 >> 4, (b2 >> 2) & 3, (b2 >> 1) & 1
    # Reserved version or layer, free-format or invalid bitrate, reserved rate
    if version == 1 or layer_bits == 0 or bitrate_index in (0, 15) or rate_index == 3:
        return None
    layer = 4 - layer_bits
    bitrate = _BITRATES[(1 if version == 3 else 2, layer)][bitrate_index] * 1000
    sample_rate = _SAMPLE_RATES[version][rate_index]
    if layer == 1:
        return (12 * bitrate // sample_rate + padding) * 4, 384, sample_rate
    # Layer III outside MPEG-1 holds half the samples of a Layer II frame
    samples = 576 if layer == 3 and version != 3 else 1152
    return samples // 8 * bitrate // sample_rate + padding, samples, sample_rate


def mp3_seconds(data: bytes) -> float:
    """
    The play length of an MP3 clip in seconds: the samples of every whole frame over their rate.

    A leading ID3v2 tag is skipped; bytes that are not a frame header (a
    trailing ID3v1 tag, damage) are passed over to the next header.

    Args:
        data: The MP3 bytes.

    Returns:
        Seconds of audio; 0.0 when no frame is found.
    """
    pos = 0
    # ID3v2: a 10-byte header whose size is four 7-bit bytes, plus a footer when flagged
    if data[:3] == b'ID3' and len(data) >= 10:
        size = (data[6] << 21) | (data[7] << 14) | (data[8] << 7) | data[9]
        pos = 10 + size + (10 if data[5] & 0x10 else 0)
    seconds = 0.0
    end = len(data)
    while pos + 4 <= end:
        frame = _frame(data[pos : pos + 4])
        if frame is None or pos + frame[0] > end:
            # Not a header here (or a cut final frame): on to the next sync byte
            nxt = data.find(b'\xff', pos + 1)
            if nxt < 0:
                break
            pos = nxt
            continue
        length, samples, sample_rate = frame
        seconds += samples / sample_rate
        pos += length
    return seconds
