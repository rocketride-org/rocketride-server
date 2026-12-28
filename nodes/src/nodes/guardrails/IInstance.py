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

import re

from rocketlib import IInstanceBase, Entry, warning
from ai.common.schema import (
    Question,
    Answer,
    is_json_item,
    is_media_item,
    is_reasoning_item,
    is_text_item,
    is_tool_call_item,
    is_tool_result_item,
)
from ai.common.validation import sanitize_prompt
from .guardrails_engine import GuardrailsEngine


def _turn_input(question: Question) -> list:
    """Return the text a turn-mode Question adds: the text and tool results of its user messages after the model's last.

    Usually that is one message; a turn that sends the results of the model's calls and
    then more from the user sends two, and both are new. The rest of `messages` is
    history, which the legacy path does not check either: the input-length and topic
    rules would trip on a long conversation, and each earlier user message was new on
    the turn that sent it.
    """
    parts = []
    for message in reversed(question.messages or []):
        if message.role == 'assistant':
            break
        content = message.content
        if isinstance(content, str):
            parts[:0] = [content]
        else:
            parts[:0] = [block.text if block.type == 'text' else block.content for block in content]
    return parts


# A JSON escape for a character that is not text: a control character (the named ones
# and the \u00XX form) or a line or paragraph separator
_JSON_BREAK = re.compile(r'\\(?:[nrtfb]|u00[01][0-9a-fA-F]|u007[fF]|u202[89])')


#: What a number or a boolean is set between when values are read as one text. Every pattern allows at most one
#: space, dash or dot between the digit groups it joins and none allows a comma, so separate numbers never read as
#: one (``[120, 45, 2024]`` is no SSN), while a number that is itself private data still matches on its own
_APART = ','


def _argument_text(value) -> list:
    """Return every piece of text in parsed JSON (a tool call's arguments, a JSON item): keys, strings and scalars.

    The values are read as they are, not as their JSON text: JSON writes a control
    character as an escape (a form feed as backslash-f), which would sit against the
    next character and hide the word boundary the patterns need. Strings and keys stay
    plain, so a caller that joins the parts reads data split over two strings whole. A
    number or a boolean is set apart (``_APART`` on each side), so it is read by itself
    and never joined to its neighbours; a null gives nothing.
    """
    if isinstance(value, dict):
        parts = []
        for key, item in value.items():
            parts.append(str(key))
            parts.extend(_argument_text(item))
        return parts
    if isinstance(value, (list, tuple)):
        return [part for item in value for part in _argument_text(item)]
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [f'{_APART}{value}{_APART}']


def _item_input(items: list) -> list:
    """Return the text a question's own items give the model, as it reads them; its media gives none.

    The text items are one text, joined with nothing between them as the prompt writes
    them (``Question.getPrompt``), so a word split over two items is checked whole. A JSON
    item is read by its keys and values, as a tool call's arguments are, and a tool result
    by its content: the structured conversation sends both to the model as text.
    """
    texts = [item.value for item in items if is_text_item(item)]
    parts = [''.join(texts)] if texts else []
    for item in items:
        if is_json_item(item):
            parts.extend(_argument_text(item.value))
        elif is_tool_result_item(item):
            parts.append(item.value.content)
    return parts


def _is_sent(entry) -> bool:
    """Say whether the structured conversation sends something of a history entry.

    The rule of ``history_message`` and ``_entry_blocks`` in ``ai.common.llm_tools``: text
    and JSON are sent from either side, tool calls and reasoning only from the model's
    entry, tool results and media only from the user's. An entry that gives nothing is
    left out of the conversation.
    """
    if isinstance(entry.content, str):
        return bool(entry.content)
    own = (is_tool_call_item, is_reasoning_item) if entry.role == 'assistant' else (is_media_item, is_tool_result_item)
    return any(
        is_text_item(item) or is_json_item(item) or any(is_own(item) for is_own in own) for item in entry.content
    )


def _history_input(question: Question) -> list:
    """Return the text of every user entry the history holds after the model's last entry, as the model reads it.

    The structured conversation puts the question into the last user message
    (``conversation`` in ``ai.common.llm_tools``): what the history holds after the
    model's last entry (the results of its last calls, and anything the user added) is
    part of what this request asks, not an earlier turn. Every role but ``assistant`` is
    the user's there. An entry the conversation does not send (``_is_sent``) is passed
    over, so the model's last entry is the last one it is sent. What comes before that
    entry is history and is not checked, as a turn's earlier messages are not.
    """
    parts = []
    for entry in reversed(question.history or []):
        if not _is_sent(entry):
            continue
        if entry.role == 'assistant':
            break
        parts[:0] = [entry.content] if isinstance(entry.content, str) else _item_input(entry.content)
    return parts


def _turn_output(answer: Answer) -> str:
    """Return the arguments of a turn's tool calls as one text, or '' when it made none.

    They leave through the client like answer text does, and a turn that stops to
    call a tool usually has no text, so the text check alone never sees them.
    """
    calls = answer.toolCalls() if answer is not None else []
    parts = []
    for call in calls:
        if isinstance(call.args, str):
            # Arguments the provider could not parse are still JSON text: an escaped
            # control character becomes a space, as the character itself would read
            parts.append(_JSON_BREAK.sub(' ', call.args))
        else:
            parts.extend(_argument_text(call.args))
    return '\n'.join(parts)


def _structured_output(answer: Answer) -> str:
    """Return what an answer sends beside its text, as one text: JSON items, reasoning, then tool-call arguments.

    Each JSON item is read by its keys and values (``_item_input``, as a question's JSON
    items are read), every one of them: ``getText`` gives the text items and, only when
    there is none, the first JSON item, yet the whole answer leaves the node. A reasoning
    item is read by its text, which the Return node writes out with the answer. Media is
    not text and is not read; neither are an item of a type this version does not know,
    a tool result, or a tool call's name and id.
    """
    if answer is None:
        return ''
    items = answer.items()
    parts = _item_input([item for item in items if is_json_item(item)])
    parts.extend(item.value.text for item in items if is_reasoning_item(item) and item.value.text)
    calls = _turn_output(answer)
    if calls:
        parts.append(calls)
    return '\n'.join(parts)


def _violation_line(violation: dict, checked: int) -> str:
    """Describe one violation for the engine log: its rule, severity, the size checked and any counts.

    The check's ``details`` is not used: the log is read by people who may not see
    the caller's text, so the line says which rule fired and how much was checked,
    never what the text said.
    """
    counts = ''.join(f', {name} {count}' for name, count in (violation.get('counts') or {}).items())
    return f'{violation["rule"]} ({violation["severity"]}), checked {checked:,} chars{counts}'


class IInstance(IInstanceBase):
    """Check questions and answers against this call's policy; the control holds nothing (no IGlobal)."""

    # This call's checks, built from its settings in beginInstance
    engine: GuardrailsEngine = None

    def __init__(self):
        """Initialize the guardrails instance state."""
        super().__init__()
        self.source_documents = []

    def beginInstance(self):
        """Build this call's guardrails engine from its settings.

        The selected profile flattens to the full set of checks: Basic and
        Strict pin most of them as constants, Custom exposes every one. The
        engine holds only these values and the module's compiled patterns.
        """
        self.engine = GuardrailsEngine(self.settings)

    def endInstance(self):
        """Release this call's engine."""
        self.engine = None

    def open(self, entry: Entry):
        """Reset per-object state."""
        self.source_documents = []

    def writeQuestions(self, question: Question):
        """Run input guardrails on the question before forwarding.

        Extracts the question text, runs input-mode evaluation, then
        either blocks, warns (logs + forwards), or passes (forwards
        silently) depending on the policy mode.

        Args:
            question: The incoming Question object.
        """
        engine = self.engine
        if engine is None:
            self._forward_question(question)
            return

        # Collect question text for evaluation: the turn's new input, not the whole history
        text_parts = _turn_input(question)
        # A history that ends with the user is the same user message as the question
        text_parts.extend(_history_input(question))
        if question.questions:
            text_parts.extend(q.text for q in question.questions)
        # The question's own items, read as the model reads them; its media is not checked
        text_parts.extend(_item_input(question.items))
        if question.context:
            text_parts.extend(question.context)

        # The model's text has its control characters taken out before it is sent, so the
        # check reads it the same way: a control character inside a word hides nothing
        full_text = sanitize_prompt(' '.join(text_parts))

        if not full_text.strip():
            # Nothing to check, forward as-is
            self._forward_question(question)
            return

        # Run input guardrails
        result = engine.evaluate(full_text, mode='input')

        if result['action'] == 'block':
            for violation in result['violations']:
                warning(f'Guardrails input blocked: {_violation_line(violation, len(full_text))}')
            self.preventDefault()
            return

        if result['action'] == 'warn':
            for violation in result['violations']:
                warning(f'Guardrails input warning: {_violation_line(violation, len(full_text))}')

        # Forward the question downstream
        self._forward_question(question)

    def _forward_question(self, question: Question):
        """Forward a question downstream exactly once.

        `preventDefault()` raises immediately (it's implemented as `raise
        APERR(Ec.PreventDefault, ...)`), so it must come AFTER the explicit
        forward, not before -- otherwise the forward call below would never
        run at all. It must still be called, though: the engine always
        re-runs its own default forward after a Python override returns
        successfully unless preventDefault() was raised during the call, so
        skipping it here would deliver this question a second time.
        """
        self.instance.writeQuestions(question)
        self.preventDefault()

    def writeAnswers(self, answer: Answer):
        """Run output guardrails on the answer before forwarding.

        Runs output-mode evaluation on the answer text as it reads (its text
        items, or its first JSON item when it has none: what the grounding and
        format rules judge), with any collected source documents as context,
        and the leak rules (content safety and PII, ``tool_call`` mode) on what
        else leaves with it: every JSON item, by its keys and values, its
        reasoning's text and the arguments of its tool calls, read together
        with the text, so data split between the text and an item is read
        whole. A rule the text alone already broke is named once, by the
        text's check. Then applies the configured policy to the
        answer whole: one offending item blocks it in ``block`` mode and is
        logged in ``warn`` mode, as offending text is; there is no mode that
        rewrites an answer. Images, audio and video are not checked: an answer
        that passes goes on whole, every item in its place. Nothing is cleaned
        before it is read: the node forwards the answer as it came, so the
        checks read what leaves.

        Args:
            answer: The incoming Answer object.
        """
        engine = self.engine
        if engine is None:
            self._forward_answer(answer)
            return

        # Each result keeps the size of the text it checked, which is what its log lines report
        results = []
        text = answer.getText() if answer else ''
        if text.strip():
            context = {'source_documents': self.source_documents}
            results.append((len(text), engine.evaluate(text, mode='output', context=context)))
        broken_by_text = {violation['rule'] for _, result in results for violation in result['violations']}
        structured = _structured_output(answer)
        if structured.strip():
            leaving = f'{text}\n{structured}' if text.strip() else structured
            result = engine.evaluate(leaving, mode='tool_call')
            result['violations'] = [v for v in result['violations'] if v['rule'] not in broken_by_text]
            results.append((len(leaving), result))

        # With nothing to check, both are empty and the answer goes on as-is
        violations = [(checked, violation) for checked, result in results for violation in result['violations']]
        actions = {result['action'] for _, result in results}

        if 'block' in actions:
            for checked, violation in violations:
                warning(f'Guardrails output blocked: {_violation_line(violation, checked)}')
            self.preventDefault()
            return

        if 'warn' in actions:
            for checked, violation in violations:
                warning(f'Guardrails output warning: {_violation_line(violation, checked)}')

        # Forward the answer downstream
        self._forward_answer(answer)

    def _forward_answer(self, answer: Answer):
        """Forward an answer downstream exactly once. See `_forward_question`
        for why `preventDefault()` must come after the forward, not before.
        """
        self.instance.writeAnswers(answer)
        self.preventDefault()

    def writeDocuments(self, documents):
        """Collect source documents for hallucination checks.

        Documents received here are stored and used as ground-truth
        context when checking answers for hallucination.

        Args:
            documents: List of Doc objects from the pipeline.
        """
        for doc in documents:
            if hasattr(doc, 'page_content'):
                content = doc.page_content
            elif isinstance(doc, dict):
                content = doc.get('page_content')
            else:
                content = doc
            if content and str(content).strip():
                self.source_documents.append(str(content))

        # Forward documents downstream. See `_forward_question` for why
        # preventDefault() must come after the forward, not before -- it
        # still has to be called, or the engine double-delivers these too.
        self.instance.writeDocuments(documents)
        self.preventDefault()

    def close(self):
        """Reset state on close."""
        self.source_documents = []
