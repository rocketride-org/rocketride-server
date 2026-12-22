"""
Unit tests for ai.common.models.transformers.sentence_transformers.

Focus areas:
- Per-model serialization of the GPU forward pass inside
  SentenceTransformerLoader.inference()

The tests drive the real inference() body and stub only the forward pass, so
the lock under test is the one that ships. torch is not installed in every
test environment, so ai.common.torch is replaced by a numpy-backed stand-in
that implements the handful of ops inference() uses.

Run from project root:
  PYTHONPATH=packages/ai/src python -m pytest \
    packages/ai/tests/ai/common/models/transformers/test_sentence_transformers.py -v
"""

from concurrent.futures import ThreadPoolExecutor
import contextlib
import gc
import sys
import threading
import time
import types

import numpy as np
import pytest

import ai.common.models.transformers.sentence_transformers as sentence_transformers_module

SentenceTransformerLoader = sentence_transformers_module.SentenceTransformerLoader


# -----------------------------------------------------------------------------
# Minimal torch stand-in
# -----------------------------------------------------------------------------


class _FakeTensor:
    """Numpy-backed tensor covering only the ops inference() performs."""

    def __init__(self, array):
        self.array = np.asarray(array, dtype=np.float64)

    def to(self, device):  # device movement is a no-op here
        return self

    def float(self):
        return self

    def size(self):
        return self.array.shape

    def unsqueeze(self, dim):
        return _FakeTensor(np.expand_dims(self.array, dim))

    def expand(self, shape):
        return _FakeTensor(np.broadcast_to(self.array, shape))

    def sum(self, dim=None):
        return _FakeTensor(self.array.sum(axis=dim))

    def __mul__(self, other):
        return _FakeTensor(self.array * other.array)

    def __truediv__(self, other):
        return _FakeTensor(self.array / other.array)

    def __getitem__(self, index):
        return _FakeTensor(self.array[index])


class _FakeFunctional:
    @staticmethod
    def normalize(tensor, p=2, dim=1):
        norm = np.linalg.norm(tensor.array, ord=p, axis=dim, keepdims=True)
        norm = np.where(norm == 0, 1.0, norm)
        return _FakeTensor(tensor.array / norm)


class _FakeNN:
    functional = _FakeFunctional


class _FakeTorch:
    nn = _FakeNN

    @staticmethod
    def no_grad():
        return contextlib.nullcontext()

    @staticmethod
    def sum(tensor, dim=None):
        return tensor.sum(dim=dim)

    @staticmethod
    def clamp(tensor, min=None):
        return _FakeTensor(np.clip(tensor.array, min, None))


@pytest.fixture
def fake_torch(monkeypatch):
    """Install a numpy-backed stand-in for ai.common.torch."""
    module = types.ModuleType('ai.common.torch')
    module.torch = _FakeTorch
    monkeypatch.setitem(sys.modules, 'ai.common.torch', module)
    return module


# -----------------------------------------------------------------------------
# Test doubles for the model bundle
# -----------------------------------------------------------------------------


class _ForwardRecorder:
    """Stands in for the transformer forward pass and records overlap."""

    def __init__(self, hidden_size=3, delay=0.02, meet=None):
        """Create the recorder.

        Args:
            hidden_size (int): Width of the fake hidden state.
            delay (float): Seconds each forward pass stays in flight.
            meet (threading.Barrier | None): When set, every forward pass waits
                on it, so passes that can overlap are guaranteed to meet.
        """
        self.hidden_size = hidden_size
        self.delay = delay
        self.meet = meet
        self.active = 0
        self.max_active = 0
        self.calls = 0
        self._state_lock = threading.Lock()

    def __call__(self, **inputs):
        with self._state_lock:
            self.active += 1
            self.calls += 1
            self.max_active = max(self.max_active, self.active)

        # Hold the critical section open long enough for overlap to show up.
        if self.meet is not None:
            self.meet.wait()
        time.sleep(self.delay)

        with self._state_lock:
            self.active -= 1

        batch, seq = inputs['attention_mask'].size()
        output = types.SimpleNamespace()
        output.last_hidden_state = _FakeTensor(np.ones((batch, seq, self.hidden_size)))
        return output


class _ModelBundle(list):
    """Weak-referenceable stand-in for a loaded model bundle.

    Production's ``actual_model`` is an ``nn.Module`` (weak-referenceable); a
    plain ``list`` is not, so it silently exercises ``_get_model_lock``'s
    no-eviction fallback instead of the path production actually takes.
    """


def _make_model(recorder):
    """Build a model bundle shaped like actual_model[0].auto_model."""
    module = types.SimpleNamespace(auto_model=recorder)
    return _ModelBundle([module])


def _make_preprocessed(batch=2, seq=4):
    return {
        'encoded': {
            'input_ids': _FakeTensor(np.ones((batch, seq))),
            'attention_mask': _FakeTensor(np.ones((batch, seq))),
        },
        'batch_size': batch,
    }


# -----------------------------------------------------------------------------
# SentenceTransformerLoader._get_model_lock
# -----------------------------------------------------------------------------


def test_get_model_lock_is_stable_per_model():
    """The same model maps to the same lock; different models do not share one."""
    model = _make_model(_ForwardRecorder())
    other_model = _make_model(_ForwardRecorder())

    first = SentenceTransformerLoader._get_model_lock(model)
    again = SentenceTransformerLoader._get_model_lock(model)
    other = SentenceTransformerLoader._get_model_lock(other_model)

    assert first is again
    assert first is not other


def test_get_model_lock_entry_is_dropped_when_model_is_collected():
    """A retired model's lock entry does not linger in the registry."""
    model = _make_model(_ForwardRecorder())
    model_id = id(model)

    SentenceTransformerLoader._get_model_lock(model)
    assert model_id in SentenceTransformerLoader._model_locks

    del model
    gc.collect()

    assert model_id not in SentenceTransformerLoader._model_locks


def test_get_model_lock_tolerates_models_without_weakref_support():
    """A model that cannot be weak-referenced still gets a working lock."""
    model = [types.SimpleNamespace(auto_model=_ForwardRecorder())]  # plain list: no __weakref__

    lock = SentenceTransformerLoader._get_model_lock(model)

    assert lock is SentenceTransformerLoader._get_model_lock(model)


# -----------------------------------------------------------------------------
# SentenceTransformerLoader.inference
# -----------------------------------------------------------------------------


def test_inference_serializes_forward_pass_for_shared_model(fake_torch):
    """Concurrent inference() calls on one model never overlap in the forward pass."""
    recorder = _ForwardRecorder()
    model = _make_model(recorder)
    metadata = {'device': 'cpu'}

    def run(_):
        return SentenceTransformerLoader.inference(model, _make_preprocessed(), metadata)

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(run, range(8)))

    assert recorder.calls == 8
    assert recorder.max_active == 1
    for result in results:
        assert result.array.shape == (2, 3)


def test_inference_allows_distinct_models_to_overlap(fake_torch):
    """Separate model instances hold separate locks and may run concurrently."""
    # One recorder shared by both bundles, so it observes true overlap across
    # them. Per-model recorders would each see a single call and would pass
    # even if one global lock serialized everything.
    recorder = _ForwardRecorder(delay=0, meet=threading.Barrier(2, timeout=5))
    model_a = _make_model(recorder)
    model_b = _make_model(recorder)
    metadata = {'device': 'cpu'}

    barrier = threading.Barrier(2, timeout=5)

    def run(model):
        barrier.wait()
        return SentenceTransformerLoader.inference(model, _make_preprocessed(), metadata)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(run, model_a), executor.submit(run, model_b)]
        for future in futures:
            future.result()

    # Both forward passes were in flight at once: distinct model ids do not
    # block each other.
    assert recorder.calls == 2
    assert recorder.max_active == 2


def test_inference_serializes_via_model_obj_unwrap(fake_torch):
    """Server-mode wrappers key the lock on the unwrapped model, not the wrapper."""
    recorder = _ForwardRecorder()
    shared_model = _make_model(recorder)

    def make_wrapper():
        wrapper = types.SimpleNamespace()
        wrapper.model_obj = shared_model
        wrapper.metadata = {'device': 'cpu'}
        return wrapper

    # Two distinct wrappers around one underlying model must share a lock.
    wrappers = [make_wrapper() for _ in range(4)]

    def run(wrapper):
        return SentenceTransformerLoader.inference(wrapper, _make_preprocessed(), None)

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(run, wrappers))

    assert recorder.calls == 4
    assert recorder.max_active == 1


# -----------------------------------------------------------------------------
# SentenceTransformer.encode (local path)
# -----------------------------------------------------------------------------


def test_encode_local_serializes_shared_model(monkeypatch, fake_torch):
    """encode() serializes the shared model through the loader's lock."""
    recorder = _ForwardRecorder()
    model = _local_encoder(monkeypatch, recorder)

    def run_encode(worker_idx):
        sentences = [f'search_document: worker-{worker_idx}-item-{i}' for i in range(4)]
        return model.encode(sentences, batch_size=2)

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(run_encode, range(8)))

    assert recorder.max_active == 1
    for result in results:
        assert isinstance(result, np.ndarray)
        assert result.shape == (4, recorder.hidden_size)


def _local_encoder(monkeypatch, recorder, batches=None):
    """A SentenceTransformer on the local path, backed by `recorder`."""
    shared_model = _make_model(recorder)

    def fake_load(model_name, device=None, allocate_gpu=None, exclude_gpus=None, **kwargs):
        metadata = {
            'embedding_dimension': recorder.hidden_size,
            'max_seq_length': 128,
            'device': device or 'cpu',
            'model_name': model_name,
            'loader': 'sentence_transformer',
            'estimated_memory_gb': 0.0,
        }
        return shared_model, metadata, -1

    def fake_preprocess(model, inputs, metadata=None):
        if batches is not None:
            batches.append(list(inputs))
        return _make_preprocessed(batch=len(inputs))

    def fake_postprocess(model, raw_output, batch_size, output_fields, **kwargs):
        if batches is not None:
            return [{'$embeddings': _embedding_of(text)} for text in batches[-1]]
        return [{'$embeddings': raw_output[i].array.tolist()} for i in range(batch_size)]

    monkeypatch.setattr(sentence_transformers_module, 'get_model_server_address', lambda: None)
    monkeypatch.setattr(SentenceTransformerLoader, 'load', staticmethod(fake_load))
    monkeypatch.setattr(SentenceTransformerLoader, 'preprocess', staticmethod(fake_preprocess))
    monkeypatch.setattr(SentenceTransformerLoader, 'postprocess', staticmethod(fake_postprocess))
    return sentence_transformers_module.SentenceTransformer('nomic-ai/nomic-embed-text-v1.5', device='cpu')


def _embedding_of(text):
    """An embedding that identifies the sentence it came from."""
    return [float(len(text)), float(ord(text[0])), 1.0]


def test_encode_local_sorts_by_length_and_restores_order(monkeypatch, fake_torch):
    """Batches are built shortest-first, and every row comes back on its own sentence."""
    batches = []
    model = _local_encoder(monkeypatch, _ForwardRecorder(delay=0.0), batches)
    sentences = ['w' * 40, 'x' * 5, 'y' * 120, 'z' * 20]

    result = model.encode(sentences, batch_size=2)

    assert [len(text) for batch in batches for text in batch] == [5, 20, 40, 120]
    for index, sentence in enumerate(sentences):
        assert list(result[index]) == _embedding_of(sentence), f'row {index} does not belong to its sentence'


# -----------------------------------------------------------------------------
# SentenceTransformer.disconnect
# -----------------------------------------------------------------------------


class _ModelClient:
    """Stands in for the model-server client: counts its closes, and can refuse the load."""

    built = []
    refuse = False

    def __init__(self, address):
        self.metadata = {}
        self.disconnects = 0
        _ModelClient.built.append(self)

    def load_model(self, model_name, model_type, loader_options=None):
        if self.refuse:
            raise ConnectionError('Model load failed: no sentence_transformer loader')
        self.metadata = {'embedding_dimension': 4, 'max_seq_length': 128}

    def disconnect(self):
        self.disconnects += 1


@pytest.fixture
def model_server(monkeypatch):
    """Route the facade to a stand-in model server; returns the client class."""
    monkeypatch.setattr(sentence_transformers_module, 'get_model_server_address', lambda: 'ms:5590')
    monkeypatch.setattr(sentence_transformers_module, 'ModelClient', _ModelClient)
    monkeypatch.setattr(_ModelClient, 'built', [])
    monkeypatch.setattr(_ModelClient, 'refuse', False)
    return _ModelClient


def test_disconnect_closes_the_model_server_connection_once(model_server):
    """disconnect() closes the connection; a second call finds nothing to close."""
    model = sentence_transformers_module.SentenceTransformer('nomic-ai/nomic-embed-text-v1.5')
    [client] = model_server.built
    assert client.disconnects == 0

    model.disconnect()
    model.disconnect()

    assert client.disconnects == 1


def test_a_refused_load_closes_its_connection(model_server):
    """The facade closes the connection a refused load opened: its caller never receives it."""
    model_server.refuse = True

    with pytest.raises(ConnectionError, match='no sentence_transformer loader'):
        sentence_transformers_module.SentenceTransformer('nomic-ai/nomic-embed-text-v1.5')

    [client] = model_server.built
    assert client.disconnects == 1


def test_disconnect_releases_the_shared_local_copy(monkeypatch, fake_torch):
    """In process, disconnect() releases the facade's use of the shared weights; a second call is harmless."""
    model = _local_encoder(monkeypatch, _ForwardRecorder(delay=0.0))
    handle = model._shared

    model.disconnect()
    model.disconnect()

    assert handle._released
    assert model._shared is None and model._model is None


@pytest.mark.full
def test_inference_reports_lock_wait_as_queue_time(fake_torch):
    """Time blocked on another thread's forward pass is queue wait, not compute."""
    recorder = _ForwardRecorder(delay=0.5)
    shared_model = _make_model(recorder)
    metadata = {'device': 'cpu'}

    SentenceTransformerLoader.take_lock_wait()

    barrier = threading.Barrier(2, timeout=5)
    waits = {}

    def run(name):
        barrier.wait()
        SentenceTransformerLoader.take_lock_wait()
        SentenceTransformerLoader.inference(shared_model, _make_preprocessed(), metadata)
        waits[name] = SentenceTransformerLoader.take_lock_wait()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(run, 'a'), executor.submit(run, 'b')]
        for future in futures:
            future.result()

    # One thread went straight through; the other queued behind it for roughly
    # the forward-pass delay. Whichever won the race, the waits differ.
    assert recorder.max_active == 1
    blocked = max(waits.values())
    assert blocked >= 25, f'expected a measurable queue wait, got {waits}'


def test_take_lock_wait_resets_between_calls(fake_torch):
    """Lock wait is consumed once, so it cannot leak into a later encode."""
    recorder = _ForwardRecorder(delay=0)
    model = _make_model(recorder)

    SentenceTransformerLoader.take_lock_wait()
    SentenceTransformerLoader.inference(model, _make_preprocessed(), {'device': 'cpu'})

    first = SentenceTransformerLoader.take_lock_wait()
    assert first >= 0.0
    assert SentenceTransformerLoader.take_lock_wait() == 0.0


def test_disconnect_on_a_facade_that_never_connected_is_harmless():
    """A facade whose construction stopped before any connection disconnects without error and holds nothing."""
    facade = sentence_transformers_module.SentenceTransformer.__new__(sentence_transformers_module.SentenceTransformer)
    facade.disconnect()
    facade.disconnect()
    assert facade._client is None and facade._shared is None
