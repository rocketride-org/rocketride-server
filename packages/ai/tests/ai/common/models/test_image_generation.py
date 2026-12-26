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

"""Unit tests for the image generation loader + facade (no torch/diffusers needed: a stand-in pipeline)."""

import base64
import contextlib
import io
import json
import re
import threading
import types

import pytest
from PIL import Image

import requests
from huggingface_hub.hf_api import ModelInfo

import ai.common.models.vision.image_generation as imgmod
import ai.common.utils.cuda_utils as cuda_utils
from ai.common.models import BaseLoader
from ai.common.models import ImageGenerationCancelled as ExportedCancelled
from ai.common.models import ImageGenerator as ExportedGenerator
from ai.common.models import ImageGeneratorLoader as ExportedLoader
from ai.common.models.vision.image_generation import (
    DEFAULT_MODEL,
    IMAGE_MODELS,
    LOAD_DOWNLOADING,
    LOAD_LOADING,
    LOAD_REMOTE,
    ImageGenerationCancelled,
    ImageGenerator,
    ImageGeneratorLoader,
    LoadProgress,
    resolve_parameters,
)

_PNG_MAGIC = b'\x89PNG'


def _png(size=(8, 8), colour='red'):
    """Encode a solid image as PNG bytes."""
    buffer = io.BytesIO()
    Image.new('RGB', size, colour).save(buffer, format='PNG')
    return buffer.getvalue()


class _FakePipeline:
    """Stands in for diffusers' StableDiffusionXLPipeline: its step loop, step-end callback and interrupt flag."""

    def __init__(self):
        """Record no calls yet."""
        self.calls = []
        self.callbacks = 0
        self._interrupt = False
        self.num_timesteps = None

    def __call__(
        self,
        prompt,
        negative_prompt,
        width,
        height,
        num_inference_steps,
        guidance_scale,
        generator,
        callback_on_step_end,
        output_type,
    ):
        """Run the step loop as diffusers does: skip steps once interrupted, call the callback after each."""
        self.calls.append(
            {
                'prompt': prompt,
                'negative_prompt': negative_prompt,
                'width': width,
                'height': height,
                'steps': num_inference_steps,
                'guidance_scale': guidance_scale,
                'generator': generator,
                'output_type': output_type,
            }
        )
        self._interrupt = False
        self.num_timesteps = num_inference_steps
        for i in range(num_inference_steps):
            if self._interrupt:
                continue
            if callback_on_step_end is not None:
                out = callback_on_step_end(self, i, 1000 - i, {'latents': 'L'})
                assert out == {'latents': 'L'}  # the callback must hand the tensors back
                self.callbacks += 1
        return types.SimpleNamespace(images=[Image.new('RGB', (width, height), 'blue')])


class _Recorder:
    """Stands in for ``device_budget``: records each call's device and cost, admits everything."""

    def __init__(self):
        """Record nothing yet."""
        self.calls = []

    def __call__(self, device):
        """Return a guard for ``device`` that records the cost it is asked to reserve."""

        @contextlib.contextmanager
        def reserve(cost):
            """Record the cost while the block runs."""
            self.calls.append((device, cost))
            yield

        return types.SimpleNamespace(reserve=reserve)


def _bundle(pipe):
    """A loaded bundle as ImageGeneratorLoader.load returns it, around a stand-in pipeline."""
    return {'pipeline': pipe, 'device': 'cpu', '_lock': threading.Lock()}


def _local_loader(monkeypatch, pipe, recorder=None):
    """Make the local loader load the stand-in pipeline and the facade run locally (nothing is installed)."""
    monkeypatch.setattr(imgmod, 'get_model_server_address', lambda: None)
    monkeypatch.setattr(imgmod, '_make_generator', lambda device, seed: ('generator', device, seed))
    monkeypatch.setattr(imgmod, 'device_budget', recorder or _Recorder())
    monkeypatch.setattr(
        ImageGeneratorLoader,
        'load',
        staticmethod(lambda *a, **kw: (_bundle(pipe), {'loader': 'image_generation', 'weights_gb': 0.0}, -1)),
    )


def _local(monkeypatch, pipe, recorder=None):
    """Build a local-mode ImageGenerator on the stand-in pipeline, its files already in the cache (no download)."""
    _local_loader(monkeypatch, pipe, recorder)
    monkeypatch.setattr(ImageGeneratorLoader, 'prepare', staticmethod(lambda *a, **kw: 'cpu'))
    return ImageGenerator()


def _fake_client_factory(captured):
    """A ModelClient stand-in recording the load and the inference request, replying with one image."""

    class FakeClient:
        def __init__(self, addr):
            captured.setdefault('clients', []).append(addr)
            self.metadata = {}

        def load_model(self, model_name=None, model_type=None, loader_options=None):
            captured.setdefault('loads', []).append((model_name, model_type, loader_options))

        def send_command(self, command, args):
            captured['cmd'] = command
            captured['args'] = args
            gate = captured.get('gate')
            if gate is not None:
                gate.wait(5)
            png = captured.get('png', _png())
            return {'result': [{'image_base64': base64.b64encode(png).decode('ascii'), 'mime_type': 'image/png'}]}

        def disconnect(self):
            captured['disconnected'] = True

    return FakeClient


def _proxy(monkeypatch, captured, model_name=DEFAULT_MODEL):
    """Build a proxy-mode ImageGenerator against the fake client."""
    monkeypatch.setattr(imgmod, 'get_model_server_address', lambda: 'localhost:5590')
    monkeypatch.setattr(imgmod, 'ModelClient', _fake_client_factory(captured))
    return ImageGenerator(model_name)


# ---------------------------------------------------------------------------
# The fixed names and the model list
# ---------------------------------------------------------------------------


def test_names_are_exported_and_fixed():
    """The loader, facade and exception come from ai.common.models; the type and batch ceiling are as agreed."""
    assert ExportedLoader is ImageGeneratorLoader
    assert ExportedGenerator is ImageGenerator
    assert ExportedCancelled is ImageGenerationCancelled
    assert ImageGeneratorLoader.LOADER_TYPE == 'image_generation'
    assert ImageGeneratorLoader.MAX_BATCH_SIZE == 2
    assert BaseLoader.MAX_BATCH_SIZE is None


def test_model_list_is_pinned():
    """Both models are offered, each pinned to a full commit sha."""
    assert DEFAULT_MODEL == 'stabilityai/stable-diffusion-xl-base-1.0'
    assert set(IMAGE_MODELS) == {DEFAULT_MODEL, 'segmind/SSD-1B'}
    for revision in IMAGE_MODELS.values():
        assert revision is None or re.fullmatch(r'[0-9a-f]{40}', revision)


def test_facade_refuses_a_model_outside_the_list(monkeypatch):
    """An unlisted id is refused before any model-server connection or local load."""
    captured = {}
    with pytest.raises(ValueError, match='not offered'):
        _proxy(monkeypatch, captured, model_name='someone/any-repo')
    assert 'clients' not in captured and 'loads' not in captured

    monkeypatch.setattr(imgmod, 'get_model_server_address', lambda: None)
    monkeypatch.setattr(ImageGeneratorLoader, 'load', staticmethod(lambda *a, **kw: pytest.fail('loaded')))
    with pytest.raises(ValueError, match='not offered'):
        ImageGenerator('someone/any-repo')


@pytest.mark.parametrize(
    'model_name, options',
    [
        pytest.param('someone/any-repo', {}, id='unlisted'),
        pytest.param(DEFAULT_MODEL, {'revision': 'main'}, id='other-revision'),
        pytest.param(DEFAULT_MODEL, {'trust_remote_code': True}, id='remote-code'),
        pytest.param(DEFAULT_MODEL, {'custom_pipeline': 'lpw_stable_diffusion_xl'}, id='custom-pipeline'),
    ],
)
def test_loader_refuses_before_installing(monkeypatch, model_name, options):
    """The loader refuses an unlisted model, another revision or repository code before anything installs."""
    monkeypatch.setattr(ImageGeneratorLoader, '_ensure_dependencies', classmethod(lambda cls: pytest.fail('installed')))
    with pytest.raises(ValueError):
        ImageGeneratorLoader.load(model_name, **options)


# ---------------------------------------------------------------------------
# Parameter bounds
# ---------------------------------------------------------------------------


def test_parameter_defaults():
    """Nothing given: 1024x1024, 30 steps, guidance 5.0, no negative prompt, a fresh seed per image."""
    assert resolve_parameters() == {
        'negative_prompt': None,
        'width': 1024,
        'height': 1024,
        'steps': 30,
        'guidance_scale': 5.0,
        'seed': None,
    }


@pytest.mark.parametrize(
    'kwargs',
    [
        pytest.param({'width': 16384}, id='16k-wide'),
        pytest.param({'height': 256}, id='too-short'),
        pytest.param({'width': 1001}, id='not-multiple-of-8'),
        pytest.param({'width': 1536, 'height': 1024}, id='area-over-1MP'),
        pytest.param({'steps': 10000}, id='10000-steps'),
        pytest.param({'steps': 0}, id='zero-steps'),
        pytest.param({'steps': True}, id='bool-steps'),
        pytest.param({'steps': 30.5}, id='float-steps'),
        pytest.param({'guidance_scale': 50}, id='guidance-high'),
        pytest.param({'guidance_scale': float('nan')}, id='guidance-nan'),
        pytest.param({'seed': -1}, id='negative-seed'),
        pytest.param({'seed': 2**32}, id='seed-too-big'),
        pytest.param({'negative_prompt': '   '}, id='empty-negative'),
        pytest.param({'negative_prompt': 'x' * 5000}, id='long-negative'),
    ],
)
def test_out_of_bounds_parameters_are_refused_before_sending(monkeypatch, kwargs):
    """A bad parameter fails in the facade with ValueError; nothing reaches the model server."""
    captured = {}
    gen = _proxy(monkeypatch, captured)
    with pytest.raises(ValueError):
        gen.generate('a red fox', **kwargs)
    assert 'cmd' not in captured


def test_wide_image_within_the_area_is_allowed():
    """SDXL's wide buckets pass: 1344x768 is under one megapixel."""
    params = resolve_parameters(width=1344, height=768)
    assert (params['width'], params['height']) == (1344, 768)


def test_loader_inference_checks_the_bounds_itself():
    """On a model server the loader is the check that counts: bad values and wire 'callbacks' are refused."""
    pipe = _FakePipeline()
    with pytest.raises(ValueError):
        ImageGeneratorLoader.inference(_bundle(pipe), {'prompts': ['x']}, steps=10000)
    with pytest.raises(TypeError):
        ImageGeneratorLoader.inference(_bundle(pipe), {'prompts': ['x']}, on_step='not callable')
    assert pipe.calls == []


# ---------------------------------------------------------------------------
# Loader stages
# ---------------------------------------------------------------------------


def test_preprocess_checks_prompts_and_reads_the_size():
    """Prompts must be text; the request's size (in metadata on a model server) sets the memory cost."""
    pre = ImageGeneratorLoader.preprocess(None, ['  a fox  '], {'width': 512, 'height': 512})
    assert pre == {'prompts': ['a fox'], 'batch_size': 1, 'pixels': 512 * 512}
    assert ImageGeneratorLoader.inference_cost_mb(pre) < ImageGeneratorLoader.inference_cost_mb({'pixels': 1024 * 1024})
    with pytest.raises(ValueError):
        ImageGeneratorLoader.preprocess(None, [b'bytes'], {})
    with pytest.raises(ValueError):
        ImageGeneratorLoader.preprocess(None, [''], {})


def test_postprocess_encodes_png_base64():
    """Each image becomes PNG base64 with its mime type; the extras come only when asked for."""
    raw = {'images': [Image.new('RGB', (8, 8), 'green')], 'seeds': [7], 'width': 8, 'height': 8, 'steps': 3}
    rows = ImageGeneratorLoader.postprocess(None, raw, 1, ['image_base64'])
    assert len(rows) == 1
    assert rows[0]['mime_type'] == 'image/png'
    data = base64.b64decode(rows[0]['image_base64'])
    assert data[:4] == _PNG_MAGIC
    assert Image.open(io.BytesIO(data)).size == (8, 8)
    assert 'seed' not in rows[0]

    rows = ImageGeneratorLoader.postprocess(None, raw, 1, ['image_base64', 'seed'])
    assert rows[0]['seed'] == 7


def test_postprocess_without_images_gives_empty_rows():
    """No image back: one empty row per prompt, as the other loaders do."""
    assert ImageGeneratorLoader.postprocess(None, {'images': []}, 2, ['image_base64']) == [{}, {}]


def test_inference_counts_progress_across_prompts(monkeypatch):
    """Two prompts of two steps: progress runs 1..4 of 4, and one seed given is used for both images."""
    monkeypatch.setattr(imgmod, '_make_generator', lambda device, seed: ('generator', device, seed))
    pipe = _FakePipeline()
    steps = []
    raw = ImageGeneratorLoader.inference(
        _bundle(pipe),
        {'prompts': ['a fox', 'a hare']},
        width=512,
        height=512,
        steps=2,
        seed=42,
        on_step=lambda step, total: steps.append((step, total)),
    )
    assert steps == [(1, 4), (2, 4), (3, 4), (4, 4)]
    assert raw['seeds'] == [42, 42]
    assert [c['generator'] for c in pipe.calls] == [('generator', 'cpu', 42)] * 2
    assert len(raw['images']) == 2


# ---------------------------------------------------------------------------
# The facade under a model server
# ---------------------------------------------------------------------------


def test_facade_proxy_sends_the_request_and_decodes(monkeypatch):
    """Proxy mode: one load of the type, one inference with the prompt and parameters, PNG bytes back."""
    png = _png((16, 16), 'yellow')
    captured = {'png': png}
    gen = _proxy(monkeypatch, captured)
    assert gen._proxy_mode is True
    assert gen.reports_steps is False
    assert captured['loads'] == [(DEFAULT_MODEL, 'image_generation', None)]

    progress = []
    out = gen.generate(
        'a red fox',
        negative_prompt='blurry',
        width=768,
        height=1280,
        steps=20,
        guidance_scale=7.0,
        seed=42,
        on_step=lambda step, total: progress.append(step),
    )
    assert out == png
    assert captured['cmd'] == 'rrext_ms_inference'
    assert captured['args'] == {
        'inputs': ['a red fox'],
        'output_fields': ['image_base64'],
        'negative_prompt': 'blurry',
        'width': 768,
        'height': 1280,
        'steps': 20,
        'guidance_scale': 7.0,
        'seed': 42,
    }
    # no step progress under a model server
    assert progress == []

    gen.disconnect()
    assert captured.get('disconnected') is True


def test_facade_proxy_leaves_unset_values_off_the_wire(monkeypatch):
    """No seed and no negative prompt: neither is sent, so the server applies its own defaults."""
    captured = {}
    gen = _proxy(monkeypatch, captured)
    gen.generate('a red fox')
    assert 'seed' not in captured['args'] and 'negative_prompt' not in captured['args']
    assert not any(callable(v) for v in captured['args'].values())


def test_facade_proxy_cancel_abandons_the_wait(monkeypatch):
    """A cancel while the server works raises ImageGenerationCancelled without waiting for the reply."""
    monkeypatch.setattr(imgmod, 'CANCEL_POLL_S', 0.01)
    gate = threading.Event()
    captured = {'gate': gate}
    gen = _proxy(monkeypatch, captured)
    polls = []

    def is_cancelled():
        polls.append(1)
        # not cancelled at the start, cancelled once the request is in flight
        return len(polls) > 1

    try:
        with pytest.raises(ImageGenerationCancelled):
            gen.generate('a red fox', is_cancelled=is_cancelled)
        assert captured['cmd'] == 'rrext_ms_inference'
    finally:
        gate.set()


def test_facade_proxy_returns_the_image_when_not_cancelled(monkeypatch):
    """With is_cancelled given but never true, the reply is waited for and returned."""
    monkeypatch.setattr(imgmod, 'CANCEL_POLL_S', 0.01)
    png = _png((4, 4), 'white')
    gen = _proxy(monkeypatch, {'png': png})
    assert gen.generate('a red fox', is_cancelled=lambda: False) == png


# ---------------------------------------------------------------------------
# The facade in this process (a stand-in pipeline: no torch)
# ---------------------------------------------------------------------------


def test_facade_local_reports_each_step(monkeypatch):
    """Local mode: on_step per denoising step, PNG bytes back, inside the device budget with the image's cost."""
    pipe = _FakePipeline()
    recorder = _Recorder()
    gen = _local(monkeypatch, pipe, recorder)
    assert gen._proxy_mode is False
    assert gen.reports_steps is True

    progress = []
    out = gen.generate('a fox', width=512, height=512, steps=4, on_step=lambda s, t: progress.append((s, t)))
    assert progress == [(1, 4), (2, 4), (3, 4), (4, 4)]
    assert out[:4] == _PNG_MAGIC
    assert Image.open(io.BytesIO(out)).size == (512, 512)

    call = pipe.calls[0]
    assert call['prompt'] == 'a fox'
    assert call['guidance_scale'] == 5.0
    assert call['output_type'] == 'pil'
    assert call['generator'][:2] == ('generator', 'cpu')
    assert recorder.calls == [('cpu', ImageGeneratorLoader.inference_cost_mb({'pixels': 512 * 512}))]

    gen.disconnect()


def test_facade_local_cancel_stops_between_steps(monkeypatch):
    """is_cancelled true after two steps: the run stops there, the interrupt flag is set, and no image comes back."""
    pipe = _FakePipeline()
    gen = _local(monkeypatch, pipe)
    progress = []

    with pytest.raises(ImageGenerationCancelled):
        gen.generate(
            'a fox',
            width=512,
            height=512,
            steps=10,
            on_step=lambda s, t: progress.append(s),
            is_cancelled=lambda: len(progress) >= 2,
        )
    assert progress == [1, 2]
    assert pipe._interrupt is True
    assert pipe.callbacks == 1  # the second callback raised instead of returning
    gen.disconnect()


def test_facade_local_cancel_before_start_runs_nothing(monkeypatch):
    """Already cancelled: nothing runs on the pipeline."""
    pipe = _FakePipeline()
    gen = _local(monkeypatch, pipe)
    with pytest.raises(ImageGenerationCancelled):
        gen.generate('a fox', is_cancelled=lambda: True)
    assert pipe.calls == []
    gen.disconnect()


def test_facade_local_cancel_while_another_call_holds_the_model_leaves_the_wait(monkeypatch):
    """Cancelled while another call generates on the same weights: this call leaves the wait; nothing runs."""
    pipe = _FakePipeline()
    gen = _local(monkeypatch, pipe)
    asked = []
    raised = []

    def is_cancelled():
        """Not cancelled at the check before the start; cancelled from then on, while the call waits."""
        asked.append(True)
        return len(asked) > 1

    def call():
        """The waiting call, on a thread of its own so a wait that never ends fails the test."""
        try:
            gen.generate('a fox', is_cancelled=is_cancelled)
        except BaseException as e:
            raised.append(e)

    gen.lock.acquire()  # another call is generating
    try:
        waiter = threading.Thread(target=call, daemon=True)
        waiter.start()
        waiter.join(10)
        assert not waiter.is_alive(), 'the cancelled call is still waiting for the model'
    finally:
        gen.lock.release()
    assert len(raised) == 1 and isinstance(raised[0], ImageGenerationCancelled)
    assert pipe.calls == []
    gen.disconnect()


# ---------------------------------------------------------------------------
# The model's files: which are fetched, the download and its progress (a fake hub: no network)
# ---------------------------------------------------------------------------

#: The files of stabilityai/stable-diffusion-xl-base-1.0 at its pinned commit, with their sizes, as the
#: Hugging Face API lists them (``/api/models/<id>/revision/<sha>?blobs=true``, read 2026-12-24)
SDXL_FILES = {
    '.gitattributes': 1562,
    '01.png': 4608613,
    'LICENSE.md': 14109,
    'README.md': 8668,
    'comparison.png': 130252,
    'model_index.json': 609,
    'pipeline.png': 80188,
    'scheduler/scheduler_config.json': 479,
    'sd_xl_base_1.0.safetensors': 6938078334,
    'sd_xl_base_1.0_0.9vae.safetensors': 6938078334,
    'sd_xl_offset_example-lora_1.0.safetensors': 49553604,
    'text_encoder/config.json': 565,
    'text_encoder/flax_model.msgpack': 492248682,
    'text_encoder/model.fp16.safetensors': 246144152,
    'text_encoder/model.onnx': 492587457,
    'text_encoder/model.safetensors': 492265168,
    'text_encoder/openvino_model.bin': 492242672,
    'text_encoder/openvino_model.xml': 1057789,
    'text_encoder_2/config.json': 575,
    'text_encoder_2/flax_model.msgpack': 2778657095,
    'text_encoder_2/model.fp16.safetensors': 1389382176,
    'text_encoder_2/model.onnx': 1041992,
    'text_encoder_2/model.onnx_data': 2778639360,
    'text_encoder_2/model.safetensors': 2778702264,
    'text_encoder_2/openvino_model.bin': 2778640120,
    'text_encoder_2/openvino_model.xml': 2790191,
    'tokenizer/merges.txt': 524619,
    'tokenizer/special_tokens_map.json': 472,
    'tokenizer/tokenizer_config.json': 737,
    'tokenizer/vocab.json': 1059962,
    'tokenizer_2/merges.txt': 524619,
    'tokenizer_2/special_tokens_map.json': 460,
    'tokenizer_2/tokenizer_config.json': 725,
    'tokenizer_2/vocab.json': 1059962,
    'unet/config.json': 1680,
    'unet/diffusion_flax_model.msgpack': 10269915611,
    'unet/diffusion_pytorch_model.fp16.safetensors': 5135149760,
    'unet/diffusion_pytorch_model.safetensors': 10270077736,
    'unet/model.onnx': 7293842,
    'unet/model.onnx_data': 10269854720,
    'unet/openvino_model.bin': 10269856428,
    'unet/openvino_model.xml': 22577438,
    'vae/config.json': 642,
    'vae/diffusion_flax_model.msgpack': 334623853,
    'vae/diffusion_pytorch_model.fp16.safetensors': 167335342,
    'vae/diffusion_pytorch_model.safetensors': 334643268,
    'vae_1_0/config.json': 607,
    'vae_1_0/diffusion_pytorch_model.fp16.safetensors': 167335342,
    'vae_1_0/diffusion_pytorch_model.safetensors': 334643268,
    'vae_decoder/config.json': 607,
    'vae_decoder/model.onnx': 198093688,
    'vae_decoder/openvino_model.bin': 197961232,
    'vae_decoder/openvino_model.xml': 992181,
    'vae_encoder/config.json': 607,
    'vae_encoder/model.onnx': 136775724,
    'vae_encoder/openvino_model.bin': 136655184,
    'vae_encoder/openvino_model.xml': 849965,
}

#: The files of segmind/SSD-1B at its pinned commit, with their sizes, read the same way
SSD_FILES = {
    '.gitattributes': 1519,
    'README.md': 10772,
    'SSD-1B-A1111.safetensors': 4465671322,
    'SSD-1B-modelspec.safetensors': 4465933050,
    'SSD-1B.safetensors': 4465671506,
    'model_index.json': 577,
    'scheduler/scheduler_config.json': 474,
    'text_encoder/config.json': 560,
    'text_encoder/model.fp16.safetensors': 246144864,
    'text_encoder/model.safetensors': 492265880,
    'text_encoder_2/config.json': 570,
    'text_encoder_2/model.fp16.safetensors': 1389382880,
    'text_encoder_2/model.safetensors': 2778702976,
    'tokenizer/merges.txt': 524619,
    'tokenizer/special_tokens_map.json': 472,
    'tokenizer/tokenizer_config.json': 737,
    'tokenizer/vocab.json': 1059962,
    'tokenizer_2/merges.txt': 524619,
    'tokenizer_2/special_tokens_map.json': 460,
    'tokenizer_2/tokenizer_config.json': 725,
    'tokenizer_2/vocab.json': 1059962,
    'unet/config.json': 1768,
    'unet/diffusion_pytorch_model.fp16.safetensors': 2662790608,
    'unet/diffusion_pytorch_model.safetensors': 5325459760,
    'vae/config.json': 602,
    'vae/diffusion_pytorch_model.fp16.safetensors': 167335342,
    'vae/diffusion_pytorch_model.safetensors': 334643268,
}

#: The components both repositories' model_index.json name (StableDiffusionXLPipeline)
COMPONENTS = {'scheduler', 'text_encoder', 'text_encoder_2', 'tokenizer', 'tokenizer_2', 'unet', 'vae'}

#: What diffusers 0.38's own download of SDXL with variant='fp16' and use_safetensors=True put in the
#: cache (this workspace's Hugging Face cache after the first real run): the weights of every folder,
#: vae_1_0's included, and no ONNX, OpenVINO, Flax or single-file checkpoint
SDXL_FP16_CACHED = [
    'model_index.json',
    'scheduler/scheduler_config.json',
    'text_encoder/config.json',
    'text_encoder/model.fp16.safetensors',
    'text_encoder_2/config.json',
    'text_encoder_2/model.fp16.safetensors',
    'tokenizer/merges.txt',
    'tokenizer/special_tokens_map.json',
    'tokenizer/tokenizer_config.json',
    'tokenizer/vocab.json',
    'tokenizer_2/merges.txt',
    'tokenizer_2/special_tokens_map.json',
    'tokenizer_2/tokenizer_config.json',
    'tokenizer_2/vocab.json',
    'unet/config.json',
    'unet/diffusion_pytorch_model.fp16.safetensors',
    'vae/config.json',
    'vae/diffusion_pytorch_model.fp16.safetensors',
    'vae_1_0/diffusion_pytorch_model.fp16.safetensors',
]


class _FakeHub:
    """
    Stands in for ``huggingface_hub``: the repository's listing, a cache, and downloads that only record.

    ``model_info`` answers the listing as the real ``ModelInfo``; ``hf_hub_download`` writes
    ``model_index.json`` (the one file the loader reads) and records every other file, which is then
    cached; ``try_to_load_from_cache`` answers a cached file's path, else None. ``before`` runs before
    a download, ``unreachable`` makes ``model_info`` fail as an offline machine does.
    """

    def __init__(self, tmp_path, files, cached=(), unreachable=False):
        """Hold the listing and the files already cached."""
        self.files = files
        self.cached = set(cached)
        self.downloaded = []
        self.before = None
        self.unreachable = unreachable
        self.index = tmp_path / 'model_index.json'
        self.index.write_text(
            json.dumps({'_class_name': 'StableDiffusionXLPipeline', **{c: ['x', 'Y'] for c in COMPONENTS}})
        )

    def model_info(self, repo_id, revision=None, files_metadata=False):
        """The listing at the revision, with sizes."""
        if self.unreachable:
            raise requests.ConnectionError('no route to huggingface.co')
        assert files_metadata is True and revision == IMAGE_MODELS[repo_id]
        return ModelInfo(
            id=repo_id, sha=revision, siblings=[{'rfilename': k, 'size': v} for k, v in self.files.items()]
        )

    def hf_hub_download(self, repo_id, filename, revision=None):
        """Fetch one file at the revision: model_index.json is the written one, any other is recorded."""
        assert revision == IMAGE_MODELS[repo_id]
        if filename == 'model_index.json':
            self.cached.add(filename)
            return str(self.index)
        if self.before is not None:
            self.before(filename)
        self.downloaded.append(filename)
        self.cached.add(filename)
        return f'/cache/{filename}'

    def try_to_load_from_cache(self, repo_id, filename, revision=None):
        """A cached file's path, else None."""
        return f'/cache/{filename}' if filename in self.cached else None


def _prepare_on(monkeypatch, hub, device='cuda:0'):
    """Make prepare run on the fake hub, with nothing to install and ``device`` as the loader's pick."""
    monkeypatch.setattr(imgmod, '_hub', lambda: hub)
    monkeypatch.setattr(ImageGeneratorLoader, '_ensure_dependencies', classmethod(lambda cls: None))
    monkeypatch.setattr(cuda_utils, 'pick_torch_device', lambda: device)


def test_the_files_fetched_are_the_ones_diffusers_downloads_for_the_device():
    """fp16 on CUDA: exactly what diffusers' own download left in the cache; fp32 elsewhere; never a checkpoint or ONNX."""
    assert imgmod._pipeline_files(SDXL_FILES, COMPONENTS, 'fp16') == SDXL_FP16_CACHED
    plain = imgmod._pipeline_files(SDXL_FILES, COMPONENTS, None)
    assert plain == [path.replace('.fp16.', '.') for path in SDXL_FP16_CACHED]
    ssd = imgmod._pipeline_files(SSD_FILES, COMPONENTS, 'fp16')
    assert ssd == [path for path in SDXL_FP16_CACHED if not path.startswith('vae_1_0/')]


def test_prepare_downloads_the_missing_files_smallest_first_and_reports_the_bytes(monkeypatch, tmp_path):
    hub = _FakeHub(tmp_path, SDXL_FILES, cached=['scheduler/scheduler_config.json'])
    _prepare_on(monkeypatch, hub)
    heard = []

    device = ImageGeneratorLoader.prepare(DEFAULT_MODEL, on_load=heard.append, is_cancelled=lambda: False)

    assert device == 'cuda:0'
    missing = [p for p in SDXL_FP16_CACHED if p not in ('model_index.json', 'scheduler/scheduler_config.json')]
    assert sorted(hub.downloaded) == sorted(missing)
    assert hub.downloaded[-1] == 'unet/diffusion_pytorch_model.fp16.safetensors'
    total = sum(SDXL_FILES[p] for p in missing)
    # The total is the Hub's own sizes of the missing files; the count moves after each file and ends on it
    assert heard[0] == LoadProgress(LOAD_DOWNLOADING, done=0, total=total)
    assert [p.total for p in heard] == [total] * (len(missing) + 1)
    assert [p.done for p in heard] == sorted(p.done for p in heard) and heard[-1].done == total
    assert {p.phase for p in heard} == {LOAD_DOWNLOADING}


def test_prepare_downloads_nothing_and_reports_nothing_when_every_file_is_cached(monkeypatch, tmp_path):
    hub = _FakeHub(tmp_path, SDXL_FILES, cached=SDXL_FP16_CACHED)
    _prepare_on(monkeypatch, hub)
    heard = []

    assert ImageGeneratorLoader.prepare(DEFAULT_MODEL, on_load=heard.append) == 'cuda:0'

    assert hub.downloaded == [] and heard == []


def test_prepare_reads_the_cache_alone_when_the_hub_cannot_be_asked(monkeypatch, tmp_path):
    """Offline: nothing is downloaded and the load reads the cache, as diffusers does."""
    hub = _FakeHub(tmp_path, SDXL_FILES, unreachable=True)
    _prepare_on(monkeypatch, hub, device='cpu')
    heard = []

    assert ImageGeneratorLoader.prepare(DEFAULT_MODEL, on_load=heard.append) == 'cpu'

    assert hub.downloaded == [] and heard == []


def test_prepare_refuses_a_model_outside_the_list_before_installing(monkeypatch):
    monkeypatch.setattr(ImageGeneratorLoader, '_ensure_dependencies', classmethod(lambda cls: pytest.fail('installed')))
    with pytest.raises(ValueError, match='not offered'):
        ImageGeneratorLoader.prepare('someone/any-repo')


def test_a_cancel_during_the_download_ends_the_wait_at_once_and_fetches_no_further_file(monkeypatch, tmp_path):
    """The file in flight finishes (nothing can stop it); the next is never started and nothing more is reported."""
    monkeypatch.setattr(imgmod, 'CANCEL_POLL_S', 0.01)
    hub = _FakeHub(tmp_path, SDXL_FILES)
    _prepare_on(monkeypatch, hub)
    flag = {'cancelled': False}
    in_flight = threading.Event()
    release = threading.Event()
    stopped = threading.Event()

    def before(filename):
        """The caller cancels while the third file downloads; that file ends only once the wait has ended."""
        if len(hub.downloaded) == 2:
            flag['cancelled'] = True
            in_flight.set()
            assert release.wait(5)

    def is_cancelled():
        """The request's flag; the download's worker seeing it set is the end of the download."""
        if flag['cancelled'] and threading.current_thread() is not threading.main_thread():
            stopped.set()
        return flag['cancelled']

    hub.before = before
    heard = []

    with pytest.raises(ImageGenerationCancelled, match='resumes'):
        ImageGeneratorLoader.prepare(DEFAULT_MODEL, on_load=heard.append, is_cancelled=is_cancelled)
    # The wait ended while the third file was still downloading
    assert in_flight.is_set() and not release.is_set()
    reported = list(heard)

    release.set()
    assert stopped.wait(5)
    assert len(hub.downloaded) == 3
    assert heard == reported and len(reported) == 3  # before the first file, after the first and the second


def test_the_local_facade_reports_the_download_then_the_load_then_the_steps(monkeypatch, tmp_path):
    pipe = _FakePipeline()
    _local_loader(monkeypatch, pipe)
    hub = _FakeHub(tmp_path, SDXL_FILES)
    _prepare_on(monkeypatch, hub)
    heard = []

    gen = ImageGenerator(on_load=heard.append, is_cancelled=lambda: False)
    steps = []
    gen.generate('a lion', width=512, height=512, steps=2, on_step=lambda s, t: steps.append((s, t)))

    # model_index.json is read before the count: every other file is reported, after one report before the first
    downloads = len(SDXL_FP16_CACHED) - 1
    assert [p.phase for p in heard] == [LOAD_DOWNLOADING] * (1 + downloads) + [LOAD_LOADING]
    assert len(hub.downloaded) == downloads
    assert heard[-1] == LoadProgress(LOAD_LOADING, device='cuda:0')
    assert steps == [(1, 2), (2, 2)]
    gen.disconnect()


def test_a_cancel_after_the_download_loads_nothing(monkeypatch, tmp_path):
    _local_loader(monkeypatch, _FakePipeline())
    monkeypatch.setattr(ImageGeneratorLoader, 'load', staticmethod(lambda *a, **kw: pytest.fail('loaded')))
    _prepare_on(monkeypatch, _FakeHub(tmp_path, SDXL_FILES, cached=SDXL_FP16_CACHED))

    with pytest.raises(ImageGenerationCancelled):
        ImageGenerator(is_cancelled=lambda: True)


def test_a_cancel_during_the_local_load_releases_this_facades_hold_and_keeps_the_others(monkeypatch):
    """Cancelled while the weights load: no generator comes back, its hold is let go, another facade's stays."""
    pipe = _FakePipeline()
    other = _local(monkeypatch, pipe)
    flag = {'cancelled': False}
    handles = []
    real_acquire = imgmod.acquire

    def acquire(*args, **kwargs):
        """The real acquire; the handle is kept to see whether it was released."""
        handles.append(real_acquire(*args, **kwargs))
        return handles[-1]

    monkeypatch.setattr(imgmod, 'acquire', acquire)

    def on_load(progress):
        """The cancel comes as the load onto the device begins, after the check before it."""
        if progress.phase == LOAD_LOADING:
            flag['cancelled'] = True

    with pytest.raises(ImageGenerationCancelled):
        ImageGenerator(on_load=on_load, is_cancelled=lambda: flag['cancelled'])

    [handle] = handles
    assert handle.model is None, "the cancelled facade's hold on the weights is released"
    assert other.generate('a fox', width=512, height=512, steps=1)
    other.disconnect()


def test_under_a_model_server_the_load_is_reported_once_as_remote(monkeypatch):
    """The server's download and load cannot be seen from here: one honest phase, before the load is asked."""
    captured = {}
    heard = []
    monkeypatch.setattr(imgmod, 'get_model_server_address', lambda: 'localhost:5590')
    monkeypatch.setattr(imgmod, 'ModelClient', _fake_client_factory(captured))

    gen = ImageGenerator(on_load=lambda progress: heard.append((progress, len(captured.get('loads', [])))))

    assert heard == [(LoadProgress(LOAD_REMOTE), 0)]
    assert captured['loads'] == [(DEFAULT_MODEL, 'image_generation', None)]
    gen.disconnect()
