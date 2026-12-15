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
The process-wide registry of local model weights (``ai.common.models.shared``).

Stand-in loaders count their loads, so the tests show one copy per model,
device and options; the user count and the idle hold; one load at a time in
the process; a model already loaded never waiting for another's load; a
failed load keeping nothing; and no local load under a model server, where
nothing of a tensor runtime is imported either.
"""

import gc
import subprocess
import sys
import threading
import time

import pytest

from ai.common.models import shared
from ai.common.models.base import BaseLoader

#: Run in a fresh interpreter with --modelserver: a facade proxies, the registry holds nothing, no tensor runtime loads
_MODEL_SERVER_PROBE = '\n'.join(
    [
        'import sys',
        "sys.argv = ['node.py', '--modelserver=localhost:5590']",
        'from ai.common.models import shared',
        'from ai.common.models.vision import detection',
        'class Client:',
        '    def __init__(self, address):',
        '        self.metadata = {}',
        '    def load_model(self, **kwargs):',
        '        pass',
        'detection.ModelClient = Client',
        'detector = detection.Detector()',
        "heavy = sorted(n for n in ('torch', 'tensorflow', 'onnxruntime', 'cupy') if n in sys.modules)",
        'clean = not heavy and shared.loaded_models() == {} and detector.lock is shared.NO_LOCK',
        "print('OK' if clean else 'BAD ' + repr(heavy))",
    ]
)


def _loader(delay: float = 0.0, fail: bool = False, gate: threading.Event = None):
    """A stand-in loader class recording each load: its arguments, and how many ran at once."""

    class Loader(BaseLoader):
        LOADER_TYPE = 'stand_in'
        loads: list = []
        state = {'active': 0, 'peak': 0}
        guard = threading.Lock()

        @staticmethod
        def load(model_name=None, device=None, **kwargs):
            with Loader.guard:
                Loader.state['active'] += 1
                Loader.state['peak'] = max(Loader.state['peak'], Loader.state['active'])
            try:
                if gate is not None:
                    gate.wait(10)
                time.sleep(delay)
                Loader.loads.append((model_name, device, kwargs))
                if fail:
                    raise RuntimeError('the weights would not load')
                return object(), {'model': model_name, 'device': device}, 0
            finally:
                with Loader.guard:
                    Loader.state['active'] -= 1

    return Loader


def test_two_users_of_one_model_share_one_copy_and_one_lock():
    Loader = _loader()
    a = shared.acquire(Loader, 'm', device='cpu', revision='1')
    b = shared.acquire(Loader, 'm', device='cpu', revision='1')

    assert len(Loader.loads) == 1
    assert a.model is b.model and a.metadata is b.metadata and a.lock is b.lock
    assert list(shared.loaded_models().values()) == [2]


def test_another_device_or_option_is_another_copy():
    Loader = _loader()
    a = shared.acquire(Loader, 'm', device='cpu', revision='1')
    b = shared.acquire(Loader, 'm', device='cuda:0', revision='1')
    c = shared.acquire(Loader, 'm', device='cpu', revision='2')

    assert len(Loader.loads) == 3
    assert len({id(a.model), id(b.model), id(c.model)}) == 3
    assert len({id(a.lock), id(b.lock), id(c.lock)}) == 3


def test_the_loader_is_called_as_the_facade_calls_it():
    """A positional name or model_name=, the device and every option reach the loader unchanged."""
    Loader = _loader()
    shared.acquire(Loader, 'm', device='cpu', revision='1')
    shared.acquire(Loader, model_name='n', device=None, task='ner')
    assert Loader.loads == [('m', 'cpu', {'revision': '1'}), ('n', None, {'task': 'ner'})]


def test_a_load_reports_its_status_until_it_ends(monkeypatch):
    """A long first load (the weights download) keeps reporting, so the run shows it and the start wait goes on."""
    import rocketlib

    from ai.common.models import base

    statuses = []
    reported = threading.Event()

    def _status(text):
        statuses.append(text)
        if len([s for s in statuses if s.startswith('Loading model org/big-model (')]) >= 2:
            reported.set()

    monkeypatch.setattr(rocketlib, 'monitorStatus', _status, raising=False)
    monkeypatch.setattr(base, 'CONST_LOAD_STATUS_SECONDS', 0.02)
    # The load ends only once it has reported twice while it lasts
    shared.acquire(_loader(gate=reported), 'org/big-model')

    assert reported.is_set()
    assert statuses[0] == 'Loading model org/big-model' and statuses[-1] == ''
    assert len([s for s in statuses[1:-1] if s.startswith('Loading model org/big-model (')]) >= 2


def test_a_load_stops_reporting_after_the_ceiling(monkeypatch):
    """A load that never ends stops reporting, so the engine's start wait still ends the start."""
    import rocketlib

    from ai.common.models import base

    statuses = []
    monkeypatch.setattr(rocketlib, 'monitorStatus', statuses.append, raising=False)
    monkeypatch.setattr(base, 'CONST_LOAD_STATUS_SECONDS', 0.01)
    monkeypatch.setattr(base, 'CONST_LOAD_STATUS_MAX_SECONDS', 0.05)
    with base.load_status('org/stuck-model'):
        time.sleep(0.4)

    assert len([s for s in statuses if s.startswith('Loading model org/stuck-model (')]) <= 5


def test_a_load_waiting_for_another_does_not_report_until_it_starts(monkeypatch):
    """A load queued behind another model's load leaves that load's status alone until its own turn."""
    import rocketlib

    statuses = []
    monkeypatch.setattr(rocketlib, 'monitorStatus', statuses.append, raising=False)
    Loader = _loader()

    # The test holds the process's load lock, as another model's load would
    with shared._load_lock:
        waiting = threading.Thread(target=shared.acquire, args=(Loader, 'org/queued-model'))
        waiting.start()
        deadline = time.monotonic() + 5
        while not any(slot.lock.locked() for slot in shared._slots.values()) and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.05)
        assert statuses == []
    waiting.join(10)

    assert statuses[0] == 'Loading model org/queued-model' and statuses[-1] == ''


def test_a_load_that_ends_keeps_the_status_of_one_still_under_way(monkeypatch):
    """Two overlapping loads: the first to end shows the other again; the last to end clears the status."""
    import rocketlib

    from ai.common.models import base

    statuses = []
    monkeypatch.setattr(rocketlib, 'monitorStatus', statuses.append, raising=False)
    first = base.load_status('org/first-model')
    first.__enter__()
    with base.load_status('org/second-model'):
        first.__exit__(None, None, None)
        assert statuses[-1] == 'Loading model org/second-model'
    assert statuses[-1] == '' and base._active_loads == []


def test_the_last_load_to_end_clears_the_status_when_the_ends_overlap(monkeypatch):
    """The first load's end shows the second; the second ends meanwhile; the status is still cleared last."""
    import rocketlib

    from ai.common.models import base

    statuses = []
    locked = []

    def status(text):
        # Each report goes out under the lock, so the two ends cannot publish out of order
        locked.append(base._active_loads_lock.locked())
        statuses.append(text)

    monkeypatch.setattr(rocketlib, 'monitorStatus', status, raising=False)
    first = base.load_status('org/first-model')
    first.__enter__()
    second = base.load_status('org/second-model')
    second.__enter__()
    ender = threading.Thread(target=first.__exit__, args=(None, None, None), name='first-end')
    ender.start()
    while 'org/first-model' in base._active_loads:
        time.sleep(0.001)
    second.__exit__(None, None, None)
    ender.join()
    assert locked == [True] * len(statuses)
    assert statuses[-1] == '' and base._active_loads == []


@pytest.mark.full
def test_the_last_release_drops_the_copy_after_the_idle_hold(monkeypatch):
    monkeypatch.setattr(shared, 'CONST_MODEL_IDLE_SECONDS', 0.05)
    Loader = _loader()
    a = shared.acquire(Loader, 'm')
    b = shared.acquire(Loader, 'm')
    a.release()
    assert list(shared.loaded_models().values()) == [1]
    b.release()

    # Held, unused, for the idle period; then dropped
    assert list(shared.loaded_models().values()) == [0]
    deadline = time.monotonic() + 5
    while shared.loaded_models() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert shared.loaded_models() == {}


def test_a_model_taken_up_again_during_its_idle_hold_is_not_loaded_again(monkeypatch):
    monkeypatch.setattr(shared, 'CONST_MODEL_IDLE_SECONDS', 30.0)
    Loader = _loader()
    first = shared.acquire(Loader, 'm')
    model = first.model
    first.release()

    again = shared.acquire(Loader, 'm')
    assert len(Loader.loads) == 1 and again.model is model
    assert list(shared.loaded_models().values()) == [1]
    again.release()


def test_a_failed_load_keeps_nothing_and_the_next_acquire_loads_again():
    with pytest.raises(RuntimeError, match='would not load'):
        shared.acquire(_loader(fail=True), 'm')
    assert shared.loaded_models() == {} and shared._slots == {}

    Loader = _loader()
    shared.acquire(Loader, 'm')
    assert len(Loader.loads) == 1


def test_concurrent_users_of_one_model_load_it_once():
    Loader = _loader(delay=0.1)
    barrier = threading.Barrier(4, timeout=10)
    got = []

    def use():
        barrier.wait()
        got.append(shared.acquire(Loader, 'm'))

    threads = [threading.Thread(target=use) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    assert len(Loader.loads) == 1
    assert len({id(s.model) for s in got}) == 1
    assert list(shared.loaded_models().values()) == [4]


def test_two_models_never_load_at_once():
    """HuggingFace's from_pretrained keeps unguarded module-level state: loads run one at a time in the process."""
    Loader = _loader(delay=0.1)
    barrier = threading.Barrier(3, timeout=10)

    def use(name):
        barrier.wait()
        shared.acquire(Loader, name)

    threads = [threading.Thread(target=use, args=(name,)) for name in ('a', 'b', 'c')]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    assert len(Loader.loads) == 3
    assert Loader.state['peak'] == 1


@pytest.mark.full
def test_a_model_already_loaded_never_waits_for_another_models_load():
    gate = threading.Event()
    Slow = _loader(gate=gate)
    Ready = _loader()
    shared.acquire(Ready, 'loaded')

    # Another model's load holds the process's load lock until the gate opens
    loading = threading.Thread(target=shared.acquire, args=(Slow, 'slow'))
    loading.start()
    deadline = time.monotonic() + 5
    while Slow.state['active'] == 0 and time.monotonic() < deadline:
        time.sleep(0.01)

    started = time.monotonic()
    again = shared.acquire(Ready, 'loaded')
    took = time.monotonic() - started
    gate.set()
    loading.join(10)

    assert Slow.state['peak'] == 1 and took < 1.0 and again.model is not None


def test_a_facade_collected_releases_its_use():
    class Facade:
        pass

    Loader = _loader()
    facade = Facade()
    shared.acquire(Loader, 'm', owner=facade)
    assert list(shared.loaded_models().values()) == [1]

    del facade
    gc.collect()
    assert shared.loaded_models() == {}  # no idle hold in these tests: dropped with its last user


def test_releasing_twice_is_harmless():
    Loader = _loader()
    a = shared.acquire(Loader, 'm')
    b = shared.acquire(Loader, 'm')
    a.release()
    a.release()
    assert list(shared.loaded_models().values()) == [1]
    b.release()


def test_a_released_handle_lets_go_of_the_weights():
    """A facade that moved on (GLiNER.to) does not keep the copy it released alive, through its handle or a finalizer."""

    class Facade:
        pass

    Loader = _loader()
    facade = Facade()
    old = shared.acquire(Loader, 'm', device='cpu', owner=facade)
    old.release()
    assert old.model is None and old.metadata == {} and old._finalizer is None
    assert shared.loaded_models() == {}  # no idle hold in these tests


def test_a_stale_idle_timer_never_drops_a_newer_hold(monkeypatch):
    """The timer of an earlier hold, firing late, leaves the slot to the hold that replaced it."""
    monkeypatch.setattr(shared, 'CONST_MODEL_IDLE_SECONDS', 60.0)
    Loader = _loader()
    shared.acquire(Loader, 'm').release()
    ((key, slot),) = shared._slots.items()
    first = slot.hold
    shared.acquire(Loader, 'm').release()
    assert slot.hold == first + 1

    shared._expire(key, slot, first)
    assert key in shared._slots
    shared._expire(key, slot, slot.hold)
    assert key not in shared._slots
    assert len(Loader.loads) == 1


def test_device_zero_is_a_device_of_its_own():
    """``device=0`` (a CUDA index) is not "no device": it gets a copy of its own."""
    Loader = _loader()
    shared.acquire(Loader, 'm', device=None)
    shared.acquire(Loader, 'm', device=0)
    assert [device for _name, device, _options in Loader.loads] == [None, 0]


def test_device_aliases_key_as_one_device():
    """CodeRabbit on #3610: 'cuda', 'cuda:0' and 0 are one place; -1 and 'cpu' another; None stays the loader's own."""
    Loader = _loader()
    for device in ('cuda', 'cuda:0', 0, ' CUDA:0 ', -1, 'cpu', None):
        shared.acquire(Loader, 'm', device=device)
    assert [device for _name, device, _options in Loader.loads] == ['cuda', -1, None]
    assert sorted(key[2] for key in shared.loaded_models()) == ['', 'cpu', 'cuda:0']


@pytest.mark.full
def test_a_wait_for_the_shared_lock_is_reported_as_queue_wait(monkeypatch):
    """CodeRabbit on #3610: a pipeline call that waited for the copy reports the wait, not as compute."""
    from ai.common.models.transformers import transformers as mod

    loader = mod.TransformersLoader
    monkeypatch.setattr(loader, 'load', staticmethod(lambda **kw: (object(), {'device': 'cpu'}, None)))
    monkeypatch.setattr(
        loader,
        'preprocess',
        staticmethod(lambda model, inputs, metadata=None: {'inputs': inputs, 'batch_size': len(inputs)}),
    )
    monkeypatch.setattr(loader, 'inference', staticmethod(lambda model, pre, metadata=None: [[]] * len(pre['inputs'])))
    monkeypatch.setattr(
        loader,
        'postprocess',
        staticmethod(lambda model, raw, batch_size, fields, **kw: [{} for _ in range(batch_size)]),
    )
    reported = []
    # The wrapper's own reference to the engine's metrics
    monkeypatch.setattr(
        mod,
        '_metrics',
        type(
            'Recorder',
            (),
            {'_add_engine_time': lambda self, times: reported.append(times), '_count_engine': lambda self, *a: None},
        )(),
    )
    local = mod.PipelineLocal('ner', 'stand-in/ner', [], None)

    # Another control holds the copy for 0.2 s while this call waits for it
    local.lock.acquire()
    timer = threading.Timer(0.2, local.lock.release)
    timer.start()
    local(['text'])
    timer.join()

    assert reported[-1]['gpu_queue_wait'] >= 150 and reported[-1]['gpu_compute'] < 150


def _ocr_facade(monkeypatch, name):
    """An OCR facade in local mode over a stand-in loader whose inference records whether the facade's lock is held."""
    import importlib

    mod = importlib.import_module(f'ai.common.models.ocr.{name}')
    cls = getattr(mod, {'doctr': 'DocTR', 'easyocr': 'EasyOCR', 'surya': 'Surya', 'trocr': 'TrOCR'}[name])
    loader = getattr(mod, f'{cls.__name__}Loader')
    held = []
    monkeypatch.setattr(mod, 'get_model_server_address', lambda: None)
    monkeypatch.setattr(loader, 'load', staticmethod(lambda **kw: ({'device': 'cpu'}, {}, None)))
    monkeypatch.setattr(loader, 'preprocess', staticmethod(lambda model, images, metadata=None: {'images': images}))

    def inference(model, pre, metadata=None):
        held.append(facade.lock.locked())
        return [{'text': 'x', 'boxes': []} for _ in pre['images']]

    monkeypatch.setattr(loader, 'inference', staticmethod(inference))
    facade = cls()
    return facade, held


@pytest.mark.parametrize('name', ['doctr', 'easyocr', 'surya', 'trocr'])
def test_an_ocr_facade_holds_the_shared_lock_for_the_forward_pass(monkeypatch, name):
    """CodeRabbit on #3610: the OCR node takes no lock, so the facade serializes the shared copy's forward pass."""
    facade, held = _ocr_facade(monkeypatch, name)
    facade.read(b'png')
    assert held == [True] and not facade.lock.locked()


def test_a_transformers_pipeline_holds_the_shared_lock_for_the_forward_pass(monkeypatch):
    """CodeRabbit on #3610: the ner node takes no lock, so the pipeline serializes the shared copy's forward pass."""
    from ai.common.models.transformers import transformers as mod

    held = []
    loader = mod.TransformersLoader
    monkeypatch.setattr(loader, 'load', staticmethod(lambda **kw: (object(), {'device': 'cpu'}, None)))
    monkeypatch.setattr(
        loader,
        'preprocess',
        staticmethod(lambda model, inputs, metadata=None: {'inputs': inputs, 'batch_size': len(inputs)}),
    )
    monkeypatch.setattr(
        loader,
        'inference',
        staticmethod(lambda model, pre, metadata=None: held.append(local.lock.locked()) or [[]] * len(pre['inputs'])),
    )
    monkeypatch.setattr(
        loader,
        'postprocess',
        staticmethod(lambda model, raw, batch_size, fields, **kw: [{} for _ in range(batch_size)]),
    )
    local = mod.PipelineLocal('ner', 'stand-in/ner', [], None)
    local(['text'])
    assert held == [True] and not local.lock.locked()


def test_an_image_embedding_disconnect_releases_its_shared_copy(monkeypatch):
    """Status on #3612: ImageEmbedding.disconnect releases its CLIP copy at endGlobal, not at garbage collection."""
    from ai.common.models.vision import ImageEmbedding
    from ai.common.models.vision import vision as mod

    monkeypatch.setattr(mod, 'get_model_server_address', lambda: None)
    monkeypatch.setattr(mod.VisionLoader, 'load', staticmethod(lambda *a, **k: (object(), {}, None)))
    embedding = ImageEmbedding('openai/clip-vit-base-patch16')
    assert list(shared.loaded_models().values()) == [1]

    embedding.disconnect()
    embedding.disconnect()  # a second disconnect is harmless
    assert shared.loaded_models() == {}
    # The facade keeps no weights alive either
    assert embedding.model._bundle is None


def test_no_weights_load_under_a_model_server(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['node.py', '--modelserver=localhost:5590'])
    Loader = _loader()
    with pytest.raises(RuntimeError, match='model server is configured'):
        shared.acquire(Loader, 'm')
    assert Loader.loads == [] and shared._slots == {}


def test_under_a_model_server_a_facade_proxies_and_nothing_of_a_tensor_runtime_is_imported():
    """Status's condition on R27: with --modelserver the registry is never used and imports nothing heavy."""
    result = subprocess.run([sys.executable, '-c', _MODEL_SERVER_PROBE], capture_output=True, text=True, timeout=120)
    assert result.stdout.strip().splitlines()[-1:] == ['OK'], result.stdout + result.stderr
