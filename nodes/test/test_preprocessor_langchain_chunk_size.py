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
The LangChain preprocessor's chunk size, overlap and length measure reach the splitter.

Every splitter the node offers names only its own options in its constructor
and passes ``chunk_size``, ``chunk_overlap`` and ``length_function`` on to
``TextSplitter`` through ``**kwargs``. Filtering the arguments by the names in
the constructor dropped all three, so every splitter chunked at ``TextSplitter``'s
default of 4000 characters with an overlap of 200, whatever the node said.

The real langchain_text_splitters classes are used. The NLTK and spaCy
splitters install their own packages when the node builds them, so for those
two only the arguments are checked; the other four split real text.
"""

from __future__ import annotations

import importlib

import langchain_text_splitters
import pytest

#: Every splitter class the node's schema offers
_SPLITTERS = (
    'RecursiveCharacterTextSplitter',
    'CharacterTextSplitter',
    'MarkdownTextSplitter',
    'LatexTextSplitter',
    'NLTKTextSplitter',
    'SpacyTextSplitter',
)

#: The splitters that need no package of their own to be built
_BUILT_HERE = _SPLITTERS[:4]

#: Far below TextSplitter's own default of 4000, so a dropped size shows
_SIZE = 120


def _module():
    """The node's preprocessor module."""
    return importlib.import_module('nodes.preprocessor_langchain.langchain')


def _preprocessor(splitter: str, mode: str = 'strlen'):
    """The node's preprocessor for ``splitter``, sized at :data:`_SIZE` in ``mode``."""
    module = _module()
    return module.PreProcessor(
        'preprocessor_langchain', {'splitter': splitter, 'mode': mode, 'strlen': _SIZE, 'tokens': _SIZE}
    )


def _text() -> str:
    """Paragraphs of words, far longer than :data:`_SIZE` and with a break every few words."""
    paragraph = ' '.join(f'word{i}' for i in range(12))
    return '\n\n'.join([paragraph] * 60)


@pytest.mark.parametrize('splitter', _SPLITTERS)
def test_every_splitter_is_given_the_size_the_overlap_and_the_measure(splitter):
    """The arguments the node passes reach each real splitter class, which takes them through ``**kwargs``."""
    module = _module()
    preprocessor = module.PreProcessor.__new__(module.PreProcessor)
    measure = object()
    kwargs = {'chunk_size': _SIZE, 'chunk_overlap': 0, 'length_function': measure}

    passed = preprocessor._filter_kwargs_for(getattr(langchain_text_splitters, splitter), kwargs)

    assert passed == kwargs


def test_a_constructor_without_kwargs_still_gets_only_what_it_names():
    """A class whose constructor takes no ``**kwargs`` is still given only the options it names."""

    class _Named:
        def __init__(self, chunk_size: int) -> None:
            self.chunk_size = chunk_size

    module = _module()
    preprocessor = module.PreProcessor.__new__(module.PreProcessor)

    assert preprocessor._filter_kwargs_for(_Named, {'chunk_size': 5, 'chunk_overlap': 0}) == {'chunk_size': 5}


@pytest.mark.parametrize('splitter', _BUILT_HERE)
def test_every_chunk_honours_a_small_chunk_size(splitter):
    """Each built splitter keeps every chunk within the node's size, not TextSplitter's 4000."""
    chunks = _preprocessor(splitter).process(_text())

    assert len(chunks) > 1
    assert max(len(chunk) for chunk in chunks) <= _SIZE


@pytest.mark.parametrize('splitter', _BUILT_HERE)
def test_the_splitter_measures_with_the_nodes_mode(splitter):
    """In token mode the splitter measures with the node's token estimate, not ``len``."""
    preprocessor = _preprocessor(splitter, mode='tokens')
    splitter_instance = preprocessor._preprocessor

    assert splitter_instance._length_function == preprocessor._getEmbeddingLength
    assert (splitter_instance._chunk_size, splitter_instance._chunk_overlap) == (_SIZE, 0)
