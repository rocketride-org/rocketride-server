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
The shared base of the media nodes: the nodes that generate images, audio and video.

A node subclasses :class:`MediaBase`, sets ``MEDIA_KIND``, and implements ``generate(question, job)``
yielding text and :class:`MediaPart` values in the model's order. See ``base`` for what the base does.
"""

from .base import MediaBase, description_of, media_return
from .job import (
    CANCEL_POLL,
    JOB_POLL_INTERVAL,
    STATUS_EVENT,
    STATUS_INTERVAL,
    UNREACHABLE_LIMIT,
    UNREACHABLE_RETRY,
    MediaJob,
)
from .parts import (
    CHUNK_BYTES,
    INLINE_MAX_BYTES,
    JOB_STATES,
    LINK_EXPIRES_IN,
    LINK_EXPIRES_MAX,
    MEDIA_KINDS,
    MEDIA_MAX_BYTES,
    MEDIA_URL_MAX_REDIRECTS,
    UNSTORED_MAX_BYTES,
    JobState,
    MediaCancelled,
    MediaJobFailed,
    MediaPart,
    MediaRefused,
    MediaUrl,
    ProviderUnreachable,
)
from .router import TMP_PREFIX, Routed, route

__all__ = [
    'CANCEL_POLL',
    'CHUNK_BYTES',
    'INLINE_MAX_BYTES',
    'JOB_POLL_INTERVAL',
    'JOB_STATES',
    'LINK_EXPIRES_IN',
    'LINK_EXPIRES_MAX',
    'MEDIA_KINDS',
    'MEDIA_MAX_BYTES',
    'MEDIA_URL_MAX_REDIRECTS',
    'STATUS_EVENT',
    'STATUS_INTERVAL',
    'TMP_PREFIX',
    'UNREACHABLE_LIMIT',
    'UNREACHABLE_RETRY',
    'UNSTORED_MAX_BYTES',
    'JobState',
    'MediaBase',
    'MediaCancelled',
    'MediaJob',
    'MediaJobFailed',
    'MediaPart',
    'MediaRefused',
    'MediaUrl',
    'ProviderUnreachable',
    'Routed',
    'description_of',
    'media_return',
    'route',
]
