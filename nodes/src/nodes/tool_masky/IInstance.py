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
Masky node instance.

As a tool, ``invoke`` hands the call to the call's view of the ``MaskyDriver``
the IGlobal created. As a pipeline step, each text record runs the call's action:
the node renders it, waits, downloads the finished file, streams it on the
matching media lane with its byte count declared on BEGIN, and writes a JSON
receipt on ``text``. Downloading keeps the output once Masky's signed URL
expires. The live action sends records into the configured Conversation, or,
with none configured, into the caller's own conversation, kept in the caller's
node state so all of a caller's requests share it.
"""

from __future__ import annotations

import hashlib
import json
import threading
from typing import Any, Dict

from rocketlib import IInstanceBase, warning

from .IGlobal import IGlobal, read_call_settings
from .masky_driver import MaskyDriver
from .masky_core import LIMITS, MaskyError, check_budget, estimate_turn, media_details, speech_over_limit, split_turns

#: Seconds a caller's live conversation stays saved after its last use: the
#: longest node state keeps a value, and every request that uses it writes it again
_CONVERSATION_TTL = 7 * 24 * 3600

_EXTENSIONS = {
    'audio/mpeg': 'mp3',
    'video/mp4': 'mp4',
    'image/png': 'png',
    'image/jpeg': 'jpg',
    'image/webp': 'webp',
    'image/gif': 'gif',
}

# Held while a call builds its view of the driver, so two threads of one call
# (parallel tool calls) end up with one view and one set of registries
_VIEW_LOCK = threading.Lock()


class IInstance(IInstanceBase):
    IGlobal: IGlobal

    # This call's settings and its view of the IGlobal's driver, built on first use
    _settings_map: Dict[str, Any] | None = None
    _call_driver: MaskyDriver | None = None
    # The live action's conversation for this request, once found or created
    _conversation: Dict[str, Any] | None = None

    def _call_settings(self) -> Dict[str, Any]:
        """
        This call's node settings: its own, read from its settings view, and its control's gates and budget.

        Read-only mode, deletion, public sharing, the credit cap and the share page
        are the control's, read from its configuration when it started; a call that
        sends one as a parameter is refused before this runs (the call's settings
        overlay refuses a key that is not a parameter).

        Returns:
            The settings mapping (action, defaults, gates, budgets, per-action options).

        Raises:
            ValueError: The base URL is unusable.
        """
        if self._settings_map is None:
            settings = read_call_settings(self.settings)
            # The node's settings, never the call's
            control = self.IGlobal
            settings.update(
                read_only=control.read_only,
                allow_delete=control.allow_delete,
                allow_public_sharing=control.allow_public_sharing,
                max_credits_per_call=control.max_credits_per_call,
                share=control.share,
            )
            self._settings_map = settings
        return self._settings_map

    def _driver(self) -> MaskyDriver | None:
        """
        This call's view of the IGlobal's driver, or None before the IGlobal began.

        The view carries the call's settings and the call's own registries (its
        images, jobs and conversations), so it is built once per call and kept:
        the IGlobal's driver is shared with every caller of the same configuration
        and is never written by a call.

        Returns:
            The call's ``MaskyDriver`` view, or None when the IGlobal has no driver.
        """
        # Step 1: a call that already has its view keeps using it
        if self._call_driver is None:
            # Step 2: build it under the lock and check again inside, so parallel
            # tool calls of one call share one view instead of each keeping their
            # own registries and losing the others' images and jobs
            with _VIEW_LOCK:
                driver = getattr(self.IGlobal, 'driver', None)
                if self._call_driver is None and driver is not None:
                    self._call_driver = driver.for_call(self._call_settings())
        return self._call_driver

    def invoke(self, param: Any) -> Any:  # noqa: ANN401
        driver = self._driver()
        if driver is None:
            raise RuntimeError("tool_masky: driver not initialized. Set the node's API Key")
        return driver.handle_invoke(param)

    # ------------------------------------------------------------------
    # Lanes in
    # ------------------------------------------------------------------

    def writeQuestions(self, question: Any) -> None:  # noqa: ANN401
        text = ' '.join(q.text for q in question.questions) if question.questions else ''
        self.writeText(text)

    def writeAnswers(self, answer: Any) -> None:  # noqa: ANN401
        text = answer.getText() if hasattr(answer, 'getText') else str(answer)
        self.writeText(text)

    def writeText(self, text: str) -> None:
        value = (text or '').strip()
        if value:
            settings = self._call_settings()
            if settings.get('action') == 'live':
                self._live(value)
            else:
                self._deliver(self._render(value))
        # The text lane carries receipts, never the incoming text.
        self.preventDefault()

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def _render(self, text: str) -> Dict[str, Any]:
        driver = self._driver()
        settings = self._call_settings()
        if driver is None:
            raise RuntimeError("tool_masky: driver not initialized. Set the node's API Key")
        action = settings.get('action', 'talking_head')

        if action == 'talking_head':
            over = speech_over_limit(text)
            if over:
                raise ValueError(over)
            return driver.speak_job(
                text=text,
                output=settings.get('output', 'video'),
                look=settings.get('default_look', ''),
                text_mode=settings.get('text_mode', 'literal'),
                wait=True,
            )

        if action == 'image':
            limit = LIMITS['image_prompt_chars']
            if len(text) > limit:
                raise ValueError(
                    f'Masky accepts {limit} characters per image prompt and this record has {len(text)}. '
                    'Shorten it upstream with a summarization node.'
                )
            source = settings.get('source_image_url', '')
            if source and not source.lower().startswith(('http://', 'https://')):
                raise ValueError(
                    'Source Image URL must be a public http(s) URL; Masky cannot read uploaded or local files.'
                )
            engine = settings.get('edit_engine', 'default') if source else settings.get('engine', 'default')
            return driver.image_job(prompt=text, source_url=source, engine=engine)

        if action == 'scene_video':
            limit = LIMITS['video_prompt_chars']
            if len(text) > limit:
                raise ValueError(
                    f'Masky accepts {limit} characters per scene-video prompt and this record has {len(text)}. '
                    'Shorten it upstream with a summarization node.'
                )
            source = settings.get('source_image_url', '')
            if source and not source.lower().startswith(('http://', 'https://')):
                raise ValueError(
                    'Source Image URL must be a public http(s) URL; Masky cannot read uploaded or local files.'
                )
            speech = settings.get('speech_line', '')
            if len(speech) > LIMITS['video_speech_chars']:
                raise ValueError(
                    f'Speech Line is {len(speech)} characters; Masky accepts {LIMITS["video_speech_chars"]}. Shorten it in the node settings.'
                )
            if settings.get('share') == 'public' and not settings.get('allow_public_sharing'):
                raise ValueError(
                    "Scene video with Share Page Public is gated by 'allowPublicSharing', which is off by default. "
                    "Enable 'allowPublicSharing' in the node config, or set Share Page to Private."
                )
            quality = settings.get('quality', '720p-draft')
            return driver.video_job(
                prompt=text,
                resolution=quality.split('-')[0],
                draft=quality.endswith('-draft'),
                duration_sec=settings.get('duration_sec'),
                fps=settings.get('fps'),
                aspect_ratio=settings.get('aspect_ratio', ''),
                seed=settings.get('seed'),
                silent=settings.get('silent'),
                expand_prompt=settings.get('expand_prompt'),
                share=settings.get('share', ''),
                image_url=settings.get('source_image_url', ''),
                speech_text=settings.get('speech_line', ''),
                wait=True,
            )

        raise MaskyError(f'Unknown pipeline action {action!r}.')

    def _live(self, text: str) -> None:
        """Send the record as one or more turns of a live conversation; write one receipt on text."""
        # Step 1: the record cut into turns Masky accepts, in the call's turn mode and output
        driver = self._driver()
        settings = self._call_settings()
        chunks = split_turns(text)
        mode, output = settings.get('turn_mode', 'chat'), settings.get('turn_output', 'audio')

        # Step 2: the cap applies to the whole record: one long record must not
        # slip past it as many turns that are each under the cap.
        total = sum(estimate_turn(chunk, mode=mode, output=output)['credits'] for chunk in chunks)
        check_budget(
            {'credits': round(total, 3), 'basis': f'{len(chunks)} live turn(s) for this record'},
            settings.get('max_credits_per_call', 1.0),
        )

        # Step 3: the conversation the turns go to, found only once the budget allows them
        conversation = self._live_conversation(driver, settings)
        wait = bool(settings.get('wait_for_turn', True))
        turn_ids, statuses, estimated, charged, warnings = [], [], 0.0, None, []

        # Step 4: each turn in order; a failure names the turns already sent, since they may be charged
        for index, chunk in enumerate(chunks, 1):
            try:
                turn = driver.turn_job(
                    conversation_id=conversation['conversation_id'],
                    slug=conversation['conversation_slug'],
                    text=chunk,
                    mode=mode,
                    output=output,
                    wait=wait,
                )
            except MaskyError as e:
                if not turn_ids:
                    raise
                sent = ', '.join(str(x) for x in turn_ids)
                # Keep the error's class (cancellation stays cancellation) and add what was already sent.
                error = type(e)(f'{e} Turns sent from this record before the failure: {sent}.')
                error.status, error.credit_detail = e.status, e.credit_detail
                raise error from None

            # Step 5: the turn's id, status and cost, added to the record's running totals
            turn_ids.append(turn.get('turn_id'))
            statuses.append(turn.get('status'))
            estimated += turn.get('estimated_credits') or 0
            if turn.get('credits_charged') is not None:
                charged = (charged or 0.0) + turn['credits_charged']
            sent = ', '.join(str(x) for x in turn_ids)

            # Step 6: a failed turn ends the record; an unconfirmed one is
            # recorded as sent; a turn still rendering past the wait ends it too
            if turn.get('status') == 'failed':
                raise MaskyError(
                    f'Live turn {turn.get("turn_id")} failed in conversation {conversation["conversation_slug"]}. '
                    f'Turns sent from this record so far: {sent}.'
                )
            if turn.get('unconfirmed'):
                # The turn was sent (and may be charged) but could not be polled. Record it
                # as sent and carry on, so the rest of the record is not dropped.
                statuses[-1] = 'sent'
                reason = '; '.join(turn.get('warnings') or ['Masky gave no way to poll it'])
                label = turn.get('turn_id') or f'{index} of {len(chunks)}'
                warnings.append(f'Turn {label} was sent but could not be confirmed: {reason}')
                continue
            if wait and turn.get('status') != 'done':
                timeout = settings.get('timeout_sec', 300)
                raise MaskyError(
                    f'Still rendering after {timeout:g} s (turn {turn.get("turn_id")}). Turns sent from this record so far: {sent}. '
                    'Raise the Render Timeout or turn off Wait for Each Turn.'
                )

        # Step 7: one receipt for the record on text, with its links, turns, statuses and cost
        receipt = {
            'conversation_slug': conversation['conversation_slug'],
            'share_url': conversation.get('share_url'),
            'live_url': conversation.get('live_url'),
            'turn_ids': turn_ids,
            'status': 'done' if wait and not warnings else 'sent',
            'turn_statuses': statuses,
            'estimated_credits': round(estimated, 3),
            'credits_charged': None if charged is None else round(charged, 4),
        }
        # Step 8: say where the charge can be read when Masky did not report it, and log each warning
        if charged is None:
            receipt['credits_note'] = (
                'Masky charges each rendered turn, but its turn record does not report the charge yet; '
                'see the credit ledger on masky.ai.'
            )
        if warnings:
            receipt['warnings'] = warnings
            for message in warnings:
                warning(f'Masky ({conversation["conversation_slug"]}): {message}')
        self.instance.writeText(json.dumps(receipt))

    def _live_conversation(self, driver: MaskyDriver, settings: Dict[str, Any]) -> Dict[str, Any]:
        """
        The conversation the live action sends to: the configured one, else the caller's own.

        With the Conversation setting blank, the caller's conversation is kept
        in the caller's node state, so every request of the caller goes to the
        same one. The read, the check that Masky still has it, the create of a
        new one and the save run under the state's lock, so two requests of a
        caller starting together make one conversation.

        Args:
            driver: The call's view of the driver.
            settings: The call's settings.

        Returns:
            The conversation: ``conversation_slug``, ``conversation_id``, ``share_url``, ``live_url``.
        """
        # Step 1: a configured Conversation wins: every record goes to it
        configured = settings.get('conversation', '')
        if configured:
            return driver.live_conversation(configured)

        # Step 2: once per request: the caller's saved conversation, found again by its slug
        if self._conversation is None:
            key = self._conversation_key(settings)
            with self.state.lock(key):
                saved = self.state.get(key)
                conversation = self._saved_conversation(driver, saved) if saved else None

                # Step 3: none saved, or Masky no longer has it: a new one, saved
                # again either way so it stays while the caller uses it
                if conversation is None:
                    conversation = driver.live_conversation('')
                record = {'slug': conversation['conversation_slug'], 'id': conversation['conversation_id']}
                self.state.put(key, record, ttl=_CONVERSATION_TTL)
            self._conversation = conversation
        return self._conversation

    def _conversation_key(self, settings: Dict[str, Any]) -> str:
        """The caller's state key for the live conversation of this account, avatar and look."""
        # Step 1: a conversation shows one avatar and look, so a call with
        # others gets a conversation of its own; hashed, so no setting appears in state
        shape = [self.IGlobal.account, settings.get('default_avatar', ''), settings.get('default_look', '')]
        digest = hashlib.sha256(json.dumps(shape).encode('utf-8')).hexdigest()[:16]
        return f'tool_masky.conversation.{digest}'

    @staticmethod
    def _saved_conversation(driver: MaskyDriver, saved: Any) -> Dict[str, Any] | None:  # noqa: ANN401
        """The saved conversation when Masky still has it, else None (it was deleted)."""
        # Step 1: looking it up by slug confirms it exists and brings its links
        slug = saved.get('slug') if isinstance(saved, dict) else None
        if not slug:
            return None
        try:
            return driver.live_conversation(slug)
        except MaskyError as e:
            if e.status == 404:
                return None
            raise

    def _deliver(self, receipt: Dict[str, Any]) -> None:
        job = receipt.get('generation_id')
        if receipt.get('poll_error'):
            raise MaskyError(
                f'Could not check on job {job} after Masky accepted it ({receipt["poll_error"]}). It may still render '
                'and be charged; check it with get_generation before sending the record again.'
            )
        if receipt.get('status') == 'failed':
            raise MaskyError(receipt.get('error') or f'Render failed (job {job}).')
        if receipt.get('status') != 'done':
            timeout = self._call_settings().get('timeout_sec', 300)
            raise MaskyError(
                f'Still rendering after {timeout:g} s (job {job}). Raise the Render Timeout or check later with get_generation.'
            )
        for message in receipt.get('warnings') or []:
            warning(f'Masky ({job}): {message}')

        media = receipt.get('media') or {}
        url, mime = media.get('url'), media.get('mime', '')
        if not url:
            raise MaskyError(f'Masky finished job {job} but returned no media URL.')
        data = self._driver().download(url)
        details = media_details(mime, data)
        media.update(details)
        name = f'{str(job).replace(":", "-")}.{_EXTENSIONS.get(mime, "bin")}'

        from ai.common.avi.descriptor import (
            forward_enriched_audio,
            forward_enriched_image,
            forward_enriched_video,
            next_stream_index,
        )

        if mime.startswith('audio/'):
            forward_enriched_audio(
                self.instance,
                None,
                mime,
                data,
                duration=details.get('duration_sec'),
                format='mp3',
                name=name,
                stream_index=next_stream_index(self, 'audio'),
            )
        elif mime.startswith('video/'):
            forward_enriched_video(
                self.instance,
                None,
                mime,
                data,
                duration=details.get('duration_sec'),
                width=details.get('width'),
                height=details.get('height'),
                name=name,
                stream_index=next_stream_index(self, 'video'),
            )
        else:
            forward_enriched_image(
                self.instance,
                None,
                mime,
                data,
                width=details.get('width'),
                height=details.get('height'),
                origin='generated',
                stream_index=next_stream_index(self, 'image'),
            )

        self.instance.writeText(json.dumps(receipt))
