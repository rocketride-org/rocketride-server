# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The local image generation node on a faked ``ImageGenerator``: no torch, no GPU, no running pipeline.

The facade the node builds (``IGlobal.ImageGenerator``) is replaced by :class:`FakeGenerator`, which
draws nothing: each step takes one second of the test's own clock (``FakeClock`` of ``media_fakes``,
which the node's jobs run on, so status events fall due without the test sleeping), it reports its steps,
checks the cancel flag after each one as the real loader does, and returns PNG bytes. The engine's
instance and the ``.tmp`` files door are the media base's stand-ins (``nodes/test/media_fakes.py``). Each
call's settings are the real view: the engine's schema of this node (``rocketlib.getServiceSchema``, so the
node must be synced into the engine) resolved with ``resolveConfig`` and overlaid with the call's params,
as the engine does. What is checked is the node: what its schema admits, what it asks of the facade, what
the media base makes of the part it yields, and its ``generate_media`` tool.

The last case imports the node in a fresh engine interpreter started as a hosted engine
(``--modelserver``), with the GPU import guard installed, and checks that no GPU library came with it.
"""

from __future__ import annotations

import base64
import json
import struct
import subprocess
import sys
import threading
import zlib
from pathlib import Path
from typing import Any, Callable, ContextManager, Dict, List, Optional, Sequence

import pytest

from rocketlib import APERR, AVI_ACTION, Ec, getServiceSchema
from rocketlib.config import ConfigError, ConfigView, resolveConfig

from ai.common.media import STATUS_EVENT, MediaCancelled
from ai.common.models import ImageGenerationCancelled
from ai.common.models.vision.image_generation import (
    DEFAULT_MODEL,
    IMAGE_MODELS,
    LOAD_DOWNLOADING,
    LOAD_LOADING,
    LOAD_REMOTE,
    WAITING_FOR_ABANDONED,
    _billed_caller,
    LoadProgress,
)

from nodes.image_generate_local import IGlobal as global_module
from nodes.image_generate_local.IGlobal import IGlobal
from nodes.image_generate_local.IInstance import IInstance, say_load

from ..media_fakes import FakeClock, fake_node, question

# Tests run on the engine's Python, so the engine directory is the interpreter's
_ENGINE_DIR = Path(sys.executable).resolve().parent

PROVIDER = 'rocketride.image_generate_local'

#: The facade's two models: its default (SDXL Base) and the other one (SSD-1B)
SDXL = DEFAULT_MODEL
[SSD] = [model for model in IMAGE_MODELS if model != DEFAULT_MODEL]

#: The settings an LLM may set through the tool: every parameter but the model (``"tool": false``)
TOOL_SETTINGS = {'width', 'height', 'steps', 'guidance_scale', 'negative_prompt', 'seed'}


def _png() -> bytes:
    """A real 1x1 PNG file: what the facade returns, PNG bytes."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        """One PNG chunk: length, type, data, CRC."""
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b'\x00\xff\x00\x00')
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', pixels) + chunk(b'IEND', b'')


PNG = _png()


class FakeGenerator:
    """
    Stands in for ``ImageGenerator``: the constructor and the ``generate`` keywords of the real facade.

    ``generate`` takes one second of the factory's clock per step, reports each step through ``on_step`` and
    then reads ``is_cancelled``, as the real loader's step callback does, raising ``ImageGenerationCancelled``
    on a cancel; otherwise it returns PNG bytes.
    """

    def __init__(self, factory: 'Factory', model_name: str, device: Optional[str]) -> None:
        """Record the build on the factory."""
        self.model_name = model_name
        self.device = device
        self.reports_steps = factory.reports_steps
        self.calls: List[Dict[str, Any]] = []
        self.steps_done = 0
        self.disconnected = False
        self._factory = factory

    def generate(
        self,
        prompt: str,
        *,
        negative_prompt: Optional[str] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        steps: Optional[int] = None,
        guidance_scale: Optional[float] = None,
        seed: Optional[int] = None,
        on_step: Optional[Callable[[int, int], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
        owner: Any = None,
        waiting: Optional[Callable[[str], ContextManager[Any]]] = None,
    ) -> bytes:
        """Wait for the caller's abandoned image when the factory says there is one, run the steps, return the PNG."""
        self.calls.append(
            {
                'prompt': prompt,
                'negative_prompt': negative_prompt,
                'width': width,
                'height': height,
                'steps': steps,
                'guidance_scale': guidance_scale,
                'seed': seed,
                'on_step': on_step,
                'owner': owner,
            }
        )
        if self._factory.abandoned_wait is not None and waiting is not None:
            # As the real facade does under a model server: the wait runs inside the node's context
            with waiting(WAITING_FOR_ABANDONED):
                self._factory.abandoned_wait()
        for step in range(1, steps + 1):
            # The time one denoising step takes, on the clock the node's jobs read
            self._factory.clock.sleep(1.0)
            self.steps_done = step
            if on_step is not None:
                on_step(step, steps)
            if self._factory.after_step is not None:
                self._factory.after_step(step)
            if is_cancelled is not None and is_cancelled():
                raise ImageGenerationCancelled(f'Image generation was cancelled at step {step}')
        return PNG

    def disconnect(self) -> None:
        """Record the release."""
        self.disconnected = True


class Factory:
    """
    What ``IGlobal`` builds its facades with: makes :class:`FakeGenerator` values and keeps them.

    A build plays the factory's ``load`` script as the real facade reports its load: each phase takes ten
    seconds of the clock, goes to ``on_load``, then the build reads ``is_cancelled`` and stops on a cancel
    with the facade's ``ImageGenerationCancelled``.
    """

    #: Seconds of the clock each phase of a build's load takes
    PHASE_SECONDS = 10.0

    def __init__(self, reports_steps: bool = True, fail_builds: int = 0, load: Sequence[LoadProgress] = ()) -> None:
        """
        Args:
            reports_steps: The facades' ``reports_steps`` (True locally, False under a model server).
            fail_builds: How many builds raise first, as a refused model-server load does.
            load: The phases each build reports (none: the model is cached and loads at once).
        """
        self.reports_steps = reports_steps
        self.fail_builds = fail_builds
        self.load = list(load)
        self.made: List[FakeGenerator] = []
        self.builds: List[Dict[str, Any]] = []
        self.clock = FakeClock()
        self.after_step: Optional[Callable[[int], None]] = None
        self.after_phase: Optional[Callable[[LoadProgress], None]] = None
        # Set: each image first waits for the caller's abandoned one, which is this call's run
        self.abandoned_wait: Optional[Callable[[], None]] = None
        self.building: Optional[threading.Event] = None
        self.release: Optional[threading.Event] = None

    def __call__(
        self,
        model_name: str,
        device: Optional[str] = None,
        *,
        on_load: Optional[Callable[[LoadProgress], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> FakeGenerator:
        """Build one facade, playing the load script; or fail as a refused load does."""
        self.builds.append({'model': model_name, 'on_load': on_load, 'is_cancelled': is_cancelled})
        if self.building is not None:
            self.building.set()
            assert self.release is not None and self.release.wait(5)
        if self.fail_builds:
            self.fail_builds -= 1
            raise ConnectionError('the model server refused the load')
        for progress in self.load:
            self.clock.sleep(self.PHASE_SECONDS)
            if on_load is not None:
                on_load(progress)
            if self.after_phase is not None:
                self.after_phase(progress)
            if is_cancelled is not None and is_cancelled():
                raise ImageGenerationCancelled('The image model download was cancelled; its next use resumes it')
        generator = FakeGenerator(self, model_name, device)
        self.made.append(generator)
        return generator


def _schema() -> Dict[str, Any]:
    """The engine-resolved schema of the node, as the engine resolves its configuration with it."""
    schema = getServiceSchema(PROVIDER)
    assert schema is not None, f'{PROVIDER} is not registered with the engine'
    return schema


def _stored() -> ConfigView:
    """The node's stored configuration of a pipeline that sets nothing (the pipeline this node ships): every default."""
    return resolveConfig(_schema(), {})


def _settings(**params: Any) -> ConfigView:
    """One call's settings: the stored configuration overlaid with the call's params, as ``IInstanceBase.settings`` does."""
    return _stored().overlay(params or None)


@pytest.fixture
def factory(monkeypatch) -> Factory:
    """The facade builder IGlobal uses, faked for the test."""
    built = Factory()
    monkeypatch.setattr(global_module, 'ImageGenerator', built)
    return built


def _global() -> IGlobal:
    """The node's IGlobal, begun (built with ``__new__``: no engine)."""
    glb = IGlobal.__new__(IGlobal)
    glb.beginGlobal()
    return glb


def _node(
    glb: IGlobal, factory: Factory, *, lanes=('answers', 'image'), cancelled: Any = False, **params: Any
) -> IInstance:
    """One binding of the node on the stand-ins and the factory's clock, with the caller's params."""
    return fake_node(
        IInstance, lanes=lanes, cancelled=cancelled, clock=factory.clock, settings=_settings(**params), IGlobal=glb
    )


def _begin_description(node: IInstance) -> Dict[str, Any]:
    """The JSON the image lane's BEGIN carried."""
    action, _, payload = node.instance.lane['image'][0]
    assert action == AVI_ACTION.BEGIN
    return json.loads(payload.decode('utf-8'))


def _tool(node: IInstance, args: Any) -> Dict[str, Any]:
    """Call the node's tool as an agent's host does (``tool.invoke``), and return its output."""
    param = {'op': 'tool.invoke', 'tool_name': 'generate_media', 'input': args}
    node.invoke(param)
    return param['output']


def _descriptor(node: IInstance) -> Dict[str, Any]:
    """The node's one tool descriptor, as ``tool.query`` lists it."""
    param = {'op': 'tool.query', 'tools': []}
    with pytest.raises(APERR) as error:
        node.invoke(param)
    assert error.value.ec == Ec.PreventDefault
    [descriptor] = param['tools']
    return descriptor


# ---------------------------------------------------------------------------
# The image, routed
# ---------------------------------------------------------------------------


def test_the_image_is_an_item_with_path_and_link_and_goes_down_the_lane_from_one_read(factory):
    node = _node(_global(), factory)

    node.writeQuestions(question('a red fox in the snow'))

    [answer] = node.instance.answers
    assert answer.error is None
    [item] = answer.items()
    assert item.type == 'image' and item.value.mimeType == 'image/png'
    assert item.value.path.startswith('.tmp/') and item.value.path.endswith('.png')
    assert item.value.url and item.value.urlExpires and item.value.data is None
    tmp = node.files.tmp
    assert tmp.files == {item.value.path[len('.tmp/') :]: PNG} and len(tmp.opened) == 1
    assert node.instance.lane_bytes('image') == PNG
    assert node.instance.lane_actions('image')[0] == AVI_ACTION.BEGIN
    assert node.instance.lane_actions('image')[-1] == AVI_ACTION.END
    description = _begin_description(node)
    assert description['model'] == SDXL and description['width'] == 1024 and description['height'] == 1024
    assert description['path'] == item.value.path
    [generator] = factory.made
    assert len(generator.calls) == 1 and generator.calls[0]['prompt'] == 'a red fox in the snow'


def test_with_only_the_image_lane_listening_nothing_is_stored_and_no_answer_is_written(factory):
    node = _node(_global(), factory, lanes=('image',))

    node.writeQuestions(question())

    assert node.instance.answers == []
    assert node.files.tmp.opened == []
    assert node.instance.lane_bytes('image') == PNG
    assert 'path' not in _begin_description(node)


def test_inline_returns_the_png_as_data_and_stores_nothing(factory):
    node = _node(_global(), factory, lanes=('answers',))

    node.writeQuestions(question(media_return='inline'))

    [item] = node.instance.answers[0].items()
    assert item.value.data == base64.b64encode(PNG).decode('ascii')
    assert item.value.path is None and item.value.url is None
    assert node.files.tmp.opened == []


def test_the_settings_reach_the_facade_as_its_keywords(factory):
    # A whole number off the wire as a float, as a JSON client may send it
    node = _node(
        _global(),
        factory,
        width=1344,
        height=768.0,
        steps=12,
        guidance_scale=7.5,
        negative_prompt='  text, blur ',
        seed=7,
    )

    node.writeQuestions(question('a lighthouse'))

    call = factory.made[0].calls[0]
    assert type(call['height']) is int
    assert {k: call[k] for k in ('width', 'height', 'steps', 'guidance_scale', 'negative_prompt', 'seed')} == {
        'width': 1344,
        'height': 768,
        'steps': 12,
        'guidance_scale': 7.5,
        'negative_prompt': 'text, blur',
        'seed': 7,
    }
    assert factory.made[0].device is None


def test_an_empty_negative_prompt_is_none_and_a_negative_seed_is_a_fresh_one(factory):
    node = _node(_global(), factory, negative_prompt='   ', seed=-1)

    node.writeQuestions(question())

    call = factory.made[0].calls[0]
    assert call['negative_prompt'] is None and call['seed'] is None


# ---------------------------------------------------------------------------
# Status and cancel
# ---------------------------------------------------------------------------


def test_progress_events_come_step_by_step(factory):
    # One step a second on the test's clock, one event a second at most
    node = _node(_global(), factory, steps=5)
    node.MEDIA_STATUS_INTERVAL = 1.0

    node.writeQuestions(question())

    events = [data for kind, data in node.instance.events if kind == STATUS_EVENT]
    stepped = [e for e in events if e['status'] == 'generating' and 'step' in e]
    # The steps in order, each event at most a second after the last; the status worker may say one twice
    assert [e['step'] for e in stepped] == sorted(e['step'] for e in stepped)
    assert len({e['step'] for e in stepped}) >= 4
    assert all(e['total'] == 5 and f'step {e["step"]} of 5' in e['message'] for e in stepped)
    assert all(e['model'] == SDXL and e['kind'] == 'image' for e in events)
    assert events[-1]['status'] == 'done'
    assert factory.made[0].calls[0]['on_step'] is not None


def test_under_a_model_server_no_step_callback_is_passed(monkeypatch):
    built = Factory(reports_steps=False)
    monkeypatch.setattr(global_module, 'ImageGenerator', built)
    node = _node(_global(), built)

    node.writeQuestions(question())

    assert built.made[0].calls[0]['on_step'] is None
    assert node.instance.answers[0].error is None


def test_the_node_hands_the_facade_its_binding_and_says_a_wait_for_the_callers_cancelled_image(monkeypatch):
    """The facade gets the node's binding, from which it reads the caller as billing names it; its wait is said as queued."""
    built = Factory(reports_steps=False)
    monkeypatch.setattr(global_module, 'ImageGenerator', built)
    node = _node(_global(), built)
    node._caller = {'orgId': 'org-1', 'userId': 'user-1', 'teamId': 'team-1', 'correlationId': 'c-1'}
    built.abandoned_wait = lambda: None

    node.writeQuestions(question())

    # The node hands over itself, never an identity it read: the platform reads who the image is for
    assert built.made[0].calls[0]['owner'] is node
    assert _billed_caller(node) == ('org-1', 'user-1')
    waited = f'{WAITING_FOR_ABANDONED}.'
    assert _in_order(_said(node), ['Generating the image.', waited, 'Generating the image.', 'The image is ready.'])
    events = [data for kind, data in node.instance.events if kind == STATUS_EVENT]
    assert {e['status'] for e in events if e['message'] == waited} == {'queued'}
    assert node.instance.answers[0].error is None


def test_a_cancel_between_steps_ends_cancelled_with_no_file_and_no_answer(factory):
    flag = {'cancelled': False}

    def cancel_at(step: int) -> None:
        """The caller cancels while step 2 runs."""
        if step == 2:
            flag['cancelled'] = True

    factory.after_step = cancel_at
    node = _node(_global(), factory, steps=10, cancelled=lambda: flag['cancelled'])

    with pytest.raises(MediaCancelled):
        node.writeQuestions(question())

    assert factory.made[0].steps_done == 2
    tmp = node.files.tmp
    assert tmp.opened == [] and tmp.files == {} and tmp.open == {}
    assert node.instance.answers == [] and node.instance.lane['image'] == []


#: The bytes of a first use's download in the load scripts below
DOWNLOAD_BYTES = 7_100_000_000

#: A first local use: the files download (reported before the first file and after each), then load onto the GPU
FIRST_USE = (
    LoadProgress(LOAD_DOWNLOADING, done=0, total=DOWNLOAD_BYTES),
    LoadProgress(LOAD_DOWNLOADING, done=2_000_000_000, total=DOWNLOAD_BYTES),
    LoadProgress(LOAD_DOWNLOADING, done=DOWNLOAD_BYTES, total=DOWNLOAD_BYTES),
    LoadProgress(LOAD_LOADING, device='cuda:0'),
)


def _said(node: IInstance) -> List[str]:
    """The sentences the node's status events said, each change once, in order."""
    said: List[str] = []
    for kind, data in node.instance.events:
        if kind == STATUS_EVENT and (not said or said[-1] != data['message']):
            said.append(data['message'])
    return said


def _in_order(said: List[str], expected: List[str]) -> bool:
    """Whether every expected sentence was said, in this order (others may come between)."""
    remaining = iter(said)
    return all(any(sentence == line for line in remaining) for sentence in expected)


def test_a_first_use_says_the_download_with_its_bytes_then_the_load_then_the_steps(monkeypatch):
    built = Factory(load=FIRST_USE)
    monkeypatch.setattr(global_module, 'ImageGenerator', built)
    node = _node(_global(), built, steps=10)

    node.writeQuestions(question('a lion'))

    assert node.instance.answers[0].error is None
    said = _said(node)
    later = 'Later images start right away.'
    # Each status change is said at once; between them the status worker and the progress share the interval
    assert _in_order(
        said,
        [
            'Getting the image model ready.',
            f'Downloading the image model for its first use. {later}',
            'Loading the image model onto the GPU.',
            'Generating the image.',
            'Storing the image.',
            'The image is ready.',
        ],
    ), said
    assert any(line.startswith('Generating the image: step ') and line.endswith(' of 10.') for line in said), said
    # The sentences hold no time: the time so far is each event's elapsed field
    assert not any(' s)' in line for line in said)
    events = [data for kind, data in node.instance.events if kind == STATUS_EVENT]
    sized = [e for e in events if e['status'] == 'downloading' and 'bytesTotal' in e]
    assert sized and all(e['bytesTotal'] == DOWNLOAD_BYTES and '7.1 GB' in e['message'] for e in sized)
    assert all('bytesTotal' not in e for e in events if e['status'] in ('loading', 'generating'))


def test_each_phase_of_the_load_is_said_in_words_with_the_bytes_at_the_jobs_interval(factory):
    """The mapping alone, on a job with no status worker: every event it sends, exactly."""
    node = _node(_global(), factory)
    job = node.makeJob()
    job.model = SDXL
    later = 'Later images start right away.'

    say_load(job, LoadProgress(LOAD_DOWNLOADING, done=0, total=DOWNLOAD_BYTES))
    factory.clock.sleep(5.0)
    say_load(job, LoadProgress(LOAD_DOWNLOADING, done=2_000_000_000, total=DOWNLOAD_BYTES))
    # A file done a second later: recorded, not sent, as the interval has not passed
    factory.clock.sleep(1.0)
    say_load(job, LoadProgress(LOAD_DOWNLOADING, done=2_500_000_000, total=DOWNLOAD_BYTES))
    factory.clock.sleep(5.0)
    say_load(job, LoadProgress(LOAD_DOWNLOADING, done=DOWNLOAD_BYTES, total=DOWNLOAD_BYTES))
    say_load(job, LoadProgress(LOAD_LOADING, device='cuda:0'))
    say_load(job, LoadProgress(LOAD_LOADING, device='cpu'))
    say_load(job, LoadProgress(LOAD_REMOTE))

    events = [data for kind, data in node.instance.events if kind == STATUS_EVENT]
    assert [(e['status'], e.get('bytesDone'), e['message']) for e in events] == [
        ('downloading', None, f'Downloading the image model for its first use. {later}'),
        ('downloading', 2_000_000_000, f'Downloading the image model for its first use: 2.0 of 7.1 GB. {later}'),
        ('downloading', DOWNLOAD_BYTES, f'Downloading the image model for its first use: 7.1 of 7.1 GB. {later}'),
        ('loading', None, 'Loading the image model onto the GPU.'),
        ('loading', None, 'Loading the image model into memory.'),
        ('loading', None, 'Loading the image model on the model server.'),
    ]
    assert all(e['model'] == SDXL and e['kind'] == 'image' for e in events)


def test_the_node_passes_its_load_callback_and_its_cancel_to_the_facade(monkeypatch):
    built = Factory(load=FIRST_USE)
    monkeypatch.setattr(global_module, 'ImageGenerator', built)
    flag = {'cancelled': False}
    node = _node(_global(), built, cancelled=lambda: flag['cancelled'])

    node.writeQuestions(question())

    [build] = built.builds
    assert callable(build['on_load']) and build['is_cancelled']() is False
    flag['cancelled'] = True
    assert build['is_cancelled']() is True


def test_a_model_already_built_says_no_load(monkeypatch):
    built = Factory(load=FIRST_USE)
    monkeypatch.setattr(global_module, 'ImageGenerator', built)
    glb = _global()
    _node(glb, built).writeQuestions(question())
    second = _node(glb, built)

    second.writeQuestions(question())

    events = [data for kind, data in second.instance.events if kind == STATUS_EVENT]
    assert len(built.builds) == 1
    assert [e['status'] for e in events if e['status'] in ('loading', 'downloading')] == []
    assert _said(second)[0] == 'Generating the image.'


def test_under_a_model_server_the_load_is_said_once_with_no_progress(monkeypatch):
    built = Factory(reports_steps=False, load=(LoadProgress(LOAD_REMOTE),))
    monkeypatch.setattr(global_module, 'ImageGenerator', built)
    node = _node(_global(), built)

    node.writeQuestions(question())

    said = _said(node)
    assert _in_order(said, ['Loading the image model on the model server.', 'Generating the image.']), said
    assert not any('Downloading' in line or 'GB' in line for line in said)


def test_a_cancel_during_the_download_ends_cancelled_keeps_no_facade_and_the_next_call_resumes(monkeypatch):
    built = Factory(load=FIRST_USE)
    monkeypatch.setattr(global_module, 'ImageGenerator', built)
    flag = {'cancelled': False}

    def cancel_during_download(progress: LoadProgress) -> None:
        """The caller cancels once 2 GB of the model are in."""
        if progress.phase == LOAD_DOWNLOADING and progress.done == 2_000_000_000:
            flag['cancelled'] = True

    built.after_phase = cancel_during_download
    glb = _global()
    node = _node(glb, built, cancelled=lambda: flag['cancelled'])

    with pytest.raises(MediaCancelled):
        node.writeQuestions(question())

    assert built.made == [] and glb.built(SDXL) is None
    assert node.instance.answers == [] and node.files.tmp.opened == []
    assert not any('Loading the image model onto' in line for line in _said(node))

    built.after_phase = None
    flag['cancelled'] = False
    again = _node(glb, built)
    again.writeQuestions(question())
    assert again.instance.answers[0].error is None and len(built.builds) == 2


def test_a_call_waiting_for_another_calls_load_sees_its_own_cancel(factory):
    """While one call builds the model, a second waits for it; its cancel ends that wait, not the build."""
    factory.building, factory.release = threading.Event(), threading.Event()
    glb = _global()
    first = threading.Thread(target=glb.generator_for, args=(SDXL,), daemon=True)
    first.start()
    try:
        assert factory.building.wait(5)

        with pytest.raises(ImageGenerationCancelled):
            glb.generator_for(SDXL, is_cancelled=lambda: True)
    finally:
        factory.release.set()
        first.join(5)

    assert len(factory.builds) == 1 and glb.built(SDXL) is factory.made[0]


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------


def test_the_calls_model_is_used_and_each_model_is_built_once(factory):
    glb = _global()

    _node(glb, factory, model=SSD).writeQuestions(question())
    _node(glb, factory, model=SSD).writeQuestions(question())
    node = _node(glb, factory, model=SDXL)
    node.writeQuestions(question())

    assert [g.model_name for g in factory.made] == [SSD, SDXL]
    assert len(factory.made[0].calls) == 2
    assert _begin_description(node)['model'] == SDXL


def test_the_model_list_is_the_facades_with_its_default():
    [model] = [param for param in _schema()['params'] if param['field'] == 'model']

    assert sorted(model['enum']) == sorted(IMAGE_MODELS)
    assert _stored().model == DEFAULT_MODEL


@pytest.mark.parametrize(
    'params',
    [
        {'model': 'runwayml/stable-diffusion-v1-5'},
        {'width': 2048},
        {'height': 256},
        {'steps': 0},
        {'guidance_scale': 25.0},
        {'seed': -2},
    ],
)
def test_the_schema_refuses_a_model_not_offered_and_a_value_outside_the_facades_bounds(params):
    # The view the engine overlays a call's params on, and the check the server's admission makes
    with pytest.raises(ConfigError):
        _settings(**params)


@pytest.mark.parametrize(
    'settings, words',
    [
        ({'width': 1001}, 'multiple of 8'),
        ({'width': 1536, 'height': 1024}, 'at most'),
    ],
)
def test_a_size_the_schema_cannot_express_is_refused_by_the_node_before_any_load(factory, settings, words):
    node = _node(_global(), factory, **settings)

    node.writeQuestions(question())

    error = node.instance.answers[0].error
    assert error.code == 'invalid_request' and words in error.message
    assert factory.made == []


def test_a_description_over_the_facades_limit_is_refused(factory):
    node = _node(_global(), factory)

    node.writeQuestions(question('x' * 4001))

    error = node.instance.answers[0].error
    assert error.code == 'invalid_request' and '4000' in error.message
    assert factory.made == []


# ---------------------------------------------------------------------------
# The facades' lifetime
# ---------------------------------------------------------------------------


def test_a_failed_build_is_not_kept_and_the_next_call_builds_again(monkeypatch):
    built = Factory(fail_builds=1)
    monkeypatch.setattr(global_module, 'ImageGenerator', built)
    glb = _global()

    first = _node(glb, built)
    first.writeQuestions(question())
    second = _node(glb, built)
    second.writeQuestions(question())

    assert first.instance.answers[0].error.code == 'provider_error'
    assert second.instance.answers[0].error is None and len(built.made) == 1


def test_end_global_disconnects_every_facade(factory):
    glb = _global()
    _node(glb, factory, model=SDXL).writeQuestions(question())
    _node(glb, factory, model=SSD).writeQuestions(question())

    glb.endGlobal()

    assert [g.disconnected for g in factory.made] == [True, True]


# ---------------------------------------------------------------------------
# The generate_media tool
# ---------------------------------------------------------------------------


def test_the_tool_takes_a_description_and_the_settings_an_llm_may_set_and_declares_a_media_output(factory):
    descriptor = _descriptor(_node(_global(), factory))

    assert descriptor['name'] == 'generate_media' and descriptor['description'].startswith('Generate an image')
    schema = descriptor['inputSchema']
    assert schema['required'] == ['description'] and schema['additionalProperties'] is False
    assert set(schema['properties']) == {'description'} | TOOL_SETTINGS
    assert schema['properties']['width']['minimum'] == 512 and schema['properties']['width']['maximum'] == 1536
    # The output schema names a media value, which is what makes the agent ask its model for the list
    value = descriptor['outputSchema']['properties']['answer']['items']['properties']['value']
    assert {'mimeType', 'path'} <= set(value['properties'])


def test_the_tool_returns_the_image_stored_and_given_by_path_never_as_bytes(factory):
    node = _node(_global(), factory, lanes=('answers',))

    output = _tool(node, {'description': 'a red fox in the snow', 'width': 768, 'height': 768})

    [item] = output['answer']
    assert item['type'] == 'image'
    value = item['value']
    assert value['mimeType'] == 'image/png' and value['path'].startswith('.tmp/') and 'data' not in value
    assert value['url'] and value['urlExpires']
    assert node.files.tmp.files == {value['path'][len('.tmp/') :]: PNG}
    call = factory.made[0].calls[0]
    assert call['prompt'] == 'a red fox in the snow' and (call['width'], call['height']) == (768, 768)
    # The tool's own call answers the agent: nothing is written down the answers lane
    assert node.instance.answers == []


def test_the_tool_feeds_the_image_lane_when_a_node_listens_there(factory):
    node = _node(_global(), factory, lanes=('answers', 'image'))

    output = _tool(node, {'description': 'a lighthouse'})

    assert node.instance.lane_bytes('image') == PNG
    assert _begin_description(node)['path'] == output['answer'][0]['value']['path']


def test_the_tool_sends_status_events_and_stops_on_a_cancel(factory):
    flag = {'cancelled': False}

    def cancel_at(step: int) -> None:
        """The caller cancels the agent's request while step 3 runs."""
        if step == 3:
            flag['cancelled'] = True

    factory.after_step = cancel_at
    node = _node(_global(), factory, cancelled=lambda: flag['cancelled'])
    node.MEDIA_STATUS_INTERVAL = 1.0

    with pytest.raises(MediaCancelled):
        _tool(node, {'description': 'a lighthouse', 'steps': 10})

    assert factory.made[0].steps_done == 3
    events = [data for kind, data in node.instance.events if kind == STATUS_EVENT]
    assert events and all(e['kind'] == 'image' and e['model'] == SDXL for e in events)
    assert {e['step'] for e in events if 'step' in e} <= {1, 2, 3} and any('step' in e for e in events)
    assert node.files.tmp.files == {} and node.files.tmp.open == {}


@pytest.mark.parametrize(
    'args, words',
    [
        ({'description': 'a fox', 'model': SSD}, 'does not take model'),
        ({'width': 768}, 'needs "description"'),
        ('not an object', 'takes a JSON object'),
    ],
)
def test_the_tool_refuses_what_an_llm_may_not_set_before_any_load(factory, args, words):
    node = _node(_global(), factory)

    with pytest.raises(ValueError, match=words):
        _tool(node, args)

    assert factory.made == []


def test_the_tool_refuses_a_value_outside_its_settings_bounds(factory):
    node = _node(_global(), factory)

    # The caller's to fix, in the settings view's own words
    with pytest.raises(ValueError, match='width'):
        _tool(node, {'description': 'a fox', 'width': 4096})

    assert factory.made == []


def test_a_refusal_of_the_node_reaches_the_agent_as_the_tools_error(factory):
    node = _node(_global(), factory)

    with pytest.raises(ValueError, match='multiple of 8'):
        _tool(node, {'description': 'a fox', 'width': 1001})

    assert factory.made == []


# ---------------------------------------------------------------------------
# The node as a real tool of an agent
# ---------------------------------------------------------------------------

#: The node's id in the agent's pipeline: the host names its tools ``<node id>.<tool>``
NODE_ID = 'image_generate_local_1'

#: The LlamaIndex driver's adapter, which reads its model's ReAct text with LlamaIndex's own parser
_LLAMAINDEX = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'agent_llamaindex' / 'llamaindex.py'


class NodeTools:
    """
    The agent host's tools channel with this one node bound to it, reached through its tool protocol.

    Discovery is the node's ``tool.query`` and a call its ``tool.invoke``, with the tool named
    ``<node id>.<tool>`` as the host names it. Each call's output is kept.
    """

    def __init__(self, node: IInstance) -> None:
        """Discover the node's tools."""
        self.node = node
        self.outputs: List[Dict[str, Any]] = []
        param = {'op': 'tool.query', 'tools': []}
        with pytest.raises(APERR):
            node.invoke(param)
        self.list = [{**descriptor, 'name': f'{NODE_ID}.{descriptor["name"]}'} for descriptor in param['tools']]

    def get(self, tool_name: str) -> Dict[str, Any]:
        """The descriptor of a tool, as the host's catalog lookup returns it."""
        for descriptor in self.list:
            if descriptor['name'] == tool_name:
                return descriptor
        raise ValueError(f'Tool {tool_name} not found')

    def invoke(self, tool_name: str, args: Dict[str, Any]) -> Any:
        """Call the node's tool by its own name."""
        param = {'op': 'tool.invoke', 'tool_name': tool_name[len(NODE_ID) + 1 :], 'input': args}
        self.node.invoke(param)
        self.outputs.append(param['output'])
        return param['output']


@pytest.fixture
def llamaindex():
    """The LlamaIndex adapter, loaded by file path (the node package's __init__ needs the engine glue)."""
    pytest.importorskip('llama_index.core', reason='llama-index-core is not installed')
    pytest.importorskip('ai.common.agent', reason='needs the engine Python: ./builder nodes:test')
    import importlib.util

    spec = importlib.util.spec_from_file_location('_image_generate_local_llamaindex', _LLAMAINDEX)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_image_the_tool_made_is_in_the_agents_answer_where_the_model_listed_it(factory, llamaindex):
    from .._agent_answer_kit import Invoker, Run

    node = _node(_global(), factory, lanes=())
    tools = NodeTools(node)
    [tool] = [descriptor['name'] for descriptor in tools.list]
    prompts: List[Any] = []

    def model(context: Any, prompt: Any, *args: Any, **kwargs: Any) -> str:
        """The agent's model: it calls the tool once, then lists the image it returned between two texts."""
        prompts.append(prompt)
        if not tools.outputs:
            call = json.dumps({'description': 'a tiger in the snow', 'width': 768, 'height': 768})
            return f'Thought: I need to draw it.\nAction: {tool}\nAction Input: {call}'
        path = tools.outputs[0]['answer'][0]['value']['path']
        listed = [
            {'type': 'text', 'text': 'Here is the tiger.'},
            {'type': 'image', 'path': path},
            {'type': 'text', 'text': 'It is orange.'},
        ]
        return f'Thought: I can answer without using any more tools.\nAnswer: {json.dumps(listed)}'

    driver = llamaindex.LlamaIndexDriver.__new__(llamaindex.LlamaIndexDriver)
    driver.call_llm = model
    invoker = Invoker(tools=tools)
    question_ = question('Draw a tiger and tell me about it.')

    run = Run(driver.run_agent(invoker, question_), prompts, invoker)

    assert run.answer.error is None
    assert run.types == ['text', 'image', 'text']
    [made] = tools.outputs
    stored = made['answer'][0]['value']
    image = run.answer.items()[1].value
    assert image.path == stored['path'] and image.mimeType == 'image/png'
    # The agent's link is minted for the listed file, under the caller's .tmp
    assert image.url == f'https://files.test/{stored["path"][len(".tmp/") :]}?ttl=3600'
    # The file the answer names is the one the node stored, once; the tool's own settings reached the facade
    assert node.files.tmp.files == {stored['path'][len('.tmp/') :]: PNG}
    call = factory.made[0].calls[0]
    assert call['prompt'] == 'a tiger in the snow' and (call['width'], call['height']) == (768, 768)
    # The tool's output schema made it a media tool: the agent asked its model for the list
    assert any('JSON array of items' in str(prompt) for prompt in prompts)


# ---------------------------------------------------------------------------
# No GPU library in the node
# ---------------------------------------------------------------------------

#: Run in a fresh engine interpreter started as a hosted engine: install the GPU import guard as the
#: engine does, import the node's modules, and report what came with them
_PROBE = (
    'import json, sys\n'
    'from ai.common.models.gpu_guard import install_gpu_guard, is_installed\n'
    'install_gpu_guard()\n'
    'error = None\n'
    'try:\n'
    '    import nodes.image_generate_local.IGlobal\n'
    '    import nodes.image_generate_local.IInstance\n'
    'except Exception as e:\n'
    "    error = f'{type(e).__name__}: {e}'\n"
    'print()\n'
    "print(json.dumps({'guard': is_installed(), 'error': error,"
    " 'loaded': sorted(m for m in ('torch', 'diffusers') if m in sys.modules)}))\n"
)


def test_the_node_imports_no_torch_on_a_hosted_engine():
    run = subprocess.run(
        [sys.executable, '-c', _PROBE, '--modelserver=127.0.0.1:5590'],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=600,
        cwd=str(_ENGINE_DIR),
        check=False,
    )
    assert run.returncode == 0, run.stdout[-1500:] + '\n' + run.stderr[-1500:]
    # The report is the probe's last line (the engine may print status lines first)
    report = json.loads(run.stdout.strip().splitlines()[-1])
    assert report['guard'] is True, 'the probe did not run as a hosted engine'
    assert report['error'] is None, report['error']
    assert report['loaded'] == []
