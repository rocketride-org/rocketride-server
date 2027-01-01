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
MediaBase - the shared IInstance of every media node, so the LLM nodes carry no media code.

A media node generates images, audio or video: the ``questions`` lane in, ``answers`` and the lane of
its kind out. It subclasses :class:`MediaBase`, names its kind, and implements one method,
``generate(question, job)``, yielding the model's parts in order: text, and :class:`MediaPart` values
holding the bytes (in memory, a stream, a file object, or a provider URL). Everything else is here:

- the settings of each call: the node's settings with the call's own ``params`` over them, read by
  ``generate`` as ``job.settings``;
- the refusals every media node makes, before the provider is called;
- one read of each media part, routed to the caller's ``.tmp`` file, the media lane and the inline value
  (``router``), with ``download`` or ``inline`` from the question's ``mediaReturn``;
- the Answer, its items in the order the node yielded them;
- status events while it waits, the submit-then-poll helper, the cancel and the token booking (``job``);
- a failure as the answer's ``error``, never a half-written file: our own sentence, or the failure's type alone;
- the ``generate_media`` tool an agent calls (``tool``), answered the same way.

It needs the node instance (the files door, the lanes and the event sender exist only there), so it is
an ``IInstanceBase``, beside ``LLMBase`` rather than part of it.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from rocketlib import IInstanceBase, tool_function, warning

from ai.common.egress_chat import sanitize_provider_message
from ai.common.schema import (
    Answer,
    AnswerError,
    AudioItem,
    ImageItem,
    Question,
    TextItem,
    VideoItem,
    is_media_item,
    is_text_item,
)
from ai.common.util import ExplainedError

from .job import STATUS_INTERVAL, MediaJob
from .parts import (
    LINK_EXPIRES_IN,
    MEDIA_KINDS,
    MediaCancelled,
    MediaPart,
    MediaRefused,
)
from .router import forget_copies, route
from .tool import MEDIA_TOOL_OUTPUT_SCHEMA, tool_arguments, tool_description, tool_input_schema, tool_params

#: The item model of each media kind.
_ITEM_TYPES = {'image': ImageItem, 'audio': AudioItem, 'video': VideoItem}


def media_return(question: Question) -> str:
    """
    The question's media preference: ``'download'`` (the default) or ``'inline'``.

    Raises:
        MediaRefused: The question names another value.
    """
    value = getattr(question, 'mediaReturn', None) or 'download'
    if value not in ('download', 'inline'):
        raise MediaRefused(f"mediaReturn is 'download' or 'inline', got {value!r}")
    return value


def description_of(question: Question) -> str:
    """
    What the question asks the node to make: its questions' text, then its text items, each on its own line.

    Args:
        question: The question.

    Returns:
        The description, stripped; empty when the question carries no text.
    """
    lines = [str(getattr(q, 'text', '') or '').strip() for q in (question.questions or [])]
    lines += [item.value.strip() for item in (getattr(question, 'items', None) or []) if is_text_item(item)]
    return '\n'.join(line for line in lines if line)


class MediaBase(IInstanceBase):
    """
    Shared base instance for media nodes. A node sets ``MEDIA_KIND`` and implements :meth:`generate`.

    Every media node is also an agent tool: :meth:`generate_media`, declared with ``@tool_function``.

    Class attributes a node may set:
        MEDIA_KIND: ``'image'``, ``'audio'`` or ``'video'``: the node's lane and its parts' default kind.
        MEDIA_ACCEPTS: The media kinds a question's items may carry for this node (an image to edit);
            any other is refused. Empty (the default): text only.
        MEDIA_STATUS_INTERVAL: Seconds between two status events while waiting.
        MEDIA_LINK_EXPIRES_IN: Seconds a stored item's link lives; the server caps it at 3600.
    """

    MEDIA_KIND: str = ''
    MEDIA_ACCEPTS: Tuple[str, ...] = ()
    MEDIA_STATUS_INTERVAL: float = STATUS_INTERVAL
    MEDIA_LINK_EXPIRES_IN: int = LINK_EXPIRES_IN

    # ------------------------------------------------------------------
    # What the node implements
    # ------------------------------------------------------------------

    def generate(self, question: Question, job: MediaJob) -> Iterable[Any]:
        """
        Call the provider for this question and yield its parts in the model's order.

        Yield a ``str`` (or a text, JSON or reasoning item) for text and a :class:`MediaPart` for each
        image, audio clip or video. Read every setting from ``job.settings`` (this call's), run a blocking
        call inside ``with job.working(...)``, a submitted job through ``job.run_job(...)``, pass
        ``job.progress`` and ``job.is_cancelled`` to a producer that takes them, set ``job.model``, and
        book the provider's reported usage with ``job.book_tokens(...)``.

        Args:
            question: The question; its description is ``description_of(question)``.
            job: This question's job.

        Returns:
            The parts, as an iterable (normally the method is a generator).
        """
        raise NotImplementedError(f'{type(self).__name__} must implement generate(question, job)')

    def cancelGeneration(self, job: MediaJob) -> None:
        """
        Optional: cancel the provider's work for this job, best effort. Called once, when the caller cancels.

        It may run on the status worker's thread while ``generate`` is blocked in a provider call, so keep it
        short and thread-safe (set a flag, close a client, send the provider's cancel). The base discards the
        file and raises :class:`MediaCancelled` itself; the hook only stops the provider.

        Args:
            job: The job being cancelled.
        """

    def makeJob(self) -> MediaJob:
        """
        The job of one question, made by :meth:`mediaAnswer` before the node's ``generate`` is called.

        Its kind is ``MEDIA_KIND`` and its status interval ``MEDIA_STATUS_INTERVAL``, on the real
        monotonic clock. A node overrides it to give the job other waits; a node's test does, to run
        the job on a fake clock (``fake_node(..., clock=FakeClock())``, in the test stand-ins at
        packages/ai/tests/ai/common/media/media_fakes.py), so no test sleeps for the interval to pass.

        Returns:
            A new :class:`MediaJob` for this node.
        """
        return MediaJob(self, self._kind(), interval=self.MEDIA_STATUS_INTERVAL)

    def endInstance(self) -> None:
        """
        End the binding: the copies this run's media base recorded for a Return node (``router.storing``) are
        forgotten, then the instance's doors close as every node's do.

        A node that overrides it calls ``super().endInstance()``.
        """
        forget_copies(self.caller.correlationId)
        super().endInstance()

    # ------------------------------------------------------------------
    # The lane
    # ------------------------------------------------------------------

    def writeQuestions(self, question: Question) -> None:
        """
        Answer a question: generate, route each media part, and write the Answer.

        With nothing listening on ``answers`` or on the node's lanes, nothing is generated. With only a media
        lane listening, the media goes down it and nothing is stored or answered, so it runs for any caller,
        even one with no file storage.

        Raises:
            MediaCancelled: The caller cancelled.
        """
        to_answers = bool(self.instance.hasListener('answers'))
        if not to_answers and not any(self._listens(kind) for kind in MEDIA_KINDS):
            return
        answer = self.mediaAnswer(question, toAnswers=to_answers, toLanes=True)
        if answer is not None:
            self.instance.writeAnswers(answer)

    def mediaAnswer(
        self,
        question: Question,
        *,
        toAnswers: bool = True,
        toLanes: bool = True,
        mediaReturn: Optional[str] = None,
        params: Optional[Mapping[str, Any]] = None,
    ) -> Optional[Answer]:
        """
        The whole of one call: resolve its settings, refuse, generate, route, and build the Answer.

        ``writeQuestions`` calls it for a question; so does the node's tool (``generate_media``, an agent's
        call), with ``mediaReturn='download'`` so a model gets a path, never bytes, and the settings the
        model set as ``params``.

        The call's settings are the node's (``self.settings``: the control's configuration with the
        caller's params for this node) with ``params`` laid over them by the view's ``overlay``, which
        checks each value against its setting; with no ``params`` they are the node's as they are. They
        are this call's job's (``job.settings``), so parallel calls on one instance (an agent's tool
        wave) each run on their own.

        Args:
            question: The question.
            toAnswers: Build an Answer: store or inline each item. False is lane-only: nothing is stored.
            toLanes: Write each media part down its lane when a node listens there.
            mediaReturn: ``'download'`` or ``'inline'`` in place of the question's own preference.
            params: Settings for this call only, by name or by path; each must be a ``param`` of the node.
                A value its setting refuses is the caller's to fix (an ``invalid_request`` error).

        Returns:
            The Answer (an ``error`` one on a failure) when ``toAnswers``; None otherwise.

        Raises:
            MediaCancelled: The caller cancelled.
            Exception: A failure, when ``toAnswers`` is False (there is no answer to carry it).
        """
        job = self.makeJob()
        parts = None
        try:
            job.settings = self.settings.overlay(params)
            inline = (mediaReturn or media_return(question)) == 'inline'
            self.refuse(question)
            job.check_cancel()
            parts = iter(self.generate(question, job))
            items = self._collect(parts, job, toAnswers=toAnswers, toLanes=toLanes, inline=inline)
            job.check_cancel()
        except MediaCancelled:
            raise
        except BaseException as e:
            if job.is_cancelled():
                job.cancel()
                raise MediaCancelled('the request was cancelled') from e
            if not isinstance(e, Exception):
                raise
            error = self._answer_error(e)
            job.status('failed', f'Could not make the {job.kind}: {error.message}')
            if not toAnswers:
                raise
            answer = Answer(error=error)
            if job.tokens:
                answer.tokens = job.tokens
            return answer
        finally:
            close = getattr(parts, 'close', None)
            if close is not None:
                try:
                    close()
                except Exception as e:  # noqa: BLE001 - the node's own clean-up failing does not change the answer
                    warning(f'media: closing generate() failed: {type(e).__name__}')

        job.status('done', f'The {job.kind} is ready')
        if not toAnswers:
            return None
        answer = Answer()
        if job.stop_reason:
            answer.stopReason = job.stop_reason
        answer.setItems(items)
        if job.tokens:
            answer.tokens = job.tokens
        return answer

    # ------------------------------------------------------------------
    # Refusals (before the provider is called)
    # ------------------------------------------------------------------

    def refuse(self, question: Question) -> None:
        """
        Refuse what no media node can serve, before the provider is called (each a :class:`MediaRefused`).

        - tools: image, audio and video models call no tools (``tools_unsupported``);
        - a conversation in ``messages``: a media node makes media from a description, not a turn;
        - no description: the question carries no text;
        - a media item of a kind this node does not take (``MEDIA_ACCEPTS``).

        Every answer is items, so nothing is refused for how it is to be answered; ``expectJson``
        is not refused either. A node with more to refuse overrides this and calls it first.
        """
        what = f'An {self._kind()} node' if self._kind()[:1] in 'aeiou' else f'A {self._kind()} node'
        if getattr(question, 'tools', None):
            raise MediaRefused(
                f'{what} takes no tools: image, audio and video models do not call tools', code='tools_unsupported'
            )
        if getattr(question, 'messages', None):
            raise MediaRefused(f'{what} makes media from a description: put it in questions or items, not in messages')
        for item in getattr(question, 'items', None) or []:
            if is_media_item(item) and item.type not in self.MEDIA_ACCEPTS:
                raise MediaRefused(f'{what} does not take {item.type} in a question')
        if not description_of(question):
            raise MediaRefused(f'{what} needs a description of what to make: the question has no text')

    # ------------------------------------------------------------------
    # The tool (an agent's call)
    # ------------------------------------------------------------------

    @tool_function(
        input_schema=lambda self: tool_input_schema(self._kind(), tool_params(self.settings)),
        description=lambda self: tool_description(self._kind()),
        output_schema=MEDIA_TOOL_OUTPUT_SCHEMA,
    )
    def generate_media(self, args: Any) -> Dict[str, Any]:
        """
        Make what an agent's call describes: the generation a question would run, its media stored and given by path.

        The call is answered by :meth:`mediaAnswer` exactly as a question on the lane is: status events, the
        cancel, the refusals, and the media lane fed when a node listens there. Its media is
        always stored under the caller's ``.tmp`` (``mediaReturn='download'``), and the settings it sets
        are this call's ``params``.

        Args:
            args: The tool input: ``description`` and any settable setting, as an object or JSON text of one.

        Returns:
            The Answer's wire form (``Answer.model_dump()``).

        Raises:
            ValueError: The input is not an object, has no description or sets a setting a model may not set;
                a value its setting refuses; or the node refused the request.
            RuntimeError: The provider failed.
            MediaCancelled: The caller cancelled.
        """
        description, params = tool_arguments(args, tool_params(self.settings))
        question = Question()
        question.addQuestion(description)
        answer = self.mediaAnswer(question, toAnswers=True, toLanes=True, mediaReturn='download', params=params)
        if answer.error is not None:
            if answer.error.code == 'provider_error':
                raise RuntimeError(answer.error.message)
            raise ValueError(answer.error.message)
        return answer.model_dump()

    # ------------------------------------------------------------------
    # Inside
    # ------------------------------------------------------------------

    def _kind(self) -> str:
        """The node's media kind, checked."""
        kind = self.MEDIA_KIND
        if kind not in MEDIA_KINDS:
            raise TypeError(f'{type(self).__name__}.MEDIA_KIND is one of {", ".join(MEDIA_KINDS)}, got {kind!r}')
        return kind

    def _listens(self, kind: str) -> bool:
        """Whether a node listens on this media lane."""
        return bool(self.instance.hasListener(kind))

    def _collect(
        self, parts: Iterable[Any], job: MediaJob, *, toAnswers: bool, toLanes: bool, inline: bool
    ) -> List[Any]:
        """
        Route each part as the node yields it, and gather the answer's items in that order.

        Adjacent text joins into one text item; text on each side of a media item stays two items.

        Raises:
            ExplainedError: The node yielded nothing at all (a ``provider_error``, in our own words).
            TypeError: The node yielded something that is not text, an item or a media part.
        """
        items: List[Any] = []
        lanes: Dict[str, bool] = {}
        produced = False
        for part in parts:
            job.check_cancel()
            if isinstance(part, str):
                part = TextItem(value=part) if part else None
            if part is None:
                continue
            produced = True
            if isinstance(part, MediaPart):
                kind = part.kind or self._kind()
                if kind not in MEDIA_KINDS:
                    raise TypeError(f'a media part is one of {", ".join(MEDIA_KINDS)}, got {kind!r}')
                if kind not in lanes:
                    lanes[kind] = toLanes and self._listens(kind)
                routed = route(
                    self,
                    job,
                    part,
                    kind,
                    to_answer=toAnswers,
                    to_lane=lanes[kind],
                    inline=inline,
                    expires_in=self.MEDIA_LINK_EXPIRES_IN,
                )
                if routed.value is not None:
                    items.append(_ITEM_TYPES[kind](value=routed.value))
                continue
            if not hasattr(part, 'type') or not hasattr(part, 'value') or is_media_item(part):
                raise TypeError(
                    f'generate() yields text, an item or a MediaPart, not {type(part).__name__}'
                    + ('; a generated media item is a MediaPart' if is_media_item(part) else '')
                )
            if not toAnswers:
                continue
            if is_text_item(part) and items and is_text_item(items[-1]):
                items[-1] = TextItem(value=items[-1].value + part.value)
            else:
                items.append(part)
        if not produced:
            raise ExplainedError(f'the provider returned no {job.kind} and no text')
        return items

    def _answer_error(self, e: Exception) -> AnswerError:
        """
        Type a failure for the answer, so a caller can tell its own mistake from the provider failing.

        Only our own words go back, as ``LLMBase`` answers a model call: our refusals (``MediaRefused``, a
        setting the settings view refused, a value the connection does not allow, a missing setting) and a
        failure our own code explains (``ExplainedError``: a refused key, a rate limit, a content-policy
        block, each as the node words it) keep their sentences. Any other failure, the provider failing a
        job included (``MediaJobFailed``, whose message is the provider's), names only its type: a
        provider's text can hold URLs, request ids, organization names or keys. The failure's text and its
        cause's (the provider's error a node's sentence was raised from) are logged, sanitized.
        """
        from rocketlib import CredentialRefused
        from rocketlib.config import ConfigError

        from ai.common.chat import SettingMissing
        from ai.common.scopes import setting_words

        if isinstance(e, MediaRefused):
            return AnswerError(code=e.code if e.code == 'tools_unsupported' else 'invalid_request', message=str(e))
        if isinstance(e, ConfigError):
            # A per-call setting the node's settings view refused: the caller's value to fix, in the view's words
            return AnswerError(code='invalid_request', message=str(e))
        if isinstance(e, CredentialRefused) and e.code == 'not_allowed':
            return AnswerError(code='invalid_request', reason='not_allowed', message=str(e))
        if isinstance(e, SettingMissing):
            return AnswerError(
                code='invalid_request',
                message=f"The node has no {setting_words(e.setting)}. Set it in the node's settings.",
            )
        said = sanitize_provider_message(str(e))
        cause = e.__cause__
        caused = f' (from {type(cause).__name__}: {sanitize_provider_message(str(cause))})' if cause is not None else ''
        warning(f'media: the {self.MEDIA_KIND or "media"} call failed: {type(e).__name__}: {said}{caused}')
        if isinstance(e, ExplainedError):
            return AnswerError(code=e.code, message=str(e))
        return AnswerError(
            code='provider_error', message=f'the {self.MEDIA_KIND} provider call failed ({type(e).__name__})'
        )
