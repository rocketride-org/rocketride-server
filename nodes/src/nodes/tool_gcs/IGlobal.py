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
Google Cloud Storage tool node - global (shared) state.

The node reads Cloud Storage through a Google Cloud Storage connection
(the ``google_storage`` type): a service account's key and the buckets the
connection may read. The node fetches its key when the pipeline starts and
builds google-cloud-storage from it, read only.

The bucket is a per-call parameter: a call naming a bucket the connection
does not list is refused before anything is sent (:meth:`IGlobal.may_read`).
The prefix and the download cap are per-call parameters too.
``gcp.projectId`` is kept and passed to the client; none of the calls the
node makes sends it.

The client is always built with an endpoint (Cloud Storage's, or the
connection's Custom endpoint for an emulator or a private deployment), which
wins over ``STORAGE_EMULATOR_HOST`` and ``API_ENDPOINT_OVERRIDE``.

The client sends on a session of the node's own (:func:`own_session`), which
takes no proxy, certificate bundle or ``.netrc`` login from the engine's
environment and keeps no cookie, and so does the token refresh under it. A
Custom endpoint's CA, when the connection names one, is trusted by both beside
the usual roots and the operator's CA; with no Custom endpoint it is not used.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Optional

from rocketlib import IGlobalBase, debug

from depends import depends

# google.cloud.storage is imported at module scope, so the requirements are
# installed before that happens. This module is only imported on the run path
# (config mode imports the validator alone), so the install never runs while a
# user is merely opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

try:
    from google.cloud import storage
except ImportError:
    storage = None

#: Cloud Storage's JSON API, unless the connection names a custom endpoint
GCS_API = 'https://storage.googleapis.com'

#: The node only reads
_GCS_SCOPES = ['https://www.googleapis.com/auth/devstorage.read_only']

#: What a Cloud Storage bucket name holds: lowercase letters, digits, dashes, underscores and dots,
#: starting and ending with a letter or a digit. Nothing else is a bucket name, and the SDK writes
#: the name into the request path as it is given, so a name holding anything else is refused before
#: the connection's list is consulted (see IGlobal.may_read and is_bucket_name).
BUCKET_CHARACTERS = re.compile(r'[a-z0-9][a-z0-9._-]*[a-z0-9]')

#: How long a bucket name may be: 63 characters, or 222 for a domain-named bucket (one holding
#: dots), whose every dot-separated component is itself 1 to 63 characters.
BUCKET_LENGTH = 63
DOMAIN_BUCKET_LENGTH = 222


def is_bucket_name(name: str) -> bool:
    """
    Whether ``name`` is a Cloud Storage bucket name, by its characters and its lengths.

    The character rule is what matters for what is sent: the SDK writes the name into the
    request path as it is given, so a name holding a character a URL reads as something else
    must never reach it. The lengths are Cloud Storage's own, including the longer bound a
    domain-named bucket (one holding dots) is allowed.

    Args:
        name: The name a call asks for, already stripped.

    Returns:
        True when it is a bucket name.
    """
    if not name or not BUCKET_CHARACTERS.fullmatch(name):
        return False
    if '.' in name:
        return len(name) <= DOMAIN_BUCKET_LENGTH and all(
            1 <= len(component) <= BUCKET_LENGTH for component in name.split('.')
        )
    return 3 <= len(name) <= BUCKET_LENGTH


#: Google's token endpoint, for a key that names none (Google's own key files name it; a hand-edited one may not)
GOOGLE_TOKEN_URI = 'https://oauth2.googleapis.com/token'

#: How long a token refresh may take, in seconds: what google-cloud-core gives the session it builds itself
#: (google/cloud/client/__init__.py:70)
REFRESH_TIMEOUT = 300


def own_session(credentials: Any, ca_file: str = '') -> Any:
    """
    The session the storage client sends every request on: the node's own, reading nothing from the environment.

    Given no session, google-cloud-core builds google-auth's ``AuthorizedSession``
    (google/cloud/client/__init__.py:250), a ``requests`` session that trusts the
    environment: a proxy (``HTTPS_PROXY``), a certificate bundle (``REQUESTS_CA_BUNDLE``)
    and the engine user's ``.netrc``, whose login for the host would be sent as a Basic
    header in place of the bearer token. Its token refresh goes on a second session it
    builds itself (google/auth/transport/requests.py:533-544), which trusts the
    environment too and carries the key's signed assertion to the key's token endpoint.

    This is the same ``AuthorizedSession`` with ``trust_env`` off and a cookie store that
    keeps nothing, given a refresh session from the repo's no-cookie helper, so neither
    session reads the environment or keeps a cookie. Both take the operator's outbound
    proxy and CA when the server names them, so the bucket calls and the token refresh
    go the same way. google-auth closes only a refresh
    session it built, so this one's ``close`` closes the refresh session as well.

    Args:
        credentials: The service account's credentials.
        ca_file: A file of the roots both sessions verify with in place of requests' own: certifi's, the
            operator's CA and the connection's own (``connection_roots_pem``); '' to keep what they verify with.

    Returns:
        The session, for the client's ``_http``.
    """
    # deferred: engine-path imports
    import requests
    from google.auth.transport.requests import AuthorizedSession, Request

    from ai.common.utils import cookies_refused, no_cookie_session
    from ai.common.utils.outbound import outbound_session

    class _OwnSession(AuthorizedSession):
        """google-auth's session, keeping no cookie and taking nothing from the environment."""

        def prepare_request(self, request):
            """Prepare as ``requests`` does, then hold the request's own cookie store to the same policy."""
            prepared = super().prepare_request(request)
            jar = getattr(prepared, '_cookies', None)
            if jar is not None:
                # requests prepares each request with a store of its own, which a redirect's Set-Cookie lands in
                # and the redirect's target is sent from (see no_cookie_session)
                jar.set_policy(cookies_refused())
            return prepared

        def close(self):
            """Close the session, then the refresh session it was given."""
            try:
                super().close()
            finally:
                refresh.close()

    refresh = no_cookie_session()
    # The retries google-auth mounts on the refresh session it builds itself
    refresh.mount('https://', requests.adapters.HTTPAdapter(max_retries=3))
    try:
        session = _OwnSession(credentials, refresh_timeout=REFRESH_TIMEOUT, auth_request=Request(refresh))
    except BaseException:
        refresh.close()
        raise
    session.cookies.set_policy(cookies_refused())
    # Nothing from the environment, and the operator's outbound proxy and CA bundle, as the refresh session
    # takes them (no_cookie_session), so the bucket calls and the token refresh go the same way
    # With a custom endpoint's CA, both verify against its roots file: that CA with certifi's roots and the
    # operator's (requests takes its roots as one file)
    outbound_session(session, ca_file)
    if ca_file:
        outbound_session(refresh, ca_file)
    return session


def project_of(config: Any) -> Optional[str]:
    """
    The project the client is built with: the node's ``projectId``, or None.

    Args:
        config: The node's config.

    Returns:
        The trimmed project id, or None when none is set (the client then
        names no project, and none of the node's calls needs one).
    """
    value = config.get('projectId') if hasattr(config, 'get') else None
    text = str(value or '').strip()
    return text or None


class IGlobal(IGlobalBase):
    """Global state for Google Cloud Storage node."""

    client: storage.Client | None = None

    #: The session the client sends on (:func:`own_session`), closed with it
    session: Any = None

    #: The buckets the connection may read (a name may be a pattern: *, ?, [abc], [!x])
    buckets: tuple = ()

    def beginGlobal(self) -> None:
        """
        Fetch the node's google_storage connection and build the storage client from its service account key.

        Raises:
            ImportError: google-cloud-storage is not installed.
            CleartextCredentialError: The connection's custom endpoint, or its key's token_uri, is http:// to a server
                that is not this machine; no credentials or session are built.
        """
        if storage is None:
            raise ImportError('google-cloud-storage is not installed.')

        # deferred: engine-path imports
        from google.api_core.client_options import ClientOptions
        from google.oauth2 import service_account

        from ai.common.utils import refuse_key_in_clear

        creds = self.server.credentials('google_storage')
        self.buckets = tuple(creds.fields.get('scopes') or ())
        info = json.loads(creds.fields['serviceAccountKey'])
        # The SDK requires token_uri, which the connection's save check does not: Google's endpoint when it is absent
        if isinstance(info, dict) and not info.get('token_uri'):
            info['token_uri'] = GOOGLE_TOKEN_URI
        # Every bucket call carries the service account's access token, and the token refresh sends a request signed
        # with its key, which buys a token as it is: over plain http:// either is readable in transit, so only a
        # server on this machine (an emulator, as the node is run in development) may take them unencrypted. Both
        # addresses are checked before the key is loaded or any session is built
        endpoint = creds.fields.get('customEndpoint') or GCS_API
        refuse_key_in_clear(
            endpoint, sender='This Google Cloud Storage connection', secret='its access token', field='custom endpoint'
        )
        if isinstance(info, dict):
            refuse_key_in_clear(
                str(info.get('token_uri') or ''),
                sender='This Google Cloud Storage connection',
                secret='a token request signed with its service account key',
                field="service account key's token_uri",
            )
        credentials = service_account.Credentials.from_service_account_info(info, scopes=_GCS_SCOPES)
        # A Custom endpoint's own CA; Cloud Storage's API holds a public certificate, so with none it is not used
        custom = str(creds.fields.get('customEndpoint') or '').strip()
        ca = str(creds.fields.get('caCertificate') or '').strip() if custom else ''
        try:
            # Every request the client makes goes on _http: its JSON calls (google/cloud/_http/__init__.py:167, :394)
            # and its downloads (google/cloud/storage/blob.py:890), and its close closes it (storage/client.py:324)
            session = own_session(credentials, self._ca_file_for(ca))
            try:
                self.client = storage.Client(
                    project=project_of(self.config),
                    credentials=credentials,
                    client_options=ClientOptions(api_endpoint=creds.fields.get('customEndpoint') or GCS_API),
                    _http=session,
                )
            except BaseException:
                # The engine calls no endGlobal for a start that fails, so the session is closed here
                session.close()
                raise
        except BaseException:
            # ...and the CA file written for it removed
            self._remove_ca_file()
            raise
        self.session = session

        debug(f'tool_gcs: connected to project {self.client.project}')

    def _ca_file_for(self, ca: str) -> str:
        """
        Write the roots the sessions verify with when the connection names a CA, for requests, which takes a file.

        The file holds certifi's roots (what requests verifies with), the operator's CA and the connection's
        own, so the CA is trusted beside them, never instead. endGlobal removes it.

        Args:
            ca: The connection's CA (PEM text), used with a Custom endpoint only; '' for none.

        Returns:
            The file's path; '' when there is no CA, and no file is written.
        """
        if not ca:
            return ''
        # deferred: engine-path imports
        from ai.common.database.tls import pem_file
        from ai.common.utils.outbound import connection_roots_pem

        self._ca_file = pem_file(connection_roots_pem(ca, base='certifi'), prefix='rr-gcs-ca-')
        return self._ca_file

    def _remove_ca_file(self) -> None:
        """Remove the CA file written for the sessions, if one was."""
        path = self.__dict__.pop('_ca_file', None)
        if path:
            try:
                os.remove(path)
            except OSError:
                # A file already gone is gone; nothing else can be done with it
                pass

    def may_read(self, bucket: str) -> bool:
        """
        Whether the connection lists ``bucket``, by the one rule every type's list is read by.

        ``scopes_admit`` is what the server reads a connection's list with, so a bucket is
        admitted here exactly where the server would admit it: a name the list holds, or a
        pattern of the shared grammar that names it.

        A name that is not a bucket name is refused before that (:func:`is_bucket_name`). Cloud
        Storage names hold lowercase letters, digits, dashes, underscores and dots and nothing
        else, and the SDK builds its path by writing the name into it ("/b/" + name), so a name
        holding a "#" would end the URL there: a list of "*-public" would admit "secret#-public"
        and the request would read the bucket "secret", which the list does not cover.

        Args:
            bucket: The bucket a call asks for.

        Returns:
            True when the name is a bucket name and the connection's list admits it.
        """
        # deferred: an engine-path import, as the node's other shared imports are
        from ai.common.scopes import scopes_admit

        if not is_bucket_name(bucket):
            return False
        return scopes_admit(self.buckets, bucket)

    def gcs_client(self) -> Any:
        """The shared storage client (an accessor: instances read IGlobal through methods)."""
        return self.client

    def endGlobal(self) -> None:
        """
        Close the storage client and the node's session under it, then remove the CA file written for them.

        Both are let go first, so a close that raises leaves neither behind; the session is
        closed even when the client's own close raises (closing it twice is harmless), and the
        CA file is removed even when a close raises.
        """
        client, self.client = self.client, None
        session, self.session = self.session, None
        try:
            if client is not None:
                client.close()
        finally:
            try:
                if session is not None:
                    session.close()
            finally:
                self._remove_ca_file()
