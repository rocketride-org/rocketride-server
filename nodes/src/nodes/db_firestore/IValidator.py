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
Firestore save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), then the checks that need no Google service and no
Google library: the authentication branch is a known one, and a service
account's uploaded key is present and parses as a JSON object. Nothing here imports
google-auth or builds credentials: the key is turned into credentials, and
Application Default Credentials are looked up, when the pipeline starts. The
auth helper (standard library only at import) is imported inside the check so
this module stays import-light.
"""

from rocketlib import IValidatorBase, warning

#: The words for a key that is not a JSON object, which core/gcp_auth.py's parser does not refuse itself.
_NOT_AN_OBJECT = (
    'The Service Account JSON key is not a JSON object: upload the key file Google Cloud gave for the service account.'
)


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the auth configuration parse; no Google call."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config and, unless ``syntaxOnly``, the auth configuration.

        Args:
            syntaxOnly (bool): True checks the shape only; no auth parsing.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        # The stored values, parameters included: a save-time check reads what
        # the form holds (the collection a call may override is one of them)
        config = self._resolved()
        if syntaxOnly:
            return

        from nodes.core.gcp_auth import GCPAuthError, _parse_auth_config

        try:
            # The authType and the uploaded key, parsed without google-auth
            key_info = _parse_auth_config(config)
            # A key of JSON null, a list, a string or a number would start as ADC. Once core/gcp_auth's
            # parser refuses a non-object key itself, in the same words, this check is redundant but harmless
            if config.get('authType', 'adc') == 'service_account' and not isinstance(key_info, dict):
                raise GCPAuthError(_NOT_AN_OBJECT)
            if not config.collection.strip():
                warning('collection is recommended')
        except GCPAuthError as e:
            warning(f'Auth configuration error: {e}')
        except Exception as e:
            warning(str(e))
