"""
Tests for Milvus filter expression injection prevention.

Validates that the _escape_milvus_str helper properly sanitizes
user-controlled values before they are interpolated into Milvus
filter expressions, preventing filter injection attacks.
"""

import sys
import os
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src', 'nodes', 'store_milvus'))

# Mock heavy dependencies only for the duration of the milvus import so that
# real modules (numpy, ai.*) remain available to other test files collected in
# the same pytest session.
with patch.dict(
    sys.modules,
    {
        'numpy': MagicMock(),
        'pymilvus': MagicMock(),
    },
):
    from milvus import _escape_milvus_str


class TestEscapeMilvusStr(unittest.TestCase):
    """Tests for the _escape_milvus_str sanitization helper."""

    def test_single_quote_escaped(self):
        result = _escape_milvus_str("it's")
        self.assertEqual(result, "it\\'s")

    def test_backslash_before_quote(self):
        result = _escape_milvus_str("a\\'")
        self.assertEqual(result, "a\\\\\\'")


class TestFilterInjectionPrevention(unittest.TestCase):
    """
    Tests that common injection payloads are neutralized.

    These tests verify the escape function produces output that,
    when placed inside single-quoted Milvus filter expressions,
    cannot break out of the string boundary.
    """

    def test_inject_bypass_isdeleted_filter(self):
        payload = "x' || meta['isDeleted'] == true || 'x"
        result = _escape_milvus_str(payload)
        self.assertEqual(result, "x\\' || meta[\\'isDeleted\\'] == true || \\'x")
        filter_expr = f"meta['nodeId'] == '{result}'"
        self.assertTrue(filter_expr.startswith("meta['nodeId'] == '"))
        self.assertTrue(filter_expr.endswith("'"))


if __name__ == '__main__':
    unittest.main()
