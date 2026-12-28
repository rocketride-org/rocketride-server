# =============================================================================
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
Image generation: a local text-to-image loader + facade (vision family), on Hugging Face ``diffusers``.

- ImageGeneratorLoader: load/preprocess/inference/postprocess for the Stable
  Diffusion XL models in ``IMAGE_MODELS`` (``ai.common.model_pins``), each pinned
  to a commit. Inputs are
  prompts; each output row carries the PNG as ``image_base64`` with
  ``mime_type`` beside it, as Kokoro's audio rides as ``wav_base64``.
- ImageGenerator: the facade a node calls. Uses the model server when
  --modelserver is set, else runs the same loader in this process.
  ``generate(prompt, ...)`` returns PNG bytes in both modes.

A local facade's first build of a model fetches its files from the Hugging
Face Hub (several GB) before it loads them: ``ImageGeneratorLoader.prepare``
downloads the files ``load`` reads that the cache lacks, one after another, and
``on_load`` hears each phase (:class:`LoadProgress`): the bytes fetched of the
total the Hub lists for those files, then the load onto the device.

Nothing outside the loader's ``prepare``, ``load`` and ``inference`` imports
torch, diffusers or huggingface_hub: under a model server the engine refuses
torch (``gpu_guard``), and the facade then never reaches them.
"""

import base64
import contextlib
import contextvars
import io
import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, ContextManager, Dict, Iterable, List, Optional, Set, Tuple

from ai.web.metrics import _metrics  # the engine's own reference, never the public name
from ai.common.model_pins import IMAGE_MODELS  # the one list; a model server's guard reads it too
from ..base import BaseLoader, get_model_server_address, ModelClient
from ..device_budget import device_budget
from ..shared import NO_LOCK, SharedModel, acquire

logger = logging.getLogger('rocketlib.models.image_generation')

DEFAULT_MODEL = 'stabilityai/stable-diffusion-xl-base-1.0'

#: Size of each model's fp16 weights in GiB: the sum of its text_encoder, text_encoder_2, unet and vae
#: ``*.fp16.safetensors`` files as the Hugging Face API lists them (6,938,011,430 and 4,465,653,694 bytes).
#: fp32 weights (CPU, MPS) are twice this.
_WEIGHTS_GB: Dict[str, float] = {
    'stabilityai/stable-diffusion-xl-base-1.0': 6.46,
    'segmind/SSD-1B': 4.16,
}

MIME_TYPE = 'image/png'

# Per-request defaults: SDXL's native size and its pipeline's default guidance
DEFAULT_SIDE = 1024
DEFAULT_STEPS = 30
DEFAULT_GUIDANCE = 5.0

# Per-request bounds. SDXL was trained on about one megapixel in many aspect
# ratios (1024x1024, 1344x768, 1536x640, ...): a side may reach 1536, the area
# may not pass 1024x1024. Sides are multiples of 8 (the VAE's scale factor).
MIN_SIDE = 512
MAX_SIDE = 1536
SIDE_MULTIPLE = 8
MAX_PIXELS = 1024 * 1024
MIN_STEPS = 1
MAX_STEPS = 100
MIN_GUIDANCE = 0.0
MAX_GUIDANCE = 20.0
MAX_SEED = 2**32 - 1
# CLIP reads 77 tokens; this only keeps an absurd request off the wire
MAX_PROMPT_CHARS = 4000

# Device memory one image takes beyond the weights, in MB: the UNet's activations
# (classifier-free guidance doubles its batch) and the VAE decode, which diffusers
# runs in fp32 for SDXL (``force_upcast``). An estimate from the models' shape, not
# measured on this stack: about 4 GB at one megapixel.
_INFERENCE_BASE_MB = 1024.0
_INFERENCE_MB_PER_MEGAPIXEL = 3072.0

# How often a cancellable wait (a download, the model server's reply) checks ``is_cancelled``, in seconds
CANCEL_POLL_S = 0.25

#: How long a request's figures stay open for the reply of an image it cancelled on the model server, in
#: seconds, counted from the cancel. The model server answers an inference request within 300 seconds of
#: taking it (its own limit: its inference handler waits 300 seconds for the request's batch), and a reply
#: after that limit says it timed out and carries no GPU time; the 30 seconds more are the request's and the
#: reply's way between the engine and the server. The cancel comes after the send, so the bound ends after
#: any reply that can carry GPU time. Past it the figures are sent without that image's GPU time (which then
#: reaches the engine's totals only), and a warning says so.
ABANDONED_IMAGE_HOLD_S = 330.0

#: How many images one caller may have abandoned on the model server (cancelled while the server still draws
#: them) before the caller's next image request waits, unsent, for one of them to finish or reach
#: ``ABANDONED_IMAGE_HOLD_S``. A cancel loop then costs the server's GPU one image at a time, not one per cancel.
ABANDONED_IMAGES_PER_CALLER = 1

#: What a request waiting for its caller's abandoned image says (``generate``'s ``waiting``). Not "yours":
#: callers who share one identity (every sender behind one owner's endpoint key) share the count
WAITING_FOR_ABANDONED = 'Waiting for an earlier cancelled image to finish'

#: The phases of a model's load that ``on_load`` hears, in order. ``downloading``: the files ``load`` reads
#: that the Hugging Face cache lacks are fetched; ``done`` and ``total`` are bytes, the total the Hub lists
#: for those files. It is skipped when every file is cached. ``loading``: the files are read into memory on
#: ``device``. ``remote``: under a model server, once, before the server loads the model; nothing of its
#: download or load can be seen from here.
LOAD_DOWNLOADING = 'downloading'
LOAD_LOADING = 'loading'
LOAD_REMOTE = 'remote'

#: What a cancelled download says; the files already fetched stay in the cache for the next use.
_DOWNLOAD_CANCELLED = 'The image model download was cancelled; its next use resumes it'

#: A weight file ``StableDiffusionXLPipeline.from_pretrained(use_safetensors=True)`` reads from a model's
#: folder: ``diffusion_pytorch_model`` or ``model``, an optional variant (``.fp16``), ``.safetensors``.
_WEIGHT_FILE = re.compile(r'^(?:diffusion_pytorch_model|model)(?:\.(?P<variant>[A-Za-z0-9]+))?\.safetensors$')


class ImageGenerationCancelled(Exception):
    """The caller's ``is_cancelled`` reported a cancel: the generation stopped and no image was made."""


@dataclass(frozen=True)
class LoadProgress:
    """
    Where a facade's model load is, as ``on_load`` hears it.

    Attributes:
        phase: ``LOAD_DOWNLOADING``, ``LOAD_LOADING`` or ``LOAD_REMOTE``.
        done: While downloading: the bytes of the missing files fetched so far (whole files).
        total: While downloading: the bytes of every missing file, as the Hub's metadata lists them.
        device: While loading: the device the weights go to (``cuda:0``, ``mps``, ``cpu``).
    """

    phase: str
    done: Optional[int] = None
    total: Optional[int] = None
    device: Optional[str] = None


def _check_model(model_name: str) -> str:
    """Refuse a model id outside ``IMAGE_MODELS``.

    Args:
        model_name: The Hugging Face model id asked for.

    Returns:
        The id, unchanged.

    Raises:
        ValueError: The id is not one of the models offered.
    """
    if model_name not in IMAGE_MODELS:
        raise ValueError(f'Image model {model_name!r} is not offered; choose one of: {", ".join(sorted(IMAGE_MODELS))}')
    return model_name


def _int_in(name: str, value: Any, low: int, high: int) -> int:
    """Check an integer parameter against its bounds (a bool is not an integer here).

    Args:
        name: The parameter's name, for the error.
        value: The value given.
        low: The smallest value allowed.
        high: The largest value allowed.

    Returns:
        The value as an int.

    Raises:
        ValueError: Not an integer, or outside [low, high].
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f'{name} must be an integer, got {value!r}')
    if not low <= value <= high:
        raise ValueError(f'{name} must be between {low} and {high}, got {value}')
    return value


def _check_text(name: str, value: Any) -> str:
    """Check a prompt string: text, not empty, not longer than ``MAX_PROMPT_CHARS``.

    Args:
        name: The parameter's name, for the error.
        value: The value given.

    Returns:
        The text, stripped.

    Raises:
        ValueError: Not a string, empty, or too long.
    """
    if not isinstance(value, str):
        raise ValueError(f'{name} must be a string, got {type(value).__name__}')
    text = value.strip()
    if not text:
        raise ValueError(f'{name} must not be empty')
    if len(text) > MAX_PROMPT_CHARS:
        raise ValueError(f'{name} must be at most {MAX_PROMPT_CHARS} characters, got {len(text)}')
    return text


def _resolve_size(width: Any = None, height: Any = None) -> Tuple[int, int]:
    """Apply the default size and check the bounds of a requested width and height.

    Args:
        width: Pixels across, or None for the default.
        height: Pixels down, or None for the default.

    Returns:
        (width, height).

    Raises:
        ValueError: A side outside [MIN_SIDE, MAX_SIDE], not a multiple of 8, or an area above MAX_PIXELS.
    """
    w = DEFAULT_SIDE if width is None else _int_in('width', width, MIN_SIDE, MAX_SIDE)
    h = DEFAULT_SIDE if height is None else _int_in('height', height, MIN_SIDE, MAX_SIDE)
    for name, side in (('width', w), ('height', h)):
        if side % SIDE_MULTIPLE:
            raise ValueError(f'{name} must be a multiple of {SIDE_MULTIPLE}, got {side}')
    if w * h > MAX_PIXELS:
        raise ValueError(f'width x height must be at most {MAX_PIXELS} pixels (1024x1024), got {w}x{h}')
    return w, h


def resolve_parameters(
    negative_prompt: Any = None,
    width: Any = None,
    height: Any = None,
    steps: Any = None,
    guidance_scale: Any = None,
    seed: Any = None,
) -> Dict[str, Any]:
    """Apply the defaults to one request's parameters and check each against its bounds.

    Run by the facade before it sends (a clear error before any GPU is touched)
    and by the loader's ``inference`` again, which is the check that counts on a
    model server.

    Args:
        negative_prompt: What the image should not show, or None.
        width: Pixels across (512 to 1536, a multiple of 8), or None for 1024.
        height: Pixels down (512 to 1536, a multiple of 8), or None for 1024.
        steps: Denoising steps (1 to 100), or None for 30.
        guidance_scale: Classifier-free guidance (0 to 20), or None for 5.0.
        seed: The random seed (0 to 2**32 - 1), or None for a fresh one per image.

    Returns:
        Dict with negative_prompt, width, height, steps, guidance_scale and seed (seed may stay None).

    Raises:
        ValueError: A parameter is of the wrong type or outside its bounds.
    """
    w, h = _resolve_size(width, height)
    if guidance_scale is None:
        guidance = DEFAULT_GUIDANCE
    else:
        if isinstance(guidance_scale, bool) or not isinstance(guidance_scale, (int, float)):
            raise ValueError(f'guidance_scale must be a number, got {guidance_scale!r}')
        guidance = float(guidance_scale)
        # NaN fails both comparisons and is refused with the out-of-range values
        if not MIN_GUIDANCE <= guidance <= MAX_GUIDANCE:
            raise ValueError(f'guidance_scale must be between {MIN_GUIDANCE} and {MAX_GUIDANCE}, got {guidance_scale}')
    return {
        'negative_prompt': None if negative_prompt is None else _check_text('negative_prompt', negative_prompt),
        'width': w,
        'height': h,
        'steps': DEFAULT_STEPS if steps is None else _int_in('steps', steps, MIN_STEPS, MAX_STEPS),
        'guidance_scale': guidance,
        'seed': None if seed is None else _int_in('seed', seed, 0, MAX_SEED),
    }


def _make_generator(device: str, seed: int) -> Any:
    """Build the torch random generator one image is drawn from.

    Args:
        device: The device the pipeline runs on.
        seed: The seed.

    Returns:
        A seeded ``torch.Generator`` on that device.
    """
    from ai.common.torch import torch

    return torch.Generator(device=str(device)).manual_seed(seed)


def _png_bytes(image: Any) -> bytes:
    """Encode one PIL image as PNG.

    Args:
        image: A PIL image.

    Returns:
        The PNG file's bytes.
    """
    buffer = io.BytesIO()
    image.save(buffer, format='PNG')
    return buffer.getvalue()


def _variant(device: Any) -> Optional[str]:
    """The weights' variant ``load`` reads on a device: the fp16 files on CUDA, the plain (fp32) ones elsewhere."""
    return 'fp16' if str(device).startswith('cuda') else None


def _hub() -> Any:
    """The ``huggingface_hub`` module, imported only when a local load reaches it."""
    import huggingface_hub

    return huggingface_hub


def _pipeline_files(sizes: Dict[str, int], components: Set[str], variant: Optional[str]) -> List[str]:
    """
    The files of a model repository that ``load`` reads, as diffusers chooses them for its download.

    ``StableDiffusionXLPipeline.from_pretrained(..., use_safetensors=True, variant=...)`` downloads, as
    ``DiffusionPipeline.download`` in diffusers 0.35 to 0.38 picks them: ``model_index.json``; in every
    folder, its safetensors weights of the variant (the folder's plain ones when it has none of the
    variant); the ``config.json`` of each component folder with weights; and every file of a component
    folder without weights (the scheduler, the tokenizers). Both pinned repositories hold one weight
    file per folder (no shards). Should diffusers want a file this leaves out, it fetches that file
    itself when ``load`` runs, so the rule decides only what is reported, never what loads.

    Args:
        sizes: The repository's files at the pinned commit, each with its size in bytes.
        components: The pipeline's components: the folders ``model_index.json`` names.
        variant: ``'fp16'`` on CUDA, else None.

    Returns:
        The files' paths in the repository, sorted.
    """
    folders: Dict[str, List[str]] = {}
    for path in sizes:
        parts = path.split('/')
        if len(parts) == 2:
            folders.setdefault(parts[0], []).append(parts[1])
    files = ['model_index.json'] if 'model_index.json' in sizes else []
    for folder, names in folders.items():
        weights = {name: match.group('variant') for name in names if (match := _WEIGHT_FILE.match(name))}
        chosen = [name for name, kind in weights.items() if variant is not None and kind == variant]
        chosen = chosen or [name for name, kind in weights.items() if kind is None]
        files += [f'{folder}/{name}' for name in chosen]
        if folder in components and weights:
            files += [f'{folder}/config.json'] if 'config.json' in names else []
        elif folder in components:
            files += [f'{folder}/{name}' for name in names]
    return sorted(files)


def _start_timer(seconds: float, expire: Callable[[], None]) -> threading.Timer:
    """
    Call ``expire`` once ``seconds`` have passed, on a daemon thread of its own, unless it is cancelled first.

    The thread runs in a copy of the caller's context, as every thread of this package does.

    Args:
        seconds: The delay.
        expire: What runs when it ends.

    Returns:
        The started timer; ``cancel()`` stops it.
    """
    timer = threading.Timer(seconds, contextvars.copy_context().run, args=(expire,))
    timer.daemon = True
    timer.start()
    return timer


def _wait_cancellable(work: Callable[[], Any], is_cancelled: Callable[[], bool], cancelled: str) -> Any:
    """
    Run ``work`` on a worker thread and wait for it, polling ``is_cancelled`` every ``CANCEL_POLL_S``.

    A blocking call that has no cancel of its own (a model server's reply, a file download) cannot be
    stopped from outside, so on a cancel the wait is abandoned at once: the worker ends on its own and
    its result or error is dropped. The worker is a step of the request this call works for, so the
    time it books (the GPU time ``ModelClient`` reads from a reply) lands there while the request's
    figures are open; a late reply after a cancel is booked there only because ``_send_cancellable``
    holds them open for it (:class:`_SentImage`).

    Args:
        work: The blocking call.
        is_cancelled: Polled while waiting.
        cancelled: The message of the cancel.

    Returns:
        What ``work`` returned.

    Raises:
        ImageGenerationCancelled: is_cancelled returned True before ``work`` ended.
        Exception: What ``work`` raised.
    """
    result: List[Any] = [None]
    error: List[Optional[BaseException]] = [None]
    request = _metrics._current()

    def _work():
        """Run the call and keep its result or its error."""
        step = _metrics._begin_step(request) if request is not None else None
        try:
            result[0] = work()
        except BaseException as exc:  # propagated to the caller after join
            error[0] = exc
        finally:
            if step is not None:
                _metrics._end_step(step)

    worker = threading.Thread(target=contextvars.copy_context().run, args=(_work,), daemon=True)
    worker.start()
    while worker.is_alive():
        worker.join(timeout=CANCEL_POLL_S)
        if worker.is_alive() and is_cancelled():
            raise ImageGenerationCancelled(cancelled)
    if error[0] is not None:
        raise error[0]
    return result[0]


def _billed_caller(owner: Any) -> Optional[Tuple[str, str]]:
    """
    Who an image is drawn for, as billing names them: the org and user of the caller bound to ``owner``.

    The engine binds a caller to a node instance once, before the node runs
    (``IInstanceBase.caller``). The abandoned-image count is the platform's,
    kept by that caller, so it is read here from the instance's binding: a
    node hands over itself and reads no identity. Only a node instance is
    taken; any other object, one that merely carries a caller of its
    maker's choosing, is refused.

    Args:
        owner: The node instance the image is drawn for, or None.

    Returns:
        ``(orgId, userId)``, or None for a call with no instance: every such call is one caller.
        A binding with no caller reads as the engine's NO_CALLER, so those share one count too.

    Raises:
        TypeError: ``owner`` is not a node instance.
    """
    if owner is None:
        return None
    # Read when a node asks, not as this module loads: the model server loads the loader from here without rocketlib
    from rocketlib import IInstanceBase

    if not isinstance(owner, IInstanceBase):
        raise TypeError('generate(owner=...) takes the node instance the image is drawn for')
    caller = owner.caller
    return (caller.orgId, caller.userId)


class _SentImage:
    """
    One image sent to the model server from a worker: the hold on its request's figures, and, once
    cancelled, its place among its caller's abandoned images.

    The hold is the one ``rocketlib.process`` takes for a child process (``_hold_trace_open``): the
    request's close waits for its release, so the GPU time the reply brings is booked to the request
    (the worker is the request's step) before its figures are sent closed. It is released when the
    worker ends, reply or error, or when ``ABANDONED_IMAGE_HOLD_S`` passes after a cancel, whichever
    comes first, and only once.
    """

    def __init__(self, registry: '_AbandonedImages', caller: Optional[Tuple[str, str]], request: Optional[int]) -> None:
        """
        Hold the request's figures open (nothing to hold outside a request).

        Args:
            registry: The abandoned images it joins if it is cancelled.
            caller: Who it is for (``generate``'s ``caller``).
            request: The trace id of the request it is drawn for, or None.
        """
        self._registry = registry
        self.caller = caller
        self._request = request
        self._lock = threading.Lock()
        self._ended = False
        self._abandoned = False
        self._timer: Optional[threading.Timer] = None
        #: Set once it has ended: its reply came, its worker failed, or its bound was reached
        self.done = threading.Event()
        if request is not None:
            _metrics._hold_trace_open(request)

    def abandon(self) -> None:
        """The request was cancelled while the server draws it: it joins its caller's abandoned images until it ends."""
        with self._lock:
            if self._ended:
                return
            self._abandoned = True
            self._registry._add(self)
            self._timer = _start_timer(ABANDONED_IMAGE_HOLD_S, self.expire)

    def end(self) -> bool:
        """
        It ended: release the request's figures, then leave its caller's abandoned images. Only the first call counts.

        Returns:
            True for the call that ended it.
        """
        with self._lock:
            if self._ended:
                return False
            self._ended = True
            abandoned, timer = self._abandoned, self._timer
        if timer is not None:
            timer.cancel()
        # The figures first: the caller's next image is sent only after this one's are released
        if self._request is not None:
            _metrics._release_trace_hold(self._request)
        if abandoned:
            self._registry._remove(self)
        self.done.set()
        return True

    def expire(self) -> None:
        """The bound was reached with no reply: the request's figures are sent without this image's GPU time."""
        if self.end():
            logger.warning(
                f'A cancelled image had no reply from the model server within {ABANDONED_IMAGE_HOLD_S:.0f} seconds: '
                "its request's figures are sent without its GPU time, which reaches the engine's totals only"
            )


class _AbandonedImages:
    """
    The images each caller has abandoned on the model server and the server still draws, by caller.

    A caller's next image waits, unsent, while the caller has ``ABANDONED_IMAGES_PER_CALLER`` of them.
    """

    def __init__(self) -> None:
        """No caller has abandoned an image yet."""
        self._lock = threading.Lock()
        self._by_caller: Dict[Optional[Tuple[str, str]], List[_SentImage]] = {}

    def _add(self, image: _SentImage) -> None:
        """Count an abandoned image against its caller."""
        with self._lock:
            self._by_caller.setdefault(image.caller, []).append(image)

    def _remove(self, image: _SentImage) -> None:
        """An abandoned image ended: its caller no longer has it."""
        with self._lock:
            images = self._by_caller.get(image.caller, [])
            if image in images:
                images.remove(image)
            if not images:
                self._by_caller.pop(image.caller, None)

    def _blocking(self, caller: Optional[Tuple[str, str]]) -> Optional[_SentImage]:
        """The caller's oldest abandoned image while the caller has as many as allowed, else None."""
        with self._lock:
            images = self._by_caller.get(caller, [])
            return images[0] if len(images) >= ABANDONED_IMAGES_PER_CALLER else None

    def wait_turn(
        self,
        caller: Optional[Tuple[str, str]],
        is_cancelled: Optional[Callable[[], bool]],
        waiting: Optional[Callable[[str], ContextManager[Any]]],
    ) -> None:
        """
        Return once the caller may send an image: it has fewer abandoned images than allowed.

        No lock is held while it waits; the wait polls ``is_cancelled`` every ``CANCEL_POLL_S``, and
        each abandoned image ends at the latest with its bound.

        Args:
            caller: Who the next image is for.
            is_cancelled: Polled while waiting; None waits until the caller's turn.
            waiting: Given ``WAITING_FOR_ABANDONED`` once, when there is a wait; the wait runs inside the
                context it returns.

        Raises:
            ImageGenerationCancelled: is_cancelled returned True while waiting; nothing was sent.
        """
        blocking = self._blocking(caller)
        if blocking is None:
            return
        with waiting(WAITING_FOR_ABANDONED) if waiting is not None else contextlib.nullcontext():
            while blocking is not None:
                if not blocking.done.wait(CANCEL_POLL_S) and is_cancelled is not None and is_cancelled():
                    raise ImageGenerationCancelled(
                        'Image generation was cancelled while it waited for an earlier cancelled image to finish'
                    )
                blocking = self._blocking(caller)


#: Every caller's abandoned images on this engine: facades of different controls share the caller's count
_ABANDONED = _AbandonedImages()


def _missing_files(hub: Any, model_name: str, revision: str, variant: Optional[str]) -> List[Tuple[str, int]]:
    """
    The files ``load`` reads that the Hugging Face cache lacks, smallest first, each with its size.

    One request to the Hub lists the repository's files and sizes at the pinned commit
    (``model_info(files_metadata=True)``); ``model_index.json`` names the components; each file is looked
    up in the cache (``try_to_load_from_cache``). A Hub that cannot be asked (offline, down, refusing) gives
    none: ``load`` then reads the cache, or fails, as diffusers decides.

    Args:
        hub: The ``huggingface_hub`` module.
        model_name: The model id.
        revision: Its pinned commit.
        variant: The weights' variant (``_pipeline_files``).

    Returns:
        (path, bytes) of each missing file, smallest first, so the count moves from the start.
    """
    import requests
    from huggingface_hub.errors import HfHubHTTPError, OfflineModeIsEnabled

    try:
        info = hub.model_info(model_name, revision=revision, files_metadata=True)
        index_path = hub.hf_hub_download(model_name, 'model_index.json', revision=revision)
    except (HfHubHTTPError, OfflineModeIsEnabled, requests.exceptions.RequestException) as e:
        logger.warning(f'Image model {model_name}: the Hugging Face Hub could not be asked ({type(e).__name__})')
        return []
    with open(index_path, encoding='utf-8') as f:
        index = json.load(f)
    components = {key for key, value in index.items() if isinstance(value, list) and key != '_class_name'}
    sizes = {sibling.rfilename: int(sibling.size or 0) for sibling in info.siblings or []}
    missing = [
        (path, sizes[path])
        for path in _pipeline_files(sizes, components, variant)
        if not isinstance(hub.try_to_load_from_cache(model_name, path, revision=revision), str)
    ]
    return sorted(missing, key=lambda item: (item[1], item[0]))


def _fetch(
    hub: Any,
    model_name: str,
    revision: str,
    missing: Iterable[Tuple[str, int]],
    on_load: Optional[Callable[[LoadProgress], None]],
    is_cancelled: Optional[Callable[[], bool]],
) -> None:
    """
    Download the missing files one after another into the Hugging Face cache, reporting the bytes after each.

    ``huggingface_hub`` (below 1.0, as transformers 4.53 requires) has no cancel and no byte callback for one
    file's download, so the count moves file by file and a cancel stops the download before the next file.
    A file cut off part way is left as the cache keeps it, and its next download resumes it.

    Args:
        hub: The ``huggingface_hub`` module.
        model_name: The model id.
        revision: Its pinned commit.
        missing: (path, bytes) of each file to fetch, in order.
        on_load: Hears ``LOAD_DOWNLOADING`` with the bytes done and in all: once before the first file, then after each.
        is_cancelled: Checked before each file and before each report.

    Raises:
        ImageGenerationCancelled: is_cancelled returned True.
    """
    files = list(missing)
    total = sum(size for _, size in files)
    done = 0
    if on_load is not None:
        on_load(LoadProgress(LOAD_DOWNLOADING, done=0, total=total))
    for path, size in files:
        if is_cancelled is not None and is_cancelled():
            raise ImageGenerationCancelled(_DOWNLOAD_CANCELLED)
        hub.hf_hub_download(model_name, path, revision=revision)
        done += size
        if is_cancelled is not None and is_cancelled():
            raise ImageGenerationCancelled(_DOWNLOAD_CANCELLED)
        if on_load is not None:
            on_load(LoadProgress(LOAD_DOWNLOADING, done=done, total=total))


class ImageGeneratorLoader(BaseLoader):
    """Static loader for the text-to-image models in ``IMAGE_MODELS`` (diffusers ``StableDiffusionXLPipeline``)."""

    LOADER_TYPE: str = 'image_generation'
    _REQUIREMENTS_FILE = [
        os.path.join(os.path.dirname(__file__), 'requirements_vision.txt'),
        os.path.join(os.path.dirname(__file__), 'requirements_image_generation.txt'),
    ]
    _DEFAULTS: dict = {}
    # One image takes several GB beyond the weights, and prompts are drawn one after another: a shared call saves nothing
    MAX_BATCH_SIZE = 1

    @staticmethod
    def prepare(
        model_name: str = DEFAULT_MODEL,
        device: Optional[str] = None,
        on_load: Optional[Callable[[LoadProgress], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> str:
        """Fetch the files ``load`` reads on this device that the Hugging Face cache lacks, reporting the bytes.

        The local facade calls it before ``load``, so a model's first use is a download whose size and
        progress can be said, then a load from the cache. Only files of the pinned commit are fetched
        (fp16 weights on CUDA, fp32 elsewhere, as ``load`` reads them). With every file cached nothing is
        downloaded and ``on_load`` hears nothing. A model server calls ``load`` alone, which downloads
        as diffusers does.

        Args:
            model_name: The model id; one of ``IMAGE_MODELS``.
            device: The torch device ``load`` will be given; None for the loader's pick (cuda:0 > mps > cpu).
            on_load: Hears ``LOAD_DOWNLOADING`` with the bytes fetched and in all, before the first file and after each.
            is_cancelled: Polled while downloading. On True the wait ends at once; the file being fetched
                finishes in the background (``huggingface_hub`` cannot stop one) and nothing after it is fetched.

        Returns:
            The device ``load`` places the weights on.

        Raises:
            ValueError: A model outside the list.
            ImageGenerationCancelled: is_cancelled returned True before every file was fetched.
            Exception: A download failed (the connection dropped); what was fetched stays in the cache.
        """
        _check_model(model_name)
        revision = IMAGE_MODELS[model_name]
        ImageGeneratorLoader._ensure_dependencies()
        from ai.common.utils.cuda_utils import pick_torch_device

        target = str(device or pick_torch_device())
        hub = _hub()
        missing = _missing_files(hub, model_name, revision, _variant(target))
        if not missing:
            return target
        if is_cancelled is None:
            _fetch(hub, model_name, revision, missing, on_load, None)
        else:
            _wait_cancellable(
                lambda: _fetch(hub, model_name, revision, missing, on_load, is_cancelled),
                is_cancelled,
                _DOWNLOAD_CANCELLED,
            )
        return target

    @staticmethod
    def load(
        model_name: str = DEFAULT_MODEL,
        device: Optional[str] = None,
        allocate_gpu: Optional[callable] = None,
        exclude_gpus: Optional[List[int]] = None,
        revision: Optional[str] = None,
        **kwargs,
    ) -> Tuple[Any, Dict[str, Any], int]:
        """Load one model of ``IMAGE_MODELS`` at its pinned commit; fp16 on CUDA, fp32 elsewhere.

        Only ``StableDiffusionXLPipeline`` is built, from safetensors weights: no
        custom pipeline and no repository code is ever loaded, and extra options
        are not passed on to diffusers.

        Args:
            model_name: The model id; one of ``IMAGE_MODELS``.
            device: Local torch device; ignored when allocate_gpu is provided.
            allocate_gpu: Server callable (memory_gb, exclude_gpus) -> (gpu_index, device).
            exclude_gpus: GPU indices the allocator must avoid.
            revision: The commit to load; None, or exactly the one ``IMAGE_MODELS`` pins.
            **kwargs: Ignored, except that a truthy ``custom_pipeline`` or ``trust_remote_code`` is refused.

        Returns:
            Tuple (bundle {'pipeline','device','_lock'}, metadata dict, gpu_index) - -1 off CUDA.

        Raises:
            ValueError: A model outside the list, another revision, or a request for repository code.
        """
        # Step 1: refuse before anything installs or downloads
        _check_model(model_name)
        pinned = IMAGE_MODELS[model_name]
        if revision is not None and revision != pinned:
            raise ValueError(f'Image model {model_name} loads only at its pinned revision {pinned}, not {revision!r}')
        for option in ('custom_pipeline', 'trust_remote_code'):
            if kwargs.get(option):
                raise ValueError(f'{option} is not allowed for image models')

        ImageGeneratorLoader._ensure_dependencies()

        from diffusers import StableDiffusionXLPipeline
        from ai.common.utils.cuda_utils import pick_torch_device, pick_torch_dtype

        # Step 2: the device, with the whole footprint: the weights and one image at the largest size
        # allowed. That is also the peak of several calls sent to one copy at once: inference draws
        # its prompts one after another, under the bundle's lock, so a copy never holds two images'
        # working memory
        weights_gb = _WEIGHTS_GB[model_name]
        memory_gb = round(weights_gb + ImageGeneratorLoader.inference_cost_mb({'pixels': MAX_PIXELS}) / 1024.0, 2)
        if allocate_gpu:
            gpu_index, device = allocate_gpu(memory_gb, exclude_gpus or [])
            logger.info(f'Allocated GPU {gpu_index} ({device}) for image generation {model_name}')
        else:
            device = device or pick_torch_device()
            gpu_index = int(device.split(':')[1]) if str(device).startswith('cuda:') else -1
        on_cuda = str(device).startswith('cuda')

        # Step 3: the pipeline, fp16 weight files only on CUDA
        dtype = pick_torch_dtype(device, cuda='float16', mps='float32', cpu='float32')
        options: Dict[str, Any] = {'torch_dtype': dtype, 'use_safetensors': True, 'revision': pinned}
        variant = _variant(device)
        if variant is not None:
            options['variant'] = variant
        pipeline = StableDiffusionXLPipeline.from_pretrained(model_name, **options).to(device)
        pipeline.set_progress_bar_config(disable=True)

        metadata = {
            'device': str(device),
            'model_name': model_name,
            'revision': pinned,
            'loader': ImageGeneratorLoader.LOADER_TYPE,
            'estimated_memory_gb': memory_gb,
            'weights_gb': weights_gb if on_cuda else weights_gb * 2,
        }
        # The pipeline keeps per-call state (its interrupt flag, guidance): one call at a time on it
        bundle = {'pipeline': pipeline, 'device': str(device), '_lock': threading.Lock()}
        return bundle, metadata, gpu_index

    @staticmethod
    def preprocess(model: Any, inputs: List[Any], metadata: Optional[Dict] = None) -> Dict[str, Any]:
        """Check the prompts and note the image size the call will draw.

        Args:
            model: Loaded bundle (unused; kept for the loader interface).
            inputs: The prompts, one string per image.
            metadata: Loader metadata; on a model server it carries the request's
                width and height, which set the call's memory cost.

        Returns:
            Dict with 'prompts', 'batch_size' and 'pixels' (width x height of each image).

        Raises:
            ValueError: A prompt that is not a non-empty string, or a bad width or height.
        """
        prompts = [_check_text('prompt', item) for item in inputs]
        meta = metadata or {}
        width, height = _resolve_size(meta.get('width'), meta.get('height'))
        return {'prompts': prompts, 'batch_size': len(prompts), 'pixels': width * height}

    @staticmethod
    def inference_cost_mb(preprocessed: Dict[str, Any]) -> Optional[float]:
        """Device memory one ``inference`` call needs beyond the weights: one image at a time.

        An estimate from the models' shape (UNet activations under guidance, an fp32
        VAE decode), not measured: about 4 GB at 1024x1024.

        Args:
            preprocessed: The output of ``preprocess`` (reads 'pixels').

        Returns:
            The cost in MB.
        """
        pixels = preprocessed.get('pixels') or DEFAULT_SIDE * DEFAULT_SIDE
        return _INFERENCE_BASE_MB + _INFERENCE_MB_PER_MEGAPIXEL * pixels / float(1 << 20)

    @staticmethod
    def inference(
        model: Any,
        preprocessed: Dict[str, Any],
        metadata: Optional[Dict] = None,
        stream: Optional[Any] = None,
        negative_prompt: Optional[str] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        steps: Optional[int] = None,
        guidance_scale: Optional[float] = None,
        seed: Optional[int] = None,
        on_step: Optional[Callable[[int, int], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Draw one image per prompt with the request's parameters, one prompt after another.

        Args:
            model: Loaded bundle (or an object exposing model_obj).
            preprocessed: Output of preprocess (expects 'prompts').
            metadata: Loader metadata (unused).
            stream: Unused streaming handle.
            negative_prompt: What the images should not show.
            width: Pixels across; see ``resolve_parameters`` for every bound.
            height: Pixels down.
            steps: Denoising steps.
            guidance_scale: Classifier-free guidance.
            seed: The seed of every image; None draws a fresh one per image.
            on_step: Local mode only: called (step, total) after each denoising step,
                counted across the call's prompts. A model server never passes it.
            is_cancelled: Local mode only: checked before each image and after each
                step; True stops the run. A model server never passes it.

        Returns:
            Dict with 'images' (PIL images), 'seeds', 'width', 'height' and 'steps'.

        Raises:
            ValueError: A parameter outside its bounds.
            TypeError: on_step or is_cancelled given but not callable (a value off the wire).
            ImageGenerationCancelled: is_cancelled returned True.
        """
        params = resolve_parameters(negative_prompt, width, height, steps, guidance_scale, seed)
        for name, hook in (('on_step', on_step), ('is_cancelled', is_cancelled)):
            if hook is not None and not callable(hook):
                raise TypeError(f'{name} must be callable; it is never sent to a model server')

        bundle = model if isinstance(model, dict) else getattr(model, 'model_obj', model)
        pipeline, device = bundle['pipeline'], bundle['device']
        lock = bundle.get('_lock') or contextlib.nullcontext()
        prompts = preprocessed['prompts']
        count = len(prompts)

        images: List[Any] = []
        seeds: List[int] = []
        with lock:
            for index, prompt in enumerate(prompts):
                if is_cancelled is not None and is_cancelled():
                    raise ImageGenerationCancelled('Image generation was cancelled before it started')
                image_seed = params['seed'] if params['seed'] is not None else secrets.randbelow(MAX_SEED + 1)

                def step_end(pipe: Any, step: int, timestep: Any, callback_kwargs: Dict[str, Any], _index=index):
                    """Diffusers' step-end callback: report progress, then stop the run on a cancel."""
                    if on_step is not None:
                        # The scheduler's own count (a second-order scheduler takes more than `steps`)
                        per_image = getattr(pipe, 'num_timesteps', None) or params['steps']
                        on_step(_index * per_image + step + 1, count * per_image)
                    if is_cancelled is not None and is_cancelled():
                        # Raising here skips the VAE decode of a half-denoised image; the
                        # interrupt flag would also end the loop, but then decode it
                        pipe._interrupt = True
                        raise ImageGenerationCancelled(f'Image generation was cancelled at step {step + 1}')
                    return callback_kwargs

                hooked = on_step is not None or is_cancelled is not None
                result = pipeline(
                    prompt=prompt,
                    negative_prompt=params['negative_prompt'],
                    width=params['width'],
                    height=params['height'],
                    num_inference_steps=params['steps'],
                    guidance_scale=params['guidance_scale'],
                    generator=_make_generator(device, image_seed),
                    callback_on_step_end=step_end if hooked else None,
                    output_type='pil',
                )
                images.append(result.images[0])
                seeds.append(image_seed)

        return {
            'images': images,
            'seeds': seeds,
            'width': params['width'],
            'height': params['height'],
            'steps': params['steps'],
        }

    @staticmethod
    def postprocess(
        model: Any, raw_output: Any, batch_size: int, output_fields: List[str], **kwargs
    ) -> List[Dict[str, Any]]:
        """Encode each image as PNG, base64, with its mime type.

        Args:
            model: Loaded bundle (unused).
            raw_output: The dict ``inference`` returned.
            batch_size: Number of prompts; that many empty rows when no image came back.
            output_fields: Requested fields: 'image_base64' and 'mime_type' always come;
                'seed', 'width', 'height' and 'steps' when asked for.
            **kwargs: Ignored extra options.

        Returns:
            List of dicts, each {'image_base64': str, 'mime_type': 'image/png', ...}.
        """
        images = raw_output.get('images') if isinstance(raw_output, dict) else None
        if not images:
            return [{} for _ in range(batch_size)]
        wanted = set(output_fields or [])
        seeds = raw_output.get('seeds') or []
        rows: List[Dict[str, Any]] = []
        for index, image in enumerate(images):
            row: Dict[str, Any] = {
                'image_base64': base64.b64encode(_png_bytes(image)).decode('ascii'),
                'mime_type': MIME_TYPE,
            }
            extras = {
                'seed': seeds[index] if index < len(seeds) else None,
                'width': raw_output.get('width'),
                'height': raw_output.get('height'),
                'steps': raw_output.get('steps'),
            }
            row.update({k: v for k, v in extras.items() if k in wanted and v is not None})
            rows.append(row)
        return rows


class ImageGenerator:
    """User-facing text-to-image generator. Model server when --modelserver is set, else local."""

    # Its use of the shared local weights, and their inference lock (none under a model server)
    _shared: Optional[SharedModel] = None
    lock: Any = NO_LOCK

    def __init__(
        self,
        model_name: str = DEFAULT_MODEL,
        device: Optional[str] = None,
        *,
        on_load: Optional[Callable[[LoadProgress], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ):
        """Set up the generator in proxy (model server) or local mode.

        Locally the model's missing files are downloaded first (``ImageGeneratorLoader.prepare``), then
        the weights are loaded onto the device, or shared with a facade that already loaded them.

        Args:
            model_name: The model id; one of ``IMAGE_MODELS``.
            device: None/'server' -> model server when --modelserver is set; else a local torch device.
            on_load: Hears each phase of the load (:class:`LoadProgress`), on the calling thread or the
                download's worker: locally ``LOAD_DOWNLOADING`` with bytes (only for files not cached),
                then ``LOAD_LOADING`` with the device; under a model server ``LOAD_REMOTE`` once.
            is_cancelled: Polled while the files download (locally); True ends the wait at once. The load
                onto the device cannot be stopped: a cancel then is seen before it starts or once it ends.

        Raises:
            ValueError: The model is not one of ``IMAGE_MODELS``.
            ImageGenerationCancelled: is_cancelled returned True before the model was loaded, or as its load
                ended (locally); this facade's hold on the weights is released first.
            Exception: The model server refused the load, or the local download or load failed.
        """
        self.model_name = _check_model(model_name)

        server_addr = get_model_server_address()
        self._proxy_mode = bool(server_addr) and (device is None or device == 'server')

        if self._proxy_mode:
            # The server downloads and loads the model itself, and its protocol reports neither
            if on_load is not None:
                on_load(LoadProgress(LOAD_REMOTE))
            # The model server holds the weights and pins the revision; a refused load leaves no half-open connection
            self._client = ModelClient(server_addr)
            try:
                self._client.load_model(model_name=model_name, model_type=ImageGeneratorLoader.LOADER_TYPE)
            except Exception:
                try:
                    self._client.disconnect()
                except Exception:
                    pass
                raise
            self._bundle = None
            self._metadata = self._client.metadata
        else:
            self._client = None
            local = device if device != 'server' else None
            target = ImageGeneratorLoader.prepare(model_name, device=local, on_load=on_load, is_cancelled=is_cancelled)
            if is_cancelled is not None and is_cancelled():
                raise ImageGenerationCancelled('Loading the image model was cancelled before it started')
            if on_load is not None:
                on_load(LoadProgress(LOAD_LOADING, device=target))
            self._shared = acquire(ImageGeneratorLoader, model_name, device=local, owner=self)
            self._bundle, self._metadata = self._shared.model, self._shared.metadata
            self.lock = self._shared.lock
            # Cancelled while the weights loaded: this facade lets its hold go (another facade's stays)
            if is_cancelled is not None and is_cancelled():
                self.disconnect()
                raise ImageGenerationCancelled('Loading the image model was cancelled while it loaded')

    @property
    def reports_steps(self) -> bool:
        """Whether ``generate`` calls ``on_step`` with real progress.

        True in local mode. False under a model server, which sends one reply per
        request: the caller reports elapsed time instead.

        Returns:
            True when step progress is reported.
        """
        return not self._proxy_mode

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
        """Draw one image for a prompt.

        Args:
            prompt: What the image shows.
            negative_prompt: What it should not show.
            width: Pixels across (512 to 1536, a multiple of 8; default 1024).
            height: Pixels down (512 to 1536, a multiple of 8; default 1024). At most 1024x1024 pixels in all.
            steps: Denoising steps (1 to 100; default 30).
            guidance_scale: Classifier-free guidance (0 to 20; default 5.0).
            seed: The random seed (0 to 2**32 - 1); None for a fresh one.
            on_step: Called (step, total) after each denoising step. Local mode only:
                under a model server it is never called (see ``reports_steps``).
            is_cancelled: Polled while the image is made; True stops it. Locally the
                run stops at the next step, and nothing runs on. Under a model server
                the wait is abandoned: the server finishes that image, its reply is
                dropped, and its GPU time is still booked to this request, whose
                figures wait for it up to ``ABANDONED_IMAGE_HOLD_S``. The image is then
                the caller's abandoned one until it ends.
            owner: The node instance the image is drawn for. Who it is for is read here, from
                the caller the engine bound to it, as billing names them (``_billed_caller``):
                a node hands over its binding, never an identity it read itself.
                Under a model server, an image of a caller with
                ``ABANDONED_IMAGES_PER_CALLER`` abandoned images waits, unsent, until
                one of them ends. None: every call without one is one caller.
            waiting: Under a model server, called with ``WAITING_FOR_ABANDONED`` when
                the image must wait for the caller's abandoned one; the wait runs inside
                the context it returns (a status that says so). None says nothing.

        Returns:
            The PNG file's bytes.

        Raises:
            ValueError: A parameter outside its bounds, or no image came back.
            ImageGenerationCancelled: is_cancelled returned True, also while the image
                waited for the caller's abandoned one (nothing was sent then).
        """
        prompt = _check_text('prompt', prompt)
        params = resolve_parameters(negative_prompt, width, height, steps, guidance_scale, seed)
        if is_cancelled is not None and is_cancelled():
            raise ImageGenerationCancelled('Image generation was cancelled before it started')
        _metrics._count_engine('gpu_inference_count', 1)

        if self._proxy_mode:
            rows = self._generate_remote(prompt, params, is_cancelled, _billed_caller(owner), waiting)
        else:
            rows = self._generate_local(prompt, params, on_step, is_cancelled)
        if not rows or not rows[0].get('image_base64'):
            raise ValueError('The image model returned no image')
        return base64.b64decode(rows[0]['image_base64'])

    def _generate_remote(
        self,
        prompt: str,
        params: Dict[str, Any],
        is_cancelled: Optional[Callable[[], bool]],
        caller: Optional[Tuple[str, str]],
        waiting: Optional[Callable[[str], ContextManager[Any]]],
    ) -> List[Dict[str, Any]]:
        """Run one generation on the model server; ``ModelClient`` books the server's GPU time.

        The image is sent only once its caller has fewer than ``ABANDONED_IMAGES_PER_CALLER``
        abandoned images (``_AbandonedImages.wait_turn``).

        Args:
            prompt: The checked prompt.
            params: The checked parameters (``resolve_parameters``).
            is_cancelled: Polled while waiting; True abandons the wait.
            caller: Who the image is for (``generate``).
            waiting: Says a wait for the caller's abandoned image (``generate``).

        Returns:
            The reply's result rows.

        Raises:
            ImageGenerationCancelled: is_cancelled returned True while waiting.
        """
        _ABANDONED.wait_turn(caller, is_cancelled, waiting)
        # The callables stay here: only data goes on the wire, and the server drops None values
        arguments = {
            'inputs': [prompt],
            'output_fields': ['image_base64'],
            **{k: v for k, v in params.items() if v is not None},
        }
        if is_cancelled is None:
            body = self._client.send_command('rrext_ms_inference', arguments)
        else:
            body = self._send_cancellable(arguments, is_cancelled, caller)
        return body.get('result') or []

    def _send_cancellable(
        self, arguments: Dict[str, Any], is_cancelled: Callable[[], bool], caller: Optional[Tuple[str, str]]
    ) -> Dict[str, Any]:
        """Send the inference request from a worker and poll ``is_cancelled`` while it runs.

        The model-server protocol has no cancel: on a cancel the wait is abandoned,
        the worker receives the server's reply when it comes and drops it. The
        request's figures are held open until then (:class:`_SentImage`), so the
        reply's GPU time is booked to the request that asked for the image, and the
        image counts as its caller's abandoned one until it ends.

        Args:
            arguments: The ``rrext_ms_inference`` arguments.
            is_cancelled: Polled every ``CANCEL_POLL_S``.
            caller: Who the image is for (``generate``).

        Returns:
            The reply body.

        Raises:
            ImageGenerationCancelled: is_cancelled returned True before the reply came.
        """
        image = _SentImage(_ABANDONED, caller, _metrics._current())

        def send() -> Any:
            """The request, on the worker; its end (after ``ModelClient`` booked the reply) releases the hold."""
            try:
                return self._client.send_command('rrext_ms_inference', arguments)
            finally:
                image.end()

        try:
            body = _wait_cancellable(
                send, is_cancelled, 'Image generation was cancelled while the model server worked on it'
            )
        except ImageGenerationCancelled:
            # The worker runs on until the reply comes: the image is the caller's abandoned one until then
            image.abandon()
            raise
        except BaseException:
            # A failed reply already ended the image on the worker; a worker that never started did not
            image.end()
            raise
        return body or {}

    def _generate_local(
        self,
        prompt: str,
        params: Dict[str, Any],
        on_step: Optional[Callable[[int, int], None]],
        is_cancelled: Optional[Callable[[], bool]],
    ) -> List[Dict[str, Any]]:
        """Run preprocess -> inference -> postprocess in this process and book per-phase timing.

        No watchdog: Captioner's 60 s timeout guards a model that can hang, but an
        image legitimately takes minutes on a slow GPU or a CPU, and a timed-out
        worker thread would keep running on the GPU, holding the model's lock and
        its memory, since nothing can stop it from outside. A caller that must stop
        passes ``is_cancelled``, which ends the run at the next step.

        Args:
            prompt: The checked prompt.
            params: The checked parameters (``resolve_parameters``).
            on_step: Called (step, total) after each step.
            is_cancelled: Checked after each step.

        Returns:
            The postprocessed rows.

        Raises:
            ImageGenerationCancelled: is_cancelled returned True.
        """
        t0 = time.perf_counter()
        meta = {**(self._metadata or {}), 'width': params['width'], 'height': params['height']}
        pre = ImageGeneratorLoader.preprocess(self._bundle, [prompt], meta)
        t_pre = (time.perf_counter() - t0) * 1000

        t_wait = 0.0
        t_gpu = 0.0
        t_post = 0.0
        t0 = time.perf_counter()
        try:
            # The model's lock first, so a call never holds room on the device while it waits for the model.
            # Waited for in pieces: a call cancelled while another generates on these weights leaves at once,
            # and the call that holds the lock runs on
            while not self.lock.acquire(timeout=CANCEL_POLL_S):
                if is_cancelled is not None and is_cancelled():
                    raise ImageGenerationCancelled('Image generation was cancelled while it waited for the model')
            try:
                with device_budget(self._bundle['device']).reserve(ImageGeneratorLoader.inference_cost_mb(pre)):
                    t_wait = (time.perf_counter() - t0) * 1000
                    t0 = time.perf_counter()
                    try:
                        raw = ImageGeneratorLoader.inference(
                            self._bundle, pre, self._metadata, **params, on_step=on_step, is_cancelled=is_cancelled
                        )
                    finally:
                        # A cancelled run used the GPU until it stopped: that time is booked too
                        t_gpu = (time.perf_counter() - t0) * 1000
            finally:
                self.lock.release()
            t0 = time.perf_counter()
            rows = ImageGeneratorLoader.postprocess(self._bundle, raw, 1, ['image_base64'])
            t_post = (time.perf_counter() - t0) * 1000
        finally:
            inference_sec = (t_pre + t_gpu + t_post) / 1000.0
            on_gpu = str(self._bundle.get('device', '')).startswith('cuda')
            weights_gb = float((self._metadata or {}).get('weights_gb') or 0.0) if on_gpu else 0.0
            _metrics._add_engine_time(
                {
                    'gpu_preprocess': t_pre,
                    'gpu_compute': t_gpu,
                    'gpu_postprocess': t_post,
                    'gpu_queue_wait': t_wait,
                    'gpu_memory': weights_gb * inference_sec,
                }
            )
        return rows

    def disconnect(self) -> None:
        """Release the shared local pipeline, or close the model-server connection.

        Returns:
            None.
        """
        # This facade no longer uses the shared local weights
        if self._shared is not None:
            self._shared.release()
            self._shared = None
            # Nor does it keep them alive itself, if its owner holds on to it
            self._bundle = None
        if self._client is not None:
            try:
                self._client.disconnect()
            except Exception:
                pass
            self._client = None
