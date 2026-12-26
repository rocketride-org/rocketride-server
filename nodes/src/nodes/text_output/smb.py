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
The SMB share a Text Output node writes to: its settings, their checks and its own sessions.

One ``SmbTarget`` is one configuration's share: the server, the store path
(the share and the folder under it) and the login of the node's SMB share
connection, and the node's own anonymize switch. The node's ``IGlobal`` holds
one for a caller's writes, and ``IValidator`` builds one to check the node's
own settings; both read the same rules here, so a start refuses what
validation refuses.
"""

import errno
import os
import re
from typing import Any, Mapping, Optional

from depends import depends  # type: ignore

depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

from rocketlib import debug  # noqa: E402

#: Characters a path component on the share may not carry; a source name that
#: holds one is written with ``_`` in its place
INVALID_COMPONENT_CHARACTERS = '<>:"|?*'


def relative_target_path(source_path: Any) -> str:
    """
    The path under the store path an object's text is written to: the object's own path with ``.txt`` added.

    The directory structure of the source is kept. A scheme (``rocketride.webhook://``),
    a drive (``C:``) and leading separators are dropped, as are empty and
    ``.`` components; a character the share refuses becomes ``_``. The name
    keeps its extension (``report.pdf`` is written as ``report.pdf.txt``), so
    two sources that differ only by extension never share one file. Two that
    differ only by a replaced character (``a:b.txt``, ``a_b.txt``) do share
    one, and the later write replaces the earlier: a known limit, in the README.

    Args:
        source_path: The object's path (``Entry.path``).

    Returns:
        The relative path, ``/``-separated, ending in ``.txt``.

    Raises:
        ValueError: The path has no name to write under, or climbs with ``..``.
    """
    text = str(source_path or '')
    # A scheme (``name://``) or a drive (one letter and a colon) is where the object came from, never a
    # folder on the share; any other colon is part of a name, and becomes ``_`` below
    text = re.sub(r'^[A-Za-z][A-Za-z0-9+.\-]*://', '', text).lstrip('/\\')
    text = re.sub(r'^[A-Za-z]:(?=[\\/]|$)', '', text)
    components = [part for part in re.split(r'[\\/]+', text) if part and part != '.']
    if any(part == '..' for part in components):
        raise ValueError(f'Object path climbs out of the store path: {source_path}')
    if not components:
        raise ValueError(f'Object path names no file: {source_path!r}')
    components = [
        ''.join('_' if char in INVALID_COMPONENT_CHARACTERS else char for char in part) for part in components
    ]
    # The whole name, its extension included: report.pdf and report.docx in one folder are two files
    components[-1] = f'{components[-1]}.txt'
    return '/'.join(components)


class SmbTarget:
    """One configuration's SMB share: the settings, their checks, and connections and sessions of its own."""

    CREDENTIALS_REQUIRED = (
        'The SMB share connection needs a user name and password; '
        "the node does not connect with the engine's own account when they are empty"
    )

    ANONYMIZE_NOT_APPLIED = (
        'Text Output does not anonymize in a pipeline; turn anonymization off and place the Anonymize node before it'
    )

    def __init__(self, config: Any, connection: Mapping[str, Any]):
        """
        Read the share's settings from a resolved configuration and the node's SMB share connection.

        Args:
            config: The node's resolved configuration (``self.config``): ``anonymize``.
            connection: The SMB share connection's fields: ``server``, ``storePath``, ``username`` and
                ``password``.
        """
        self.smb_server: Optional[str] = connection.get('server')
        self.store_path: Optional[str] = connection.get('storePath')
        self.username: Optional[str] = connection.get('username')
        self.password: Optional[str] = connection.get('password')
        self.anonymize: bool = bool(config.get('anonymize', False))
        # This target's own SMB connections and sessions, never smbclient's
        # process-wide pool, so no other configuration can reach them; open
        # between open() and close()
        self.smb_connection_cache: Optional[dict] = None

    def open(self) -> None:
        """
        Check the settings, then sign in and verify the share on sessions of this target's own.

        Raises:
            ValueError: A setting is missing or not valid; nothing is opened.
            Exception: The sign-in or the share check failed; what was opened is closed again.
        """
        # Refused before anything is opened
        self.check_settings()
        self.smb_connection_cache = {}
        try:
            self.connect()
        except BaseException:
            # A failed start closes what it opened itself: the connection may
            # already sit in the cache when the sign-in is refused
            self.close()
            raise

    def close(self) -> None:
        """Close this target's SMB connections and sessions; calling it again does nothing."""
        cache, self.smb_connection_cache = self.smb_connection_cache, None
        SmbTarget.close_connection_cache(cache)

    def check_settings(self) -> None:
        """
        Check every value's syntax, the connection's and the node's own; nothing is connected.

        Raises:
            ValueError: The first value that is missing or not valid, in words naming it.
        """
        # RFC-1123
        IP_REGEX = (
            r'^(([0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])\.){3}([0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])$'
        )
        HOSTNAME_REGEX = r'^(([a-zA-Z0-9]|[a-zA-Z0-9][a-zA-Z0-9\-]*[a-zA-Z0-9])\.)*([A-Za-z0-9]|[A-Za-z0-9][A-Za-z0-9\-]*[A-Za-z0-9])$'
        SERVER_REGEX = f'{IP_REGEX}|{HOSTNAME_REGEX}'
        SmbTarget.validate_param('Server Name', self.smb_server, pattern=SERVER_REGEX)
        SmbTarget.validate_param(
            'Store Path', self.store_path, min_lenght=3, max_length=256, validator=SmbTarget.validate_smb_path
        )

        # An empty pair would log in as the engine's own account, so both are
        # required; a value of only whitespace counts as empty.
        self.smb_credentials()
        SmbTarget.validate_param('User Name', self.username, validator=SmbTarget.validate_smb_username)
        SmbTarget.validate_param('Password', self.password, max_length=127)
        self.check_node_settings()

    def check_node_settings(self) -> None:
        """
        Check the node's own setting: the anonymize switch; nothing is connected.

        Raises:
            ValueError: The setting is not valid, in words saying so.
        """
        # In a pipeline the node is one component: it adds no classification
        # of its own, so a setting that promises masking is refused, never ignored
        if self.anonymize:
            raise ValueError(SmbTarget.ANONYMIZE_NOT_APPLIED)

    def connect(self, connection_cache: Optional[dict] = None) -> None:
        """Authenticate and test connection to the target share.

        according to the configuration parameters.

        Args:
            connection_cache (dict): the cache to hold the session in; this
                target's own cache when not given.

        Raise:
            An exception if connection failed.
        """
        import smbclient
        from smbprotocol.exceptions import SMBOSError

        session_args = self.smb_session_args(connection_cache)

        # Register the credential against this server only. ClientConfig is a
        # process-wide singleton, so using it here would let one target
        # overwrite the credential another target is already connected with,
        # in any process that runs both.
        #
        # The protocol stays "negotiate", so a server that accepts only
        # Kerberos still works. With a user name and password given, the
        # client signs in with exactly that pair (on Windows, an SSPI
        # credential acquired from them), never the process's own logon.
        smbclient.register_session(self.smb_server, **session_args)

        # Build paths to check
        share = next(iter(re.split(r'[\\/]', self.store_path)), None)
        server_path = f'//{self.smb_server}/{share}'
        server_store_path = f'//{self.smb_server}/{self.store_path}'

        # Server path should be available
        smbclient.stat(server_path, **session_args)

        try:
            # Check full store path for existence
            smbclient.stat(server_store_path, **session_args)
        except SMBOSError as e:
            # Re-raise if it is not 'File not found'
            if e.errno != errno.ENOENT:
                raise

        debug('Connected', server_path)

    def smb_credentials(self) -> dict:
        """The configured user and password, passed to every smbclient call.

        smbclient pools sessions for the whole process, and a call that names no
        user may run on any session already open to the same server. Naming the
        configured user on every call keeps each call on this target's own user.

        Returns:
            The ``username`` and ``password`` keyword arguments for smbclient.

        Raises:
            ValueError: when the user name or password is empty or only
                whitespace, since an empty pair would log in as the engine's
                own account.
        """
        username, password = self.username, self.password
        if SmbTarget.is_blank(username) or SmbTarget.is_blank(password):
            raise ValueError(SmbTarget.CREDENTIALS_REQUIRED)
        # Checked stripped, passed as configured: a password's whitespace is its own
        return {'username': username, 'password': password}

    @staticmethod
    def is_blank(value: Any) -> bool:
        """Whether a credential value is missing, empty or only whitespace.

        Args:
            value: the configured value.

        Returns:
            True when the value gives no credential at all.
        """
        return value is None or not str(value).strip()

    def smb_session_args(self, connection_cache: Optional[dict] = None) -> dict:
        """The keyword arguments for every smbclient call: the configured user and a cache of this target's own.

        smbclient matches a pooled session by user name only, never by password,
        so a shared pool would let another configuration naming the same user
        reach this target's session. Each target therefore keeps its sessions
        in a cache of its own, opened in open() and closed in close().

        Args:
            connection_cache (dict): a cache to use instead of the target's own.

        Returns:
            The ``username``, ``password`` and ``connection_cache`` keyword arguments.

        Raises:
            ValueError: when the user name or password is empty.
            RuntimeError: when the target's cache is not open, rather than fall
                back to smbclient's process-wide pool.
        """
        args = self.smb_credentials()
        cache = connection_cache if connection_cache is not None else self.smb_connection_cache
        if cache is None:
            raise RuntimeError('SMB connection cache is not open')
        args['connection_cache'] = cache
        return args

    @staticmethod
    def close_connection_cache(cache: Optional[dict]) -> None:
        """Close every SMB connection and session held in the given cache.

        Args:
            cache (dict): the cache to close; nothing is done when it is None.
        """
        if cache is None:
            return
        import smbclient

        smbclient.reset_connection_cache(fail_on_error=False, connection_cache=cache)

    @staticmethod
    def validate_param(
        param_name: str,
        param_value: Optional[str],
        is_required: bool = True,
        min_lenght: Optional[int] = None,
        max_length: Optional[int] = None,
        pattern: Optional[str] = None,
        validator: Any = None,
    ) -> None:
        """Validate parameter to match the requirements."""
        if not param_value:
            if is_required:
                raise ValueError(f'{param_name} not specified')
            else:
                return

        if min_lenght is not None and len(param_value) < min_lenght:
            raise ValueError(f'{param_name} too short')

        if max_length is not None and len(param_value) > max_length:
            raise ValueError(f'{param_name} too long')

        if pattern and not re.match(pattern, param_value):
            raise ValueError(f'{param_name} not valid')

        if validator:
            try:
                validator(param_value)
            except ValueError as e:
                raise ValueError(f'{param_name} {e}')

    @staticmethod
    def validate_smb_username(username: str) -> None:
        """Require the domain-like form ``DOMAIN\\user``."""
        m = re.match(r'^(.+)\\(.+)$', username)
        if not m:
            raise ValueError('should be specified using domain-like format')

    @staticmethod
    def validate_smb_path(smb_path: str) -> None:
        """Validate sub-path to be not rooted, not containing dot folders and special characters."""
        path_items = re.split(r'[\\/]', smb_path)
        for i, dir_name in enumerate(path_items):
            if i == 0:
                SHARE_REGEX = r"^[a-zA-Z0-9\s!@#$%&'_\-\.~\(\){}]{1,80}$"
                if not re.match(SHARE_REGEX, dir_name):
                    raise ValueError('Share Name not valid')
            if not dir_name and i < len(path_items) - 1:
                raise ValueError('should not be rooted' if i == 0 else 'should not contain empty folder')
            if dir_name == '.' or dir_name == '..':
                raise ValueError('should not contain dot-folders')
            if any(dir_name.find(c) != -1 for c in INVALID_COMPONENT_CHARACTERS):
                raise ValueError('contains invalid characters')
