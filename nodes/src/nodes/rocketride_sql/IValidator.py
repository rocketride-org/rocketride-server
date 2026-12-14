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
RocketRide SQL save-time validation: the configuration alone.

The engine imports this module alone in CONFIG mode. The node reaches its
database only through the database door at run time, so nothing here
connects, reads a DSN or reads the environment: the resolver checks the
stored configuration against the schema, and the ``scope`` setting is
checked to be a scope word the door takes. A value that is none is a
validation error, as it was when the setting was an enum the resolver held
it to (``org``, ``team``, ``user``); the resolver does not hold a string to
its ``pattern``, so the check is made here.
"""

from rocketlib import ConfigError, IValidatorBase

from ai.common.door_scope_words import scope_problem


class IValidator(IValidatorBase):
    """The resolver's schema check, then the scope word; never a connection."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored configuration; nothing is connected either way.

        The scope word is checked in both modes: it is part of the shape, as the
        resolver's enum check of the old setting was, and reaches no network.

        Args:
            syntaxOnly (bool): True checks the shape only; the checks here have no network part.

        Raises:
            ConfigError: The stored configuration does not fit the schema, or its scope is no scope word the
                database door takes.
        """
        # Step 1: the schema, through the resolver
        config = self.config
        # Step 2: the scope word the door will be asked for; one it would refuse is an error, as a value outside
        # the old setting's enum was
        problem = scope_problem(config['scope'])
        if problem is not None:
            raise ConfigError(problem)
