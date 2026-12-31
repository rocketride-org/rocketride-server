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
The two preprocessors' flush may run more than once per object.

Each flush chunks only the input that arrived after the previous one, a flush
with nothing new emits nothing, and chunk and table ids run on across the
flushes of one object (a store replaces an object's chunks when it sees chunk 0
again). The splitter and the LLM are stand-ins: no model, no provider. The
documents are recorded through stand-ins for ``Doc`` and ``DocMetadata``, which
would otherwise read the engine's current object.
"""

from __future__ import annotations

import importlib
from types import SimpleNamespace


class _Metadata:
    """Stand-in for ``DocMetadata``: keeps the fields it is given."""

    tableId = 0  # DocMetadata's default

    def __init__(self, owner=None, **fields):
        """Keep the fields; the owning instance is not read."""
        self.__dict__.update(fields)

    def model_copy(self):
        """An independent copy, as the pydantic model gives."""
        return _Metadata(**self.__dict__)


class _Doc:
    """Stand-in for ``Doc``: content and metadata."""

    def __init__(self, page_content='', type='Document', metadata=None):
        """Keep the content and its metadata."""
        self.page_content = page_content
        self.metadata = metadata


def _recorded(monkeypatch, node: str):
    """Import a node's instance module with its documents recorded by the stand-ins."""
    module = importlib.import_module(f'nodes.{node}.IInstance')
    monkeypatch.setattr(module, 'DocMetadata', _Metadata)
    monkeypatch.setattr(module, 'Doc', _Doc)
    return module


def _ids(batches, field: str) -> list:
    """One metadata field of every document written, batch after batch."""
    return [getattr(doc.metadata, field) for batch in batches for doc in batch]


# ==== preprocessor_langchain =====================================================


def _langchain(monkeypatch):
    """An opened langchain preprocessor whose splitter splits on spaces; returns it, the texts split and the batches written."""
    module = _recorded(monkeypatch, 'preprocessor_langchain')
    split, written = [], []

    # The splitter records what it is given; the engine side records each write
    def process(text):
        split.append(text)
        return text.split()

    inst = module.IInstance()
    inst.IGlobal = SimpleNamespace(preprocessor_for=lambda settings: SimpleNamespace(process=process))
    inst._settings = SimpleNamespace()
    inst.instance = SimpleNamespace(writeDocuments=written.append)
    inst.open(None)
    return inst, split, written


def test_langchain_splits_each_text_once_however_often_it_is_flushed(monkeypatch):
    """Two flushes in a row split once; a third splits only what arrived after them, ids running on."""
    inst, split, written = _langchain(monkeypatch)

    # The first flush splits the text; the second has nothing new and does nothing
    inst.writeText('alpha beta')
    inst.flush()
    inst.flush()
    assert split == ['alpha beta\n']
    assert [[doc.page_content for doc in batch] for batch in written] == [['alpha', 'beta']]

    # Later text is split alone, and its chunk ids follow the first flush's
    inst.writeText('gamma')
    inst.flush()
    assert split == ['alpha beta\n', 'gamma\n']
    assert _ids(written, 'chunkId') == [0, 1, 2]


def test_langchain_flush_without_any_text_emits_nothing(monkeypatch):
    """An object that sent no text is not split and writes nothing, however often it is flushed."""
    inst, split, written = _langchain(monkeypatch)
    inst.flush()
    inst.flush()
    assert (split, written) == ([], [])


def test_langchain_gives_each_table_its_own_id(monkeypatch):
    """Every chunk of a table carries that table's id, and text flushed between tables does not reset the count."""
    inst, split, written = _langchain(monkeypatch)
    inst.writeTable('a b')
    inst.writeText('x')
    inst.flush()
    inst.writeTable('c d')
    assert [doc.metadata.tableId for batch in written for doc in batch if doc.metadata.isTable] == [0, 0, 1, 1]


# ==== preprocessor_code ==========================================================


def test_code_gives_each_table_its_own_id(monkeypatch):
    """Every chunk of a table carries that table's id, and text between tables does not reset the count."""
    module = _recorded(monkeypatch, 'preprocessor_code')
    written = []
    inst = module.IInstance()
    inst.IGlobal = SimpleNamespace(preprocessor=SimpleNamespace(process=lambda text, language: text.split()))
    inst._settings = SimpleNamespace(language='python')
    inst.instance = SimpleNamespace(writeDocuments=written.append)
    inst.open(None)

    inst.writeTable('a b')
    inst.writeText('x')
    inst.writeTable('c d')
    assert [doc.metadata.tableId for batch in written for doc in batch if doc.metadata.isTable] == [0, 0, 1, 1]


# ==== preprocessor_llm ===========================================================


class _LLM:
    """Stand-in for ``IInvokeLLM``: each request is a tuple naming what it asks."""

    GetContextLength = staticmethod(lambda: ('context',))
    GetOutputLength = staticmethod(lambda: ('output',))
    GetTokenCounter = staticmethod(lambda: ('counter',))
    Ask = staticmethod(lambda question: ('ask', question))


class _Question:
    """Stand-in for ``Question``: keeps the context it was given."""

    def __init__(self, **kwargs):
        """Start with no context."""
        self.context = []
        self.expectJson = False

    def addInstruction(self, *args):
        """Instructions do not matter here."""

    def addExample(self, *args):
        """Examples do not matter here."""

    def addContext(self, text):
        """Keep the context."""
        self.context.append(text)

    def getPrompt(self):
        """The prompt, measured once for the base size."""
        return ' '.join(self.context)


def _llm(monkeypatch):
    """An opened LLM preprocessor over a stand-in model; returns it, the texts asked about and the batches written."""
    module = _recorded(monkeypatch, 'preprocessor_llm')
    monkeypatch.setattr(module, 'IInvokeLLM', _LLM)
    monkeypatch.setattr(module, 'Question', _Question)
    asked, written = [], []

    def invoke(request):
        # The sizes and the token counter first, then one answer per text chunk asked
        kind = request[0]
        if kind == 'context':
            return 100000
        if kind == 'output':
            return 10000
        if kind == 'counter':
            return lambda text: len(text.split())
        asked.append(request[1].context)
        return SimpleNamespace(getJson=lambda: {'chunks': [{'content': f'chunk {len(asked)}'}]})

    inst = module.IInstance()
    inst._settings = SimpleNamespace(numberOfTokens=512)
    inst.instance = SimpleNamespace(invoke=invoke, writeDocuments=written.append)
    inst.beginInstance()
    inst.open(None)
    return inst, asked, written


def test_llm_chunks_each_text_once_however_often_it_is_flushed(monkeypatch):
    """Two flushes in a row ask the model once; a third asks only about what arrived after them."""
    inst, asked, written = _llm(monkeypatch)

    # The first flush chunks the text and the table; the second has nothing new: no call, no write
    inst.writeText('the first document')
    inst.writeTable('| a | b |')
    inst.flush()
    inst.flush()
    assert asked == [['the first document']]
    assert [[doc.page_content for doc in batch] for batch in written] == [['| a | b |', 'chunk 1']]

    # Later input is chunked alone; chunk and table ids follow the first flush's
    inst.writeText('the second document')
    inst.writeTable('| c | d |')
    inst.flush()
    assert asked == [['the first document'], ['the second document']]
    assert _ids(written, 'chunkId') == [0, 1, 2, 3]
    assert [doc.metadata.tableId for batch in written for doc in batch if doc.metadata.isTable] == [0, 1]


def test_llm_flush_without_any_input_asks_and_writes_nothing(monkeypatch):
    """An object that sent nothing makes no model call and writes nothing, however often it is flushed."""
    inst, asked, written = _llm(monkeypatch)
    inst.flush()
    inst.flush()
    assert (asked, written) == ([], [])
