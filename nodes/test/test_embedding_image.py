"""
Tests for the embedding_image node (in skip_nodes: the model test is excluded from default run).

The open() test loads the node's IInstance.py with its imports stubbed and runs
by default. The embedding test requires ai.common.models.vision and is marked
@pytest.mark.skip_node so it is excluded by default (same as other skip_nodes).
Run it with:

    builder nodes:test-full --pytest="-m skip_node -k embedding_image"
    pytest nodes/test/test_embedding_image.py -v -m skip_node
"""

import importlib.util
import sys
import types
from pathlib import Path


from ._avi_descriptor_stub import avi_descriptor_stub

_NODE_DIR = Path(__file__).parents[1] / 'src' / 'nodes' / 'embedding_image'

_BEGIN, _WRITE, _END = 0, 1, 2


def _load_instance_module(monkeypatch):
    """Load the node's real IInstance.py with rocketlib, ai.common.* and its IGlobal stubbed."""
    package = types.ModuleType('_embedding_image_open')
    package.__path__ = [str(_NODE_DIR)]
    iglobal = types.ModuleType(package.__name__ + '.IGlobal')
    iglobal.IGlobal = object
    stubs = {
        package.__name__: package,
        iglobal.__name__: iglobal,
        'rocketlib': types.SimpleNamespace(
            IInstanceBase=type('IInstanceBase', (), {}),
            AVI_ACTION=types.SimpleNamespace(BEGIN=_BEGIN, WRITE=_WRITE, END=_END),
        ),
        'ai.common.schema': types.SimpleNamespace(Doc=object, DocMetadata=object),
        'ai.common.image': types.SimpleNamespace(ImageProcessor=object),
        # Built from the real module's own names (nodes/test/_avi_descriptor_stub), so a
        # function this node starts importing is here without an edit. This file is
        # deselected by skip_node, so a hand-built stand-in drifting here would have
        # surfaced in nobody's run until the node was turned back on
        'ai.common.avi.descriptor': avi_descriptor_stub(
            description_from_payload=lambda data: {}, attach_source=None, attach_name=None
        ),
    }
    for name, value in stubs.items():
        monkeypatch.setitem(sys.modules, name, value)
    spec = importlib.util.spec_from_file_location(package.__name__ + '.IInstance', _NODE_DIR / 'IInstance.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_open_drops_the_previous_objects_image_bytes(monkeypatch):
    """An object whose END never ran leaves its bytes buffered; opening the next object drops them."""
    instance = _load_instance_module(monkeypatch).IInstance()
    instance.writeImage(_BEGIN, 'image/png', b'')
    instance.writeImage(_WRITE, 'image/png', b'previous object')
    assert instance.image_data == bytearray(b'previous object')

    instance.open(None)

    assert instance.image_data is None
