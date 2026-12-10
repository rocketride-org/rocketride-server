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
The sys.modules guard of the node tests is registered for every node test and pins the real numpy. Its rules
are packages/ai/tests/_sys_modules_guard.py and are tested there.
"""

import sys

import pytest

from . import _sys_modules_watch as watch


def test_the_guard_is_registered_for_every_node_test(request):
    assert request.config.pluginmanager.get_plugin('rocketride-nodes-sys-modules-guard') is watch.GUARD
    assert request.config.getoption('nodes_sys_modules_guard') in ('fail', 'report', 'off')
    assert watch.GUARD.in_tree(request.path)


def test_numpy_is_pinned_to_the_real_module():
    pytest.importorskip('numpy')
    pinned = watch.GUARD.pinned.get('numpy')
    assert pinned is not None, 'numpy is installed but the guard did not pin it'
    assert not watch.rules.is_stand_in(pinned)
    assert sys.modules['numpy'] is pinned
