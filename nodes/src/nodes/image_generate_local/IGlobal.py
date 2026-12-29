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
Global handler for the local image generation node.

The model is a per-call parameter, so the control keeps one ``ImageGenerator``
facade (``ai.common.models``) per model a call has asked for, built on first
use. The facade is the model server's client for that model when the engine
runs with ``--modelserver``, else the process's one copy of that model's
pipeline, shared with every other control (``ai.common.models.shared``). The
facade's fixed model list bounds the map.

Nothing here imports torch or diffusers: a hosted engine refuses them in node
code, and the facade reaches them only in local mode, inside its loader.
"""

import threading
from typing import Callable, Dict, Optional

from rocketlib import IGlobalBase, warning
from ai.common.models import ImageGenerationCancelled, ImageGenerator
from ai.common.models.vision.image_generation import CANCEL_POLL_S, LoadProgress


class IGlobal(IGlobalBase):
    """The control's state: one ``ImageGenerator`` facade per model a call has asked for."""

    def beginGlobal(self):
        """Prepare the per-model facades, built on first use (a local load downloads gigabytes)."""
        self._lock = threading.Lock()
        self._generators: Dict[str, ImageGenerator] = {}
        self._build_locks: Dict[str, threading.Lock] = {}

    def _build_lock(self, model: str) -> threading.Lock:
        """
        The lock one model's facade is built under.

        ``self._lock`` guards only the maps; a build runs under its own model's
        lock, so a call for a model already built never waits on another
        model's load.

        Args:
            model: The model id.

        Returns:
            That model's build lock.
        """
        with self._lock:
            return self._build_locks.setdefault(model, threading.Lock())

    def built(self, model: str) -> Optional[ImageGenerator]:
        """
        The facade of one model when a call has already built it, else None.

        Args:
            model: The model id.

        Returns:
            The facade, or None.
        """
        with self._lock:
            return self._generators.get(model)

    def generator_for(
        self,
        model: str,
        *,
        on_load: Optional[Callable[[LoadProgress], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> ImageGenerator:
        """
        The facade of one model, built on first use.

        A facade whose load fails or is cancelled is never cached (a refused
        model-server load closes its own connection), so the next call tries
        again; a cancelled download resumes there. A call that waits while
        another builds the model hears nothing of that load, and sees its own
        cancel while it waits.

        Args:
            model: The model id; one of the facade's ``IMAGE_MODELS``.
            on_load: Hears the phases of the load this call makes (``ImageGenerator``'s ``on_load``).
            is_cancelled: The caller's cancel: it stops this call's download, or its wait for another's build.

        Returns:
            The facade.

        Raises:
            ValueError: The model is not one the facade offers.
            ImageGenerationCancelled: The caller cancelled before the facade was ready.
            Exception: The model server refused the load, or the local download or load failed.
        """
        generator = self.built(model)
        if generator is not None:
            return generator
        lock = self._build_lock(model)
        while not lock.acquire(timeout=CANCEL_POLL_S):
            if is_cancelled is not None and is_cancelled():
                raise ImageGenerationCancelled('The image request was cancelled while another call loaded the model')
        try:
            # Another call for this model may have built it while this one waited
            generator = self.built(model)
            if generator is None:
                # device=None: the model server when --modelserver is set, else local
                generator = ImageGenerator(model_name=model, device=None, on_load=on_load, is_cancelled=is_cancelled)
                with self._lock:
                    self._generators[model] = generator
            return generator
        finally:
            lock.release()

    def endGlobal(self):
        """Disconnect every facade: a local one releases its shared pipeline, a remote one closes its connection."""
        generators, self._generators = self._generators, {}
        self._build_locks = {}
        for model, generator in generators.items():
            try:
                generator.disconnect()
            except Exception as e:  # one facade failing to release must not keep the others from releasing
                warning(f'image_generate_local: releasing {model} failed: {type(e).__name__}: {e}')
        self._lock = None
