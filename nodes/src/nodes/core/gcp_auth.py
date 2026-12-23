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
Google Cloud credentials for a node: the service account key its Google connection holds.

The key is never a node setting: the node fetches its connection and hands the key's text here, and the project
is the one the key names. The engine host's own identity (Application Default Credentials) is never used: a node
always signs in with its connection's key.
"""

import importlib.util
import json
from typing import Any, Optional, Tuple

#: Why a service-account key that is not a JSON object is refused. Fixed, it names no value.
SERVICE_ACCOUNT_KEY_NOT_AN_OBJECT = (
    "The connection's service account key is not a JSON object: paste the key file Google Cloud gave for the "
    'service account, its whole text.'
)

# Default scope when callers omit one. Service-account credentials require an
# explicit scope set; without it google-auth leaves requires_scopes=True and
# client refresh fails.
_DEFAULT_SCOPES = ['https://www.googleapis.com/auth/cloud-platform']


class GCPAuthError(Exception):
    """Raised when GCP authentication fails or config is invalid."""

    pass


def _missing_google_auth() -> GCPAuthError:
    return GCPAuthError("google-auth library is not installed. Ensure node requirements include 'google-auth'.")


def parse_service_account_key(key: Any) -> dict:
    """
    A connection's service account key text as the JSON object it holds.

    Needs no google-auth.

    Args:
        key: The key file's whole text, as the connection holds it.

    Returns:
        dict: The parsed key info.

    Raises:
        GCPAuthError: An empty key, one that is not JSON, or one that is not a JSON object.
    """
    if not isinstance(key, str) or not key.strip():
        raise GCPAuthError("The connection holds no service account key: paste the key file's whole text.")
    try:
        key_info = json.loads(key)
    except ValueError as e:
        raise GCPAuthError(f'Failed to parse the service account key: {e}')

    # A key that parses to anything but an object (JSON null among them) is no key: refused as such, never read
    # as an empty key
    if not isinstance(key_info, dict):
        raise GCPAuthError(SERVICE_ACCOUNT_KEY_NOT_AN_OBJECT)
    return key_info


def get_gcp_credentials(key: str, scopes: Optional[list[str]] = None) -> Tuple[Any, Optional[str]]:
    """
    Google Cloud credentials from the service account key of a node's connection, and the key's project.

    Args:
        key: The service account key text the node's connection holds. An empty or unreadable key is refused.
        scopes: The OAuth scopes; cloud-platform when none.

    Returns:
        tuple[google.auth.credentials.Credentials, Optional[str]]: The scoped credentials, and the project the
        key names (its ``project_id``, trimmed), or None when it names none.

    Raises:
        GCPAuthError: The key is unreadable, or google-auth is missing.
    """
    resolved_scopes = list(scopes) if scopes else list(_DEFAULT_SCOPES)

    key_info = parse_service_account_key(key)
    try:
        from google.oauth2 import service_account
    except ImportError:
        raise _missing_google_auth()

    try:
        creds = service_account.Credentials.from_service_account_info(key_info)
        creds = creds.with_scopes(resolved_scopes)
    except Exception as e:
        raise GCPAuthError(f'Invalid Service Account format: {e}')

    project_id = str(key_info.get('project_id') or '').strip() or None
    return creds, project_id


def google_auth_available() -> bool:
    """
    True when google-auth can be imported.

    A missing ``google`` parent package makes ``find_spec`` raise rather than
    return None, so both are "absent".
    """
    try:
        return importlib.util.find_spec('google.auth') is not None
    except (ModuleNotFoundError, ValueError):
        return False
