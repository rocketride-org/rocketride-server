# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Reducto parser's log names what it extracted by size, never by content.

The text and the tables are a caller's document: they go to the pipeline, and
only their sizes go to the engine log, even at the debug level.
"""

from __future__ import annotations

import importlib
from types import SimpleNamespace

#: Words that must never reach the log: a caller's document.
SECRET_TEXT = 'Patient Jane Roe, born 1980-04-02, diagnosis F32.1'
SECRET_TABLE = '| Account | Balance |\n| DE89 3704 0044 | 12,345.67 |'


def _response() -> SimpleNamespace:
    """A parse response as the Reducto SDK returns it: one chunk, a text block and a table block."""
    blocks = [
        SimpleNamespace(type='Text', content=SECRET_TEXT),
        SimpleNamespace(type='Table', content=SECRET_TABLE),
    ]
    return SimpleNamespace(result=SimpleNamespace(chunks=[SimpleNamespace(blocks=blocks)]))


def test_the_extracted_text_and_tables_reach_the_caller_and_only_their_sizes_reach_the_log(monkeypatch):
    parser_module = importlib.import_module('nodes.reducto.parser')
    logged: list[str] = []
    monkeypatch.setattr(parser_module, 'debug', lambda message: logged.append(message))
    parser = parser_module.Parser.__new__(parser_module.Parser)

    text, tables = parser.extract_content(_response())

    assert SECRET_TEXT in text and tables == [SECRET_TABLE]
    assert logged, 'the parser logged nothing at all'
    leaked = [line for line in logged if 'Jane Roe' in line or 'DE89' in line or 'F32.1' in line]
    assert leaked == []
    assert any(f'{len(text)} chars of text, 1 table(s)' in line for line in logged)
