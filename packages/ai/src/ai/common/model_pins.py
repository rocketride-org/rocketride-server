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
The models that load only at a pinned commit, with that commit: the one list both sides of a load read.

- :data:`IMAGE_MODELS`: the text-to-image models offered, each with the commit it loads at. The
  engine's image loader (``ai.common.models.vision.image_generation``) loads only these, at these
  commits, and sends that commit to a model server; a model server's request guard admits only
  these, at these commits, for the ``image_generation`` loader.

This module imports nothing but the standard library: a model server's request guard reads it
without loading ``ai.common.models``, whose package imports every loader and its dependencies.
"""

from types import MappingProxyType
from typing import Mapping

#: The image models offered: model id -> the commit it loads at (Hugging Face API ``sha``, read 2026-12-24).
#: No other id loads, so a caller cannot make a GPU download an arbitrary repository. Both are
#: ``StableDiffusionXLPipeline`` repositories (their ``model_index.json``) and run no repository code.
#: Read-only: every reader shares this one mapping, so none can move a pin for the others.
IMAGE_MODELS: Mapping[str, str] = MappingProxyType(
    {
        # License: openrail++
        'stabilityai/stable-diffusion-xl-base-1.0': '462165984030d82259a11f4367a4eed129e94a7b',
        # License: apache-2.0
        'segmind/SSD-1B': '60987f37e94cd59c36b1cba832b9f97b57395a10',
    }
)
