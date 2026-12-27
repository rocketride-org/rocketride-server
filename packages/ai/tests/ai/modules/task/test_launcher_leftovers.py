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

"""
Unit tests for ``ai.modules.task.launcher.base.Leftovers``: what a runtime could not remove is held and removed again.

The runtimes' own tests pin what is held and what goes back with it; here is the holding itself: every pass tries what
is held, one that keeps failing stops none of the others, two passes never overlap, what is gone is let go once, and
the log tells an operator once what stays.
"""

from __future__ import annotations

import asyncio

import pytest

from ai.modules.task.launcher import base
from ai.modules.task.launcher.base import Leftovers


async def _settle():
    """Let what a pass started run to its end: no fake here waits for a clock."""
    for _ in range(100):
        await asyncio.sleep(0)


async def _pass(leftovers):
    """One pass, to its end."""
    leftovers.look()
    await _settle()


@pytest.fixture
def said(monkeypatch):
    """What the engine's log is told, by level."""
    lines = {'warning': [], 'debug': []}
    for level, kept in lines.items():
        monkeypatch.setattr(base, level, kept.append)
    return lines


class _Things:
    """A runtime's things by name; one named in ``refused`` is not removed."""

    def __init__(self, *refused):
        """
        Args:
            refused: The names the runtime refuses to remove.
        """
        self.refused = set(refused)
        self.tried = []
        self.gone = []

    def hold(self, leftovers, name):
        """Hold ``name``, whose removal was refused once."""

        async def remove():
            """The runtime's answer."""
            self.tried.append(name)
            if name in self.refused:
                raise RuntimeError(f'{name} refused')

        leftovers.hold(name, remove, RuntimeError('refused'), lambda: self.gone.append(name))


async def test_one_that_keeps_failing_stops_none_of_the_others(said):
    """The first of three is refused each time: the other two go in the first pass, and it is tried in every one."""
    leftovers, things = Leftovers(), _Things('a')
    for name in 'abc':
        things.hold(leftovers, name)
    await _pass(leftovers)
    assert things.tried == ['a', 'b', 'c'] and things.gone == ['b', 'c']
    await _pass(leftovers)
    assert things.tried == ['a', 'b', 'c', 'a']
    things.refused.clear()
    await _pass(leftovers)
    await _pass(leftovers)
    assert things.tried == ['a', 'b', 'c', 'a', 'a'] and things.gone == ['b', 'c', 'a']
    # An operator is told of each once, however many passes fail
    assert len(said['warning']) == 3


async def test_a_pass_ends_after_so_many_refusals_and_the_next_goes_on_from_there(monkeypatch, said):
    """A runtime that refuses everything gets a few tries a pass, not one for each thing it kept; none is passed over."""
    monkeypatch.setattr(base, 'CONST_LEFTOVERS_REFUSED_PER_PASS', 2)
    leftovers, things = Leftovers(), _Things(*'abcde')
    for name in 'abcde':
        things.hold(leftovers, name)
    await _pass(leftovers)
    assert things.tried == ['a', 'b']
    await _pass(leftovers)
    assert things.tried == ['a', 'b', 'c', 'd']
    await _pass(leftovers)
    assert things.tried == ['a', 'b', 'c', 'd', 'e', 'a']
    # Once it removes again, one pass clears them all
    things.refused.clear()
    await _pass(leftovers)
    assert sorted(things.gone) == list('abcde')


async def test_a_pass_that_still_runs_is_not_joined_by_another(said):
    """A removal takes longer than the time between passes: the next pass does not ask for the same thing again."""
    leftovers, let_end, tried = Leftovers(), asyncio.Event(), []

    async def slow():
        """A removal that ends when the test lets it."""
        tried.append('slow')
        await let_end.wait()

    leftovers.hold('slow', slow, RuntimeError('refused'))
    await _pass(leftovers)
    await _pass(leftovers)
    assert tried == ['slow']
    let_end.set()
    await _settle()
    await _pass(leftovers)
    assert tried == ['slow']


async def test_what_is_held_twice_is_let_go_once(said):
    """A second failed removal of the same thing, as by a second cleanup(), adds nothing."""
    leftovers, things = Leftovers(), _Things()
    things.hold(leftovers, 'a')
    things.hold(leftovers, 'a')
    await _pass(leftovers)
    assert things.tried == ['a'] and things.gone == ['a']
    assert len(said['warning']) == 1


@pytest.mark.parametrize(
    'why, reason',
    [
        (RuntimeError('could not kill'), 'could not kill'),
        (asyncio.CancelledError(), 'its removal was cut short'),
        (TimeoutError(), 'TimeoutError'),
    ],
    ids=['with words', 'cancelled', 'without words'],
)
async def test_the_warning_says_why_it_was_not_removed(why, reason, said):
    """An operator reads the reason; a cancel and an error without words get one that says something."""
    Leftovers().hold('thing', lambda: None, why)
    assert said['warning'] == [
        f'thing was not removed ({reason}); it may still run, and the engine keeps trying, about once a minute'
    ]


async def test_no_more_than_so_many_are_held(monkeypatch, said):
    """A runtime that removes nothing for weeks must not fill the memory: one too many is named and not held. Once
    there is room again, the next one is.
    """
    monkeypatch.setattr(base, 'CONST_LEFTOVERS_HELD', 2)
    leftovers, things = Leftovers(), _Things('a', 'b')
    for name in 'abc':
        things.hold(leftovers, name)
    assert ['keeps trying' in line for line in said['warning']] == [True, True, False]
    assert said['warning'][2].startswith('c was not removed (refused); it may still run, and the engine does not try')
    await _pass(leftovers)
    assert things.tried == ['a', 'b']
    things.refused.clear()
    await _pass(leftovers)
    things.hold(leftovers, 'd')
    await _pass(leftovers)
    assert things.gone == ['a', 'b', 'd']


async def test_a_look_with_nothing_held_starts_no_pass(said):
    """The server's cleanup loop looks every minute: with nothing held there is nothing to start or to log."""
    leftovers = Leftovers()
    running = asyncio.all_tasks()
    leftovers.look()
    assert asyncio.all_tasks() == running
    assert said == {'warning': [], 'debug': []}
