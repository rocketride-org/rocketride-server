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
The process-wide registry of local model weights (``ai.common.models.shared``, R27).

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
