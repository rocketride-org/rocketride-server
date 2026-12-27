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

"""A model node's refusals reach the person in plain words: the node and what it lacks, never a Python class name.

An LLM node that cannot make a call writes an answer whose ``error`` says why, with no content, for every
question. A setting the node holds no value for names the node by its title and the setting; a refusal of the
node's connection is the connection's own sentence. Neither carries the kind of error. A provider's failure
names only its kind: the provider's words can echo a key, and they are in the log.
"""

import contextlib

from rocketlib import CredentialRefused

from ai.common.chat import ChatCall
from ai.common.llm_base import LLMBase
from ai.common.schema import Question
from ai.common.llm_tools import is_turn


class _Inner:
    """The instance a node writes its answers to."""

    def __init__(self):
        self.written = []

    def writeAnswers(self, answer):
        self.written.append(answer)

    def sendSSE(self, *a, **k):
        pass


class _Glb:
    """The node's identity as the engine gives it: no name of its own, the local model server's provider."""

    id = 'llm_1'
    name = ''
    logicalType = 'rocketride.llm_openai_api'


class _Refusing:
    """A chat whose call is refused with ``error`` before anything is sent."""

    supports_tools = True

    def __init__(self, error: Exception):
        self.error = error

    def resolve_call(self, settings):
        raise self.error

    @contextlib.contextmanager
    def calling(self, call: ChatCall):
        yield call


def _answer(error: Exception):
    """The answer a node of the local model server writes for a text question its chat refuses with ``error``."""
    ig = type('G', (), {'_chat': _Refusing(error), 'glb': _Glb()})()
    cls = type('Node', (LLMBase,), {'IGlobal': ig, 'settings': {}})
    node = cls.__new__(cls)
    node.instance = _Inner()
    question = Question()
    question.addQuestion('Say hello')
    assert not is_turn(question)
    node.writeQuestions(question)
    return node.instance.written[0]


def test_a_node_with_no_model_says_so_with_its_title_and_where_to_set_it():
    from ai.common.chat import SettingMissing

    answer = _answer(SettingMissing('model'))
    assert (answer.error.code, answer.error.message) == (
        'invalid_request',
        "OpenAI-Compatible API has no model. Set it in the node's settings.",
    )
    assert answer.getText() == '' and answer.items() == []


def test_a_refusal_of_the_node_connection_is_its_own_sentence_without_a_class_name():
    refusal = CredentialRefused('Local LLM (yours) allows more than one model: choose one', 'not_allowed')

    answer = _answer(refusal)
    assert answer.error.message == 'Local LLM (yours) allows more than one model: choose one'
    assert answer.getText() == ''


def test_a_provider_failure_names_its_kind_and_no_text():
    answer = _answer(RuntimeError('provider down'))
    assert (answer.error.code, answer.error.message) == (
        'provider_error',
        'the model provider call failed (RuntimeError)',
    )
    assert answer.getText() == '' and answer.stopReason is None
