# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Kokoro TTS (``kokoro.KPipeline`` / Kokoro-82M): the loader and the user-facing ``Kokoro`` facade.

The loader serves the RocketRide model server and the local path alike. On the
model server the weights download on first use there; GPU placement follows
``allocate_gpu`` like the Whisper and transformers loaders. Locally the
``Kokoro`` facade acquires one pipeline per (repo, language) for the whole
process (``ai.common.models.shared``); the voice is per synthesis.
"""

from __future__ import annotations

import base64
import os
import tempfile
import threading
import wave
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ..base import BaseLoader, ModelClient, get_model_server_address
from ..shared import NO_LOCK, SharedModel, acquire


class KokoroLoader(BaseLoader):
    """Static loader: one ``KPipeline`` per (lang_code, repo_id); voice is per inference."""

    LOADER_TYPE: str = 'kokoro'
    _REQUIREMENTS_FILE = os.path.join(os.path.dirname(__file__), 'requirements_kokoro.txt')
    _DEFAULTS: dict = {'lang_code': 'a', 'repo_id': 'hexgrad/Kokoro-82M'}
    # Kokoro-82M weights (~330 MB fp32) + activations; conservative for GPU placement
    _ESTIMATED_MEMORY_GB: float = 0.55
    # Japanese and Mandarin voices need misaki's language extras; installed only when that language loads
    _LANG_REQUIREMENTS: Dict[str, str] = {'j': 'requirements_kokoro_ja.txt', 'z': 'requirements_kokoro_zh.txt'}

    @classmethod
    def _ensure_language(cls, lang: str) -> None:
        """Install the misaki extra of a Japanese or Mandarin pipeline, and the unidic dictionary Japanese reads."""
        name = cls._LANG_REQUIREMENTS.get(lang)
        if not name:
            return
        from depends import depends

        depends(os.path.join(os.path.dirname(__file__), name))
        if lang != 'j':
            return
        import unidic

        # The unidic wheel ships without its dictionary; misaki's Japanese tagger fails without it
        if not os.path.exists(os.path.join(unidic.DICDIR, 'mecabrc')):
            import subprocess
            import sys

            subprocess.run([sys.executable, '-m', 'unidic', 'download'], check=True)

    @classmethod
    def _ensure_dependencies(cls) -> None:
        """Install kokoro/soundfile via requirements file, then ensure en_core_web_sm is present.

        The spaCy ``en_core_web_sm`` wheel version must match the installed spaCy
        major.minor (it lives on GitHub, not PyPI), so the URL is derived at
        runtime instead of being pinned in a requirements file.
        """
        super()._ensure_dependencies()

        try:
            import en_core_web_sm  # noqa: F401

            return
        except ImportError:
            pass
        try:
            import spacy
        except ImportError:
            return  # KPipeline import will raise a clearer error
        import subprocess
        import sys

        major, minor = spacy.__version__.split('.')[:2]
        model_ver = f'{major}.{minor}.0'
        url = f'https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-{model_ver}/en_core_web_sm-{model_ver}-py3-none-any.whl'
        # NOTE: this download runs in a pip subprocess, which validates TLS with
        # pip's own bundled CA store — it is NOT covered by the ai.common.ssl
        # OS-trust-store injection (that patches this process's `ssl` context
        # only). Behind a TLS-intercepting proxy this fetch can still fail with
        # a cert error even though in-process HTTPS downloads succeed.
        subprocess.run(
            [sys.executable, '-m', 'pip', 'install', url],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    @staticmethod
    def load(
        model_name: str,
        device: Optional[str] = None,
        allocate_gpu: Optional[callable] = None,
        exclude_gpus: Optional[List[int]] = None,
        lang_code: str = 'a',
        repo_id: str = 'hexgrad/Kokoro-82M',
        **kwargs,
    ) -> Tuple[Any, Dict[str, Any], int]:
        """
        Load ``KPipeline`` for Kokoro-82M.

        Server mode: estimate memory, ``allocate_gpu``, then build pipeline on CPU or CUDA
        (sets ``torch.cuda.set_device`` when device name is ``cuda:N``).
        """
        KokoroLoader._ensure_dependencies()

        from kokoro import KPipeline

        exclude_gpus = exclude_gpus or []
        memory_gb = KokoroLoader._ESTIMATED_MEMORY_GB
        gpu_index = -1
        kp_dev: Optional[str] = None

        if allocate_gpu:
            gpu_index, torch_device = allocate_gpu(memory_gb, exclude_gpus)
            if torch_device == 'cpu' or gpu_index < 0:
                kp_dev = 'cpu'
                gpu_index = -1
            elif isinstance(torch_device, str) and torch_device.startswith('cuda'):
                from ai.common.torch import torch

                idx = int(torch_device.split(':')[1]) if ':' in torch_device else 0
                if torch.cuda.is_available():
                    torch.cuda.set_device(idx)
                kp_dev = 'cuda'
            elif torch_device == 'mps':
                kp_dev = 'mps'
            else:
                kp_dev = 'cpu'
                gpu_index = -1
        else:
            if device is None:
                kp_dev = None
            elif isinstance(device, str) and device.startswith('cuda'):
                from ai.common.torch import torch

                idx = int(device.split(':')[1]) if ':' in device else 0
                if torch.cuda.is_available():
                    torch.cuda.set_device(idx)
                kp_dev = 'cuda'
            else:
                kp_dev = device

        lang = str(lang_code or 'a').strip().lower()
        rid = str(repo_id or 'hexgrad/Kokoro-82M').strip()

        KokoroLoader._ensure_language(lang)
        pipeline = KPipeline(lang_code=lang, repo_id=rid, device=kp_dev)

        bundle = {
            'pipeline': pipeline,
            '_lock': threading.Lock(),
        }

        metadata = {
            'model_name': model_name,
            'loader': KokoroLoader.LOADER_TYPE,
            'lang_code': lang,
            'repo_id': rid,
            'estimated_memory_gb': memory_gb,
            'device': kp_dev or 'auto',
        }

        return bundle, metadata, gpu_index

    @staticmethod
    def preprocess(model: Any, inputs: List[Any], metadata: Optional[Dict] = None) -> Dict[str, Any]:
        """Normalize raw inputs into a list of dicts with text, voice, and speed fields."""
        items: List[Dict[str, Any]] = []
        for item in inputs:
            if isinstance(item, dict):
                items.append(
                    {
                        'text': str(item.get('text', '')),
                        'voice': str(item.get('voice', '') or 'af_heart').strip(),
                        'speed': float(item.get('speed', 1) or 1),
                    }
                )
            else:
                items.append({'text': str(item), 'voice': 'af_heart', 'speed': 1.0})
        return {'items': items, 'batch_size': len(items)}

    @staticmethod
    def inference(
        model: Any,
        preprocessed: Dict[str, Any],
        metadata: Optional[Dict] = None,
        stream: Optional[Any] = None,
    ) -> Any:
        """Run Kokoro TTS synthesis for each item and return base64-encoded WAV audio."""
        if hasattr(model, 'model_obj'):
            bundle = model.model_obj
        else:
            bundle = model

        pipeline = bundle.get('pipeline')
        lock = bundle.get('_lock')
        if pipeline is None:
            raise ValueError('Kokoro bundle missing pipeline')

        items_out: List[Dict[str, str]] = []
        ctx = lock if lock is not None else threading.Lock()

        with ctx:
            for row in preprocessed.get('items') or []:
                text = row.get('text') or ''
                voice = row.get('voice') or 'af_heart'
                speed = float(row.get('speed', 1) or 1)
                chunks: List[np.ndarray] = []
                for _gs, _ps, audio in pipeline(text, voice=voice, speed=speed):
                    if audio is None:
                        continue
                    if hasattr(audio, 'detach'):
                        arr = audio.detach().cpu().numpy().astype(np.float32)
                    else:
                        arr = np.asarray(audio, dtype=np.float32)
                    if arr.size == 0:
                        continue
                    if arr.ndim > 1:
                        arr = arr.reshape(-1)
                    chunks.append(arr)
                if not chunks:
                    raise ValueError('Kokoro returned no audio samples')
                audio_arr = np.concatenate(chunks) if len(chunks) > 1 else chunks[0]
                audio_arr = np.clip(audio_arr, -1.0, 1.0)

                fd, wav_path = tempfile.mkstemp(suffix='.wav')
                os.close(fd)
                try:
                    with wave.open(wav_path, 'wb') as wavf:
                        wavf.setnchannels(1)
                        wavf.setsampwidth(2)
                        wavf.setframerate(24000)
                        wavf.writeframes((audio_arr * 32767).astype(np.int16).tobytes())
                    with open(wav_path, 'rb') as f:
                        raw = f.read()
                finally:
                    try:
                        os.remove(wav_path)
                    except OSError:
                        pass

                items_out.append(
                    {
                        'wav_base64': base64.b64encode(raw).decode('ascii'),
                        'mime_type': 'audio/wav',
                    }
                )

        return {'items': items_out}

    @staticmethod
    def postprocess(
        model: Any,
        raw_output: Any,
        batch_size: int,
        output_fields: List[str],
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """Filter each inference item to only the requested output_fields."""
        items = raw_output.get('items') if isinstance(raw_output, dict) else None
        if not items:
            return [{} for _ in range(batch_size)]

        results: List[Dict[str, Any]] = []
        for item in items:
            row = {k: item[k] for k in output_fields if k in item}
            results.append(row)
        return results


class Kokoro:
    """
    User-facing Kokoro TTS for one language: the model server when ``--modelserver`` is set, else local.

    Locally the language's pipeline is the process's one copy (``ai.common.models.shared``),
    shared by every control that speaks that language; ``KokoroLoader.inference`` serializes
    synthesis on it. Both paths return the same WAV bytes (24 kHz mono, 16-bit).
    """

    # Its use of the shared local weights, and their inference lock (none under a model server)
    _shared: Optional[SharedModel] = None
    lock: Any = NO_LOCK

    def __init__(self, lang_code: str = 'a', repo_id: str = 'hexgrad/Kokoro-82M', device: Optional[str] = None) -> None:
        """
        Load (or attach to) one language's Kokoro pipeline.

        Args:
            lang_code: The Kokoro language code (the first letter of a voice).
            repo_id: The Hugging Face repository of the weights.
            device: The device (None: the loader's choice; ``'server'``: the model server).

        Raises:
            Exception: The model server refused the load, or the local load failed.
        """
        self.lang_code = lang_code
        self.repo_id = repo_id
        options = {'lang_code': lang_code, 'repo_id': repo_id}
        server_addr = get_model_server_address()
        self._proxy_mode = bool(server_addr) and (device is None or device == 'server')

        if self._proxy_mode:
            # The model server holds the weights; a refused load leaves no half-open connection
            self._client = ModelClient(server_addr)
            try:
                self._client.load_model(model_name=repo_id, model_type=KokoroLoader.LOADER_TYPE, loader_options=options)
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
            self._shared = acquire(
                KokoroLoader,
                repo_id,
                device=device if device != 'server' else None,
                **options,
                owner=self,
            )
            self._bundle, self._metadata = self._shared.model, self._shared.metadata
            self.lock = self._shared.lock

    def synthesize(self, text: str, voice: str, speed: float = 1.0) -> bytes:
        """
        Speak ``text`` in ``voice``.

        Args:
            text: The text to speak.
            voice: The Kokoro voice (its first letter is this facade's language).
            speed: The speech rate (1 = normal).

        Returns:
            The WAV file's bytes.

        Raises:
            ValueError: No audio came back.
        """
        inputs = [{'text': text, 'voice': voice, 'speed': speed}]
        if self._proxy_mode:
            body = self._client.send_command('rrext_ms_inference', {'inputs': inputs, 'output_fields': ['wav_base64']})
            rows = body.get('result') or []
        else:
            preprocessed = KokoroLoader.preprocess(self._bundle, inputs, self._metadata)
            raw = KokoroLoader.inference(self._bundle, preprocessed, self._metadata)
            rows = KokoroLoader.postprocess(self._bundle, raw, 1, ['wav_base64'])
        if not rows or not rows[0].get('wav_base64'):
            raise ValueError('Kokoro returned no audio')
        return base64.b64decode(rows[0]['wav_base64'])

    def disconnect(self) -> None:
        """Release the shared local pipeline, or close the model-server connection."""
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
