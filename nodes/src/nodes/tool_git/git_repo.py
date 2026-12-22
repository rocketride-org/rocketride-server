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
pygit2-based git repository wrapper.

All git operations go through libgit2 (via pygit2).  No host ``git`` binary
is required — libgit2 is bundled inside the pygit2 wheel.

Public surface
--------------
GitRepo          — main class, one instance per configured node
GitError         — raised on any git operation failure
"""

from __future__ import annotations

import os
import re
import stat
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePath
from typing import Any, Dict, Generator, List, Optional, Tuple

from depends import depends  # type: ignore

depends(os.path.join(os.path.dirname(os.path.realpath(__file__)), 'requirements.txt'))

import pygit2


# ---------------------------------------------------------------------------
# pygit2 constant compatibility (names changed across versions)
# ---------------------------------------------------------------------------


def _c(name: str, fallback: int) -> int:
    """Return pygit2 constant by name, using fallback if the attribute is absent."""
    return getattr(pygit2, name, fallback)


_GIT_SORT_TIME = _c('GIT_SORT_TIME', 2)

_GIT_STATUS_INDEX_NEW = _c('GIT_STATUS_INDEX_NEW', 1)
_GIT_STATUS_INDEX_MODIFIED = _c('GIT_STATUS_INDEX_MODIFIED', 2)
_GIT_STATUS_INDEX_DELETED = _c('GIT_STATUS_INDEX_DELETED', 4)
_GIT_STATUS_INDEX_RENAMED = _c('GIT_STATUS_INDEX_RENAMED', 8)
_GIT_STATUS_INDEX_TYPECHANGE = _c('GIT_STATUS_INDEX_TYPECHANGE', 16)
_GIT_STATUS_WT_MODIFIED = _c('GIT_STATUS_WT_MODIFIED', 256)
_GIT_STATUS_WT_DELETED = _c('GIT_STATUS_WT_DELETED', 512)
_GIT_STATUS_WT_TYPECHANGE = _c('GIT_STATUS_WT_TYPECHANGE', 1024)
_GIT_STATUS_WT_RENAMED = _c('GIT_STATUS_WT_RENAMED', 2048)
_GIT_STATUS_WT_NEW = _c('GIT_STATUS_WT_NEW', 128)

_GIT_MERGE_ANALYSIS_UP_TO_DATE = _c('GIT_MERGE_ANALYSIS_UP_TO_DATE', 2)
_GIT_MERGE_ANALYSIS_FASTFORWARD = _c('GIT_MERGE_ANALYSIS_FASTFORWARD', 4)
_GIT_MERGE_ANALYSIS_NORMAL = _c('GIT_MERGE_ANALYSIS_NORMAL', 8)

_GIT_RESET_HARD = _c('GIT_RESET_HARD', 3)

# libgit2 credential type bitmask (passed as ``allowed_types`` to credential callbacks).
# Names changed from GIT_CREDTYPE_* to GIT_CREDENTIAL_* in libgit2 1.0; try both.
_GIT_CREDENTIAL_USERPASS_PLAINTEXT = _c('GIT_CREDENTIAL_USERPASS_PLAINTEXT', _c('GIT_CREDTYPE_USERPASS_PLAINTEXT', 1))
_GIT_CREDENTIAL_SSH_KEY = _c('GIT_CREDENTIAL_SSH_KEY', _c('GIT_CREDTYPE_SSH_KEY', 2))

# libgit2's redirect setting that follows no redirect to another host. pygit2 offers no argument for it, and
# its fetch and push options leave it 0, which libgit2 takes as following one, Authorization header and all.
_GIT_REMOTE_REDIRECT_NONE = getattr(getattr(pygit2, 'C', None), 'GIT_REMOTE_REDIRECT_NONE', 1)

#: Why a remote call is refused when that setting cannot be made
_REDIRECTS_NOT_REFUSED = (
    'The remote call is refused: this pygit2 did not let the node turn off redirects to another host, '
    'so the configured credentials could follow one.'
)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class GitError(Exception):
    """Raised when a git operation fails."""


# ---------------------------------------------------------------------------
# Remote URLs: the host part libgit2 reads, and the endpoint it connects to
# ---------------------------------------------------------------------------

#: The port a remote URL's scheme means when the URL names none
_DEFAULT_PORTS = {'https': 443, 'http': 80, 'ssh': 22, 'git': 9418}

#: A URL scheme as RFC 3986 spells one
_SCHEME = re.compile(r'[A-Za-z][A-Za-z0-9+.-]*')

#: A Windows drive letter, which starts a local path, not a host
_DRIVE = re.compile(r'^[A-Za-z]:')

#: What a plain authority never holds: a character another URL parser ends the host part at (? #), an escape
#: (% \), whitespace or a control character
_NOT_PLAIN = re.compile(r'[?#%\\\s\x00-\x1f\x7f-\x9f]')

#: A plain host with an optional port: a name, or an IPv6 address in brackets
_HOST_PORT = re.compile(r'(?:\[(?P<ipv6>[0-9A-Fa-f:.]+)\]|(?P<name>[^\[\]:@]+))(?::(?P<port>[0-9]{1,5}))?')

#: Why a repository URL is refused when its host part is not a plain host
_URL_NOT_PLAIN = (
    'The repository URL is refused: it must have no "#", and its host part must be a plain host, that is an '
    'optional user, a host name or an IPv6 address in brackets, and an optional port, with no "?", "#", "%", '
    '"\\", whitespace, control character or second "@".'
)

#: An endpoint: the scheme, host and port a remote URL connects to
_Endpoint = Tuple[str, str, int]


def _remote_authority(text: str) -> Optional[Tuple[str, str]]:
    """The scheme and authority of a remote URL, read as libgit2 reads them; None for a local path or another scheme.

    The authority is everything between ``://`` and the first ``/``. In SSH's
    short form ``[user@]host:path`` (no scheme, and no slash before the colon)
    it is everything before the first colon; an ``@`` after that colon and
    before the first slash leaves the authority unclear (``a:b@c:path``), so
    it is given as empty, which is not plain.
    """
    # Step 1: a URL with a scheme names a host only for the schemes the credentials can be for
    head, sep, rest = text.partition('://')
    if sep:
        scheme = head.lower()
        scheme = 'ssh' if scheme in ('git+ssh', 'ssh+git') else scheme
        if not _SCHEME.fullmatch(head) or scheme not in _DEFAULT_PORTS:
            return None
        return scheme, rest.split('/', 1)[0]

    # Step 2: SSH's short form; a drive letter, or a slash before the colon, starts a local path
    colon = text.find(':')
    slashes = [i for i in (text.find('/'), text.find('\\')) if i >= 0]
    first_slash = min(slashes, default=len(text))
    if colon <= 0 or colon > first_slash or _DRIVE.match(text):
        return None
    return 'ssh', '' if '@' in text[colon:first_slash] else text[:colon]


def _plain_host_port(scheme: str, authority: str) -> Optional[Tuple[str, int]]:
    """The host and port of *authority*; None unless it is a plain host.

    A plain host is one optional user part (``user[:password]@``), then a host
    name or an IPv6 address in brackets, then an optional ``:port``. Anything
    else (a ``?``, ``#``, ``%``, ``\\``, whitespace or a control character
    anywhere, a second ``@``, no host, a port out of range) is not plain.
    """
    # Step 1: characters and @ signs no plain authority holds
    if _NOT_PLAIN.search(authority) or authority.count('@') > 1:
        return None

    # Step 2: the host and port after the user part
    match = _HOST_PORT.fullmatch(authority.rpartition('@')[2])
    if match is None:
        return None
    port = int(match['port']) if match['port'] else _DEFAULT_PORTS[scheme]
    return (match['ipv6'] or match['name'], port) if 0 < port < 65536 else None


def _ssh_path(text: str) -> str:
    """The path of an SSH remote URL: after the authority of ``ssh://``, after the first colon of the short form."""
    head, sep, rest = text.partition('://')
    if sep:
        return rest.partition('/')[2]
    return text[text.find(':') + 1 :]


def _ssh_on_origin(url: Any, origin: Any, ssh_host: str = '') -> bool:
    """
    Whether an SSH remote URL is on the Git connection's SSH host and under its path: the only URLs its key goes to.

    The host is compared as ``_endpoint`` reads it (DNS case, a trailing dot, IDNA), on any port (SSH runs on its own
    port, not the connection's http or https one), with the connection's SSH host, or its URL's host when it names
    none. The path is compared segment by segment with the connection's path, as ``ConnectionOrigin`` compares an
    http one; a path with a dot segment, a backslash or an escape is not on it.

    Args:
        url: The remote URL libgit2 is authenticating.
        origin: The connection's origin (``ai.common.utils.ConnectionOrigin``).
        ssh_host: The connection's SSH host as ``ssh_host_of`` reads it; '' for the origin's host.

    Returns:
        True when the key may be given for ``url``.
    """
    endpoint = _endpoint(url)
    if endpoint is None or endpoint[0] != 'ssh' or endpoint[1] != (ssh_host or origin.host):
        return False
    path = _ssh_path(url.strip())
    if '\\' in path or '%' in path:
        return False
    pieces = path.split('/')
    if pieces and pieces[0] == '':
        pieces = pieces[1:]
    if pieces and pieces[-1] == '':
        pieces = pieces[:-1]
    if any(piece in ('.', '..') for piece in pieces):
        return False
    return tuple(pieces[: len(origin.prefix)]) == tuple(origin.prefix)


#: What a connection's SSH host never holds: a user, a port, a path, a query, an escape or whitespace
_SSH_HOST_NOT_PLAIN = re.compile(r'[/:@?#%\\\[\]\s\x00-\x1f\x7f-\x9f]')


def ssh_host_of(value: Any) -> str:
    """
    A Git connection's SSH host as the key's host comparison reads it: lower-cased, IDNA-encoded, one trailing dot off.

    Args:
        value: The connection's SSH host field.

    Returns:
        The host, or '' when the field is empty (the connection's URL's host is used then).

    Raises:
        GitError: The field is not a host name alone (a user, port, path or scheme in it), or does not encode.
    """
    import idna  # deferred: installed with requests in every engine, as _endpoint's is

    host = str(value or '').strip().rstrip('.')
    if not host:
        return ''
    refusal = "The Git connection's SSH host must be a host name alone, such as ssh.github.com: no user, port or path."
    if _SSH_HOST_NOT_PLAIN.search(host):
        raise GitError(refusal)
    if not host.isascii():
        try:
            host = idna.encode(host, uts46=True).decode('ascii')
        except (idna.IDNAError, UnicodeError):
            raise GitError(refusal) from None
    return host.lower()


def _url_refused(url: Any) -> bool:
    """Whether a repository URL is refused: one with a ``#``, or a remote URL whose authority is not plain."""
    text = url.strip() if isinstance(url, str) else ''
    remote = _remote_authority(text)
    return '#' in text or (remote is not None and _plain_host_port(*remote) is None)


def _endpoint(url: Any) -> Optional[_Endpoint]:
    """The scheme, host and port a remote URL connects to; None for a local path, ``file://`` or what does not parse.

    The SSH short form ``user@host:path`` is ``ssh`` on port 22. A user name or
    password in the URL is no part of it, the host is compared as DNS compares
    it (case, a trailing dot and IDNA), and a port the URL leaves out is its
    scheme's. A URL ``_url_refused`` refuses has none.
    """
    # Step 1: the authority as libgit2 reads it, which must be a plain host
    text = url.strip() if isinstance(url, str) else ''
    remote = _remote_authority(text)
    host_port = _plain_host_port(*remote) if remote is not None and not _url_refused(text) else None
    if host_port is None:
        return None
    scheme, (host, port) = remote[0], host_port

    # Step 2: the host as the HTTP clients and libgit2 send it: an ASCII name lower-cased as written; any other name
    # IDNA 2008 with the UTS 46 mapping (requests calls idna.encode(host, uts46=True)), so faß.de is xn--fa-hia.de.
    # Python's own 'idna' codec is IDNA 2003, which maps 'ß' to 'ss': a token configured for faß.de would have been
    # given to fass.de, another host. A name that does not encode has no endpoint, so nothing is given to it
    import idna  # deferred: installed with requests in every engine, as the node's other imports are

    host = host.rstrip('.')
    if not host.isascii():
        try:
            host = idna.encode(host, uts46=True).decode('ascii')
        except (idna.IDNAError, UnicodeError):
            return None
    host = host.lower()
    return (scheme, host, port) if host else None


# ---------------------------------------------------------------------------
# Auth callbacks
# ---------------------------------------------------------------------------


class _Callbacks(pygit2.RemoteCallbacks):
    """Remote callbacks that note each reference the remote refused to update during a push.

    libgit2 reports a refused reference (a hook that declined it, a protected
    branch) only through ``push_update_reference``; ``Remote.push`` itself
    returns as if the push succeeded. Every network call gets these
    callbacks, so ``push`` can fail on a refusal whatever the authentication.

    They also refuse every redirect to another host: pygit2 hands the
    callbacks the fetch or push options it built (a clone's fetch options
    included) just before the call, and the setters below turn redirects to
    another host off in them. libgit2 would otherwise send the credentials it
    already holds to the host a redirect names, without asking the callbacks.
    Each setter reads the setting back and refuses the call when it did not
    take, and no credential is given in a call whose options never came, so a
    pygit2 that drops either step refuses the call rather than losing the guard.
    """

    def __init__(self) -> None:
        """Start with no refusal noted."""
        # Step 1: pygit2's own setup, then an empty list of (reference, the remote's reason)
        super().__init__()
        self.refused: List[tuple] = []

    @staticmethod
    def _refuse_redirects(opts: Any) -> Any:
        """Turn redirects to another host off in *opts*; raise GitError when the setting does not read back as off."""
        # Step 1: the setting; options with no such field refuse the assignment, which the read-back reports
        try:
            opts.follow_redirects = _GIT_REMOTE_REDIRECT_NONE
        except AttributeError:
            pass

        # Step 2: read back before the network call starts; a missing setting or another value is refused
        if getattr(opts, 'follow_redirects', None) != _GIT_REMOTE_REDIRECT_NONE:
            raise GitError(_REDIRECTS_NOT_REFUSED)
        return opts

    def _refuse_unguarded_call(self) -> None:
        """Raise GitError unless this call's fetch or push options have redirects to another host turned off."""
        # Step 1: the options pygit2 handed this call; none at all means the setters never ran
        for opts in (self.fetch_options, self.push_options):
            if opts is not None and getattr(opts, 'follow_redirects', None) == _GIT_REMOTE_REDIRECT_NONE:
                return
        raise GitError(_REDIRECTS_NOT_REFUSED)

    @property
    def fetch_options(self) -> Any:
        """The fetch options pygit2 built for this call, or None before it builds them."""
        return getattr(self, '_fetch_options', None)

    @fetch_options.setter
    def fetch_options(self, opts: Any) -> None:
        """Keep the fetch options, with redirects to another host refused."""
        self._fetch_options = self._refuse_redirects(opts)

    @property
    def push_options(self) -> Any:
        """The push options pygit2 built for this call, or None before it builds them."""
        return getattr(self, '_push_options', None)

    @push_options.setter
    def push_options(self, opts: Any) -> None:
        """Keep the push options, with redirects to another host refused."""
        self._push_options = self._refuse_redirects(opts)

    def push_update_reference(self, refname: str, message: Optional[str]) -> None:
        """Note a reference the remote refused; ``message`` is None for one it accepted."""
        # Step 1: only a refusal carries a message; push reads the list once the remote has answered
        if message:
            self.refused.append((refname, message))


#: How long the redirect check may wait for the Git server's answer, in seconds
_DISCOVERY_TIMEOUT = 30


def _refuse_off_origin_redirect(url: str, service: str, username: str, token: str, origin: Any) -> None:
    """
    Refuse a remote call whose repository the Git server redirects off the connection's origin.

    libgit2 follows a redirect to another path on the same host with the credential it already holds, without
    asking :meth:`_ConnectionCallbacks.credentials` again (its "no redirect" setting stops only redirects to another
    host), so the origin check there never sees the path the token goes to. The request a smart-HTTP server
    redirects is the first one libgit2 makes, the discovery ``GET <url>/info/refs?service=<service>`` (a POST is
    never replayed to a redirect), so that request is made here first, with the connection's login and redirects
    off: a redirect to a URL off the origin refuses the call before libgit2 runs. What remains is a server that
    answers this request and libgit2's differently: it is the connection's own server, already trusted with the
    token, and the README says so.

    Args:
        url: The repository URL the call is for (the clone URL, or the remote's fetch or push URL).
        service: ``git-upload-pack`` for a clone or fetch, ``git-receive-pack`` for a push.
        username: The connection's user name.
        token: The connection's token; never quoted.
        origin: The connection's origin (``ai.common.utils.ConnectionOrigin``).

    Raises:
        GitError: The server redirects off the origin, or could not be asked. Nothing names the token.
    """
    # deferred: engine-path imports, as the node's others are
    from urllib.parse import urljoin

    from ai.common.utils.no_env_http import no_cookie_session
    from ai.common.utils.outbound import outbound_session

    probe = f'{str(url).rstrip("/")}/info/refs?service={service}'
    try:
        origin.require(probe, 'The Git remote URL')
    except ValueError as exc:
        raise GitError(str(exc)) from None
    session = outbound_session(no_cookie_session())
    try:
        response = session.get(
            probe, auth=(username, token), allow_redirects=False, stream=True, timeout=_DISCOVERY_TIMEOUT
        )
        status, location = response.status_code, response.headers.get('Location', '')
        response.close()
    except Exception as exc:
        # Unanswered, the redirect cannot be ruled out: the call is refused rather than handed to libgit2 blind
        raise GitError(
            f'The Git server could not be asked whether it redirects the repository ({type(exc).__name__}), so the '
            "Git connection's token is not given to it."
        ) from None
    finally:
        session.close()
    if 300 <= status < 400 and location:
        try:
            origin.require(urljoin(probe, location), 'The URL the Git server redirects to')
        except ValueError:
            raise GitError(
                "The Git server redirects the repository off the Git connection's server and path, so the "
                "connection's token is not given to it."
            ) from None


class _ConnectionCallbacks(_Callbacks):
    """
    A Git connection's credentials, each given only where the connection names.

    The user name and token go to an http or https URL on the connection's origin (scheme, host, port, path); the SSH
    key goes to an SSH URL on the connection's SSH host under its path (``_ssh_on_origin``). Any other URL gets
    nothing. The key is written to a temporary file for libgit2 on its first use and removed when the call ends
    (``close``).
    """

    def __init__(
        self, username: str, token: str, ssh_key: str, ssh_passphrase: str, origin: Any, ssh_host: str = ''
    ) -> None:
        """Store the connection's credentials, its origin (``ConnectionOrigin``) and its SSH host ('' for the origin's)."""
        super().__init__()
        self._username = username or 'git'
        self._token = token
        self._key_content = ssh_key
        self._passphrase = ssh_passphrase
        self._origin = origin
        self._ssh_host = ssh_host
        self._tmp_path: Optional[str] = None

    def credentials(
        self,
        url: str,
        username_from_url: Optional[str],
        allowed_types: int,
    ) -> Any:
        """Return the connection's credential for ``url``: its key for an SSH URL, its UserPass for an http(s) one."""
        endpoint = _endpoint(url)
        if endpoint is not None and endpoint[0] == 'ssh':
            return self._key(url, username_from_url, allowed_types)

        # The URL libgit2 is authenticating: the connection's scheme, host and port, under its path; never quoted
        try:
            self._origin.require(url, 'The Git remote URL')
        except ValueError as exc:
            raise GitError(str(exc)) from None
        self._refuse_unguarded_call()
        if not self._token:
            raise GitError(
                'The Git connection holds no token, so the HTTPS remote gets no credential: add a token to the '
                'connection, or use an SSH remote.'
            )
        if not (allowed_types & _GIT_CREDENTIAL_USERPASS_PLAINTEXT):
            raise GitError('The Git server does not accept a user name and token, which the Git connection sends.')
        return pygit2.UserPass(self._username, self._token)

    def _key(self, url: str, username_from_url: Optional[str], allowed_types: int) -> Any:
        """Write the connection's key to a temp file on first use and return a Keypair for an SSH URL on its SSH host."""
        if not _ssh_on_origin(url, self._origin, self._ssh_host):
            raise GitError(
                f"The Git remote URL is not an SSH remote on the Git connection's server (SSH host "
                f'{self._ssh_host or self._origin.host}, under the path of {self._origin.url}); the SSH key is not '
                'given to it.'
            )
        self._refuse_unguarded_call()
        if not self._key_content:
            raise GitError(
                'The Git connection holds no SSH key, so the SSH remote gets no credential: add one to the '
                'connection, or use an HTTPS remote.'
            )
        if not (allowed_types & _GIT_CREDENTIAL_SSH_KEY):
            raise GitError('The Git server does not accept an SSH key, which the Git connection holds for SSH remotes.')
        # Write the private key to a temp file so libgit2 can read it. The file is removed in close()
        if self._tmp_path is None:
            fd = tempfile.NamedTemporaryFile(mode='w', suffix='.pem', delete=False)
            try:
                fd.write(self._key_content)
            finally:
                fd.close()
            self._tmp_path = fd.name
            # Restrict permissions: owner read-only
            os.chmod(self._tmp_path, stat.S_IRUSR)
        return pygit2.Keypair(
            username_from_url or 'git',
            pubkey='',
            privkey=self._tmp_path,
            passphrase=self._passphrase or '',
        )

    def close(self) -> None:
        """Delete the temporary key file if it was created."""
        if self._tmp_path is not None:
            try:
                os.chmod(self._tmp_path, stat.S_IRUSR | stat.S_IWUSR)
                os.unlink(self._tmp_path)
            except OSError:
                pass
            self._tmp_path = None


# ---------------------------------------------------------------------------
# Helper utilities
# ---------------------------------------------------------------------------


def scrub_credentials(exc: Exception) -> str:
    """Scrub potential credentials from a libgit2 error message.

    Redacts the user part of a URL of any scheme: ``ssh://user:pass@host``
    becomes ``ssh://<redacted>@host``, as ``https://user:pass@host`` becomes
    ``https://<redacted>@host``. The user part is everything after ``://`` up
    to the last ``@`` before the next ``/``. One pass with ``str.find``, no
    regular expression, so a remote's long message costs time in proportion
    to its length.
    """
    # Step 1: each :// in turn; its authority ends at the next / (or the end of the text). That / can be the
    # first of the next URL's ://, whose : is then the last character already copied, so the search for the
    # next :// starts one character back
    text = str(exc)
    out: List[str] = []
    done = 0
    while (sep := text.find('://', max(done - 1, 0))) >= 0:
        start = sep + 3
        end = text.find('/', start)
        end = len(text) if end < 0 else end

        # Step 2: the user part, up to the authority's last @, is redacted; the scheme and host stay
        at = text.rfind('@', start, end)
        out.append(text[done:start])
        out.append('<redacted>' + text[at:end] if at >= 0 else text[start:end])
        done = end
    out.append(text[done:])
    return ''.join(out)


def _without_login(url: str) -> str:
    """*url* with any user name and password before its host removed, for a tool result that names the URL.

    Only a URL with a scheme can carry a password (``https://user:pass@host/repo``): its authority, up to its last
    ``@``, loses the login. SSH's short form ``user@host:path`` holds a user name and no password, and is kept as it is.
    """
    head, sep, rest = url.partition('://')
    if not sep:
        return url
    authority, slash, path = rest.partition('/')
    return f'{head}{sep}{authority.rpartition("@")[2]}{slash}{path}'


def _in_git_dir(full: PurePath, workdir: PurePath) -> bool:
    """Whether *full*, a resolved path inside *workdir*, is in the working tree's ``.git``, whatever its case.

    The name is compared without case on every platform: on a filesystem that
    ignores case (Windows and macOS by default) ``.GIT`` and ``.Git`` are the
    same folder as ``.git``. Where both exist, the first part of the path is
    also compared with ``.git`` as a file, which catches any other spelling
    the filesystem takes for the same folder.
    """
    # Step 1: the first part of the path below the working tree, by name without case
    parts = full.relative_to(workdir).parts
    if not parts:
        return False
    if os.path.normcase(parts[0]).casefold() == '.git':
        return True

    # Step 2: the same folder under another spelling, where both exist
    first, dotgit = workdir / parts[0], workdir / '.git'
    try:
        return os.path.exists(first) and os.path.exists(dotgit) and os.path.samefile(first, dotgit)
    except OSError:
        return False


def _sig(repo: pygit2.Repository, name: str = '', email: str = '') -> pygit2.Signature:
    """Build a git signature, falling back to repo config then defaults."""
    cfg_name = ''
    cfg_email = ''
    try:
        cfg_name = repo.config['user.name']
        cfg_email = repo.config['user.email']
    except (KeyError, pygit2.GitError):
        pass
    return pygit2.Signature(
        name or cfg_name or 'RocketRide Agent',
        email or cfg_email or 'agent@rocketride.local',
    )


def _commit_to_dict(commit: pygit2.Commit) -> Dict[str, Any]:
    """Convert a pygit2 Commit to a serialisable dict."""
    return {
        'sha': str(commit.id),
        'short_sha': str(commit.id)[:8],
        'message': commit.message.strip(),
        'author': commit.author.name,
        'author_email': commit.author.email,
        'date': datetime.fromtimestamp(commit.author.time, tz=timezone.utc).isoformat(),
        'committer': commit.committer.name,
    }


def _entry_to_dict(entry: pygit2.IndexEntry) -> Dict[str, str]:
    """Serialise a pygit2 IndexEntry to a plain dict."""
    return {'path': entry.path, 'id': str(entry.id)}


def _conflict_path(conflict: Any) -> str:
    """Return a useful path from either pygit2 conflict representation."""
    if isinstance(conflict, tuple):
        ancestor, ours, theirs = conflict
    else:
        ancestor = getattr(conflict, 'ancestor', None)
        ours = getattr(conflict, 'our', None) or getattr(conflict, 'ours', None)
        theirs = getattr(conflict, 'their', None) or getattr(conflict, 'theirs', None)
    for entry in (ours, theirs, ancestor):
        if entry is not None and getattr(entry, 'path', None):
            return entry.path
    return '<unknown>'


def _bounded_paths(paths: List[str], limit: int = 10) -> str:
    """Return a comma-separated path list capped at *limit* entries."""
    shown = ', '.join(paths[:limit])
    remaining = len(paths) - limit
    if remaining > 0:
        shown += f' (+{remaining} more)'
    return shown


# ---------------------------------------------------------------------------
# Main class
# ---------------------------------------------------------------------------


class GitRepo:
    """
    Thin wrapper around a pygit2.Repository providing all tool operations.

    Parameters
    ----------
    repo_path:
        Absolute path to an existing local repository.
    auth_type:
        ``"none"``, or ``"connection"`` (a Git connection's credentials).
    username, token, ssh_key, ssh_passphrase:
        The Git connection's credentials.
    origin, ssh_host:
        The Git connection's origin and SSH host: where each credential may go.

    The gates are each call's: the destructive operations (force-push,
    force-deleting a branch) take ``safe_mode`` per call, and the node's
    instance refuses every write tool when the call's read-only setting is on.
    """

    def __init__(
        self,
        *,
        repo_path: str,
        auth_type: str = 'none',
        username: str = '',
        token: str = '',
        ssh_key: str = '',
        ssh_passphrase: str = '',
        origin: Any = None,
        ssh_host: str = '',
    ) -> None:
        """Configure the wrapper and optionally open an existing local repository.

        Args:
            repo_path: Absolute path to an existing local repository, or empty
                string to defer opening (use ``clone`` / ``init`` at runtime).
            auth_type: Remote authentication method: ``"none"``, or
                ``"connection"`` for a Git connection's credentials.
            username: The connection's user name, sent with its token.
            token: The connection's personal access token or password, for HTTPS remotes.
            ssh_key: The connection's PEM-encoded SSH private key, for SSH remotes.
            ssh_passphrase: Passphrase for the SSH private key (may be empty).
            origin: In the connection mode, the Git connection's
                ``ConnectionOrigin``: the user name and token are given only to
                URLs on it, path included, and the SSH key only to SSH URLs on
                its SSH host under its path, whatever the configured URL or a
                repository's remotes name. A clone or fetch from any other
                server gets no credential; a push there is refused.
            ssh_host: The connection's SSH host (``ssh_host_of``); '' for the
                origin's host.
        """
        self._origin = origin
        self._ssh_host = ssh_host
        self._repo_path = repo_path
        self._auth_type = auth_type.lower()
        self._username = username
        self._token = token
        self._ssh_key = ssh_key
        self._ssh_passphrase = ssh_passphrase
        self._repo: Optional[pygit2.Repository] = None

        if repo_path:
            self._repo = self._open(repo_path)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _open(path: str) -> pygit2.Repository:
        """Open an existing repository at *path*, raising GitError if not found."""
        try:
            return pygit2.Repository(path)
        except pygit2.GitError as exc:
            raise GitError(f'Not a git repository: {path!r} — {exc}') from exc

    def open(self, path: str) -> None:
        """Open an existing local repository at *path* and bind it to this wrapper.

        Validates that *path* exists and is a directory before opening, then sets
        ``self._repo`` and ``self._repo_path``. Raises GitError on any failure
        (missing path, not a directory, or not a git repository).
        """
        p = Path(path)
        if not p.exists():
            raise GitError(f'repoPath {path!r} does not exist')
        if not p.is_dir():
            raise GitError(f'repoPath {path!r} is not a directory')
        self._repo = self._open(path)
        self._repo_path = path

    @contextmanager
    def _callbacks(self) -> Generator[_Callbacks, None, None]:
        """Context manager that yields the callbacks for the configured authentication, never None.

        With no authentication the plain callbacks still note refused
        references, and their credential call passes, as no callbacks would.
        A Git connection's token and key are given only where it names.
        """
        # Step 1: the connection's credentials, for its origin only; none still gets the push check
        cb: _Callbacks
        if self._auth_type == 'connection':
            if self._origin is None:
                raise GitError('The Git connection has no server: the node gives its credentials to no URL.')
            cb = _ConnectionCallbacks(
                self._username, self._token, self._ssh_key, self._ssh_passphrase, self._origin, self._ssh_host
            )
        else:
            cb = _Callbacks()

        # Step 2: an SSH key written for the call is deleted when it ends
        try:
            yield cb
        finally:
            if isinstance(cb, _ConnectionCallbacks):
                cb.close()

    def _check_redirects(self, url: Optional[str], service: str) -> None:
        """On a Git connection, refuse a repository its server redirects off the connection's origin (http(s) only).

        A repository on another server is not probed: the probe would carry the connection's login there, and the
        clone or fetch itself gets no credential (the callbacks give none off the origin).
        """
        if self._auth_type != 'connection' or self._origin is None or not url:
            return
        if not str(url).lower().startswith(('https://', 'http://')):
            # Not smart HTTP: the connection's token is a user name and password, which only HTTP(S) takes
            return
        # A remote whose authority is not plain (a backslash, a space, a second @) names one host to one parser and
        # another to the probe's client: refused before the probe sends the token anywhere
        if _url_refused(url):
            raise GitError(_URL_NOT_PLAIN)
        if not self._origin.admits(url):
            return
        _refuse_off_origin_redirect(url, service, self._username, self._token, self._origin)

    def _refuse_push_off_connection(self, url: Optional[str]) -> None:
        """
        On a Git connection, refuse a push to a remote server other than the connection's.

        The node writes only where the connection says: a push elsewhere would carry the repository's commits to a
        server the connection does not name, and that server gets no credential of it. A local path is not a server.

        Raises:
            GitError: The remote is a server other than the connection's. Never quotes a login or a secret.
        """
        if self._auth_type != 'connection' or self._origin is None or not url:
            return
        endpoint = _endpoint(url)
        if endpoint is None:
            return
        on_connection = (
            _ssh_on_origin(url, self._origin, self._ssh_host) if endpoint[0] == 'ssh' else self._origin.admits(url)
        )
        if not on_connection:
            raise GitError(
                f"tool_git pushes only to the Git connection's server ({self._origin.url}): this remote is elsewhere, "
                "and the node sends no other server the repository's commits or the connection's credentials."
            )

    def _require_repo(self) -> pygit2.Repository:
        """Return the active repository or raise GitError if none is loaded."""
        if self._repo is None:
            raise GitError('No repository loaded. Set repoPath in config or call clone first.')
        return self._repo

    @staticmethod
    def _safe_guard(operation: str, safe_mode: bool) -> None:
        """Raise GitError if the call's safe mode is on, blocking the named operation."""
        if safe_mode:
            raise GitError(f'{operation!r} is blocked in safe mode. Set safeMode=false in node config to allow it.')

    def _resolve_ref(self, repo: pygit2.Repository, ref: str) -> pygit2.Commit:
        """Resolve a ref string (branch name, tag, sha) to a Commit."""
        try:
            obj = repo.revparse_single(ref)
            if obj.type_str == 'tag':
                obj = obj.peel(pygit2.Commit)
            if obj.type_str != 'commit':
                raise GitError(f'{ref!r} does not resolve to a commit')
            return obj  # type: ignore[return-value]
        except (KeyError, pygit2.GitError):
            # KeyError: missing ref. pygit2.GitError: malformed ref syntax.
            raise GitError(f'Ref {ref!r} not found') from None

    # ------------------------------------------------------------------
    # Group 1 — Repository
    # ------------------------------------------------------------------

    def close(self) -> None:
        """Let go of the repository: libgit2's handles on its files, pack files included, are released now.

        A ``pygit2.Repository`` dropped without this keeps those handles until
        the garbage collector finds it, and on Windows an open pack file stops
        its folder from being deleted. Closing the wrapper deletes nothing.
        """
        # Step 1: the wrapper forgets the repository first, so a failed release cannot leave it half held
        repo, self._repo = self._repo, None
        if repo is not None:
            repo.free()

    @staticmethod
    def _refuse_occupied(path: str) -> None:
        """Raise GitError when *path* is a file or a folder with something in it: a new repository needs an empty one."""
        # Step 1: a path that does not exist yet, or an empty folder, is free; anything else is refused
        dest = Path(path)
        if dest.exists():
            if dest.is_file():
                raise GitError(f'Destination {path!r} exists as a file')
            if dest.is_dir() and any(dest.iterdir()):
                raise GitError(f'Destination {path!r} exists and is not empty')

    def clone(self, url: str, path: str, branch: Optional[str] = None) -> Dict[str, Any]:
        """Clone *url* into *path*; a remote with no commits yet gives an empty clone, with no SHA.

        A URL with a ``#``, or whose host part is not a plain host, is refused:
        libgit2 reads the host part up to the first ``/`` and the host after its
        last ``@``, where another parser can read a different host.
        """
        # Step 1: such a URL is refused before anything connects; the message does not repeat the URL
        if _url_refused(url):
            raise GitError(_URL_NOT_PLAIN)

        # Step 2: the destination must be new or empty
        self._refuse_occupied(path)

        # Step 3: the clone, with the configuration's credentials (on a connection, after the redirect check)
        self._check_redirects(url, 'git-upload-pack')
        with self._callbacks() as cb:
            try:
                kwargs: Dict[str, Any] = {'callbacks': cb}
                if branch:
                    kwargs['checkout_branch'] = branch
                repo = pygit2.clone_repository(url, path, **kwargs)
            except pygit2.GitError as exc:
                raise GitError(f'Clone failed: {scrub_credentials(exc)}') from exc

        # Step 4: the wrapper works on it from now on, before anything else is read from it
        self._repo = repo
        self._repo_path = path

        # Step 5: an empty remote leaves HEAD unborn: its branch is the one HEAD names, and there is no commit. The
        # result names the URL without a user name or password written in it
        shown = _without_login(url)
        if repo.head_is_unborn:
            target = repo.lookup_reference('HEAD').target
            name = (
                target[len('refs/heads/') :] if isinstance(target, str) and target.startswith('refs/heads/') else None
            )
            return {'status': 'cloned', 'url': shown, 'path': path, 'branch': name, 'sha': None, 'empty': True}
        return {
            'status': 'cloned',
            'url': shown,
            'path': path,
            'branch': repo.head.shorthand,
            'sha': str(repo.head.target),
        }

    def init(self, path: str, initial_branch: str = 'main') -> Dict[str, Any]:
        """Initialise a new empty repository at *path*, refused where something, a repository above all, already is.

        libgit2 opens an existing repository again instead of failing, which
        would hand back its history and remotes as a "new" repository.
        """
        # Step 1: the destination must be new or empty
        self._refuse_occupied(path)

        # Step 2: the repository, in a folder made for it when needed
        Path(path).mkdir(parents=True, exist_ok=True)
        try:
            repo = pygit2.init_repository(path, initial_head=initial_branch)
        except pygit2.GitError as exc:
            raise GitError(f'Init failed: {exc}') from exc
        self._repo = repo
        self._repo_path = path
        return {'status': 'initialised', 'path': path, 'branch': initial_branch}

    # ------------------------------------------------------------------
    # Group 2 — Status & Info
    # ------------------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        """Return working-tree status."""
        repo = self._require_repo()
        staged: List[str] = []
        unstaged: List[str] = []
        untracked: List[str] = []

        flags_staged = (
            _GIT_STATUS_INDEX_NEW
            | _GIT_STATUS_INDEX_MODIFIED
            | _GIT_STATUS_INDEX_DELETED
            | _GIT_STATUS_INDEX_RENAMED
            | _GIT_STATUS_INDEX_TYPECHANGE
        )
        flags_unstaged = (
            _GIT_STATUS_WT_MODIFIED | _GIT_STATUS_WT_DELETED | _GIT_STATUS_WT_TYPECHANGE | _GIT_STATUS_WT_RENAMED
        )

        for filepath, flags in repo.status().items():
            if flags & flags_staged:
                staged.append(filepath)
            if flags & flags_unstaged:
                unstaged.append(filepath)
            if flags & _GIT_STATUS_WT_NEW:
                untracked.append(filepath)

        branch = repo.head.shorthand if not repo.head_is_unborn else '(unborn)'
        return {
            'branch': branch,
            'staged': staged,
            'unstaged': unstaged,
            'untracked': untracked,
            'clean': not staged and not unstaged and not untracked,
        }

    def log(
        self,
        max_count: int = 20,
        branch: Optional[str] = None,
        path: Optional[str] = None,
        author: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Return commit history."""
        repo = self._require_repo()
        max_count = min(max(1, int(max_count)), 200)

        if branch:
            try:
                start = repo.branches[branch].target
            except KeyError:
                raise GitError(f'Branch {branch!r} not found') from None
        elif repo.head_is_unborn:
            return []
        else:
            start = repo.head.target

        since_ts = _parse_ts(since) if since else None
        until_ts = _parse_ts(until) if until else None

        commits = []
        # The walk runs newest commit time first, so the range uses commit time as git log does;
        # a rebased commit keeps an older author date and would otherwise end the walk early.
        for commit in repo.walk(start, _GIT_SORT_TIME):
            if since_ts and commit.commit_time < since_ts:
                break
            if until_ts and commit.commit_time > until_ts:
                continue
            if author and author.lower() not in commit.author.name.lower():
                continue
            if path and not _commit_touches_path(repo, commit, path):
                continue
            commits.append(_commit_to_dict(commit))
            if len(commits) >= max_count:
                break

        return commits

    def show(self, ref: str) -> Dict[str, Any]:
        """Return full commit details including diff."""
        repo = self._require_repo()
        commit = self._resolve_ref(repo, ref)
        result = _commit_to_dict(commit)
        if commit.parents:
            diff = repo.diff(commit.parents[0].tree, commit.tree)
        else:
            # Initial commit — diff against an empty tree so all lines show as additions.
            empty = repo.TreeBuilder().write()
            diff = repo.diff(repo.get(empty), commit.tree)
        result['diff'] = diff.patch or ''
        result['stats'] = {
            'files_changed': diff.stats.files_changed,
            'insertions': diff.stats.insertions,
            'deletions': diff.stats.deletions,
        }
        return result

    # ------------------------------------------------------------------
    # Group 3 — Diff & Inspection
    # ------------------------------------------------------------------

    def diff(
        self,
        ref_a: Optional[str] = None,
        ref_b: Optional[str] = None,
        path: Optional[str] = None,
        staged: bool = False,
    ) -> Dict[str, Any]:
        """Produce a unified diff."""
        repo = self._require_repo()

        if staged:
            # Index vs HEAD
            if repo.head_is_unborn:
                d = repo.index.diff_to_tree()
            else:
                head_commit = repo.revparse_single('HEAD')
                d = repo.index.diff_to_tree(head_commit.peel(pygit2.Tree))
        elif ref_a and ref_b:
            tree_a = self._resolve_ref(repo, ref_a).peel(pygit2.Tree)
            tree_b = self._resolve_ref(repo, ref_b).peel(pygit2.Tree)
            d = repo.diff(tree_a, tree_b)
        elif ref_a:
            tree_a = self._resolve_ref(repo, ref_a).peel(pygit2.Tree)
            d = repo.diff(tree_a)
        else:
            # Working tree vs HEAD
            if repo.head_is_unborn:
                d = repo.index.diff_to_tree()
            else:
                d = repo.diff(repo.revparse_single('HEAD').peel(pygit2.Tree))

        patch = d.patch or ''
        if path:
            filtered = _filter_diff_by_path(patch, path)
            return filtered

        return {
            'patch': patch,
            'files_changed': d.stats.files_changed,
            'insertions': d.stats.insertions,
            'deletions': d.stats.deletions,
        }

    def blame(self, path: str, ref: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return per-line blame for *path*."""
        repo = self._require_repo()
        kwargs: Dict[str, Any] = {}
        if ref:
            kwargs['newest_commit'] = self._resolve_ref(repo, ref).id
        try:
            blame_obj = repo.blame(path, **kwargs)
        except pygit2.GitError as exc:
            raise GitError(f'blame failed for {path!r}: {exc}') from exc

        # Read file content from the same ref used for blame, not always HEAD.
        lookup_ref = ref or 'HEAD'
        try:
            entry = self._resolve_ref(repo, lookup_ref).peel(pygit2.Tree)[path]
        except KeyError:
            raise GitError(f'{path!r} not found in {lookup_ref!r}') from None
        blob = repo.get(entry.id)
        lines = (blob.data.decode('utf-8', errors='replace')).splitlines()

        result = []
        for hunk in blame_obj:
            for line_offset in range(hunk.lines_in_hunk):
                line_no = hunk.final_start_line_number + line_offset
                line_text = lines[line_no - 1] if line_no - 1 < len(lines) else ''
                result.append(
                    {
                        'line': line_no,
                        'content': line_text,
                        'sha': str(hunk.final_commit_id)[:8],
                        'author': hunk.final_signature.name,
                        'date': datetime.fromtimestamp(hunk.final_signature.time, tz=timezone.utc).isoformat(),
                    }
                )
        return result

    def file_at(self, path: str, ref: str) -> Dict[str, Any]:
        """Return file content at a specific commit/ref."""
        repo = self._require_repo()
        commit = self._resolve_ref(repo, ref)
        try:
            entry = commit.peel(pygit2.Tree)[path]
        except KeyError:
            raise GitError(f'{path!r} not found in {ref!r}') from None
        blob = repo.get(entry.id)
        if blob is None or blob.type_str != 'blob':
            raise GitError(f'{path!r} is not a file at {ref!r}')
        content = blob.data.decode('utf-8', errors='replace')
        return {
            'path': path,
            'ref': ref,
            'sha': str(blob.id)[:8],
            'size': blob.size,
            'content': content,
        }

    def write_file(self, path: str, content: str) -> Dict[str, Any]:
        """Write *content* to *path* in the working tree (creates or overwrites)."""
        repo = self._require_repo()
        workdir = Path(repo.workdir).resolve()
        full = (workdir / path).resolve()
        if not full.is_relative_to(workdir):
            raise GitError(f'Path {path!r} escapes the repository working directory')
        # Prevent writes to .git directory
        if _in_git_dir(full, workdir):
            raise GitError(f'Path {path!r} is inside the .git directory')
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content, encoding='utf-8')
        return {'path': path, 'size': len(content.encode('utf-8')), 'status': 'written'}

    # ------------------------------------------------------------------
    # Group 4 — Staging & Commits
    # ------------------------------------------------------------------

    def stage(self, paths: List[str]) -> Dict[str, Any]:
        """Stage files (add to index)."""
        repo = self._require_repo()
        workdir = Path(repo.workdir).resolve()
        repo.index.read()
        staged = []
        for p in paths:
            full = (workdir / p).resolve()
            if not full.is_relative_to(workdir):
                raise GitError(f'Path {p!r} escapes the repository working directory')
            # Prevent staging files inside .git directory
            if _in_git_dir(full, workdir):
                raise GitError(f'Path {p!r} is inside the .git directory')
            if not full.exists():
                # Deleted file — remove from index
                try:
                    repo.index.remove(p)
                    staged.append(f'removed: {p}')
                except KeyError:
                    pass
            else:
                repo.index.add(p)
                staged.append(p)
        repo.index.write()
        return {'staged': staged, 'count': len(staged)}

    def commit(
        self,
        message: str,
        author_name: str = '',
        author_email: str = '',
    ) -> Dict[str, Any]:
        """Create a commit from the current index."""
        repo = self._require_repo()
        repo.index.read()
        tree = repo.index.write_tree()
        sig = _sig(repo, author_name, author_email)
        parents = [] if repo.head_is_unborn else [repo.head.target]
        sha = repo.create_commit('HEAD', sig, sig, message, tree, parents)
        return {
            'sha': str(sha),
            'short_sha': str(sha)[:8],
            'message': message,
            'author': sig.name,
        }

    def stash(
        self,
        op: str = 'push',
        message: str = '',
        index: int = 0,
    ) -> Dict[str, Any]:
        """Push, pop, list, or drop stash entries."""
        repo = self._require_repo()
        op = op.lower()

        if op == 'push':
            sig = _sig(repo)
            msg = message or f'stash: {datetime.now(tz=timezone.utc).isoformat()}'
            try:
                oid = repo.stash(sig, msg)
            except pygit2.GitError as exc:
                raise GitError(f'stash push failed: {scrub_credentials(exc)}') from exc
            return {'status': 'stashed', 'sha': str(oid)[:8], 'message': msg}

        if op == 'list':
            entries = []
            for i, entry in enumerate(repo.listall_stashes()):
                entries.append(
                    {
                        'index': i,
                        'message': entry.message,
                        'sha': str(entry.commit_id)[:8],
                    }
                )
            return {'stashes': entries, 'count': len(entries)}

        if op == 'pop':
            try:
                repo.stash_pop(index)
            except pygit2.GitError as exc:
                raise GitError(f'stash pop failed: {scrub_credentials(exc)}') from exc
            return {'status': 'popped', 'index': index}

        if op == 'drop':
            try:
                repo.stash_drop(index)
            except pygit2.GitError as exc:
                raise GitError(f'stash drop failed: {scrub_credentials(exc)}') from exc
            return {'status': 'dropped', 'index': index}

        raise GitError(f'Unknown stash op {op!r}. Use push, pop, list, or drop.')

    # ------------------------------------------------------------------
    # Group 5 — Branches
    # ------------------------------------------------------------------

    def branch_list(
        self,
        remote: bool = False,
        all_branches: bool = False,
    ) -> Dict[str, Any]:
        """List branches."""
        repo = self._require_repo()
        current = repo.head.shorthand if not repo.head_is_unborn else None
        local = [{'name': b, 'current': b == current} for b in repo.branches.local]
        result: Dict[str, Any] = {'local': local}
        if remote or all_branches:
            result['remote'] = list(repo.branches.remote)
        return result

    def branch_create(
        self,
        name: str,
        from_ref: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a new branch."""
        repo = self._require_repo()
        ref = from_ref or ('HEAD' if not repo.head_is_unborn else None)
        if ref is None:
            raise GitError('Cannot create branch in an empty repository — make an initial commit first')
        commit = self._resolve_ref(repo, ref)
        try:
            branch = repo.branches.create(name, commit)
        except pygit2.GitError as exc:
            raise GitError(f'branch create failed: {exc}') from exc
        return {'name': branch.branch_name, 'sha': str(branch.target)[:8]}

    def checkout(self, branch: str) -> Dict[str, Any]:
        """Checkout an existing branch."""
        repo = self._require_repo()
        try:
            b = repo.branches[branch]
        except KeyError:
            raise GitError(f'Branch {branch!r} not found') from None
        repo.checkout(b)
        return {
            'branch': branch,
            'sha': str(repo.head.target)[:8],
        }

    def branch_delete(self, name: str, force: bool = False, *, safe_mode: bool = True) -> Dict[str, Any]:
        """Delete a branch; a force deletion is refused while the call's ``safe_mode`` is on."""
        repo = self._require_repo()
        if force:
            self._safe_guard('force-deleting a branch', safe_mode)
        try:
            b = repo.branches[name]
        except KeyError:
            raise GitError(f'Branch {name!r} not found') from None

        if not force and not repo.head_is_unborn:
            branch_tip = b.target
            head_tip = repo.head.target
            try:
                base = repo.merge_base(branch_tip, head_tip)
                if base != branch_tip:
                    raise GitError(
                        f'Branch {name!r} is not fully merged into HEAD. '
                        'Use force=true to delete it anyway (requires safeMode=false).'
                    )
            except pygit2.GitError:
                raise GitError(
                    f'Branch {name!r} has no common ancestor with HEAD. '
                    'Use force=true to delete it anyway (requires safeMode=false).'
                ) from None

        b.delete()
        return {'deleted': name}

    def merge(self, branch: str) -> Dict[str, Any]:
        """Merge *branch* into the current branch."""
        repo = self._require_repo()
        try:
            their_branch = repo.branches[branch]
        except KeyError:
            raise GitError(f'Branch {branch!r} not found') from None

        analysis, _ = repo.merge_analysis(their_branch.target)

        if analysis & _GIT_MERGE_ANALYSIS_UP_TO_DATE:
            return {'status': 'up_to_date', 'branch': branch}

        dirty_paths = sorted(repo.status())
        if dirty_paths:
            raise GitError(
                'Merge requires a clean working tree; commit, stash, or remove changes first. '
                f'Dirty paths: {_bounded_paths(dirty_paths)}'
            )

        if analysis & _GIT_MERGE_ANALYSIS_FASTFORWARD:
            repo.checkout_tree(repo.get(their_branch.target))
            repo.head.set_target(their_branch.target)
            return {
                'status': 'fast_forwarded',
                'branch': branch,
                'sha': str(their_branch.target)[:8],
            }

        if analysis & _GIT_MERGE_ANALYSIS_NORMAL:
            repo.merge(their_branch.target)
            if repo.index.conflicts:
                conflicts = sorted({_conflict_path(conflict) for conflict in repo.index.conflicts})
                # The clean-worktree guard above makes this hard reset safe:
                # only merge artifacts exist to discard. Clear MERGE_HEAD /
                # MERGE_MSG and restore both the index and worktree to HEAD.
                repo.state_cleanup()
                repo.reset(repo.head.target, _GIT_RESET_HARD)
                raise GitError(
                    f'Merge conflict in: {_bounded_paths(conflicts)}. '
                    'Merge aborted (state reset to HEAD); resolve conflicts manually outside the agent and retry.'
                )
            tree = repo.index.write_tree()
            sig = _sig(repo)
            sha = repo.create_commit(
                'HEAD',
                sig,
                sig,
                f"Merge branch '{branch}'",
                tree,
                [repo.head.target, their_branch.target],
            )
            repo.state_cleanup()
            return {
                'status': 'merged',
                'branch': branch,
                'sha': str(sha)[:8],
            }

        raise GitError(f'Merge analysis result {analysis!r} not handled')

    # ------------------------------------------------------------------
    # Group 6 — Remote
    # ------------------------------------------------------------------

    def fetch(
        self,
        remote: str = 'origin',
        branch: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fetch from a remote."""
        repo = self._require_repo()
        try:
            rem = repo.remotes[remote]
        except KeyError:
            raise GitError(f'Remote {remote!r} not found') from None
        self._check_redirects(rem.url, 'git-upload-pack')
        with self._callbacks() as cb:
            refspecs = [f'refs/heads/{branch}:refs/remotes/{remote}/{branch}'] if branch else []
            try:
                stats = rem.fetch(refspecs or None, callbacks=cb)
            except pygit2.GitError as exc:
                raise GitError(f'fetch failed: {scrub_credentials(exc)}') from exc
        return {
            'remote': remote,
            'received_objects': stats.received_objects,
            'indexed_objects': stats.indexed_objects,
            'total_deltas': stats.total_deltas,
        }

    def pull(
        self,
        remote: str = 'origin',
        branch: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fetch then fast-forward merge."""
        fetch_result = self.fetch(remote, branch)
        repo = self._require_repo()

        target_branch = branch or (repo.head.shorthand if not repo.head_is_unborn else None)
        if not target_branch:
            return {**fetch_result, 'merge': 'skipped (empty repo)'}

        remote_ref = f'refs/remotes/{remote}/{target_branch}'
        try:
            remote_commit = repo.references[remote_ref].peel(pygit2.Commit)
        except (KeyError, pygit2.GitError):
            return {**fetch_result, 'merge': 'skipped (remote ref not found)'}

        analysis, _ = repo.merge_analysis(remote_commit.id)

        if analysis & _GIT_MERGE_ANALYSIS_UP_TO_DATE:
            return {**fetch_result, 'merge': 'up_to_date'}

        if analysis & _GIT_MERGE_ANALYSIS_FASTFORWARD:
            repo.checkout_tree(remote_commit)
            repo.head.set_target(remote_commit.id)
            return {**fetch_result, 'merge': 'fast_forwarded', 'sha': str(remote_commit.id)[:8]}

        raise GitError('Cannot fast-forward. The branch has diverged. Merge manually or rebase before pulling.')

    def push(
        self,
        remote: str = 'origin',
        branch: Optional[str] = None,
        force: bool = False,
        *,
        safe_mode: bool = True,
    ) -> Dict[str, Any]:
        """Push to a remote; a force-push is refused while the call's ``safe_mode`` is on."""
        if force:
            self._safe_guard('force push', safe_mode)
        repo = self._require_repo()
        target = branch or (repo.head.shorthand if not repo.head_is_unborn else None)
        if not target:
            raise GitError('Cannot push: repository HEAD is unborn (no commits yet)')
        try:
            rem = repo.remotes[remote]
        except KeyError:
            raise GitError(f'Remote {remote!r} not found') from None

        prefix = '+' if force else ''
        refspec = f'{prefix}refs/heads/{target}:refs/heads/{target}'
        push_url = getattr(rem, 'push_url', None) or rem.url
        self._refuse_push_off_connection(push_url)
        self._check_redirects(push_url, 'git-receive-pack')
        with self._callbacks() as cb:
            try:
                rem.push([refspec], callbacks=cb)
            except pygit2.GitError as exc:
                raise GitError(f'push failed: {scrub_credentials(exc)}') from exc

        # A reference the remote refused (a hook, a protected branch) is not pushed, though push returned
        if cb.refused:
            reasons = '; '.join(f'{ref}: {scrub_credentials(Exception(message))}' for ref, message in cb.refused)
            raise GitError(f'push rejected by the remote ({reasons}); nothing of it was pushed')
        return {'remote': remote, 'branch': target, 'status': 'pushed'}

    # ------------------------------------------------------------------
    # Group 7 — Search
    # ------------------------------------------------------------------

    def grep(
        self,
        pattern: str,
        ref: Optional[str] = None,
        path: Optional[str] = None,
        ignore_case: bool = False,
        max_results: int = 1000,
    ) -> List[Dict[str, Any]]:
        """Search tracked files for a pattern. Stops after *max_results* hits."""
        repo = self._require_repo()
        flags = re.IGNORECASE if ignore_case else 0
        try:
            rx = re.compile(pattern, flags)
        except re.error as exc:
            raise GitError(f'Invalid pattern {pattern!r}: {exc}') from exc

        if ref:
            commit = self._resolve_ref(repo, ref)
            tree = commit.peel(pygit2.Tree)
        elif repo.head_is_unborn:
            return []
        else:
            tree = repo.head.peel(pygit2.Tree)

        results: List[Dict[str, Any]] = []
        _grep_tree(repo, tree, rx, path or '', results, max_results=max(1, int(max_results)))
        return results

    def ls_files(
        self,
        path: Optional[str] = None,
        untracked: bool = False,
    ) -> Dict[str, Any]:
        """List tracked (and optionally untracked) files."""
        repo = self._require_repo()
        repo.index.read()

        tracked = [e.path for e in repo.index if not path or _path_matches(e.path, path)]

        result: Dict[str, Any] = {'tracked': tracked, 'count': len(tracked)}

        if untracked:
            untracked_files = [
                f
                for f, flags in repo.status().items()
                if flags & _GIT_STATUS_WT_NEW and (not path or _path_matches(f, path))
            ]
            result['untracked'] = untracked_files

        return result


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _path_matches(entry_path: str, prefix: str) -> bool:
    """Return True if *entry_path* equals *prefix* or lives under it as a directory."""
    prefix = prefix.rstrip('/')
    return entry_path == prefix or entry_path.startswith(prefix + '/')


def _parse_ts(value: str) -> int:
    """Parse an ISO date string to a Unix timestamp."""
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return int(dt.timestamp())
    except ValueError as exc:
        raise GitError(f'Invalid date {value!r}: {exc}') from exc


def _commit_touches_path(
    repo: pygit2.Repository,
    commit: pygit2.Commit,
    path: str,
) -> bool:
    """Return True if *commit* modifies *path*."""
    if not commit.parents:
        # For the initial commit, inspect the tree directly instead of assuming a match.
        try:
            tree = commit.peel(pygit2.Tree)
            tree[path]
            return True
        except KeyError:
            return False
        except pygit2.GitError:
            return False
    parent = commit.parents[0]
    diff = repo.diff(parent.tree, commit.tree)
    return any(_path_matches(d.delta.new_file.path, path) or _path_matches(d.delta.old_file.path, path) for d in diff)


# Matches the header line of a per-file section in a unified diff.
# Group 1 captures the b-side path, which handles filenames with spaces
# better than splitting on whitespace.
_DIFF_HEADER_RE = re.compile(r'^diff --git a/.+ b/(.+)$')


def _filter_diff_by_path(patch: str, path: str) -> Dict[str, Any]:
    """Filter a unified diff by path and recalculate stats. Returns filtered patch and counts."""
    lines = patch.splitlines(keepends=True)
    result: List[str] = []
    include = False
    files_changed = 0
    insertions = 0
    deletions = 0

    for line in lines:
        if line.startswith('diff --git'):
            m = _DIFF_HEADER_RE.match(line.rstrip())
            if m:
                file_path = m.group(1)
                # Match exact path or path/ prefix
                include = file_path == path or file_path.startswith(path + '/')
                if include:
                    files_changed += 1
            else:
                include = False

        if include:
            result.append(line)
            # Count additions and deletions in hunks
            if line.startswith('+') and not line.startswith('+++'):
                insertions += 1
            elif line.startswith('-') and not line.startswith('---'):
                deletions += 1

    return {
        'patch': ''.join(result),
        'files_changed': files_changed,
        'insertions': insertions,
        'deletions': deletions,
    }


def _grep_tree(
    repo: pygit2.Repository,
    tree: pygit2.Tree,
    rx: Any,
    prefix: str,
    results: List[Dict[str, Any]],
    _path: str = '',
    *,
    max_results: int = 1000,
) -> None:
    """Recursively search a tree for lines matching *rx*. Stops once results hits *max_results*."""
    for entry in tree:
        if len(results) >= max_results:
            return
        entry_path = entry.name if not _path else f'{_path}/{entry.name}'
        obj = repo.get(entry.id)
        if obj is None:
            continue
        if obj.type_str == 'tree':
            # Recurse if this directory could contain files that satisfy the prefix.
            if not prefix or _path_matches(entry_path, prefix) or prefix.startswith(entry_path + '/'):
                _grep_tree(repo, obj, rx, prefix, results, entry_path, max_results=max_results)
        elif obj.type_str == 'blob':
            if prefix and not _path_matches(entry_path, prefix):
                continue
            try:
                text = obj.data.decode('utf-8', errors='replace')
            except (AttributeError, TypeError):
                # obj.data may be absent or non-bytes for unusual blob types
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    results.append(
                        {
                            'file': entry_path,
                            'line': lineno,
                            'content': line,
                        }
                    )
                    if len(results) >= max_results:
                        return
