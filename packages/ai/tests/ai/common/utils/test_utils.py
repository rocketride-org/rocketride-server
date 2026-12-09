# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Unit tests for ``ai.common.utils.safe_str``.

This is the shared `safe_str` used by every node-side agent driver
(`agent_langchain`, `agent_deepagent`, `agent_crewai`, `agent_rocketride`).
The `ai` package keeps a separate, internal `safe_str` in
``ai.common.agent._internal.utils`` for agent runtime use; the two are
unrelated.

Run with::

    pytest packages/ai/tests/ai/common/utils/test_utils.py -v
"""

from __future__ import annotations

from ai.common.utils import safe_str


class TestSafeStr:
    def test_none_returns_empty_string(self):
        assert safe_str(None) == ''

    def test_int_stringified(self):
        assert safe_str(42) == '42'

    def test_object_whose_str_raises_returns_empty(self):
        # Defensive contract: a malformed __str__ must not propagate. This is
        # the whole reason this helper exists — agent transcript code calls
        # it on arbitrary LLM-driven objects.
        class _Broken:
            def __str__(self):
                raise RuntimeError('boom')

        assert safe_str(_Broken()) == ''
