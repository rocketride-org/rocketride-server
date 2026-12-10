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
The LangChain preprocessor passes a splitter the options its parent classes take.

LangChain's splitters declare their own options plus ``**kwargs`` and hand the
size options to ``TextSplitter.__init__`` through it. The classes here are
stand-ins of that shape, so the test needs no LangChain install.
"""

from __future__ import annotations

import importlib
import sys
from types import ModuleType

import pytest


class _Base:
    def __init__(self, chunk_size=4000, chunk_overlap=200, length_function=len):
        pass


class _Child(_Base):
    def __init__(self, separators=None, **kwargs):
        super().__init__(**kwargs)


class _GrandKw(_Child):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)


class _Closed(_Base):
    def __init__(self, x=None):
        super().__init__()


@pytest.fixture
def filter_kwargs(monkeypatch):
    fake = ModuleType('langchain_text_splitters')
    fake.TextSplitter = _Base
    monkeypatch.setitem(sys.modules, 'langchain_text_splitters', fake)
    monkeypatch.delitem(sys.modules, 'nodes.preprocessor_langchain.langchain', raising=False)
    module = importlib.import_module('nodes.preprocessor_langchain.langchain')
    yield lambda cls, kwargs: module.PreProcessor._filter_kwargs_for(None, cls, kwargs)
    # The module is bound to the fake: never leave it for a later importer
    sys.modules.pop('nodes.preprocessor_langchain.langchain', None)


_KWARGS = dict(chunk_size=50, chunk_overlap=0, length_function=len, separators=['\n'], bogus=1)


def test_parent_options_reach_a_splitter_that_forwards_kwargs(filter_kwargs):
    expected = dict(chunk_size=50, chunk_overlap=0, length_function=len, separators=['\n'])
    assert filter_kwargs(_Child, _KWARGS) == expected
    assert filter_kwargs(_GrandKw, _KWARGS) == expected


def test_walk_stops_at_a_constructor_without_kwargs(filter_kwargs):
    assert filter_kwargs(_Closed, dict(_KWARGS, x=1)) == {'x': 1}
