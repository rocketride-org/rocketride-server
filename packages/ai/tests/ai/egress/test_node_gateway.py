# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
Tests for ai.egress.client.NodeGateway: what a node's ``self.server`` calls.

The open-egress cases send through a real CONNECT listener, so the client the
gateway builds is checked against the proxy that reads it.
"""

from __future__ import annotations


import pytest

from ai.egress.client import EgressConfigError, NodeGateway

TOKEN = 'per-launch-token'


def _section(**overrides):
    section = {
        'runtime': 'spawn',
        'host': '127.0.0.1',
        # 'doors' is the only listener, and it is the one a gateway uses:
        # NodeGateway reads ports['doors'] and nothing else
        'ports': {'doors': 7480},
        'token': TOKEN,
    }
    section.update(overrides)
    return section


# ==== From the task file ========================================================


def test_a_task_file_without_an_egress_section_has_no_gateway():
    assert NodeGateway.from_task({'taskId': 't', 'config': {}}) is None


def test_a_task_files_section_builds_the_gateway_and_its_repr_hides_the_token():
    gateway = NodeGateway.from_task({'taskId': 't', 'egress': _section()})
    assert isinstance(gateway, NodeGateway)
    assert TOKEN not in repr(gateway)


@pytest.mark.parametrize('section', ['spawn', ['spawn'], _section(token='')])
def test_a_section_that_cannot_be_used_is_refused(section):
    with pytest.raises(EgressConfigError):
        NodeGateway.from_task({'egress': section})


# ==== credential and db_url =====================================================
