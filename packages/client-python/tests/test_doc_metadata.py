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

"""DocMetadata built from a pipeline instance carries the caller's own fields to every chunk.

The caller sends them as ``objinfo['customMetadata']``; the engine keeps them on the
object as ``customMetadata``. A value the engine or the node sets wins over a caller
field of the same name, so a caller cannot mark a chunk deleted or move it to another
document.
"""

from types import SimpleNamespace

from rocketride.schema import DocMetadata


def _instance(custom):
    """A pipeline instance as DocMetadata reads it, its current object carrying ``custom``."""
    current = SimpleNamespace(
        objectId='obj-1', path='docs/a.txt', permissionId=7, componentId='sig-1', customMetadata=custom
    )
    return SimpleNamespace(
        instance=SimpleNamespace(currentObject=current),
        IEndpoint=SimpleNamespace(endpoint=SimpleNamespace(jobConfig={'nodeId': 'node-1'})),
    )


def test_caller_fields_reach_the_chunk():
    meta = DocMetadata(_instance({'owner': 'alice', 'sensitivity': 'high'}), chunkId=3).toDict()
    assert meta['owner'] == 'alice'
    assert meta['sensitivity'] == 'high'
    assert meta['chunkId'] == 3
    assert meta['objectId'] == 'obj-1'


def test_engine_and_node_values_win_over_caller_fields():
    custom = {'objectId': 'other', 'parent': 'elsewhere', 'isDeleted': True, 'chunkId': 9, 'page': 1}
    meta = DocMetadata(_instance(custom), chunkId=2, page=5).toDict()
    assert meta['objectId'] == 'obj-1'
    assert meta['parent'] == 'docs/a.txt'
    assert meta['isDeleted'] is False
    assert meta['chunkId'] == 2
    assert meta['page'] == 5


def test_object_without_caller_fields_is_unchanged():
    assert DocMetadata(_instance(None)).toDict() == {
        'objectId': 'obj-1',
        'chunkId': 0,
        'nodeId': 'node-1',
        'parent': 'docs/a.txt',
        'permissionId': 7,
        'signature': 'sig-1',
        'isDeleted': False,
        'isTable': False,
        'tableId': 0,
    }
