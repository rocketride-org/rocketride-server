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

"""A node's flush hook resolves through ``IInstanceBase`` under either of its names.

The hook is ``flush``; ``closing`` is its older name, kept so nodes not yet renamed
keep working. The engine probes a node class for each name, counting a name only
when the class overrides the base's (python-instance.cpp), and calls one hook:
``flush`` first. Code that calls a node directly (a test, another node) may use
either spelling, so the base runs the node's hook under the other name when only
that one is defined, and never loops back.
"""

import pytest
from rocketlib import IInstanceBase
from rocketlib.filters import _overrides


class _FlushOnly(IInstanceBase):
    """A node renamed to the new hook."""

    def __init__(self):
        """Nothing called yet."""
        self.calls = []

    def flush(self):
        """Record the call."""
        self.calls.append('flush')


class _ClosingOnly(IInstanceBase):
    """A node still on the older name."""

    def __init__(self):
        """Nothing called yet."""
        self.calls = []

    def closing(self):
        """Record the call."""
        self.calls.append('closing')


class _Both(IInstanceBase):
    """A node defining both names: the engine calls flush alone."""

    def __init__(self):
        """Nothing called yet."""
        self.calls = []

    def flush(self):
        """Record the call."""
        self.calls.append('flush')

    def closing(self):
        """Record the call."""
        self.calls.append('closing')


class _Neither(IInstanceBase):
    """A node with nothing to flush."""

    def __init__(self):
        """Nothing called yet."""
        self.calls = []


class _FlushCallsBase(IInstanceBase):
    """A renamed node whose hook ends in the base's own."""

    def __init__(self):
        """Nothing called yet."""
        self.calls = []

    def flush(self):
        """Record the call, then the base's flush."""
        self.calls.append('flush')
        super().flush()


class _ClosingCallsBase(IInstanceBase):
    """A node on the older name whose hook ends in the base's own."""

    def __init__(self):
        """Nothing called yet."""
        self.calls = []

    def closing(self):
        """Record the call, then the base's closing."""
        self.calls.append('closing')
        super().closing()


class _InheritsClosing(_ClosingOnly):
    """A node whose hook is defined on a class between it and the base."""


@pytest.mark.parametrize(
    'cls, flush, closing',
    [
        (_FlushOnly, True, False),
        (_ClosingOnly, False, True),
        (_Both, True, True),
        (_Neither, False, False),
        (_InheritsClosing, False, True),
    ],
)
def test_a_name_counts_as_defined_only_where_the_node_overrides_the_base(cls, flush, closing):
    """The base defines both names, so only an override counts: the test the engine makes when it probes a class."""
    assert _overrides(cls, 'flush') is flush
    assert _overrides(cls, 'closing') is closing


@pytest.mark.parametrize('call', ['flush', 'closing'])
def test_a_node_that_defines_only_flush_is_reached_by_either_name(call):
    """Code still calling the older name reaches a renamed node's hook."""
    # Called under one name, the node's flush runs once
    node = _FlushOnly()
    getattr(node, call)()
    assert node.calls == ['flush']


@pytest.mark.parametrize('call', ['flush', 'closing'])
def test_a_node_that_defines_only_closing_is_reached_by_either_name(call):
    """Code calling the new name reaches a node not yet renamed."""
    # Called under one name, the node's closing runs once
    node = _ClosingOnly()
    getattr(node, call)()
    assert node.calls == ['closing']


def test_a_node_that_defines_both_answers_each_name_with_its_own_method():
    """Neither name forwards to the other: each runs once, and only its own."""
    # One call under each name, each reaching its own method
    node = _Both()
    node.flush()
    node.closing()
    assert node.calls == ['flush', 'closing']


@pytest.mark.parametrize('call', ['flush', 'closing'])
def test_a_node_that_defines_neither_does_nothing_under_either_name(call):
    """With no hook on the node, the two base methods do not call each other."""
    # The call returns at once: no recursion between the two base methods
    node = _Neither()
    getattr(node, call)()
    assert node.calls == []


@pytest.mark.parametrize('cls, hook', [(_FlushCallsBase, 'flush'), (_ClosingCallsBase, 'closing')])
@pytest.mark.parametrize('call', ['flush', 'closing'])
def test_a_hook_that_ends_in_the_base_runs_once_under_either_name(cls, hook, call):
    """super() from a node's own hook stops in the base: the node is not called back under the other name."""
    # Whichever name is called, the node's hook runs exactly once
    node = cls()
    getattr(node, call)()
    assert node.calls == [hook]


@pytest.mark.parametrize('call', ['flush', 'closing'])
def test_a_hook_defined_between_the_node_and_the_base_is_reached_by_either_name(call):
    """A node inheriting its hook from its own base class is reached under the new name too."""
    # The inherited closing counts as the node's own, so flush reaches it
    node = _InheritsClosing()
    getattr(node, call)()
    assert node.calls == ['closing']
