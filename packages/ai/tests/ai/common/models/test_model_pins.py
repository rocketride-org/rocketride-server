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

"""Unit tests for ai.common.model_pins: the one list of pinned models the image loader and a model server's guard read."""

import ast
import re
import sys
from pathlib import Path

import pytest

import ai.common.model_pins as model_pins
import ai.common.models.vision.image_generation as imgmod


def test_image_loader_reads_the_one_list():
    """The loader's IMAGE_MODELS is the model_pins mapping itself, not a copy of it."""
    assert imgmod.IMAGE_MODELS is model_pins.IMAGE_MODELS


def test_every_image_model_has_a_full_commit():
    """Each model is pinned to a full 40-hex commit sha: a guard admits nothing at a branch or a short sha."""
    assert model_pins.IMAGE_MODELS
    for model, revision in model_pins.IMAGE_MODELS.items():
        assert re.fullmatch(r'[0-9a-f]{40}', revision), model


def test_the_list_is_read_only():
    """No reader can move a pin for the others: the shared mapping refuses writes."""
    with pytest.raises(TypeError):
        model_pins.IMAGE_MODELS['attacker/huge-repo'] = 'a' * 40


def test_imports_only_the_standard_library():
    """The module imports nothing outside the standard library, so a model server's guard reads it cheaply."""
    tree = ast.parse(Path(model_pins.__file__).read_text(encoding='utf-8'))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split('.')[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, 'no relative import: the module must not load its package siblings'
            imported.add(node.module.split('.')[0])
    assert imported <= set(sys.stdlib_module_names)
