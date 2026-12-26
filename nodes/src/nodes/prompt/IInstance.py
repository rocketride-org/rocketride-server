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

import copy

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
        Collect a question for merging; the raw question is not passed downstream.

        Carried forward, whoever put it on the question: its questions, its
        items (its own content: text with an image, audio or video), its
        conversation (history, whose entries hold text or items, or turn-mode
        messages and tools), its context,
        documents, instructions, examples and goals, and its role, expectJson,
        filter, type and mediaReturn. A prompt fed by another prompt (a chain, or a join of
        two branches) therefore refines what came before it. Items keep their
        arrival order and the instructions come before this node's own, which
        flush adds last.

        An item already held from an earlier input (equal as the Question type
        stores it) is held once, since two branches of a diamond carry the same
        input. Within one question nothing is dropped: what it holds twice is
        carried twice. A turn has one conversation, so the history, or the
        messages and tools, come from the first question that has them; a
        question has one role, expectJson, filter, type and mediaReturn, so each
        is the first value received (see _keep_first_values).

        Args:
            question: The incoming question.

        Raises:
            The engine's PreventDefault error, always (preventDefault), so the
            engine does not forward the raw question.
        """
        # The questions it asks, in arrival order
        for q in question.questions:
            self.question.addQuestion(q.text)

        # Its own content as items (text with an image, audio or video), in its
        # order, as its questions are: each one is part of what it asks
        for item in question.items or []:
            self.question.addItem(item)

        # What was held before this question arrived: an item of this question
        # equal to one of those is held once; the question's own items all pass
        held_context = list(self.question.context)
        held_documents = list(self.question.documents)
        held_instructions = list(self.question.instructions)
        held_examples = list(self.question.examples)
        held_goals = list(self.question.goals)

        # Its context, documents and instructions, in its order
        for context in question.context or []:
            if context not in held_context:
                self.question.addContext(context)
        for document in question.documents or []:
            if document not in held_documents:
                self.question.addDocuments(document)
        for instruction in question.instructions or []:
            if instruction not in held_instructions:
                self.question.addInstruction(instruction.subtitle, instruction.instructions)

        # Its examples and goals, in its order, under the same rule; each is
        # added through the type, so the merged question holds its own copy
        for example in question.examples or []:
            if example not in held_examples:
                self.question.addExample(example.given, example.result)
        for goal in question.goals or []:
            if goal not in held_goals:
                self.question.addGoal(goal)

        # Its role, expectJson, filter, type and mediaReturn, where none was received before
        self._keep_first_values(question)

        # Chat clients send the conversation so far as the question's history, and
        # the raw question does not go downstream, so the merged one keeps it.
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

    #: The fields a question holds one value of, carried from a received question.
    #: ``mediaReturn`` is the caller's choice for generated media (download or
    #: inline): a media node after the prompt reads it from the merged question.
    _SINGLE_VALUED = ('role', 'expectJson', 'filter', 'type', 'mediaReturn')

    def _keep_first_values(self, question: Question):
        """
        Take the received question's role, expectJson, filter, type and mediaReturn where none is held yet.

        A question holds one value of each, so where two questions meet the
        first value received wins, as the history and turn messages do. A field
        equal to the Question type's default (or None) is no value: a question
        that left it unset does not hold the field against a later one that
        sets it, and the merged question keeps the default when no input set it.

        Args:
            question: The incoming question.
        """
        # The type's own defaults, from a question nobody has touched
        defaults = Question()
        for field in self._SINGLE_VALUED:
            default = getattr(defaults, field)

            # A field the incoming question left at the default carries nothing
            value = getattr(question, field)
            if value is None or value == default:
                continue

            # A value already held arrived first, and wins
            held = getattr(self.question, field)
            if held is not None and held != default:
                continue

            # A copy, so a node downstream that edits it (a store adds the
            # found object ids to the filter) never changes the question sent
            setattr(self.question, field, copy.deepcopy(value))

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

    def _add_instruction_once(self, title: str, text: str):
        """
        Add an instruction unless an equal one is already held.

        The instruction is built by the Question type itself, so "equal" means
        equal as that type stores it: same title and same text.

        Args:
            title: The instruction's title.
            text: The instruction's text.
        """
        # Build it the way the type does, then drop it if an earlier one equals it
        self.question.addInstruction(title, text)
        added = self.question.instructions[-1]
        if added in self.question.instructions[:-1]:
            self.question.instructions.pop()

    def _received_input(self):
        """
        Whether anything at all was written to this node during the turn.

        Instructions count: before flush adds this node's own, the only ones
        held are those the received questions carried, and they are input.
        """
        return any(
            getattr(self.question, lane, None)
            for lane in ('context', 'questions', 'items', 'documents', 'messages', 'instructions')
        )

    def _shape(self) -> str:
        """
        Describe the merged question by its counts and the prompt's length, for the debug log.

        Never the text itself: everything in it came from the caller.
        """
        counts = ', '.join(
            f'{len(getattr(self.question, part, None) or [])} {part}'
            for part in ('instructions', 'questions', 'context', 'documents', 'history', 'messages', 'tools', 'items')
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

            # Add each instruction after those the received questions carried,
            # so this node refines what came before it; one already held is not
            # repeated
            for i, instruction in enumerate(instructions):
                instruction_name = f'User Instruction {i + 1}' if len(instructions) > 1 else 'User Instruction'
                self._add_instruction_once(instruction_name, instruction)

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
