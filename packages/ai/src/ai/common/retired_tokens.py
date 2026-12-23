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

"""Leaf definitions for retired 3.x task tokens and credential-shaped token prefixes.

Kept dependency-free so both ``ai.web`` and ``ai.modules.task`` import a single source
of truth without circular imports.
"""

from typing import Any

#: Retired 3.x task-token prefixes (removed in B1).
RETIRED_TASK_TOKEN_PREFIXES = ('tk_', 'pk_')

#: Credential-shaped prefixes refused as ``use(token=...)`` pipeline-id overrides.
CREDENTIAL_TOKEN_PREFIXES = (*RETIRED_TASK_TOKEN_PREFIXES, 'rr_')

#: Clear migration message when a retired 3.x task token is passed as a task address / target.
RETIRED_TASK_TOKEN_MESSAGE = (
    'Task tokens (tk_/pk_) are retired: authenticate with an rr_ API key and '
    'target a run by its address (developerId.pipelineId[.source]) or control id (=control/<32 hex>)'
)

#: Clear migration message when a retired 3.x task token is presented at authentication.
RETIRED_TASK_TOKEN_AUTH_MESSAGE = 'Task tokens (tk_/pk_) are retired: authenticate with an rr_ API key instead'


def is_retired_task_token(value: Any) -> bool:
    """Return True when ``value`` looks like a retired 3.x ``tk_``/``pk_`` task token."""
    return (
        isinstance(value, str)
        and value.startswith(RETIRED_TASK_TOKEN_PREFIXES)
        and '.' not in value
        and '/' not in value
    )


def is_credential_shaped_token(value: Any) -> bool:
    """Return True when ``value`` starts with a retired task-token or API-key prefix."""
    return isinstance(value, str) and value.startswith(CREDENTIAL_TOKEN_PREFIXES)
