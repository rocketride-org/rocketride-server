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
Local model weights, loaded once per process and shared by every control that names the same model.

Without a model server each control's model facade (``Detector``,
``DocTR``, ``SentenceTransformer`` and the rest) loads its own copy of the
weights, so two controls naming one model hold it twice. A facade's local
branch acquires its weights here instead: one copy per model, keyed by the
loader, the model's identity (``BaseLoader.generate_model_id``: the name and
the weight options) and the device.

- A user count per model: each facade that acquires it counts once, and
  releases it when it is disconnected or collected.
- One load at a time in the process: HuggingFace ``from_pretrained`` keeps
  unguarded module-level state, so two loads at once can corrupt each other.
  A facade asking for a model that is already loaded never waits for another
  model's load.
- One inference lock per loaded model (``SharedModel.lock``), taken once per
  forward pass: by the node around its facade's call where the node already
  serialized its own copy (the vision nodes, anonymize's GLiNER), else by the
  facade itself (OCR, transformers). It is not re-entrant, so never both.
- A model nobody uses keeps its weights for ``CONST_MODEL_IDLE_SECONDS``
  before they are dropped, so a control that ends just before another starts
  does not cost a reload.

Never under a model server: there the facades proxy to it and nothing is
loaded here. This module imports nothing beyond the standard library and
``ai.common.models.base`` (no tensor runtime), and ``acquire`` refuses to
load when ``--modelserver`` is set.
"""

from __future__ import annotations

import contextlib
import threading
import weakref
from typing import Any, Dict, Optional, Tuple

from .base import is_model_server_enabled, load_status

# =============================================================================
# CONSTANTS
# =============================================================================

#: How long a model nobody uses keeps its weights before they are dropped, in seconds.
#:
#: THROUGHPUT FOR MEMORY (on the override list): one shared copy has one
#: inference lock, so controls that each ran their own copy in parallel now queue on it. Production
#: inference runs on the model server; this is the local path. Revisit with a second copy per model
#: when the queue grows.
CONST_MODEL_IDLE_SECONDS = 300.0

#: The lock a facade takes under a model server: none. The server batches, and a lock here would only throttle it
NO_LOCK = contextlib.nullcontext()

# =============================================================================
# THE REGISTRY
# =============================================================================


class _Slot:
    """One model's state: its load lock, its weights once loaded, who uses it, and its idle timer."""

    __slots__ = ('lock', 'loaded', 'model', 'metadata', 'gpu_index', 'inference', 'users', 'pending', 'timer', 'hold')

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.loaded = False
        self.model: Any = None
        self.metadata: Dict[str, Any] = {}
        self.gpu_index: Any = None
        self.inference = threading.Lock()
        self.users = 0
        self.pending = 0
        self.timer: Optional[threading.Timer] = None
        self.hold = 0


#: Guards the table and each slot's counts and timer
_table_lock = threading.Lock()

#: One load at a time in the process (re-entrant: a loader that builds on another loads through it)
_load_lock = threading.RLock()

#: The models loaded or loading, by (loader type, model id, device)
_slots: Dict[Tuple[str, str, str], _Slot] = {}


class SharedModel:
    """
    One facade's use of a shared model: its weights, its metadata and the lock its inference takes.

    Attributes:
        model: The loaded weights, as the loader returned them (a model or a bundle).
        metadata: The loader's metadata for them.
        gpu_index: The GPU the loader placed them on, as it returned it.
        lock: The model's inference lock, shared by every user of the copy. The caller holds it for
            one call, so forward passes run one at a time. A local caption copy has a second lock, the
            worker lock (``vision/caption.py``): a caption that times out frees the inference lock while
            its model call still runs, and the worker lock keeps the next call out until that one returns.
    """

    def __init__(self, key: Tuple[str, str, str], slot: _Slot) -> None:
        self._key = key
        self._slot = slot
        self._released = False
        self._finalizer: Optional[weakref.finalize] = None
        self.model = slot.model
        self.metadata = slot.metadata
        self.gpu_index = slot.gpu_index
        self.lock = slot.inference

    def bind(self, owner: Any) -> 'SharedModel':
        """Release this use when ``owner`` (the facade holding it) is collected; returns self."""
        self._finalizer = weakref.finalize(owner, self.release)
        return self

    def release(self) -> None:
        """Stop using the model; the last user starts its idle hold. Releasing twice is harmless."""
        with _table_lock:
            if self._released:
                return
            self._released = True
            self._slot.users -= 1
            _hold_if_unused(self._key, self._slot)
        # A released handle holds no weights: a facade that moved on (GLiNER.to) does not keep the old copy alive
        self.model = None
        self.metadata = {}
        if self._finalizer is not None:
            self._finalizer.detach()
            self._finalizer = None


def acquire(loader_cls: Any, *args: Any, owner: Any = None, **kwargs: Any) -> SharedModel:
    """
    Use the model ``loader_cls.load(*args, **kwargs)`` loads, loading it only if no user holds it yet.

    The arguments are exactly the facade's call to the loader. The model's key
    is the loader, its identity (``generate_model_id`` of the model's name,
    positional or ``model_name=``, and the other options; the device and the
    GPU placement options are not identity) and the device.

    Args:
        loader_cls: The ``BaseLoader`` subclass that loads the model.
        *args: The loader's positional arguments (at most the model's name).
        owner: The facade using it: when it is collected, its use is released (``SharedModel.release``
            releases it sooner, from the facade's ``disconnect``).
        **kwargs: The loader's keyword arguments.

    Returns:
        The facade's use of the model.

    Raises:
        RuntimeError: A model server is configured: local weights are never loaded then.
        Exception: The load failed; nothing is kept, so the next acquire tries again.
    """
    # Step 1: never local under a model server, where every facade proxies
    if is_model_server_enabled():
        raise RuntimeError(
            f'{loader_cls.LOADER_TYPE}: a model server is configured, so no weights load in this process '
            f'(device {kwargs.get("device")!r}: name no device, and the facade uses the model server)'
        )

    # Step 2: the model's slot, counted as pending so no idle hold drops it meanwhile
    if len(args) > 1:
        raise TypeError('acquire passes at most the model name positionally; name the other options')
    name = str(args[0]) if args else str(kwargs.get('model_name') or '')
    options = {k: v for k, v in kwargs.items() if k != 'model_name'}
    key = (
        str(loader_cls.LOADER_TYPE),
        loader_cls.generate_model_id(name, **options),
        _device_key(kwargs.get('device')),
    )
    with _table_lock:
        slot = _slots.get(key)
        if slot is None:
            slot = _slots[key] = _Slot()
        slot.pending += 1
        if slot.timer is not None:
            slot.timer.cancel()
            slot.timer = None

    # Step 3: the first user loads it, one load at a time in the process; the others wait for this model only
    try:
        with slot.lock:
            if not slot.loaded:
                with _load_lock, load_status(name or loader_cls.LOADER_TYPE):
                    slot.model, slot.metadata, slot.gpu_index = loader_cls.load(*args, **kwargs)
                slot.loaded = True
    except BaseException:
        with _table_lock:
            slot.pending -= 1
            _hold_if_unused(key, slot, now=True)
        raise

    # Step 4: counted as a user, released with its owner
    with _table_lock:
        slot.pending -= 1
        slot.users += 1
    shared = SharedModel(key, slot)
    if owner is not None:
        shared.bind(owner)
    return shared


def _device_key(device: Any) -> str:
    """
    The device part of a model's key: one string per place the loaders put weights.

    None (the loader's own choice) keys apart from every named device. The
    aliases the loaders place alike key alike: ``'cuda'`` and ``0`` are
    ``'cuda:0'``, an index ``n`` is ``'cuda:n'``, and ``-1`` (the transformers
    pipelines' CPU) is ``'cpu'``.
    """
    if device is None:
        return ''
    if isinstance(device, int) and not isinstance(device, bool):
        return 'cpu' if device < 0 else f'cuda:{device}'
    text = str(device).strip().lower()
    return 'cuda:0' if text == 'cuda' else text


def _hold_if_unused(key: Tuple[str, str, str], slot: _Slot, now: bool = False) -> None:
    """With nobody using or loading ``slot``, drop it after the idle hold (at once with ``now``); call under the table lock."""
    if slot.users > 0 or slot.pending > 0 or _slots.get(key) is not slot:
        return
    # A slot that never loaded (its load failed) has nothing to hold
    if now or not slot.loaded or CONST_MODEL_IDLE_SECONDS <= 0:
        _drop(key, slot)
        return
    slot.hold += 1
    timer = threading.Timer(CONST_MODEL_IDLE_SECONDS, _expire, args=(key, slot, slot.hold))
    timer.daemon = True
    slot.timer = timer
    timer.start()


def _expire(key: Tuple[str, str, str], slot: _Slot, hold: int) -> None:
    """The idle hold ``hold`` ran out: drop the slot unless someone took it up again (or a newer hold began)."""
    with _table_lock:
        if slot.timer is None or slot.hold != hold or slot.users > 0 or slot.pending > 0 or _slots.get(key) is not slot:
            return
        slot.timer = None
        _drop(key, slot)


def _drop(key: Tuple[str, str, str], slot: _Slot) -> None:
    """Forget the slot and its weights (their memory goes with the last reference); call under the table lock."""
    _slots.pop(key, None)
    slot.model = None
    slot.metadata = {}
    slot.loaded = False


def loaded_models() -> Dict[Tuple[str, str, str], int]:
    """The models held now and the number of users of each (an idle model counts 0): for tests and diagnostics."""
    with _table_lock:
        return {key: slot.users for key, slot in _slots.items() if slot.loaded}
