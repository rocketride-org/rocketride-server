# =============================================================================
# RocketRide Engine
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
Bright Data save-time validation.

The engine imports this module alone in CONFIG mode. The key is the node's
connection's, fetched when the pipeline starts, so nothing here reaches
Bright Data: the check is the schema and that at least one zone is set.
"""

from rocketlib import IValidatorBase, warning


class IValidator(IValidatorBase):
    """Schema check through the resolver, and a warning when neither tool has a zone."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config against the schema.

        Args:
            syntaxOnly (bool): True when only the shape is checked; there is no probe either way.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        # The schema check: a config that does not fit raises ConfigError here
        cfg = self.config
        if not str(cfg.get('unlockerZone') or '').strip() and not str(cfg.get('serpZone') or '').strip():
            warning('set unlockerZone, serpZone or both: each tool needs its own zone')
