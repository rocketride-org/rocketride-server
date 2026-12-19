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
Text Output save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), the syntax check is the share's own rules, and,
unless only the syntax is asked for, a probe signs in and verifies the share.
"""

from rocketlib import IValidatorBase, warning

from .smb import SmbTarget


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the share's rules, then a probe of the share."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config and, unless ``syntaxOnly``, sign in and verify the share.

        Args:
            syntaxOnly (bool): if true, then do not connect, but only validate the syntax of parameters.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
            ValueError: A setting is missing or not valid.
            Exception: The probe was refused for a reason that is a configuration mistake.
        """
        target = SmbTarget(self.config)
        target.check_settings()
        if syntaxOnly:
            return
        try:
            target.probe()
        except ValueError:
            raise
        except Exception as e:
            if SmbTarget.is_smb_config_error(e):
                raise
            # Not bad config, so do not reject it. Validation also runs on
            # the Platform host, which frequently has no route to the
            # customer's SMB share, and failing here would reject
            # configurations that are actually correct.
            warning(f'Could not verify SMB target (config not rejected): {e}')
