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
LlamaParse save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``: the mode selector typed), and the semantic check
reads the advanced JSON block, which the schema can only see as text, against
the options the node passes to LlamaParse (``options``). Validation is local:
the node holds no key (its service declares a ``llamaparse`` credential, and a
connection's key is tested in Agent Connections), so nothing here imports the
SDK, installs a package or calls LlamaParse.
"""

from typing import List

from rocketlib import IValidatorBase, warning

from .options import option_problems, parse_advanced_block


def advanced_config_problems(text: str) -> List[str]:
    """
    Report what is wrong with an advanced configuration block: its JSON, or an option the node will not pass.

    The same block is refused at the call's start (``parser.llama_parse_args``)
    with the same sentences, so a pipe saved with a warning here does not run.

    Args:
        text: The JSON text of the block.

    Returns:
        list: Human-readable problems; empty when the block is usable.
    """
    # A blank block is an empty object at run time, so it is no problem here
    try:
        parsed = parse_advanced_block(text)
    except ValueError as e:
        return [str(e)]
    return option_problems(parsed)


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the advanced JSON block."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config and, unless ``syntaxOnly``, the advanced block.

        Syntax only: nothing here leaves the process (no SDK client, no
        install, no request); a refused key is named at the first parse.

        Args:
            syntaxOnly (bool): True checks the shape only.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        self.config
        # The mode and the advanced block are params, which self.config refuses: the stored values are in the full view
        config = self._resolved()
        if syntaxOnly or config.configMode != 'advanced':
            return
        for problem in advanced_config_problems(config.advanced_config):
            warning(f'LlamaParse: {problem}')
