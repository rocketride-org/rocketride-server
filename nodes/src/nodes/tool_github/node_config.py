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
GitHub tool node - reading the resolved node config and the GitHub connection.

The schema validates the node's scalars (types, ranges, the tool allowlist's
names); this module keeps the checks it cannot express: ``defaultRepo`` is
``owner/repo``, the connection's API URL is an https base URL (or an http one,
for a server that is not GitHub's own) with no login, query or fragment, and the connection's credential mode is one credential: a
personal access token, or a GitHub App whose PEM key decodes to an RSA key and
whose installation id is numeric. ``IGlobal.beginGlobal`` and
``IValidator.validateConfig`` share the option readers so they can never
disagree. No message holds a credential.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import urlsplit

from ai.common.utils import ConnectionOrigin, ConnectionOriginError, decode_data_url

from . import credentials, github_client

_INSTALLATION_ID_RE = re.compile(r'[0-9]+')
#: The connection's credential modes (its ``credentialMode`` selector): a personal access token, or a GitHub App.
MODE_PAT = 'pat'
MODE_APP = 'app'
# The fields of each credential mode the node reads, with the words a message names each by;
# the node is handed its connection's mode's fields only.
_MODE_FIELDS = {
    MODE_PAT: (('pat', 'token'),),
    MODE_APP: (('appId', 'App ID'), ('privateKey', 'private key'), ('installationId', 'installation ID')),
}


def _decode_pem_blob(value: str) -> str:
    """Decode a ``data-url`` upload (or pasted raw PEM text) into PEM text."""
    value = (value or '').strip()
    if not value:
        return ''
    try:
        raw, _mime = decode_data_url(value)
        return raw.decode('utf-8')
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f'tool_github: invalid GitHub App private key upload: {exc}') from exc


def _text(value) -> str:
    """A config value as stripped text; zero is a value, not an absent field."""
    return '' if value is None else str(value).strip()


def _check_filled(what: str, value: str) -> None:
    """
    Refuse a field of the GitHub connection that holds ``<REDACTED>``, never printing the value.

    ``<REDACTED>`` stands where a credential was taken out, so it is not a
    credential to send. The message writes the word without its angle
    brackets: the server masks a connection's value wherever it shows, and
    the mask would hide what is wrong.

    Args:
        what: The field as a person reads it (``token``, ``App ID``).
        value: The field's value as text.

    Raises:
        ValueError: The value holds ``<REDACTED>``.
    """
    if '<REDACTED>' in value:
        raise ValueError(
            f"tool_github: the GitHub connection's {what} holds REDACTED in place of a credential; write the "
            'credential itself in the GitHub connection'
        )


# ==== The connection =========================================================


#: The ends of GitHub's own host names, GitHub.com and GHE.com (GitHub Enterprise Cloud with data residency): they
#: always have https, so http is never taken for them (``read_api_url``)
_GITHUB_OWN_HOSTS = ('.github.com', '.ghe.com')

#: The refusal of an http API URL that names one of GitHub's own hosts
HTTP_TO_GITHUB = (
    "tool_github: the GitHub connection's API URL must be https for GitHub.com and GHE.com; "
    'http is taken only for a test server or a GitHub Enterprise Server of your own'
)


def read_connection(fields: Mapping) -> dict:
    """
    Read the GitHub connection's fields as the GitHub it reaches and the one credential the node uses.

    Every connection holds its API URL (``apiUrl``), which every request goes
    to, and states its credential mode (``credentialMode``): ``pat``, a
    personal access token (``pat``), or ``app``, a GitHub App (``appId``,
    ``privateKey`` and an optional ``installationId``). The mode decides; the
    node never infers it from which fields hold a value. The server hands the
    node its connection's mode's fields only, and the node reads that mode's
    fields only.

    Args:
        fields: The connection's fields by short name (``Credential.fields``).

    Returns:
        ``{'api': Api, 'kind': 'pat', 'token': ...}``, or ``{'api': Api,
        'kind': 'app', 'appId': ..., 'privateKeyPem': ..., 'installationId':
        ..., 'rawKey': ...}`` with the installation ID ``''`` to find it per
        repository.

    Raises:
        ValueError: The connection's API URL is missing or not an https or http
            base URL, its credential mode is none of ``pat`` and ``app``, or its
            mode's fields are missing or malformed: an empty token or one with
            a space or line break in it, a field holding ``<REDACTED>``, or a
            missing or malformed App field. The message never holds a value.
    """
    api = github_client.Api.of(read_api_url(fields.get('apiUrl')))
    mode = _text(fields.get('credentialMode'))
    if mode not in _MODE_FIELDS:
        raise ValueError(
            'tool_github: the GitHub connection states no credential mode the node knows; choose Personal '
            'access token or GitHub App in the GitHub connection'
        )
    for name, what in _MODE_FIELDS[mode]:
        _check_filled(what, _text(fields.get(name)))
    if mode == MODE_APP:
        # Checked above as stored; an uploaded key file is stored encoded, so its text is checked too
        _check_filled('private key', _decode_pem_blob(fields.get('privateKey')))
        return {
            'api': api,
            'kind': 'app',
            **_read_app(fields.get('appId'), fields.get('privateKey'), fields.get('installationId')),
        }
    token = _text(fields.get('pat'))
    if not token:
        raise ValueError(
            'tool_github: the GitHub connection signs in with a personal access token but holds none; give it the token'
        )
    # A line break inside a token would be refused by requests with the header value in
    # its error text; refuse it here, without the value.
    if any(char.isspace() for char in token):
        raise ValueError(
            "tool_github: the GitHub connection's personal access token must not contain spaces or line breaks"
        )
    return {'api': api, 'kind': 'pat', 'token': token}


def read_api_url(value) -> str:
    """
    The GitHub connection's API URL, checked: the REST API's base URL, without a trailing slash.

    Every request the node sends, with its token or App key on it, goes to this
    base, so only a plain URL is taken: ``https`` or ``http``, a host (and
    port), an optional base path such as GitHub Enterprise Server's
    ``/api/v3``, and nothing else. An ``http`` URL is taken as the other
    connection types take one (a test server, or a GitHub Enterprise Server
    reached without TLS): the token then travels unencrypted, which is the
    connection's owner's choice, stated in the field's description. It is
    never taken for GitHub's own hosts (``github.com``, ``ghe.com`` and their
    subdomains), which always have https.

    Args:
        value: The connection's ``apiUrl`` field.

    Returns:
        The URL as ``<scheme>://<host>[:port][/path]``, no trailing slash, built
        by the shared rule (``ConnectionOrigin``): the scheme and the host
        lower-cased (a non-ASCII host IDNA-encoded) and the scheme's own port
        (443, or 80 for http) dropped, the path as written.

    Raises:
        ValueError: The URL is empty, holds ``<REDACTED>``, or, once the
            whitespace around it is trimmed, a space, line break, backslash
            or control character, is neither https nor http,
            names no host or port 0, carries a login, a query or a fragment,
            has a ``.``, ``..`` or empty path segment, or is http and names one
            of GitHub's own hosts. The message never repeats the URL: one
            written with a login in it would show it.
    """
    url = _text(value)
    _check_filled('API URL', url)
    if not url:
        raise ValueError(
            'tool_github: the GitHub connection holds no API URL; give it https://api.github.com for GitHub.com, '
            'or https://<host>/api/v3 for GitHub Enterprise Server'
        )
    wrong = (
        "tool_github: the GitHub connection's API URL must be an https or http URL of the REST API: "
        'https://api.github.com for GitHub.com, or https://<host>/api/v3 for GitHub Enterprise Server, '
        'with no login, query or fragment'
    )
    # On the value with the whitespace around it trimmed, as every connection field is saved: urlsplit drops a
    # control character that leads the URL (and a tab or a line break anywhere), so what is checked below would not
    # be what was written
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url):
        raise ValueError(wrong)
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - a port that is not a number raises here
    except ValueError:
        raise ValueError(wrong) from None
    scheme = parts.scheme.lower()
    if scheme not in ('https', 'http') or not parts.hostname or '@' in parts.netloc:
        raise ValueError(wrong)
    if parts.query or parts.fragment or url.endswith(('?', '#')):
        raise ValueError(wrong)
    # One trailing slash names the same path; a second one is an empty segment, refused below
    path = parts.path[:-1] if parts.path.endswith('/') else parts.path
    if any(segment in ('', '.', '..') or '%' in segment for segment in path.split('/')[1:]):
        raise ValueError(wrong)
    # The shared rule builds the result: the host urlsplit reads is not always the host requests sends the token
    # to (a backslash, port 0 or a control character), and it refuses each of those
    try:
        origin = ConnectionOrigin.of(f'{scheme}://{parts.netloc}{path}')
    except ConnectionOriginError:
        raise ValueError(wrong) from None
    # GitHub's own hosts answer http with a redirect to https: every call would work, and each would first send
    # the token unencrypted. One missing letter is enough, so it is refused here
    if origin.scheme == 'http' and f'.{origin.host}'.endswith(_GITHUB_OWN_HOSTS):
        raise ValueError(HTTP_TO_GITHUB)
    return origin.url


def _read_app(app_id, private_key, installation_id) -> dict:
    """Validate one GitHub App credential; the installation ID may be empty (found per repository)."""
    app_id = _text(app_id)
    private_key_pem = _decode_pem_blob(private_key)
    installation_id = _text(installation_id)
    missing = [name for name, value in (('App ID', app_id), ('private key', private_key_pem)) if not value]
    if missing:
        raise ValueError(f'tool_github: {", ".join(missing)} required for GitHub App auth')
    # GitHub also accepts a client ID as the JWT issuer, so retain nonnumeric IDs.
    if re.fullmatch(r'[+-]?[0-9]+', app_id) and int(app_id) <= 0:
        raise ValueError('tool_github: numeric App ID must be greater than zero for GitHub App auth')
    # The installation ID is a path segment of the token URL; only ASCII digits may reach it.
    if installation_id and not _INSTALLATION_ID_RE.fullmatch(installation_id):
        raise ValueError('tool_github: installation ID must be numeric for GitHub App auth')
    if installation_id and int(installation_id) <= 0:
        raise ValueError('tool_github: installation ID must be greater than zero for GitHub App auth')
    # Parse the PEM now so a malformed key surfaces at pipeline open, not on the first tool call.
    github_client.load_app_private_key(private_key_pem)
    return {
        'appId': app_id,
        'privateKeyPem': private_key_pem,
        'installationId': installation_id,
        'rawKey': private_key if isinstance(private_key, str) else '',
    }


# ==== Options ================================================================


def read_tools(raw) -> frozenset:
    """Parse the ``tools`` allowlist into a set of names; empty means every tool.

    The schema types the stored value as an array of the known names; this
    turns it into the set the instance publishes and fails closed on a list
    of blank entries. ``IInstance.validate_tool_names`` checks the names.
    """
    if raw is None:
        return frozenset()
    if not isinstance(raw, (list, tuple)) or not all(isinstance(name, str) for name in raw):
        raise ValueError('tool_github: tools must be a list of tool names')
    names = frozenset(name.strip() for name in raw if name.strip())
    if raw and not names:
        # Entries that are all blank are a mistake, not a request for every tool: fail closed.
        raise ValueError(
            'tool_github: tools has only blank entries; name the tools to publish, or leave tools empty to publish every tool'
        )
    return names


def _whole_number(cfg, key: str, default: int, highest: int) -> int:
    """An integer setting from 0 to ``highest``; absent or None is ``default``, anything else fails naming ``key``."""
    value = cfg.get(key)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= highest:
        raise ValueError(f'tool_github: {key} must be a whole number from 0 to {highest}')
    return value


def read_control_options(cfg) -> dict:
    """
    Read the options that widen what a call may do with the node's credential.

    The read-only gate, the tool allowlist, the GraphQL mutation gate and the
    rate-limit retry policy are the node's configuration, read once when the
    control starts, so no call can widen them. Writes are allowed only when
    ``readOnly`` reads exactly false, and mutations only when
    ``graphqlAllowMutations`` reads exactly true. At start the configuration is
    the resolved view, which gives a setting the stored config leaves absent or
    None the schema's default: ``readOnly`` false (writes allowed),
    ``graphqlAllowMutations`` false, ``tools`` empty (every tool), and each
    retry setting its default. The exact comparisons keep a non-boolean value
    closed, and an absent or None gate closed for a direct caller that passes a
    plain mapping.

    Args:
        cfg: The control's configuration (``IGlobal.config``, the resolved view at start).

    Returns:
        ``readOnly``, ``tools`` (the names; empty means every tool), ``graphqlAllowMutations``,
        ``rateLimitBudgetSeconds`` and ``rateLimitMaxRetries``.

    Raises:
        ValueError: ``tools`` is not a list of names, or a retry setting is out of its range.
    """
    return {
        'readOnly': cfg.get('readOnly') is not False,
        'tools': read_tools(cfg.get('tools')),
        'graphqlAllowMutations': cfg.get('graphqlAllowMutations') is True,
        'rateLimitBudgetSeconds': _whole_number(
            cfg, 'rateLimitBudgetSeconds', github_client.DEFAULT_RETRY_BUDGET_SECONDS, 600
        ),
        'rateLimitMaxRetries': _whole_number(cfg, 'rateLimitMaxRetries', github_client.DEFAULT_MAX_RETRIES, 10),
    }


def read_options(cfg) -> dict:
    """
    Read a call's own options: the default repository and the GraphQL response cap.

    Neither widens what a call may do with the credential: every tool takes the
    repository as an argument anyway, and the cap only decides whether the node
    reads a response GitHub has already sent. The scalars arrive typed and ranged.
    """
    default_repo = _text(cfg.get('defaultRepo'))
    try:
        credentials.check_scope(default_repo, None)
    except github_client.CredentialError:
        raise ValueError('tool_github: defaultRepo must be a repository in owner/repo form') from None
    return {
        'defaultRepo': default_repo,
        'graphqlMaxResponseBytes': cfg.graphqlMaxResponseBytes,
    }
