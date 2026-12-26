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
Stand-ins for what a media node reaches on the engine, for a media node's own unit test.

Test code only, outside the shipped ``ai`` package. The media base's tests import it from here; the node tests
load this file by path (``nodes/test/media_fakes.py``), so it imports nothing relative to its own folder.

No engine and no server run in such a test. The node under test answers a question through
``MediaBase`` exactly as it would in an engine, and these record what it did:

- :class:`FakeInstance`: ``hasListener``, the lane writers, ``writeAnswers``, ``sendSSE``,
  ``captureBinding`` and ``isRequestCancelled`` (a bool, or a callable read at each call).
- :class:`FakeTmp`: the ``.tmp`` door's chunked write (``open_write`` / ``write_chunk`` /
  ``close_write`` / ``discard_write``) and ``get_url``; it keeps committed files, discarded paths
  and every chunk's size. :class:`FakeFiles` is ``self.files`` holding it as ``tmp``.
- :class:`FakeClock`: a monotonic clock that only its own ``sleep`` moves, with a hook per sleep.
- :func:`fake_node`: an instance of the node's own class on those stand-ins, built with ``__new__``
  (no engine); with ``settings=``, that view is the node's ``self.settings`` (what the engine builds
  from the control's configuration and the caller's params); with ``clock=``, its jobs run on that
  clock (``MediaBase.makeJob``), so the status interval passes without the test sleeping.
- :func:`question`: a question with one line of text and, optionally, a ``mediaReturn``.

A node's test::

    from rocketlib import getServiceSchema
    from rocketlib.config import resolveConfig
    from ..media_fakes import FakeClock, fake_node, question  # nodes/test/<node>/test_<node>.py

    clock = FakeClock()
    settings = resolveConfig(getServiceSchema('rocketride.my_node'), {})  # the node's own schema
    node = fake_node(IInstance, lanes=('answers', 'image'), clock=clock, settings=settings)
    node.IGlobal = glb  # whatever else the node reads, set as on any instance
    node.writeQuestions(question('a red fox in the snow'))
    (answer,) = node.instance.answers
    assert node.files.tmp.files  # what was stored, by its path inside .tmp

A ``generate`` that waits calls ``job.wait(seconds)`` (or a producer step that calls
``clock.sleep``): on a fake clock the wait moves the clock, and the job's status events fall due.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple, Type, TypeVar

from rocketlib import AVI_ACTION
from rocketlib.config import ConfigView, resolveConfig

from ai.common.media import MediaBase, MediaJob
from ai.common.schema import Question

#: A media node class, as ``fake_node`` takes it and returns an instance of it.
NodeClass = TypeVar('NodeClass', bound=MediaBase)


class FakeTmp:
    """
    The ``.tmp`` folder of the files door (``self.files.tmp``), held in memory.

    Attributes:
        open: The write handles open now: handle -> (path, bytes so far).
        files: The committed files: path inside ``.tmp`` -> bytes.
        discarded: The paths whose write was discarded, in order.
        chunk_sizes: The size of every ``write_chunk``, in order.
        opened: Every path a write was opened on, in order.
        urls: Every ``get_url`` call: (path, expires_in).
        url_error: Raised by ``get_url`` when set (a store that mints no link).
    """

    def __init__(self) -> None:
        """Start with no files."""
        self.open: Dict[str, Tuple[str, bytearray]] = {}
        self.files: Dict[str, bytes] = {}
        self.discarded: List[str] = []
        self.chunk_sizes: List[int] = []
        self.opened: List[str] = []
        self.urls: List[Tuple[str, Optional[int]]] = []
        self.url_error: Optional[Exception] = None
        self._next = 0

    def open_write(self, path: str) -> str:
        """Open a write handle on ``path``."""
        self._next += 1
        handle = f'h{self._next}'
        self.open[handle] = (path, bytearray())
        self.opened.append(path)
        return handle

    def write_chunk(self, handle: str, data: bytes) -> int:
        """Append to an open handle; the bytes written."""
        self.open[handle][1].extend(data)
        self.chunk_sizes.append(len(data))
        return len(data)

    def close_write(self, handle: str) -> None:
        """Commit the file."""
        path, data = self.open.pop(handle)
        self.files[path] = bytes(data)

    def discard_write(self, handle: str) -> None:
        """Drop the file: it never appears."""
        path, _ = self.open.pop(handle)
        self.discarded.append(path)

    def get_url(self, path: str, expires_in: Optional[int] = None, download_name: Optional[str] = None) -> str:
        """A link naming the path and its life (or ``url_error`` raised)."""
        if self.url_error is not None:
            raise self.url_error
        self.urls.append((path, expires_in))
        return f'https://files.example/{path}?expires={expires_in}'


class FakeFiles:
    """``self.files``: only its ``tmp`` folder is used by the media base."""

    def __init__(self) -> None:
        """Make the tmp folder."""
        self.tmp = FakeTmp()


class FakeInstance:
    """
    The engine's instance of one binding (``self.instance``).

    Attributes:
        lanes: The lanes a node listens on (``hasListener``).
        cancelled: The cancel flag: a bool, or a callable read at each ``isRequestCancelled``.
        answers: Every answer written, in order.
        events: Every SSE event sent: (type, data).
        lane: Every write down each media lane: (action, mime type, bytes).
    """

    def __init__(self, lanes=('answers',), cancelled: Any = False) -> None:
        """
        Args:
            lanes: The lanes a node listens on.
            cancelled: The cancel flag: a bool, or a callable read at each ``isRequestCancelled``.
        """
        self.lanes = set(lanes)
        self.cancelled = cancelled
        self.answers: List[Any] = []
        self.events: List[Tuple[str, Dict[str, Any]]] = []
        self.lane: Dict[str, List[Tuple[int, str, bytes]]] = {'image': [], 'audio': [], 'video': []}

    def hasListener(self, lane: str) -> bool:
        """Whether a node listens on ``lane``."""
        return lane in self.lanes

    def isRequestCancelled(self) -> bool:
        """The cancel flag."""
        return bool(self.cancelled() if callable(self.cancelled) else self.cancelled)

    def writeAnswers(self, answer: Any) -> None:
        """Record an answer."""
        self.answers.append(answer)

    def writeImage(self, action: int, mime: str, buffer: bytes) -> None:
        """Record an image lane write."""
        self.lane['image'].append((action, mime, bytes(buffer)))

    def writeAudio(self, action: int, mime: str, buffer: bytes) -> None:
        """Record an audio lane write."""
        self.lane['audio'].append((action, mime, bytes(buffer)))

    def writeVideo(self, action: int, mime: str, buffer: bytes) -> None:
        """Record a video lane write."""
        self.lane['video'].append((action, mime, bytes(buffer)))

    def sendSSE(self, type: str, /, **data: Any) -> None:
        """Record an event (the engine's signature, ``type`` positional-only)."""
        self.events.append((type, data))

    def captureBinding(self) -> 'FakeInstance':
        """The binding stamp: this instance sends its events."""
        return self

    def lane_bytes(self, kind: str) -> bytes:
        """Every WRITE on a lane, joined."""
        return b''.join(buf for action, _, buf in self.lane[kind] if action == AVI_ACTION.WRITE)

    def lane_actions(self, kind: str) -> List[int]:
        """The actions on a lane, in order."""
        return [action for action, _, _ in self.lane[kind]]


class FakeClock:
    """A monotonic clock moved only by its own ``sleep``: pass it as a job's ``clock`` and ``sleep``."""

    def __init__(self, on_sleep: Optional[Callable[[float], None]] = None) -> None:
        """
        Args:
            on_sleep: Called with the time after each sleep (to flip a flag at a moment).
        """
        self.now = 0.0
        self.on_sleep = on_sleep

    def __call__(self) -> float:
        """The time."""
        return self.now

    def sleep(self, seconds: float) -> None:
        """Move the clock."""
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep(self.now)


def fake_node(
    node_class: Type[NodeClass],
    *,
    lanes=('answers',),
    cancelled: Any = False,
    clock: Optional[FakeClock] = None,
    settings: Optional[ConfigView] = None,
    **attributes: Any,
) -> NodeClass:
    """
    An instance of a media node's class on the stand-ins, built with ``__new__`` so no engine is needed.

    ``self.files`` and ``self.settings`` are read-only properties on the base, so they are replaced on
    a subclass made here (the instance's class is that subclass of ``node_class``). With ``clock``, the
    subclass's ``makeJob`` gives every job that clock and its ``sleep``.

    Args:
        node_class: The node's ``IInstance`` class (a ``MediaBase``).
        lanes: The lanes listened on.
        cancelled: The cancel flag (see :class:`FakeInstance`).
        clock: The clock the node's jobs run on; None is the real one.
        settings: The node's ``self.settings``: its schema resolved with its stored configuration, and the
            caller's params overlaid, as the engine builds it. None is a node with no settings at all.
        **attributes: Attributes to set on the instance (``MEDIA_LINK_EXPIRES_IN``, ``IGlobal``, ...).

    Returns:
        The instance: ``instance`` a :class:`FakeInstance`, ``files`` a :class:`FakeFiles`.
    """
    files = FakeFiles()
    view = settings if settings is not None else resolveConfig({}, {})

    class Faked(node_class):
        """``node_class`` with its files door, its settings and, when given, its jobs' clock replaced."""

        @property
        def files(self) -> FakeFiles:
            """The stand-in files door."""
            return files

        @property
        def settings(self) -> ConfigView:
            """The test's settings view."""
            return view

        def makeJob(self) -> MediaJob:
            """The base's job, on the test's clock when it gave one."""
            if clock is None:
                return super().makeJob()
            return MediaJob(self, self.MEDIA_KIND, interval=self.MEDIA_STATUS_INTERVAL, clock=clock, sleep=clock.sleep)

    Faked.__name__ = Faked.__qualname__ = node_class.__name__
    node = Faked.__new__(Faked)
    node.instance = FakeInstance(lanes, cancelled)
    for name, value in attributes.items():
        setattr(node, name, value)
    return node


def question(text: str = 'a red fox in the snow', media_return: Optional[str] = None) -> Question:
    """A question with one line of text and, optionally, a media preference (``'download'`` or ``'inline'``)."""
    q = Question() if media_return is None else Question(mediaReturn=media_return)
    q.addQuestion(text)
    return q


def once(chunks: List[bytes], counter: Dict[str, int]):
    """A one-shot stream of chunks that counts in ``counter`` how often it is started and how many chunks it gave."""
    counter['starts'] = counter.get('starts', 0) + 1
    for chunk in chunks:
        counter['chunks'] = counter.get('chunks', 0) + 1
        yield chunk
