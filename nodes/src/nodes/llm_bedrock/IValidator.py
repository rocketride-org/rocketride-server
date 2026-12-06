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
bedrock save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), then the checks that need no provider: the AWS
keys are not unfilled placeholders, the token limit is positive and the model
id has the shape Bedrock names models with. Nothing here calls AWS or installs
anything: keys AWS refuses, a region it cannot be reached in or a model it does
not have are reported when the pipeline first calls the model.
"""

import re

from rocketlib import IValidatorBase, warning
from ai.common.config import warn_if_credential_unresolved


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the checks that need no provider."""

    def validateConfig(self, syntaxOnly: bool = False):
        """
        Validate the configuration for the Amazon Bedrock node.

        Nothing here leaves the process (R418). A stored value of the wrong
        type is a warning, never an exception.

        Args:
            syntaxOnly: Run the schema check alone.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        # The schema check: a config that does not fit raises ConfigError here.
        # syntaxOnly asks for that check alone.
        # The model leaves are per-call parameters, which self.config refuses: the
        # checks read the values a call that sets none of them runs with
        config = self.config.overlay(None)
        if syntaxOnly:
            return

        # A ${...} the engine left unfilled names the variable that is missing
        warn_if_credential_unresolved(self.config.node.provider, 'accessKey', config.get('accessKey'))
        warn_if_credential_unresolved(self.config.node.provider, 'secretKey', config.get('secretKey'))

        # A key of spaces passes the schema's "required": AWS's SDK would take a blank
        # key as none and fall back to the engine's own AWS identity, so it is named here
        if not str(config.get('accessKey') or '').strip() or not str(config.get('secretKey') or '').strip():
            warning("Amazon Bedrock: no AWS key: set the node's Access key and Secret key.")

        model = config.get('customModel') or config.get('model')
        modelTotalTokens = config.get('modelTotalTokens')

        # Lower-bound token check (UI shows tokens only for custom models). The
        # schema passes a blank limit and a ${...} no variable filled as text,
        # which is no limit either; comparing it with 0 would raise out of the save
        if modelTotalTokens is not None and (
            isinstance(modelTotalTokens, bool)
            or not isinstance(modelTotalTokens, (int, float))
            or modelTotalTokens <= 0
        ):
            warning('Token limit must be greater than 0 for custom models')

        # Model identifier sanity: must be provider-prefixed ID or ARN
        # Examples: "anthropic.claude-3-7-sonnet-20250219-v1:0" or "arn:aws:bedrock:..."
        if model and not isinstance(model, str):
            # The schema types the model as text; anything else is named, never raised
            warning(
                "Enter a full Bedrock model identifier (e.g., 'anthropic.claude-3-7-sonnet-20250219-v1:0') or an ARN"
            )
        elif model:
            has_region_prefix = bool(re.match(r'^(us\.|eu\.|apac\.)', model))
            has_provider_prefix = bool(re.match(r'^[a-z0-9]+\.', model))
            is_arn = model.startswith('arn:')
            if not (is_arn or has_provider_prefix or has_region_prefix):
                warning(
                    "Enter a full Bedrock model identifier (e.g., 'anthropic.claude-3-7-sonnet-20250219-v1:0') or an ARN"
                )
            # An ARN does not name its provider, and a call without one is refused (F36): said at save, with
            # no call to AWS (R418)
            provider = str(config.get('modelProvider') or '').strip().lower()
            if is_arn and not provider:
                warning(
                    'Amazon Bedrock: the model id is an ARN, which does not name its provider: set the custom '
                    "model's Model provider (Anthropic, Meta, Amazon, ...)."
                )
            # An imported GPT-OSS is refused at its first call (F36): said at save too
            if is_arn and provider == 'openai' and ':imported-model/' in model:
                warning(
                    'Amazon Bedrock: an imported model with OpenAI as its Model provider (an imported GPT-OSS) is '
                    "not supported yet: use Bedrock's own GPT-OSS instead, with a model id such as "
                    'openai.gpt-oss-120b-1:0 or openai.gpt-oss-20b-1:0.'
                )
