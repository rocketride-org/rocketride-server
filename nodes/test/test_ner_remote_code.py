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
The NER node's model loader, with the real transformers library: a model whose config names classes of its own
(``auto_map``) is refused with its repository code off, in words naming the model and the settings.

The library comes the way the node gets it when it loads a model: the loader's own ``depends()`` (transformers) and
``ai.common.torch`` (torch). The model is a local folder holding only a config, so nothing is downloaded and no code
of its own exists to run. The case is skipped, naming why, only when the libraries cannot be installed here.
"""

import json

import pytest

from ai.common.models.transformers.transformers import TransformersLoader


@pytest.fixture(scope='module')
def real_library():
    """The loader's transformers and torch, installed as it installs them; a skip naming why when they cannot be."""
    try:
        TransformersLoader._ensure_dependencies()
        import transformers  # noqa: F401
        from ai.common.torch import torch  # noqa: F401
    except Exception as e:  # noqa: BLE001 - the reason is the skip's text
        pytest.skip(f'transformers or torch could not be installed or imported here: {e}')


def test_a_local_model_whose_config_names_its_own_classes_is_refused_by_the_real_library(
    real_library, tmp_path, monkeypatch
):
    """No network: the config's auto_map names a class of its own; with the flag off the library refuses, and the
    loader says so in its words. Without that sentence the load still fails, closed: the library refuses anyway.
    """
    monkeypatch.delenv('RR_TRUSTED_MODEL_CODE', raising=False)
    (tmp_path / 'config.json').write_text(
        json.dumps(
            {
                'model_type': 'custom-test',
                'auto_map': {'AutoConfig': 'its_code.TheConfig', 'AutoModel': 'its_code.TheModel'},
            }
        ),
        encoding='utf-8',
    )
    monkeypatch.setattr(TransformersLoader, '_load_tokenizer', staticmethod(lambda name: None))

    with pytest.raises(ValueError) as refused:
        TransformersLoader._load_model(str(tmp_path), 'cpu', None, [], None)

    said = str(refused.value)
    assert said.startswith(f'The model {tmp_path} needs to run code from its own repository, which is not allowed')
    assert "the node's Model setting" in said and 'RR_TRUSTED_MODEL_CODE' in said
