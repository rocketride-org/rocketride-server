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
Google Cloud credentials for a node: a service account key its connection holds, or Application Default Credentials.

The key is never a node setting: the node fetches its connection and hands the key's text here.
"""

import importlib.util
import json
from typing import Any, Optional, Tuple

from hosting import is_hosted, is_shared_host
from rocketlib import args as engine_args

#: Why a service-account key that is not a JSON object is refused. Fixed, it names no value.
SERVICE_ACCOUNT_KEY_NOT_AN_OBJECT = (
    "The connection's service account key is not a JSON object: paste the key file Google Cloud gave for the "
    'service account, its whole text.'
)

#: The hosted engine's own startup flag, on its server process's arguments.
SAAS_FLAG = '--saas'

#: Why Application Default Credentials are refused on a hosted engine or the engine's own host: they are the
#: host's identity, which no pipe may use there. Fixed, it names no value.
ADC_REFUSED_ON_A_SHARED_HOST = (
    "Application Default Credentials are the engine host's own Google Cloud identity, which a pipe never uses "
    "on RocketRide Cloud: set the node's Authentication Type to Service account connection and choose a "
    'connection holding the key.'
)

# Default scope when callers omit one. Service-account credentials require an
# explicit scope set; without it google-auth leaves requires_scopes=True and
# client refresh fails. ADC also accepts this when passed to google.auth.default.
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

    # A key that parses to anything but an object (JSON null among them) is no key: it must never read as
    # "no key" and fall through to the host's Application Default Credentials
    if not isinstance(key_info, dict):
        raise GCPAuthError(SERVICE_ACCOUNT_KEY_NOT_AN_OBJECT)
    return key_info


def _on_a_platform_host() -> bool:
    """
    Whether this process runs where the host's identity is the platform's, never a pipe's.

    A task of a hosted engine (``--hosted``), a task on the engine's own host
    (``--shared-host``), or the hosted engine's server process itself, where
    a node's validator runs: its own startup arguments carry ``--saas``
    (rocketlib's ``args``, the first signal ``task_engine._is_saas_engine``
    reads). Flags only, never an environment variable.
    """
    return is_hosted() or is_shared_host() or SAAS_FLAG in engine_args()


def get_gcp_credentials(
    project_id: Optional[str], key: Optional[str], scopes: Optional[list[str]] = None
) -> Tuple[Any, Optional[str]]:
    """
    Google Cloud credentials: from a service account key, or the host's Application Default Credentials.

    Args:
        project_id: The node's project id; blank takes the key's (or ADC's) project.
        key: The service account key text the node's connection holds, or None for ADC. A key that is given is
            always used: an empty or unreadable one is refused, never read as ADC.
        scopes: The OAuth scopes; cloud-platform when none.

    Returns:
        tuple[google.auth.credentials.Credentials, str]: The credentials and the resolved project ID.

    Raises:
        GCPAuthError: The key is unreadable, google-auth is missing, or ADC is refused or unavailable.
    """
    resolved_scopes = list(scopes) if scopes else list(_DEFAULT_SCOPES)
    project_id = project_id or None

    # Step 1: a service account builds scoped credentials from its key
    if key is not None:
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

        if not project_id:
            project_id = key_info.get('project_id')

        return creds, project_id

    # Step 2: otherwise Application Default Credentials, the host's own Google Cloud identity. On a hosted
    # engine, or in a task on the engine's host, that identity is the platform's, never a pipe's: refused
    # there (flags, never an environment variable)
    if _on_a_platform_host():
        raise GCPAuthError(ADC_REFUSED_ON_A_SHARED_HOST)
    try:
        import google.auth
    except ImportError:
        raise _missing_google_auth()
    try:
        creds, default_project_id = google.auth.default(scopes=resolved_scopes)
        if not project_id:
            project_id = default_project_id
        return creds, project_id
    except Exception as e:
        raise GCPAuthError(f'Failed to acquire Application Default Credentials: {e}')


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
