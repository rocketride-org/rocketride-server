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
The sys.modules guard of nodes/test: registered for every node test, watching the node packages and the SDKs.

Its rules are the ones packages/ai/tests/_sys_modules_guard.py holds (and tests
there); this file checks the nodes copy is wired in and watches what the node
tests stand in for.
"""

import sys
import types

from . import _sys_modules_watch as watch


def test_the_guard_is_registered_for_every_node_test(request):
    assert request.config.pluginmanager.get_plugin('rocketride-sys-modules-watch') is watch
    assert request.config.getoption('nodes_sys_modules_guard') in ('fail', 'report', 'off')


def test_it_watches_the_node_packages_and_the_sdks_the_node_tests_stand_in_for():
    for name in ('tool_gohighlevel', 'audio_player', 'rerank_cohere', 'db_firestore'):
        assert name in watch.WATCHED, name
    for name in ('sounddevice', 'langchain_core', 'cohere', 'pygit2', 'rocketlib', 'ai'):
        assert name in watch.WATCHED, name
    assert 'json' not in watch.WATCHED


def test_a_cffi_lib_its_package_registered_is_no_leak_and_a_hand_made_one_is():
    # pygit2's first import registers its cffi Lib object (not a module) at pygit2._libgit2.lib
    Lib = type('Lib', (), {'__module__': '_cffi_backend'})
    package, ext = types.ModuleType('pygit2'), types.ModuleType('pygit2._libgit2')
    package.__file__, ext.__file__ = '/x/pygit2/__init__.py', '/x/pygit2/_libgit2.pyd'
    lib = Lib()
    lib.__name__ = 'pygit2._libgit2.lib'
    ext.lib = lib
    modules = {'pygit2': package, 'pygit2._libgit2': ext}
    assert watch.changes({}, {**modules, 'pygit2._libgit2.lib': lib}) == []
    # Not its parent's attribute: a stand-in
    other = Lib()
    other.__name__ = 'pygit2._libgit2.other'
    assert [n for n, _w in watch.changes({}, {**modules, 'pygit2._libgit2.other': other})] == ['pygit2._libgit2.other']


def test_the_leaks_left_for_their_owners_each_carry_a_reason():
    assert watch.EXPECTED
    assert all(isinstance(reason, str) and reason for reason in watch.EXPECTED.values())


def test_a_stand_in_under_a_watched_name_is_a_leak_and_one_elsewhere_is_not_watched(monkeypatch):
    monkeypatch.setitem(sys.modules, 'sounddevice', types.ModuleType('sounddevice'))
    monkeypatch.setitem(sys.modules, '_private_test_module', types.ModuleType('_private_test_module'))
    watched = watch.watched_modules()
    assert 'sounddevice' in watched and '_private_test_module' not in watched
    assert [name for name, _what in watch.changes({}, {'sounddevice': watched['sounddevice']})] == ['sounddevice']
