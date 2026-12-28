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
from os.path import dirname
from typing import Optional

from rocketlib import Ec, Entry, IInstanceBase, debug, shorten_path_components

from .IGlobal import IGlobal
from .smb import relative_target_path


class IInstance(IInstanceBase):
    """
    Instance processor for the Text Output node.

    Collects one object's text and writes it as a UTF-8 ``.txt`` file on the
    connection's SMB share, keeping the source's directory structure under the
    connection's store path.
    """

    IGlobal: IGlobal

    #
    # Current object context properties
    #
    current_object: Optional[Entry] = None
    target_object_path: Optional[str] = None
    target_dir_path: Optional[str] = None
    target_object_text: Optional[str] = None

    def beginInstance(self) -> None:
        pass

    def endInstance(self) -> None:
        pass

    def transform_key_tag_name(self) -> str:
        """The instance tag an object's last write to this share is recorded under."""
        target = self.IGlobal.target
        return f'text-output://{target.smb_server}/{target.store_path}/status'.replace('\\', '/').lower()

    def writeTextBegin(self):
        self.target_object_text = ''

    def writeText(self, text: str):
        """
        Accumulate text content for the current object.

        Args:
            text: Text content to append to the current object's text buffer.
        """
        if self.current_object is None:
            return
        if self.target_object_text is None:
            self.target_object_text = ''
        self.target_object_text += text

    def open(self, object: Entry):
        """
        Open a new source object for processing.

        Args:
            object: The source Entry object to process.
        """
        self.current_object = object
        self.target_object_text = ''
        self.target_object_path = None

        try:
            # Build full path of target object.
            #
            # This node writes over SMB via smbclient (the SMB protocol, not the
            # Win32 file API), so the \\?\ extended-length prefix does NOT apply and
            # must not be added — it is not a valid SMB path. The remote filesystem
            # still enforces the 255-char per-component limit, though, so we
            # deterministically hash-truncate any over-long segment of the derived
            # name (a no-op for normal names; stable across runs so the change /
            # skip detection in get_transform_key stays consistent).
            target = self.IGlobal.target
            safe_target = shorten_path_components(relative_target_path(object.path))
            self.target_object_path = f'//{target.smb_server}/{target.store_path}/{safe_target}'

            # An object that carries no tags (a webhook's) has no last write to compare with
            tags = self.instance_tags()
            if tags is None:
                return

            # Get key of the last transform, then the actual one
            prev_transform_key = tags.get(self.transform_key_tag_name(), '')
            transform_key = self.get_transform_key()
        except Exception:
            self.handle_object_error()
            return

        # Skip transform if target file exists and
        # source and target files are matched and not changed
        if not self.current_object.objectFailed and transform_key == prev_transform_key:
            self.skip_object('object transformed and not changed')

    def close(self):
        """Write the accumulated text to the share, when there is any."""
        import smbclient

        if self.current_object is None:
            return

        if not self.current_object.objectFailed:
            try:
                # Write only non-empty file
                if self.target_object_text:
                    # Every call names the configured user and this global's own session cache
                    session_args = self.IGlobal.target.smb_session_args()

                    # Ensure, target directory exists with minor optimization - don't call SMB function if directory hasn't changed
                    target_dir_path = dirname(self.target_object_path)
                    if self.target_dir_path != target_dir_path:
                        smbclient.makedirs(target_dir_path, True, **session_args)
                        self.target_dir_path = target_dir_path

                    # Write target file in UTF-8
                    with smbclient.open_file(self.target_object_path, 'w', encoding='utf8', **session_args) as f:
                        f.write(self.target_object_text)

                    # Store the updated transformation key with the object, where it carries tags
                    tags = self.instance_tags()
                    if tags is not None:
                        tags[self.transform_key_tag_name()] = self.get_transform_key()

                    debug('Transform completed:', f'[{self.current_object.path}]:[{self.target_object_path}]')

                # Don't write empty file
                else:
                    self.skip_object('no text extracted')

            except Exception:
                self.handle_object_error()

        # Reset current object context
        self.current_object = None
        self.target_object_path = None
        self.target_object_text = None

    def instance_tags(self):
        """The current object's instance tags, or None when it carries none."""
        try:
            return self.current_object.instanceTags
        except Exception:
            return None

    def get_transform_key(self) -> str:
        """Build transform key for current object."""
        import smbclient
        from smbprotocol.exceptions import SMBOSError

        source_change_key = (
            self.current_object.changeKey or f'{self.current_object.modifyTime};{self.current_object.size}'
        )

        target_change_key = None
        try:
            stat = smbclient.stat(self.target_object_path, **self.IGlobal.target.smb_session_args())
            target_change_key = f'{int(stat.st_mtime):x};{stat.st_size:x}'
        except SMBOSError as e:
            if e.errno != errno.ENOENT:
                raise
            target_change_key = '0;0'

        return f'{self.current_object.flags};{source_change_key};{target_change_key}'

    def handle_object_error(self):
        """Update current object with error details of exeption occurred."""
        try:
            raise
        except BaseException as e:
            self.current_object.completionCode(e)

    def skip_object(self, msg: str):
        """Skip further processing of the current object."""
        debug('Transform skipped:', msg, f'[{self.current_object.path}]')
        self.current_object.completionCode(Ec.Skipped, msg)
