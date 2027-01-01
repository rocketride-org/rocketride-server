# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""The two renderings the engine sends besides the conversation: the system prompt and the material.

``fixtures/question_prompts.json`` holds each case's Question and the exact text of its system
prompt, its system prompt with the JSON repair instruction, and its context, documents and goals.
The TypeScript tests (``question.prompts.test.ts``) read the same file, so the two SDKs render
the same text. ``getPrompt()`` is built from the two, so its legacy text (pinned in
``test_question_turn.py``) holds them in place.
"""

import json
import os

import pytest

from rocketride.schema import Question, UserMessage

FIXTURE = json.load(open(os.path.join(os.path.dirname(__file__), 'fixtures', 'question_prompts.json')))
CASES = FIXTURE['cases']


@pytest.mark.parametrize('case', CASES, ids=[case['name'] for case in CASES])
def test_the_system_prompt_and_the_material_render_as_the_fixture_holds_them(case):
    q = Question.model_validate(case['question'])

    assert q.getSystemPrompt() == case['system']
    assert q.getSystemPrompt(has_previous_json_failed=True) == case['repairSystem']
    assert q.getMaterialPrompt() == case['material']


@pytest.mark.parametrize('case', CASES, ids=[case['name'] for case in CASES])
def test_the_prompt_is_built_from_the_two(case):
    q = Question.model_validate(case['question'])
    prompt = q.getPrompt(has_previous_json_failed=True)

    assert prompt.startswith(case['repairSystem'])
    assert case['material'] in prompt


def test_a_turn_adds_the_material_to_its_last_user_message():
    q = Question.model_validate({**CASES[0]['question'], 'history': [], 'questions': [], 'expectJson': False})
    q.addMessage(UserMessage(content='Do the task.'))

    (last,) = q.getTurnMessages()
    assert [block.text for block in last.content] == ['Do the task.', CASES[0]['material'].strip()]
