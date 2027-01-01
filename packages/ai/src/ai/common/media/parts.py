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
What a media node hands the base: its parts, its job states, and the errors the base knows.

A node's ``generate`` yields, in the model's order, text (a ``str`` or an item model) and
:class:`MediaPart` values. A media part names its bytes by a source the base reads once:
bytes already in memory, an iterable of byte chunks, a binary file object, or a
:class:`MediaUrl` the provider returned. The limits every media node shares are here too.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional, Tuple

from rocketride.mixins.chat import MEDIA_ITEM_TYPES

#: The media kinds, each also the name of its lane: the SDK's media item types.
MEDIA_KINDS = MEDIA_ITEM_TYPES

#: An item is returned inline only when it is smaller than this many bytes; a larger one is stored, so the caller still gets it.
INLINE_MAX_BYTES = 16 * 1024 * 1024

#: The most of one stream a Return node holds by value when it reached ``INLINE_MAX_BYTES`` and the caller has no
#: ``.tmp`` to store it in: past it the object fails, rather than hold a stream of any length in memory.
UNSTORED_MAX_BYTES = 4 * INLINE_MAX_BYTES

#: The link validity a media node asks for by default, in seconds: the server's cap.
LINK_EXPIRES_IN = 3600

#: The longest link the server mints, in seconds (``file_store.py``); a longer request is clamped to it.
LINK_EXPIRES_MAX = 3600

#: The most bytes one lane write carries, and one read of a stream or file object asks for: 1 MiB, the channel's chunk.
CHUNK_BYTES = 1024 * 1024

#: The most bytes one generated item may have, from any source: a larger one fails before or while it is read.
MEDIA_MAX_BYTES = 1024 * 1024 * 1024

#: The most redirects a :class:`MediaUrl` read follows, each to an https link on one of the provider's hosts.
MEDIA_URL_MAX_REDIRECTS = 5

#: The states a provider's job reports through :class:`JobState`.
JOB_STATES = ('queued', 'working', 'done', 'failed', 'cancelled')


@dataclass
class MediaUrl:
    """
    A file the provider hosts, read once by an HTTP GET as it streams.

    The link is read only over https and only from one of ``hosts``; a redirect is followed only to an https
    link on one of them (at most ``MEDIA_URL_MAX_REDIRECTS``), and any other fails the part before it is sent.

    Attributes:
        url: The provider's link to the file (``https``). Only a link the provider returned.
        hosts: The provider's own hosts its files are served from (``files.provider.example``), exactly; a
            link or a redirect to any other host is refused.
        headers: Headers the GET sends (a provider whose files need its key).
        client: The node's own ``httpx.Client`` to send the GET through (its base URL, its auth); None builds
            a plain client on the operator's outbound settings (``httpx_kwargs``), closed after the read.
        timeout: Seconds one connect or one read may take. There is no limit on the whole download's time;
            its bytes stop at ``MEDIA_MAX_BYTES``.
    """

    url: str
    hosts: Tuple[str, ...]
    headers: Optional[Mapping[str, str]] = None
    client: Any = None
    timeout: float = 60.0

    def __post_init__(self) -> None:
        """Refuse ``hosts`` given as anything but a list of host names (``host_names``).

        Raises:
            TypeError: ``hosts`` is a string (``('files.provider.example')`` with no trailing comma), or
                not a tuple, list or set of strings.
        """
        host_names(self.hosts)


def host_names(hosts: Any) -> frozenset:
    """
    Return the host names of a ``MediaUrl.hosts`` value, in lower case.

    Read where the value is set and again where a link is checked against it, since the field can be
    assigned after the value is built. One string, or a string-like value, would be read as its
    characters, each a host (``e`` would allow ``https://e/``); a generator would be empty after its
    first use.

    Raises:
        TypeError: ``hosts`` is not a tuple, list or set whose members are all strings.
    """
    if not isinstance(hosts, (tuple, list, set, frozenset)) or not all(isinstance(host, str) for host in hosts):
        raise TypeError('hosts is the list of the provider hosts, not one string: write (host,)')
    return frozenset(host.lower() for host in hosts)


@dataclass
class MediaPart:
    """
    One generated image, audio clip or video, as the node hands it to the base.

    Attributes:
        mime_type: The file's type (``image/png``). Required, except for a :class:`MediaUrl` source, where None
            takes the response's ``Content-Type``.
        source: The bytes: ``bytes`` / ``bytearray`` / ``memoryview``, an iterable of byte chunks (a
            generator streaming from the provider), a binary file object (``read(n)``), or a
            :class:`MediaUrl`. Read exactly once.
        kind: ``'image'``, ``'audio'`` or ``'video'``; None is the node's own kind (``MEDIA_KIND``). It
            names the item type and the lane the part is written to.
        name: A file name for the lane's description (``sunset.png``). The stored file gets its own name.
        size: The total bytes, when the node knows them and the source cannot say (a stream). A source that
            delivers a different number fails the part.
        description: More keys for the lane's ``BEGIN`` description (``width``, ``height``, ``duration``, ...).
    """

    mime_type: Optional[str]
    source: Any
    kind: Optional[str] = None
    name: Optional[str] = None
    size: Optional[int] = None
    description: Optional[Dict[str, Any]] = None


@dataclass
class JobState:
    """
    What a provider's job reports, as the node's ``status`` function translates it for ``run_job``.

    Attributes:
        state: ``'queued'``, ``'working'``, ``'done'``, ``'failed'`` or ``'cancelled'`` (by the provider).
        message: The provider's own words: the failure for ``failed`` and ``cancelled``; ignored otherwise.
        step: The step reached, when the provider reports real progress.
        total: The steps in all, beside ``step``.
        extra: More fields for the status event (``queuePosition``, ...), sent as given.
    """

    state: str
    message: str = ''
    step: Optional[int] = None
    total: Optional[int] = None
    extra: Dict[str, Any] = field(default_factory=dict)


class MediaCancelled(Exception):
    """
    The caller cancelled the request while the node generated.

    Raised out of ``writeQuestions`` (and ``mediaAnswer``) once the base has stopped the reader,
    discarded any file it was writing and called the node's cancel hook. No answer is written and no
    lane is ended: the engine refuses lane writes after a cancel and fails the request as cancelled.
    """


class MediaRefused(ValueError):
    """
    A question the node refuses before the provider is called: the caller's to fix, not to retry.

    A node raises it too, for a value its provider would refuse (a size out of range). It becomes the
    answer's ``error`` with this ``code`` and the message as written, so write it for the caller.

    Args:
        message: The sentence the caller reads.
        code: ``'invalid_request'`` (the default) or ``'tools_unsupported'``.
    """

    def __init__(self, message: str, code: str = 'invalid_request') -> None:
        """Keep the code beside the message."""
        super().__init__(message)
        self.code = code


class MediaJobFailed(RuntimeError):
    """
    The provider failed the item: its job reported ``failed`` or ``cancelled`` (``run_job``).

    The message is the provider's own words, sanitized (``sanitize_provider_message``), for the run log:
    the base logs it, and the answer's error names only this type, since a provider's text can hold
    request ids, organization names or keys. A provider that could not be reached for 3 minutes is not
    this: ``run_job`` fails the item with our own sentence then, an ``ExplainedError``.
    """


class ProviderUnreachable(ConnectionError):
    """
    Raised by a node's ``status`` or ``result`` function when it could not ask the provider.

    ``run_job`` retries it every 15 seconds and fails the item after 3 minutes of it, with our own sentence
    (an ``ExplainedError``) that names only the type of the last error. A transport error
    (a timeout, a refused connection) and an HTTP 429 or 5xx count the same without this wrapper.
    """
