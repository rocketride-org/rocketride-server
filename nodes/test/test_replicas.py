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
The two-replica harness can fail: a counter kept on the IGlobal answers differently as the balancer
alternates, so every two-replica test built on the harness is able to catch that bug. What a door
reaches for each caller is tested in test_doors/test_scopes.py.
"""

import textwrap

from .framework.replicas import Call, Owner, run_alternating_and_alone

# ==== Fixture nodes ==============================================================

_IGLOBAL = """
from rocketlib import IGlobalBase


class IGlobal(IGlobalBase):
    def beginGlobal(self):
        self.count = 0
"""

#: Keeps the count on the IGlobal: per replica, so wrong under a balancer.
_ON_THE_GLOBAL = """
from rocketlib import IInstanceBase


class IInstance(IInstanceBase):
    def writeText(self, text):
        self.IGlobal.count += 1
        self.instance.writeText(str(self.IGlobal.count))
        return self.preventDefault()
"""


def _node(tmp_path, name, instance_source, global_source=_IGLOBAL):
    """Write a fixture node package and return its directory."""
    node = tmp_path / name
    node.mkdir()
    (node / '__init__.py').write_text('')
    (node / 'IGlobal.py').write_text(textwrap.dedent(global_source))
    (node / 'IInstance.py').write_text(textwrap.dedent(instance_source))
    return node


def _texts(outputs):
    """The text each call forwarded."""
    return [[args[0] for name, args in call if name == 'writeText'] for call in outputs]


def _count(owner):
    """One call that counts."""
    return Call(owner=owner, invoke=lambda instance: instance.writeText('tick'))


ALICE = Owner(orgId='org-a', userId='alice')

# ==== The balancer test ==========================================================


def test_state_on_the_global_fails_the_two_replica_test(tmp_path):
    node = _node(tmp_path, 'counter_global', _ON_THE_GLOBAL)
    alternating, reference = run_alternating_and_alone(node, 'counter', 'counter_1', [_count(ALICE)] * 4)
    assert _texts(reference) == [['1'], ['2'], ['3'], ['4']]
    assert _texts(alternating) == [['1'], ['1'], ['2'], ['2']]
    assert alternating != reference
