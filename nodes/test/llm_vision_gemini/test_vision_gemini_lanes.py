# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Gemini Vision node answers each frame once, with that frame's answer, on whichever lane comes first.

With the ``documents`` and ``image`` lanes both fed by one frame source, the
node asks the model once per frame and hands the answer to the other lane,
only for the frame it was made for. These tests drive both handlers with a
model that answers with the frame it was given.
"""

import base64
import importlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from ai.common.schema import Doc

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_gemini'


def _package(monkeypatch):
    """The node loaded as a package of its own; its name."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_vision_gemini_lanes_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    return package


def _node(module, question, **instance):
    """A node of the module's IInstance asking ``question``, writing to ``instance``'s lanes."""
    node_class = type(
        'Node',
        (module.IInstance,),
        {'settings': SimpleNamespace(prompt='Describe'), 'preventDefault': lambda self: None},
    )
    node = node_class.__new__(node_class)
    node.instance = SimpleNamespace(**instance)
    node._question = question
    node.open(None)
    return node


def _lanes(module, node):
    """The node's two lanes, each taking a frame as frame_grabber sends it."""

    def document(frame):
        """The frame on the documents lane."""
        node.writeDocuments([Doc(type='Image', page_content=base64.b64encode(frame.encode()).decode())])

    def image(frame):
        """The frame on the image lane: its begin, its bytes, its end."""
        node.writeImage(module.AVI_ACTION.BEGIN, 'image/png', b'')
        node.writeImage(module.AVI_ACTION.WRITE, 'image/png', frame.encode())
        node.writeImage(module.AVI_ACTION.END, 'image/png', b'')

    return document, image


def test_documents_lane_first_each_frame_gets_its_own_answer(monkeypatch):
    """Documents lane before image lane, as frame_grabber sends: each frame's answer names that frame, one call each."""
    module = importlib.import_module(f'{_package(monkeypatch)}.IInstance')
    asked = []

    def question(q):
        """The model: answers with the frame its data URL carries."""
        asked.append(base64.b64decode(q.context[0].split(',', 1)[1]).decode())
        return SimpleNamespace(getText=lambda: f'about {asked[-1]}')

    texts, docs = [], []
    node = _node(module, question, writeText=texts.append, writeDocuments=docs.extend)
    document, image = _lanes(module, node)

    frames = ['frame-1', 'frame-2']
    for frame in frames:
        document(frame)
        image(frame)

    assert [doc.page_content for doc in docs] == texts == ['about frame-1', 'about frame-2']
    assert asked == frames


@pytest.mark.parametrize('image_first', [False, True], ids=['documents-first', 'image-first'])
def test_an_answer_is_reused_only_for_the_frame_it_was_made_for(monkeypatch, image_first):
    """A failed first call leaves frame 1's answer cached; frame 2 on either lane must not take it."""
    module = importlib.import_module(f'{_package(monkeypatch)}.IInstance')
    monkeypatch.setattr(module, 'warning', lambda *a, **kw: None)
    asked = []

    def question(q):
        """The model: the first call fails, every other answers with the frame its data URL carries."""
        asked.append(base64.b64decode(q.context[0].split(',', 1)[1]).decode())
        if len(asked) == 1:
            raise RuntimeError('provider unavailable')
        return SimpleNamespace(getText=lambda: f'about {asked[-1]}')

    texts, docs = [], []
    node = _node(module, question, writeText=texts.append, writeDocuments=docs.extend)
    document, image = _lanes(module, node)

    for frame in ['frame-1', 'frame-2']:
        for lane in (image, document) if image_first else (document, image):
            lane(frame)

    # The first lane lost frame 1; every answer either lane wrote names its own frame
    answered = [doc.page_content for doc in docs]
    first, second = (texts, answered) if image_first else (answered, texts)
    assert first == ['about frame-2']
    assert second == ['about frame-1', 'about frame-2']
    assert asked == ['frame-1', 'frame-1', 'frame-2']


def test_a_downstream_failure_on_the_image_lane_passes_through_unchanged(monkeypatch):
    """The next node failing on the image lane reaches the engine as it was raised, not as an inference warning."""
    module = importlib.import_module(f'{_package(monkeypatch)}.IInstance')
    warned: list[str] = []
    monkeypatch.setattr(module, 'warning', lambda message, *a, **kw: warned.append(str(message)))
    downstream = Exception('Exception: injected downstream failure at (downstream.py:7)')

    def fail_downstream(text):
        """The image-lane write failing as it does when the next node fails."""
        raise downstream

    node = _node(module, lambda q: SimpleNamespace(getText=lambda: 'an answer'), writeText=fail_downstream)
    _, image = _lanes(module, node)

    with pytest.raises(Exception) as caught:
        image('frame-1')

    assert caught.value is downstream
    assert warned == []
