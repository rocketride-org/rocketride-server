# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
LLMBase - the shared IInstance of every LLM node.

The chat is the control's; the model, its limits and the tuning leaves are
this call's (plan 4.1 rule 4): each request resolves them from
``self.settings`` and serves them on the chat (``ChatBase.calling``), so one
control answers a call on one model and the next on another without
rebuilding its IGlobal.
"""

import inspect
from typing import Any, Callable, List, Optional, Tuple

from rocketlib import IInstanceBase, IJson, debug, getServiceDefinition, invoke_function, warning
from rocketlib.doors import DoorError
from ai.common.chat import ChatBase, ChatCall, SettingMissing
from ai.common.egress_chat import sanitize_provider_message
from ai.common.schema import Question, Answer, AnswerError, MediaItem, MediaValue
from ai.common.scopes import setting_words
from ai.common.llm_native_stream import STOP_SEQUENCES_VAR
from ai.common.llm_adapter import turn_usage
from ai.common.llm_failover import FAILOVER, is_failover_error
from ai.common.llm_tools import (
    MEDIA_READER_VAR,
    InvalidRequest,
    MediaRequestTooLarge,
    MediaTooLarge,
    MediaUnreadable,
    ToolsUnsupported,
    check_media_input,
    needs_native_tools,
    tmp_location,
)
from ai.common.util import ExplainedError


#: The field of an ``IInvokeLLM.Ask`` (its extra fields are allowed) by which a caller asks ``ask`` to answer a
#: failure our own code classifies (``_explained_error``: an ``ExplainedError``, a refusal of the question such as
#: media or tools the model does not take, a setting the node lacks, a value its connection does not allow) as the
#: Answer's ``error``, as ``writeQuestions`` answers it, instead of raising it: what an invoke raises reaches the
#: caller across the engine as a plain ``Exception`` with the message alone. Any other failure is raised as before.
#: The agents' ``call_llm`` and ``call_llm_json`` set it.
EXPLAINED_AS_ANSWER = 'explained_as_answer'


def _missing_text(e: SettingMissing, node: str) -> str:
    """What a person reads of a call refused for a setting the node lacks: the node, the setting, where to set it."""
    return f"{node} has no {setting_words(e.setting)}. Set it in the node's settings."


def _answer_error(e: Exception, node: str) -> AnswerError:
    """Type a failed call, so a client can tell its own mistake from the provider failing.

    Every failed question is answered this way: the Answer carries the error and no content.
    Only our own messages go back. The provider's text can hold URLs, request ids and org
    names, so a provider error names just the exception type; the full text is logged. A
    failure our own code explains (``ExplainedError``: a refused key, a rate limit, a model the
    provider lacks, each as the node words it; a reply the model spent its whole output budget
    on before answering) is answered with its code and its sentence as written. A value the
    node's connection does not allow (``Credential.require``) is answered
    ``invalid_request`` with the reason ``not_allowed`` and the server's own sentence, which
    names the connection, never a secret. A setting the node lacks is answered
    ``invalid_request`` with the sentence naming the node (``node``) and the setting. A
    question the caller must fix (``InvalidRequest``: a broken turn rule, colliding tool
    names, a tool result with no call, media its model does not take, a media file that
    cannot be read or is too large) is ``invalid_request`` in its own words.
    """
    explained = _explained_error(e, node)
    if explained is not None:
        return explained
    return AnswerError(code='provider_error', message=f'the model provider call failed ({type(e).__name__})')


def _explained_error(e: Exception, node: str) -> Optional[AnswerError]:
    """The error of a failed call our own code classifies, with its code and our sentence; None for any other.

    The classified part of ``_answer_error`` (see there): ``ask`` answers these as data for a caller that asks
    (``EXPLAINED_AS_ANSWER``), and raises any other.
    """
    from rocketlib import CredentialRefused

    if isinstance(e, CredentialRefused) and e.code == 'not_allowed':
        return AnswerError(code='invalid_request', reason='not_allowed', message=str(e))
    if isinstance(e, SettingMissing):
        return AnswerError(code='invalid_request', message=_missing_text(e, node))
    if isinstance(e, ToolsUnsupported):
        return AnswerError(code='tools_unsupported', message=str(e))
    if isinstance(e, InvalidRequest):
        return AnswerError(code='invalid_request', message=str(e))
    if isinstance(e, ExplainedError):
        return AnswerError(code=e.code, reason=e.reason, message=str(e))
    return None


class LLMBase(IInstanceBase):
    """Shared base instance for LLM-style nodes.

    This class is the canonical node-level base for LLM providers and adapters.
    Provider-specific request/retry behavior remains in ai.common.chat.ChatBase.

    The chat client is the CONTROL's (plan 4.1 rule 1): the node's IGlobal
    builds ``_chat`` once in ``beginGlobal`` from ``self.config``, the
    control's resolved configuration, and every binding of that control
    reads it through ``self.IGlobal``. The values of a call are this
    binding's: ``_call`` resolves them from ``self.settings``.
    """

    def _call(self) -> ChatCall:
        """Return this call's generation values, resolved from ``self.settings``."""
        return self.IGlobal._chat.resolve_call(self.settings)

    def _node_title(self) -> str:
        """
        The node's title as the canvas shows it: the name it was given, else its service's title.

        Returns:
            The title; the provider's name when its service is not found.
        """
        glb = getattr(self.IGlobal, 'glb', None)
        name = str(getattr(glb, 'name', '') or '').strip()
        if name and name != str(getattr(glb, 'id', '') or ''):
            return name
        provider = str(getattr(glb, 'logicalType', '') or '')
        definition = getServiceDefinition(provider) if provider else None
        title = IJson.toDict(definition).get('title') if definition else None
        return title if isinstance(title, str) and title.strip() else provider or 'The model node'

    def _question(
        self,
        question: Question,
        on_chunk: Optional[Callable[[str], None]] = None,
        on_finish: Optional[Callable[[Optional[str]], None]] = None,
        on_reasoning_chunk: Optional[Callable[[str], None]] = None,
        stop: Optional[List[str]] = None,
    ) -> Answer:
        chat = self.IGlobal._chat
        call = self._call()
        # Every driver passes here, including those that override chat(), so the refusals
        # happen before any file is read or any provider called, and cost no tokens: media
        # the call's model does not take, and a question only native tool calling can send
        # (a turn, tools, a tool call or result in the history) to a driver without it.
        media = check_media_input(question, call.media_input, call.model)
        if needs_native_tools(question) and not getattr(chat, 'supports_tools', False):
            raise ToolsUnsupported(call.model or type(chat).__name__)
        # Publish the stop sequences on the per-call contextvar so ChatBase's model sinks
        # forward them to the provider API. A contextvar (not a chat() kwarg) leaves the
        # many chat()/_chat() provider overrides untouched. Reset in finally so a stop from
        # one request never bleeds into the next on a reused chat instance. The media
        # reader is published the same way: the chat reads the caller's files through it.
        token = STOP_SEQUENCES_VAR.set(stop or None)
        reader_token = MEDIA_READER_VAR.set(self._read_media)
        try:
            # Every request the chat sends for this question reads this call's values
            with chat.calling(call):
                self._check_media_sizes(media, chat)
                # Legacy drivers override chat(self, question) without streaming callbacks.
                try:
                    accepts_stream = 'on_chunk' in inspect.signature(chat.chat).parameters
                except (TypeError, ValueError):
                    accepts_stream = True
                if not accepts_stream:
                    return chat.chat(question)
                return chat.chat(
                    question,
                    on_chunk=on_chunk,
                    on_finish=on_finish,
                    on_reasoning_chunk=on_reasoning_chunk,
                )
        finally:
            MEDIA_READER_VAR.reset(reader_token)
            STOP_SEQUENCES_VAR.reset(token)

    def _check_media_sizes(self, media: List[MediaItem], chat: ChatBase) -> None:
        """
        Refuse, from the files' sizes before any file is read, media over its item's limit or over the request's total.

        Every item counts, so one file named again and again counts each time it is named,
        and a user-side history entry's media counts as the question's own does (`media` is
        what ``check_media_input`` gives). The reader checks the same limits again as it
        reads (``MediaInput.block``), for a file that grows in between.

        Args:
            media: The media items the question sends its model, in order.
            chat: The call's chat, whose driver names the limits.

        Raises:
            MediaUnreadable: A file that cannot be found or reached.
            MediaTooLarge: A file over its kind's limit (``ChatBase.media_input_limit``).
            MediaRequestTooLarge: Files over the request's total (``ChatBase.media_request_limit``).
        """
        # A question with no media asks its driver for no limit and reads nothing
        if not media:
            return
        total = chat.media_request_limit()
        sent = 0
        for item in media:
            size = self._media_file(item.value)[2]
            limit = chat.media_input_limit(item.type)
            if size > limit:
                raise MediaTooLarge(item.type, item.value.path or '', size, limit)
            sent += size
            if sent > total:
                raise MediaRequestTooLarge(sent, total)

    def _media_file(self, value: MediaValue) -> Tuple[Any, str, int]:
        """
        Find the file of one media item in the caller's ``.tmp``: its door, its path there and its size.

        Args:
            value: The item's value; its ``path`` names the file.

        Returns:
            ``(door, rest, size)``: the files door of the path's scope, the path inside it, and the size in bytes.

        Raises:
            MediaUnreadable: Not a ``.tmp`` path, no such file (a file in ``.tmp`` is kept for a
                limited time), or the files door refused it.
        """
        kind = value.mimeType.split('/', 1)[0]
        path = value.path or ''
        location = tmp_location(path)
        if location is None:
            raise MediaUnreadable(kind, path, "it is not a path in the caller's .tmp")
        scope, rest = location
        try:
            door = self.files.tmp.at(scope) if scope else self.files.tmp
            info = door.stat(rest)
        except DoorError as e:
            raise MediaUnreadable(kind, path, str(e)) from e
        if not info.get('exists'):
            raise MediaUnreadable(
                kind, path, 'there is no such file (a file in .tmp is kept for a limited time): attach it again'
            )
        return door, rest, int(info.get('size') or 0)

    def _read_media(self, value: MediaValue, max_size: int) -> bytes:
        """
        Read the file of one media item of the question being served, from the caller's ``.tmp``.

        The ``MediaReader`` this node publishes for each request (``MEDIA_READER_VAR``): the
        chat reads the files through the node's door, which is the caller's, so a path to
        another person's ``.tmp`` (or a scope the caller cannot reach) is refused by the
        files door. Only the file's MIME type and size are logged, never its bytes.

        Args:
            value: The item's value; its ``path`` names the file (``.tmp/<rest>``,
                ``@<word>/.tmp/<rest>`` or ``=team/<id>/.tmp/<rest>``).
            max_size: The most bytes the item may hold.

        Returns:
            The file's bytes.

        Raises:
            MediaUnreadable: Not a ``.tmp`` path, no such file (a file in ``.tmp`` is kept for a
                limited time), or the files door refused it.
            MediaTooLarge: The file holds more than ``max_size`` bytes.
        """
        kind = value.mimeType.split('/', 1)[0]
        path = value.path or ''
        door, rest, size = self._media_file(value)
        if size > max_size:
            raise MediaTooLarge(kind, path, size, max_size)
        try:
            data = door.read(rest, max_size=max_size)
        except DoorError as e:
            # The size check above passed: a file that grew past the limit while it was read is refused by the door
            raise MediaUnreadable(kind, path, str(e)) from e
        debug(f'    Media input: {value.mimeType}, {len(data)} bytes')
        return data

    def writeQuestions(self, question: Question):
        # Stream the model's reasoning live, one line at a time, on the chat
        # 'thinking' lane (same channel as agents). The answer is written normally.
        buf: list = []

        def _noop(_text: str) -> None:
            pass

        def _emit_thinking(message: str) -> None:
            if message:
                try:
                    self.instance.sendSSE('thinking', message=message)
                except Exception:
                    pass

        def _flush_reasoning(force: bool = False) -> None:
            # Emit complete lines; keep the trailing partial in buf so the next
            # delta can continue it — unless forced (long paragraph or stream end).
            lines = ''.join(buf).splitlines(keepends=True)
            remainder = lines.pop() if (lines and not force and not lines[-1].endswith('\n')) else ''
            buf[:] = [remainder] if remainder else []
            for line in lines:
                _emit_thinking(line.strip())

        def on_reasoning_chunk(text: str) -> None:
            if not text:
                return
            buf.append(text)
            # Stream live: emit complete lines, or force a flush once a newline-less
            # paragraph grows enough to show progress.
            if '\n' in text:
                _flush_reasoning()
            elif sum(len(p) for p in buf) >= 120:
                _flush_reasoning(force=True)

        # Scope this turn's model calls so a prior call's usage can't bleed into this
        # answer and the collector stays bounded to one turn.
        with turn_usage() as read_usage:
            try:
                answer = self._question(
                    question,
                    on_chunk=_noop,
                    on_reasoning_chunk=on_reasoning_chunk,
                )
            except Exception as e:
                # The provider's raw text can echo the key it refused: what is logged is sanitized
                said = sanitize_provider_message(str(e))
                warning(f'writeQuestions: LLM call failed: {type(e).__name__}: {said}')
                # Every failure is the Answer's error, with no content, whatever the question
                answer = Answer(error=_answer_error(e, self._node_title()))
                # A turn that failed after burning tokens still spent them: the adapters
                # report from their own finally, so the scope holds what was billed —
                # hang it on the error answer or the Trace shows nothing for exactly the
                # turn the user opens.
                failed_usage = read_usage()
                if failed_usage:
                    answer.tokens = failed_usage
                self.instance.writeAnswers(answer)
                return

            _flush_reasoning(force=True)  # emit any trailing partial line
            usage = read_usage()  # turn total: summed across every model call this turn
            if usage:
                answer.tokens = usage  # shown in the Trace "Tokens" grid on the answers lane
            self.instance.writeAnswers(answer)

    @invoke_function
    def getContextLength(self, _param):
        """Return the context window of this call's model."""
        chat = self.IGlobal._chat
        with chat.calling(self._call()):
            return chat.getTotalTokens()

    @invoke_function
    def getOutputLength(self, _param):
        """Return the most tokens one reply of this call's model may hold."""
        chat = self.IGlobal._chat
        with chat.calling(self._call()):
            return chat.getOutputTokens()

    @invoke_function
    def getTokenCounter(self, _param):
        """Return a counter of this call's model's tokens; it keeps the call, so it counts the same wherever it runs."""
        chat = self.IGlobal._chat
        call = self._call()

        def count(value: str) -> int:
            with chat.calling(call):
                return chat.getTokens(value)

        return count

    @invoke_function
    def ask(self, param):
        # Each invoke shows its own cost: the scope reads only the calls made while it
        # was open (its own, plus any nested sub-agent calls it drove). When an agent
        # drives this invoke, the agent's outer scope still sees the same calls for the
        # turn total; the outermost scope bounds and clears the collector.
        with turn_usage() as read_usage:
            try:
                answer = self._question(param.question, stop=getattr(param, 'stop', None))
            except Exception as e:
                # An invoke raises back across the engine as a plain Exception with the message
                # alone, losing the type and the code. A caller that asks for it (the agents'
                # call_llm, EXPLAINED_AS_ANSWER) gets a failure our code classifies as data instead:
                # the Answer's error, as writeQuestions answers it. Any other failure is raised
                as_data = getattr(param, EXPLAINED_AS_ANSWER, False)
                # An agent with backup models asks whether one of them could answer (FAILOVER is False)
                has_backup = getattr(param, FAILOVER, None) is False
                explained = _explained_error(e, self._node_title()) if as_data or has_backup else None
                # A refusal of our own (invalid_request, tools_unsupported) is one any model would get;
                # only a provider error is looked at
                if has_backup and (explained is None or explained.code == 'provider_error'):
                    setattr(param, FAILOVER, is_failover_error(e))
                if explained is None or not as_data:
                    raise
                debug(f'ask: the call failed, answered with its error: {type(e).__name__}: {explained.message}')
                answer = Answer(error=explained)
            usage = read_usage()
            if usage:
                answer.tokens = usage  # shown in the Trace "Tokens" grid on this invoke's row
        return answer
