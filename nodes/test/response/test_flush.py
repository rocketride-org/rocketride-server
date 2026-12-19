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
The response node writes its result in flush, which may run more than once per object, and never from close.

Each flush writes the text gathered since the previous one as one entry and
starts gathering again; the object's own fields (its hash entry, metadata,
name and path) are written by its first flush only. ``close`` writes nothing:
a cancelled request skips the flush pass, and a write into its result from
``close`` would be refused and stop the close pass of every node after it.
"""

from __future__ import annotations

import importlib
from types import SimpleNamespace


class _Object:
    """Stand-in for the engine's current object: the result dict and the fields the node copies."""

    def __init__(self, failed: bool = False):
        """An object with a name, a path, metadata and a component id; ``failed`` as a cancel leaves it."""
        # An empty result, and every field the node copies into it on its first flush
        self.response = {}
        self.hasComponentId, self.componentId = True, 'abc123'
        self.hasMetadata, self.metadata = True, {'author': 'ann', 'tika:parser': 'x'}
        self.hasName, self.name = True, 'report.pdf'
        self.hasPath, self.path = True, 'docs/q3/report.pdf'
        self.objectFailed = failed


def _instance(provider: str = 'rocketride.response_hash', failed: bool = False):
    """An opened response instance over a stand-in object, its keys the lanes' own names."""
    # The real node over stand-ins for the control and the engine side of the binding
    module = importlib.import_module('nodes.response.IInstance')
    inst = module.IInstance()
    inst.IGlobal = SimpleNamespace(config=SimpleNamespace(node=SimpleNamespace(provider=provider)))
    inst.instance = SimpleNamespace(currentObject=_Object(failed))
    inst.open(None)
    return inst


def test_each_flush_writes_the_text_since_the_previous_one():
    """Two flushes in a row write the text once; a third writes only what arrived after them."""
    inst = _instance()

    # The first flush writes the gathered text; the second has nothing new
    inst.writeText('alpha')
    inst.flush()
    inst.flush()
    assert inst.instance.currentObject.response['text'] == ['alpha\n\n']

    # Later text is its own entry
    inst.writeText('beta')
    inst.flush()
    assert inst.instance.currentObject.response['text'] == ['alpha\n\n', 'beta\n\n']


def test_the_objects_own_fields_are_written_by_its_first_flush_only():
    """The hash entry, metadata, name and folder appear once, however often the object is flushed."""
    # Two flushes of an object that sent no text
    inst = _instance()
    inst.flush()
    inst.flush()

    # One hash entry, its metadata less tika's, its name and folder; no text entry
    response = inst.instance.currentObject.response
    assert response['hash'] == ['abc123']
    assert response['metadata'] == {'author': 'ann'}
    assert (response['name'], response['path']) == ('report.pdf', 'docs/q3')
    assert 'text' not in response


def test_the_next_object_is_described_again():
    """open() starts a new object: its first flush writes its own fields."""
    # One object flushed, then the next one opened in its place
    inst = _instance()
    inst.flush()
    inst.instance.currentObject = _Object()
    inst.open(None)

    # The new object's first flush describes it
    inst.flush()
    assert inst.instance.currentObject.response['hash'] == ['abc123']


def test_close_writes_nothing_into_the_result():
    """A cancelled object skips the flush pass: close leaves its result untouched, and raises nothing."""
    # Text gathered, no flush, then the close a cancel still runs
    inst = _instance(failed=True)
    inst.writeText('never sent')
    inst.close()
    assert inst.instance.currentObject.response == {}
