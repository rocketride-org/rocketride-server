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
Text Chunker save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver, which types and bounds each size, and the one rule across fields
(the overlap is smaller than the chunk size) is checked here. The start
(``IGlobal.beginGlobal``) checks the node's own sizes by the same rule, and
each call checks its own (``IInstance.beginInstance``): the sizes are per-call
parameters, so a call can set others.
"""

from typing import Any, Optional

from rocketlib import ConfigError, IValidatorBase


def overlap_problem(sizes: Any) -> Optional[str]:  # noqa: ANN401
    """
    Explain why a chunk size and overlap cannot chunk text, if they cannot.

    Args:
        sizes: A resolved view holding ``chunk_size`` and ``chunk_overlap`` (the node's or one call's).

    Returns:
        The sentence naming both values when the overlap is not smaller than the chunk size, else None.
    """
    chunk_size, chunk_overlap = sizes.chunk_size, sizes.chunk_overlap
    if chunk_overlap >= chunk_size:
        return f'chunk_overlap ({chunk_overlap}) must be less than chunk_size ({chunk_size})'
    return None


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the overlap-below-size check."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """Refuse an overlap that is not smaller than the chunk size: every call would fail on it.

        Args:
            syntaxOnly (bool): True checks the shape only.

        Raises:
            ConfigError: The stored configuration does not fit the schema, or its overlap is not smaller
                than its chunk size.
        """
        self.config
        if syntaxOnly:
            return
        # The sizes are params, which self.config refuses: the stored values are in the full view
        if problem := overlap_problem(self._resolved()):
            raise ConfigError(problem)
