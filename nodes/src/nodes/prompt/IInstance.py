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

from rocketlib import IInstanceBase
from .IGlobal import IGlobal
from ai.common.schema import Question
from rocketlib import debug, error, Entry


class IInstance(IInstanceBase):
    IGlobal: IGlobal

    def __init__(self):
        """Initialize the prompt node instance state."""
        super().__init__()
        self.has_output = False
        # A fresh question for a fresh turn: the instance lives exactly one
        # binding (plan 4.1 rule 2), so nothing from an earlier turn can be here
        self.question = Question()

    def open(self, entry: Entry):
        # The turn starts here. One binding may open several objects before it
        # is returned (a source pipe does), so the question is per OBJECT: what
        # an earlier object collected must not ride the next one
        self.has_output = False
        self.question = Question()

    # The engine forwards a handler's raw input unless preventDefault() raises, so
    # each collector ends with it, after the input is stored. Only the merged
    # question from flush() goes downstream.

    def writeQuestions(self, question: Question):
        """
        Collect questions for merging; the raw question is not passed downstream.
        """
        for q in question.questions:
            self.question.addQuestion(q.text)
        # Chat clients send the conversation so far as the question's history, and
        # the raw question no longer goes downstream, so the merged one keeps it.
        # A turn has one conversation, so only the first history is kept.
        if not self.question.history:
            for item in question.history or []:
                self.question.addHistory(item)
        # A turn-mode question carries its conversation and tools instead, under the same
        # rule. The configured instructions added in flush become its system prompt.
        if question.messages and not self.question.messages:
            self.question.messages = list(question.messages)
            self.question.tools = list(question.tools)
        return self.preventDefault()

    def writeDocuments(self, documents):
        """
        Collect documents for merging; the raw documents are not passed downstream.
        """
        # Create a question from documents
        self.question.addDocuments(documents)
        return self.preventDefault()

    def writeText(self, text: str):
        """
        Collect text for merging; the raw text is not passed downstream.
        """
        # Create a question from text

        self.question.addContext(text)
        return self.preventDefault()

    def writeTable(self, table: str):
        """
        Collect table data for merging; the raw table is not passed downstream.
        """
        # Create a question from table data
        self.question.addContext(table)
        return self.preventDefault()

    def _received_input(self):
        """Whether anything at all was written to this node during the turn."""
        return any(getattr(self.question, lane, None) for lane in ('context', 'questions', 'documents', 'messages'))

    def _shape(self) -> str:
        """
        Describe the merged question by its counts and the prompt's length, for the debug log.

        Never the text itself: everything in it came from the caller.
        """
        counts = ', '.join(
            f'{len(getattr(self.question, part, None) or [])} {part}'
            for part in ('instructions', 'questions', 'context', 'documents', 'history', 'messages', 'tools')
        )
        return f'{counts}; prompt {len(self.question.getPrompt())} chars'

    def flush(self):
        """
        When the node is flushed, merge all inputs collected since the last flush into one question.

        SILENCE WHEN NOTHING ARRIVED. A pipe can hold several prompt nodes - one
        per intake lane - and a turn reaches exactly one of them. The others were
        still emitting, because the flush does not otherwise ask whether anything
        was written, and a question carrying nothing but its own instructions is
        still a question: downstream an agent answers it, so one turn drew two
        answers, and whatever the empty lane produced was recorded as what the
        person asked. A node that heard nothing has nothing to ask.

        A flush may run more than once per object: each one starts the next
        question fresh, so a second flush in a row hears nothing and emits
        nothing, and input after it becomes a question of its own.
        """
        # Decided by THIS flush alone, even one driven without a matching open.
        self.has_output = False
        try:
            if not self._received_input():
                return

            # The instructions for THIS call (the schema supplies the default; a
            # caller's parameter or environment may set them per call)
            instructions = list(self.settings.instructions)

            # Add each instruction to the question
            for i, instruction in enumerate(instructions):
                instruction_name = f'User Instruction {i + 1}' if len(instructions) > 1 else 'User Instruction'
                self.question.addInstruction(instruction_name, instruction)

            # The question's shape, never its words: the prompt is the caller's
            # question, conversation, documents and text, never the engine log's
            debug(f'Enhanced question: {self._shape()}')

            # Output the single merged question
            self.instance.writeQuestions(self.question)
            self.has_output = True

        except Exception as e:
            # NOTHING IS EMITTED ON THE WAY OUT. What stood here recovered from
            # `self.collected_inputs`, a list nothing in the repo ever appended
            # to — it was written once in `__init__` and read here, so the
            # recovery could never fire and read as a safety net that was not
            # one. A half-built question is worse than none: downstream an agent
            # answers whatever is emitted, and an answer to a question the
            # person did not ask is recorded as what they wanted.
            #
            # AT ERROR LEVEL, because a turn was dropped: the person asked
            # something and nothing downstream will answer it, which looks from
            # the outside like the pipeline ignoring them. The exception TYPE is
            # named — a bare message reads the same for a missing config key as
            # for a broken collaborator. Only the type: the exception's text may
            # quote the caller's words (a validation error echoes its input, and
            # a failure in the next node may carry the question), and those
            # never go to the engine log.
            error(f'prompt node dropped a turn: {type(e).__name__}')

        finally:
            # The question is answered, dropped or empty: the next flush merges only
            # what arrives after this one, and never adds the instructions twice. A
            # new question, so the one handed downstream is never changed under it
            self.question = Question()
