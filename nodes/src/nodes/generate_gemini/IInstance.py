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
A Gemini media node: a question's description in, Gemini's images, speech or video out.

``MediaBase`` (``ai.common.media``) does the rest: the call's settings, the refusals, the routing to
the answer, the file and the lane, the status events, the cancel and the generate tool. This node calls
Gemini and hands over the parts in the model's order.
"""

from typing import Any, Iterable

from ai.common.media import MediaBase, MediaJob, MediaRefused, description_of
from ai.common.schema import Question

from .IGlobal import IGlobal


class IInstance(MediaBase):
    """Generates the medium of the node's service from the question's description."""

    IGlobal: IGlobal

    def beginInstance(self):
        """Take the control's kind: the node's lane, its items' type and what its tool says it makes."""
        self.MEDIA_KIND = self.IGlobal.kind

    def generate(self, question: Question, job: MediaJob) -> Iterable[Any]:
        """
        Call Gemini on this call's model and settings (``job.settings``) and yield its text and media, in its order.

        Args:
            question: The question; its description is the prompt.
            job: This call's job.

        Returns:
            The kind's generator of parts.

        Raises:
            CredentialRefused: The node's connection does not allow the model (code ``not_allowed``).
            MediaRefused: The description is longer than ``MAX_PROMPT_CHARS``.
        """
        # The SDK's module, imported once beginGlobal has installed it
        from .gemini_generate import MAX_PROMPT_CHARS

        model = job.settings.model
        job.model = model
        # The model is one the node's connection allows, or nothing is sent
        self.IGlobal.connection.require('model', model)
        prompt = description_of(question)
        if len(prompt) > MAX_PROMPT_CHARS:
            raise MediaRefused(f'The description is at most {MAX_PROMPT_CHARS} characters, got {len(prompt)}')
        return self.IGlobal.generator(self.IGlobal.client, question, job)
