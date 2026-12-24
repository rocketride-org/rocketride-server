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
A node that cannot start for a request (its ``beginGlobal`` raises) is marked for that request, so the server can tell
its publisher (R01-C11-04-b2). Read once, and only when the request's error is that failure.
"""

import pytest

from rocketlib import CredentialRefused
from rocketlib import filters
from rocketlib.filters import IGlobalBase

TEXT = 'QA_FAIL_BEGIN marker: this node refuses to start'


@pytest.fixture(autouse=True)
def _no_marks():
    """Each case starts with no marked starts in this process."""
    getattr(filters, '_FAILED_STARTS', {}).clear()
    yield
    getattr(filters, '_FAILED_STARTS', {}).clear()


class _Refuses(IGlobalBase):
    """A node global whose start raises what it is given."""

    failure: BaseException = RuntimeError(TEXT)

    def beginGlobal(self):
        raise self.failure

    def endGlobal(self):
        raise RuntimeError('an end that fails is no failed start')


def _building(failure=None, *, request='req-1', node='f_1'):
    """The node global as the engine builds it for ``request`` (None: engine-level work, no request)."""
    node_global = _Refuses()
    if failure is not None:
        node_global.failure = failure
    if request is not None:
        node_global._rr_binding = request
    node_global._rr_node = node
    return node_global


def _start(node_global):
    with pytest.raises(BaseException):
        node_global.beginGlobal()


def _take(request, answer):
    take = getattr(filters, 'take_failed_start', None)
    assert take is not None, 'nothing marks a node that could not start'
    return take(request, answer)


def test_a_node_that_cannot_start_for_a_request_is_marked_for_it_once():
    _start(_building())
    assert _take('req-1', TEXT) == {'node': 'f_1', 'text': TEXT}
    assert _take('req-1', TEXT) is None


@pytest.mark.parametrize(
    'answer',
    [TEXT, f'{TEXT} at (IGlobal.py:4)', {'message': TEXT}, f'Error: something went wrong: {TEXT}'],
)
def test_the_answer_that_gives_the_failure_finds_it(answer):
    """Wherever the answer says it was raised, or whatever it says first."""
    _start(_building())
    assert _take('req-1', answer) == {'node': 'f_1', 'text': TEXT}


def test_an_answer_with_another_error_is_not_the_failed_start():
    """A start the node that asked for it dealt with did not fail the request."""
    _start(_building())
    assert _take('req-1', 'the model answered 500') is None


def _refused_while_handled():
    try:
        raise CredentialRefused('no connection named "pg" for you')
    except CredentialRefused:
        try:
            raise RuntimeError('could not start')
        except RuntimeError as error:
            return error


@pytest.mark.parametrize(
    'failure, request_id',
    [
        (CredentialRefused('no connection named "pg" for you'), 'req-1'),  # a refused connection is its own answer
        (_refused_while_handled(), 'req-1'),  # and so is what was raised while one was handled
        (RuntimeError(TEXT), None),  # engine-level work: no request to name
    ],
)
def test_what_is_not_a_node_failing_for_a_request_is_not_marked(failure, request_id):
    _start(_building(failure, request=request_id))
    assert _take('req-1', str(failure)) is None


def test_an_end_that_fails_is_not_marked():
    node_global = _building()
    with pytest.raises(RuntimeError):
        node_global.endGlobal()
    assert _take('req-1', 'an end that fails is no failed start') is None
