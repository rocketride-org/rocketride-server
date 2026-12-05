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

import base64
import importlib.util
import json
from typing import Any, Callable, Optional, Tuple

from hosting import is_hosted, is_shared_host
from rocketlib import args as engine_args

#: Why a service-account key that is not a JSON object is refused. Fixed, it names no value.
SERVICE_ACCOUNT_KEY_NOT_AN_OBJECT = (
    'The Service Account JSON key is not a JSON object: upload the key file Google Cloud gave for the service account.'
)

#: The hosted engine's own startup flag, on its server process's arguments.
SAAS_FLAG = '--saas'

#: Why Application Default Credentials are refused on a hosted engine or the engine's own host: they are the
#: host's identity, which no pipe may use there. Fixed, it names no value.
ADC_REFUSED_ON_A_SHARED_HOST = (
    "Application Default Credentials are the engine host's own Google Cloud identity, which a pipe never uses "
    "on RocketRide Cloud: set the node's Authentication Type to Service Account JSON and upload the key."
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


def _parse_auth_config(config: Any) -> Optional[dict]:
    """
    The dependency-independent half of credential resolution.

    Validates ``authType`` and, for a service account, decodes the uploaded
    key. Needs no google-auth, so the save-time check can run it even before
    the node's requirements are installed.

    Returns:
        dict | None: The parsed service-account key info, or None for ADC.

    Raises:
        GCPAuthError: An unknown authType, or a missing or unparseable key.
    """
    auth_type = config.get('authType', 'adc')
    if auth_type == 'adc':
        return None
    if auth_type != 'service_account':
        raise GCPAuthError(f'Unknown authType: {auth_type}')

    key_data = config.get('serviceAccountKey')
    if not key_data:
        raise GCPAuthError("Service Account JSON key is required when authType is 'service_account', but missing.")

    # RocketRide UI usually uploads files as base64 data-url: data:application/json;base64,...
    try:
        if key_data.startswith('data:'):
            _, b64_data = key_data.split(',', 1)
            key_info = json.loads(base64.b64decode(b64_data).decode('utf-8'))
        else:
            # Fallback if raw JSON string is passed directly
            key_info = json.loads(key_data)
    except Exception as e:
        raise GCPAuthError(f'Failed to parse Service Account JSON key: {e}')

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


def get_gcp_credentials(config: dict, scopes: Optional[list[str]] = None) -> Tuple[Any, Optional[str]]:
    """
    Resolves GCP credentials from the given node configuration.

    Returns:
        tuple[google.auth.credentials.Credentials, str]: The credentials and the resolved project ID.

    Raises:
        GCPAuthError: If configuration is invalid or missing.
    """
    resolved_scopes = list(scopes) if scopes else list(_DEFAULT_SCOPES)
    project_id = config.get('projectId')

    # Step 1: the config errors that need no google-auth
    key_info = _parse_auth_config(config)

    # Step 2: a service account builds scoped credentials from its key
    if key_info is not None:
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

    # Step 3: otherwise Application Default Credentials, the host's own Google Cloud identity. On a hosted
    # engine, or in a task on the engine's host, that identity is the platform's, never a pipe's: refused
    # there (the GCP twin of R436; flags, never an environment variable)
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


def check_credentials_at_save_time(config: Any, scopes: list, report: Callable[[str], None]) -> None:
    """
    The save-time credential check shared by the GCP validators.

    Builds the configured credentials once and reports problems through
    ``report`` (a node's ``warning``); never raises, the user is still editing.
    CONFIG mode installs no node requirements, so with google-auth absent the
    dependency-independent config errors (authType, the service-account key)
    are still reported and only the credential build is skipped, said as such.

    Args:
        config: The resolved node config (authType, serviceAccountKey, projectId).
        scopes: The OAuth scopes the node needs.
        report: Where a problem is written, one message per call.
    """
    if not google_auth_available():
        # The config errors that need no google-auth are still reported now;
        # only the credential build itself waits for the requirements
        try:
            _parse_auth_config(config)
        except GCPAuthError as e:
            report(f'Auth configuration error: {e}')
            return
        report(
            'Credential check skipped: google-auth is not installed yet. '
            'It runs once the node has started and installed its requirements.'
        )
        return
    try:
        get_gcp_credentials(config, scopes=scopes)
    except GCPAuthError as e:
        report(f'Auth configuration error: {e}')
    except Exception as e:
        report(str(e))
