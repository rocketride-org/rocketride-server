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

import errno
import os
import re
from threading import Lock
from typing import Any
from zlib import crc32

import engLib
from engLib import Filters
from depends import depends  # type: ignore

depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')


class IEndpoint:
    """General connection to integration target 'Text Output'."""

    CREDENTIALS_REQUIRED = (
        'SMB share needs a user name and password; '
        "the node does not connect with the engine's own account when they are empty"
    )

    def beginEndpoint(self):
        """Call from engLib, Endpoint initialization."""
        # This endpoint's own SMB connections and sessions, never smbclient's
        # process-wide pool, so no other configuration can reach them
        self.smb_connection_cache = {}

        # Connect and open key-value storage only when action is running
        if self.task_type == 'action':
            # Refused before anything is opened
            self.smb_credentials()
            try:
                self.connect()
            except BaseException:
                # A failed start closes what it opened itself: the connection
                # may already sit in the cache when the sign-in is refused, and
                # nothing promises that endEndpoint follows a failed beginEndpoint
                self.close_own_connection_cache()
                raise

    def endEndpoint(self):
        """Call from engLib, Endpoint cleanup."""
        # Close this endpoint's SMB connections and sessions
        self.close_own_connection_cache()

    def close_own_connection_cache(self):
        """Close this endpoint's SMB connections and sessions; calling it again does nothing."""
        cache, self.smb_connection_cache = self.smb_connection_cache, None
        IEndpoint.close_connection_cache(cache)

    def validateConfig(self, syntaxOnly: bool):
        """Call from engLib, Endpoint configuration validation.

        Args:
            syntaxOnly (bool): if true, then do not connect, but only validate the syntax of parameters.
        """
        try:
            # RFC-1123
            IP_REGEX = r'^(([0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])\.){3}([0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])$'
            HOSTNAME_REGEX = r'^(([a-zA-Z0-9]|[a-zA-Z0-9][a-zA-Z0-9\-]*[a-zA-Z0-9])\.)*([A-Za-z0-9]|[A-Za-z0-9][A-Za-z0-9\-]*[A-Za-z0-9])$'
            SERVER_REGEX = f'{IP_REGEX}|{HOSTNAME_REGEX}'
            IEndpoint.validate_param('Server Name', self.smb_server, pattern=SERVER_REGEX)

            # An empty pair would log in as the engine's own account, so both are
            # required; a value of only whitespace counts as empty.
            self.smb_credentials()
            IEndpoint.validate_param('User Name', self.username, validator=IEndpoint.validate_smb_username)
            IEndpoint.validate_param('Password', self.password, max_length=127)
            IEndpoint.validate_param(
                'Store Path', self.store_path, min_lenght=3, max_length=256, validator=IEndpoint.validate_smb_path
            )
            IEndpoint.validate_param(
                'Anonymization Character', self.anonymize_char, is_required=self.anonymize, min_lenght=1, max_length=1
            )

            if not syntaxOnly:
                # The probe keeps its session in a cache of its own and closes it,
                # so validation never leaves a session in the process
                probe_cache = {}
                try:
                    self.connect(connection_cache=probe_cache)
                finally:
                    IEndpoint.close_connection_cache(probe_cache)

        except ValueError as e:
            engLib.error(e)
        except Exception as e:
            if IEndpoint.is_smb_config_error(e):
                engLib.error(e)
            else:
                # Not bad config, so do not reject it. Validation also runs on
                # the Platform host, which frequently has no route to the
                # customer's SMB share, and failing here would reject
                # configurations that are actually correct.
                engLib.warning(f'Could not verify SMB target (config not rejected): {e}')

    def getConfigSubKey(self):
        """Call from engLib, target service uniqueness key."""
        if self.endpoint.serviceMode == 1:  # source mode
            raise Exception('Source mode not supported')
        else:  # target mode
            return f'{self.smb_server}/{self.store_path}'.lower()

    def getPipeFilters(self):
        """Call from engLib, list of pipe filters."""
        if self.anonymize:
            self.endpoint.taskConfig['wantsPolicies'] = False
            self.endpoint.taskConfig['wantsContext'] = False
            self.endpoint.taskConfig['wantsText'] = True
            return [Filters.CLASSIFY, 'anonymize_text']

        else:
            return []

    # NtStatus codes that mean the configuration itself is wrong: the credential
    # was rejected, the account may not use the share, or the share/path is not
    # there. Anything else (timeouts, dropped transports) says the validating host
    # cannot reach the server, which is not the user's mistake.
    #
    # Classified on NtStatus rather than errno on purpose. SMBOSError maps only a
    # handful of statuses onto errno and leaves the rest at 0, and
    # STATUS_ACCESS_DENIED is one of the unmapped ones. Note also that errno EPERM
    # comes from STATUS_SHARING_VIOLATION ("file in use by another process"), which
    # is transient and must NOT reject a configuration.
    _CONFIG_ERROR_STATUS_NAMES = (
        'STATUS_ACCESS_DENIED',
        'STATUS_LOGON_FAILURE',
        'STATUS_WRONG_PASSWORD',
        'STATUS_PASSWORD_EXPIRED',
        'STATUS_PRIVILEGE_NOT_HELD',
        'STATUS_BAD_NETWORK_NAME',
        'STATUS_OBJECT_NAME_NOT_FOUND',
        'STATUS_OBJECT_PATH_NOT_FOUND',
        'STATUS_NOT_FOUND',
    )

    @staticmethod
    def is_smb_config_error(exc: Exception) -> bool:
        """Whether a connect() failure means the configuration is wrong.

        Args:
            exc (Exception): the exception raised by connect().

        Returns:
            True when the failure is a configuration mistake the user must fix,
            False when it only says this host could not reach the server.
        """
        try:
            from smbprotocol.exceptions import SMBAuthenticationError
            from smbprotocol.header import NtStatus
        except Exception:
            # smbprotocol unavailable: nothing can be classified, so do not
            # reject the configuration on the strength of a guess.
            return False

        # A rejected credential is raised during session setup as its own class,
        # which derives from SMBException and is NOT an OSError, so it carries no
        # errno and would slip past any errno-based check.
        if isinstance(exc, SMBAuthenticationError):
            return True

        ntstatus = getattr(exc, 'ntstatus', None)
        if ntstatus is None:
            return False

        expected = {getattr(NtStatus, name) for name in IEndpoint._CONFIG_ERROR_STATUS_NAMES if hasattr(NtStatus, name)}
        return ntstatus in expected

    def connect(self, connection_cache: dict = None):
        """Authenticate and test connection to the target share.

        according to the configuration parameters.

        Args:
            connection_cache (dict): the cache to hold the session in; this
                endpoint's own cache when not given.

        Raise:
            An exception if connection failed.
        """
        import smbclient
        from smbprotocol.exceptions import SMBOSError

        session_args = self.smb_session_args(connection_cache)

        # Register the credential against this server only. ClientConfig is a
        # process-wide singleton, so using it here would let one endpoint's
        # validation overwrite the credential another endpoint is already
        # connected with, in any process that runs both.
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

        engLib.debug('Connected', server_path)

    def smb_credentials(self) -> dict:
        """The configured user and password, passed to every smbclient call.

        smbclient pools sessions for the whole process, and a call that names no
        user may run on any session already open to the same server. Naming the
        configured user on every call keeps each call on this endpoint's own user.

        Returns:
            The ``username`` and ``password`` keyword arguments for smbclient.

        Raises:
            ValueError: when the user name or password is empty or only
                whitespace, since an empty pair would log in as the engine's
                own account.
        """
        username, password = self.username, self.password
        if IEndpoint.is_blank(username) or IEndpoint.is_blank(password):
            raise ValueError(IEndpoint.CREDENTIALS_REQUIRED)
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

    def smb_session_args(self, connection_cache: dict = None) -> dict:
        """The keyword arguments for every smbclient call: the configured user and a cache of this endpoint's own.

        smbclient matches a pooled session by user name only, never by password,
        so a shared pool would let another configuration naming the same user
        reach this endpoint's session. Each endpoint therefore keeps its sessions
        in a cache of its own, opened in beginEndpoint and closed in endEndpoint.

        Args:
            connection_cache (dict): a cache to use instead of the endpoint's own
                (the validation probe's).

        Returns:
            The ``username``, ``password`` and ``connection_cache`` keyword arguments.

        Raises:
            ValueError: when the user name or password is empty.
            RuntimeError: when the endpoint's cache is not open, rather than fall
                back to smbclient's process-wide pool.
        """
        args = self.smb_credentials()
        cache = connection_cache if connection_cache is not None else self.smb_connection_cache
        if cache is None:
            raise RuntimeError('SMB connection cache is not open')
        args['connection_cache'] = cache
        return args

    @staticmethod
    def close_connection_cache(cache: dict):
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
        param_value: str,
        is_required: bool = True,
        min_lenght: int = None,
        max_length: int = None,
        pattern: str = None,
        validator: Any = None,
    ) -> bool:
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
    def validate_smb_username(username: str):
        m = re.match(r'^(.+)\\(.+)$', username)
        if not m:
            raise ValueError('should be specified using domain-like format')
        # domain = m.group(1)
        # username = m.group(2)

    @staticmethod
    def validate_smb_path(smb_path: str):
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
            if any(dir_name.find(c) != -1 for c in '<>:"|?*'):
                raise ValueError('contains invalid characters')

    def _settings_changed(self) -> bool:
        """Check classification settings and reset saved state if changed.

        Returns:
            * True if the settings have been changed
              and all objects are to be transformed,
              including unchanged objects from a previous transformation.
            * False if the settings have been changed and
              only new and changed objects need to be transformed.
        """
        if self.settings_changed_value is not None:
            return self.settings_changed_value

        with self.settings_changed_lock:
            if self.settings_changed_value is not None:
                return self.settings_changed_value

            # Current settings key
            settings_key = self.settings_key

            # Last settings key
            prev_settings_key = self.endpoint.keystore.getValue(':settings-key:')

            # If settings changed...
            if settings_key != prev_settings_key:
                # Update settings key
                self.endpoint.keystore.setValue(':settings-key:', settings_key)

                self.settings_changed_value = True

            else:
                self.settings_changed_value = False

            return self.settings_changed_value

    @property
    def settings_key(self) -> str:
        """Key of the transform settings: classify policies and mask options, '' when anonymize is off."""
        if not self.anonymize:
            return ''
        classify_hash = crc32(str(self.endpoint.taskConfig.get('classifyPolicies')).encode())
        return f'{classify_hash:x};{self.anonymize_char};{self.anonymize_all}'

    #
    # Configuration parameters
    #
    task_type = property(lambda self: self.endpoint.jobConfig.get('type'))
    smb_server = property(lambda self: self.endpoint.parameters.get('server'))
    username = property(lambda self: self.endpoint.parameters.get('username'))
    password = property(lambda self: self.endpoint.parameters.get('password'))
    anonymize = property(lambda self: self.endpoint.parameters.get('anonymize', False))
    anonymize_char = property(lambda self: self.endpoint.parameters.get('anonymizeChar', '\u2588'))
    anonymize_all = property(lambda self: self.endpoint.parameters.get('anonymizeAll', False))
    store_path = property(lambda self: self.endpoint.parameters.get('storePath'))

    settings_changed: bool = property(lambda self: self._settings_changed())
    """
    Whether or not the transform related settings have been changed
    * True to transform all objects
    * False to transform only new and changed objects
    """
    settings_changed_value: bool = None
    settings_changed_lock = Lock()
    smb_connection_cache: dict = None
    """This endpoint's own SMB connections and sessions, open between beginEndpoint and endEndpoint."""
