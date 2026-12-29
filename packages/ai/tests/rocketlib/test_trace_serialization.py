# =============================================================================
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
A question or answer the ``full`` trace cannot serialize never ends the engine (#3714).

At trace level ``full`` the engine writes each question and answer into the
trace as JSON inside ``Binder::callMethods``, which is noexcept. A value the
JSON writer refuses (an integer outside the IEEE-754 double range, which a
caller can put in a tool's ``inputSchema``) threw out of it, and
``std::terminate`` ended the engine with every request on it. Integers outside
the 64-bit range but within IEEE-754 double range serialize as JSON numbers
(R09-C08-01-b1). The test runs a real engine child (``--monitor=app``, as the
server launches it) that writes, each on its own ``full`` pipe, unserializable
questions and answers, double-fallback integers, and ordinary ones, and reads
the ``>DBG`` lines the server would parse. The response node there only says
what it got, so the test sees each value reach a node past the trace.
"""

from __future__ import annotations

import json
from typing import Dict, List

import pytest

pytest.importorskip('engLib')

from tests.rocketlib.test_frame_injection import _case, _frames, _server_lines  # noqa: E402

# A prompt-headed chain: one response node on the questions lane, one on the answers lane
CHAIN = {
    'pipeline': {
        'schema': 2,
        'source': 'prompt_1',
        'components': [
            {'id': 'prompt_1', 'provider': 'rocketride.prompt', 'config': {}},
            {
                'id': 'questions_1',
                'provider': 'rocketride.response_questions',
                'config': {},
                'input': [{'lane': 'questions', 'from': 'prompt_1'}],
            },
            {
                'id': 'answers_1',
                'provider': 'rocketride.response_answers',
                'config': {},
                'input': [{'lane': 'answers', 'from': 'prompt_1'}],
            },
        ],
    }
}

# Each case writes one value on its own full pipe and names the request tree it ran in. The
# response node only says what it got: whether it can keep such a value is its own matter.
WRITES = f"""
import nodes.response.IInstance as response
from ai.common.schema import Answer, Question
from rocketlib import getObject

CHAIN = {CHAIN!r}

def got(lane):
    def receive(self, value):
        print(f'GOT {{lane}} {{self.instance.currentObject.name}}', flush=True)
    return receive

response.IInstance.writeQuestions = got('questions')
response.IInstance.writeAnswers = got('answers')

def turn(n):
    return Question.model_validate(
        {{'messages': [{{'role': 'user', 'content': 'hi'}}], 'tools': [{{'name': 'lookup', 'inputSchema': {{'n': n}}}}]}}
    )

def reply(n):
    answer = Answer(expectJson=True)
    answer.setAnswer({{'n': n}})
    return answer

def write(name, lane, value):
    pipe = target.getPipe('full')
    try:
        print(f'TREE {{name}} {{pipe.traceId}}', flush=True)
        pipe.open(getObject(obj={{'url': 'rocketride.discord://1/2', 'name': name}}))
        getattr(pipe, 'write' + lane)(value)
        pipe.close()
    finally:
        target.putPipe(pipe)

loader = engLib.ILoader()
loader.beginLoad(CHAIN)
target = loader.target
case('question-past-double', lambda: write('question-past-double', 'Questions', turn(10**400)))
case('question-below-double', lambda: write('question-below-double', 'Questions', turn(-(10**400))))
case('question-past-64-bits', lambda: write('question-past-64-bits', 'Questions', turn(10**30)))
case('question-below-64-bits', lambda: write('question-below-64-bits', 'Questions', turn(-(10**30))))
case('question-ordinary', lambda: write('question-ordinary', 'Questions', turn(7)))
case('answer-past-double', lambda: write('answer-past-double', 'Answers', reply(10**400)))
case('answer-past-64-bits', lambda: write('answer-past-64-bits', 'Answers', reply(10**30)))
case('answer-ordinary', lambda: write('answer-ordinary', 'Answers', reply(7)))
loader.endLoad()
print('ALIVE', flush=True)
"""


def _trace_data(lines: List[str], name: str, lane: str) -> List[Dict]:
    """
    The ``data`` of the ENTER and the LEAVE line of one lane in the request tree one case ran in.

    Args:
        lines: The child's lines, as the server's reader hands them over.
        name: The case.
        lane: The lane (``questions`` or ``answers``).

    Returns:
        The two ``data`` objects, ENTER first.
    """
    trees = [int(line.split(' ')[2]) for line in lines if line.startswith(f'TREE {name} ')]
    assert len(trees) == 1, f'case {name}: {trees!r}'
    found = []
    for frame in _frames(lines, 'DBG*'):
        _, kind, _, _, trace_id, payload = frame.split('*', 5)
        trace = json.loads(payload)
        if kind in ('ENTER', 'LEAVE') and int(trace_id, 16) == trees[0] and trace.get('lane') == lane:
            found.append((kind, trace.get('data')))
    assert [kind for kind, _ in found] == ['ENTER', 'LEAVE'], f'case {name}: {found!r}'
    return [data for _, data in found]


def test_a_value_the_full_trace_cannot_serialize_leaves_an_error_and_the_engine_running(tmp_path):
    """Outside double range a question or answer is traced as an error, still reaches the node, and the engine lives (#3714)."""
    lines = _server_lines(tmp_path, WRITES, check=True)

    # The engine ran every case to the end, and each value reached the node past the trace
    assert 'ALIVE' in lines
    for name, lane in (
        ('question-past-double', 'questions'),
        ('question-below-double', 'questions'),
        ('question-past-64-bits', 'questions'),
        ('question-below-64-bits', 'questions'),
        ('question-ordinary', 'questions'),
        ('answer-past-double', 'answers'),
        ('answer-past-64-bits', 'answers'),
        ('answer-ordinary', 'answers'),
    ):
        assert _case(lines, name) == 'written'
        assert f'GOT {lane} {name}' in lines

    # A value the trace cannot serialize (past IEEE-754 double): an error in place of the payload
    for name in ('question-past-double', 'question-below-double'):
        for data in _trace_data(lines, name, 'questions'):
            assert data == {'error': 'The questions could not be serialized'}
    for data in _trace_data(lines, 'answer-past-double', 'answers'):
        assert data == {'error': 'The answers could not be serialized'}

    # Outside 64-bit integer range but within double range: serialized via double fallback (R09-C08-01-b1)
    for data in _trace_data(lines, 'question-past-64-bits', 'questions'):
        assert data['questions']['tools'][0]['inputSchema'] == {'n': 1e30}
    for data in _trace_data(lines, 'question-below-64-bits', 'questions'):
        assert data['questions']['tools'][0]['inputSchema'] == {'n': -1e30}
    # An answer's content is its list of items: a JSON answer is one json item
    for data in _trace_data(lines, 'answer-past-64-bits', 'answers'):
        assert data['answers']['answer'] == [{'type': 'json', 'value': {'n': 1e30}}]

    # An ordinary one is traced whole, as before
    for data in _trace_data(lines, 'question-ordinary', 'questions'):
        assert data['questions']['tools'][0]['inputSchema'] == {'n': 7}
    for data in _trace_data(lines, 'answer-ordinary', 'answers'):
        assert data['answers']['answer'] == [{'type': 'json', 'value': {'n': 7}}]
