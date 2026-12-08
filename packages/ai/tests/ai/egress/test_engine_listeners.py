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
Every listener the service writes is one the gateway's reader knows (R343).

This test used to read the C++ ``Listeners`` array out of
``engine-lib/engLib/egress/egress.cpp`` and compare the two lists, because the
engine parsed the task file's ``egress`` section itself and refused a section
naming a listener its own array did not hold. That array, and the engine's
parsing of the section, went with the proxy: the section is read now by the
Python data server alone (``ProxyEndpoints.from_task_file``), so there is no
second list to agree with and nothing to read out of C++ source.

What still has to hold is the half that was always the point: the service must
not write a listener name the reader will refuse. Both lists are Python now,
so the comparison is direct.
"""

from __future__ import annotations

from ai.egress import client, service


def test_every_listener_the_service_writes_is_one_the_reader_knows():
    assert set(service.LISTENERS) <= set(client.LISTENERS)


def test_doors_is_the_only_listener():
    # The other eleven names were the proxy's, and the service never wrote
    # one. A name added back here reaches `from_task_file`'s check, so it
    # belongs with a listener the gateway can actually serve
    assert client.LISTENERS == ('doors',)
    assert service.LISTENERS == ('doors',)
