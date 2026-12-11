# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================


from ai.common.schema import Answer, Question
from rocketlib import IInstanceBase

from .IGlobal import IGlobal


class IInstance(IInstanceBase):
    """Send a question to Desearch and emit the search results."""

    IGlobal: IGlobal

    def writeQuestions(self, question: Question) -> None:
        """Search for a single non-empty question and emit its results."""
        search = self.IGlobal.search
        if search is None:
            raise RuntimeError('search_desearch: search backend not initialized')

        questions = question.questions or []
        if len(questions) != 1 or not questions[0].text.strip():
            raise ValueError('search_desearch: provide one non-empty question')

        answer = Answer(expectJson=bool(question.expectJson))
        answer.setAnswer({'results': search.search(questions[0].text.strip())})

        if self.instance.hasListener('answers'):
            self.instance.writeAnswers(answer)
        if self.instance.hasListener('text'):
            self.instance.writeText(answer.getText())
        if self.instance.hasListener('questions'):
            self.instance.writeQuestions(question)

        self.preventDefault()
