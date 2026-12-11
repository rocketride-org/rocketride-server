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
Pinecone save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), then the checks that need no provider: the key is
not a ${...} placeholder nor blank, and the collection (index) name follows
Pinecone's rules. A save runs on the server's event loop, so nothing here calls
Pinecone: a wrong key or an index of the other type is reported by the
store's first call (``pinecone.Store._doesCollectionExist``).
"""

import re
from typing import Mapping

from rocketlib import IValidatorBase, warning

from ai.common.config import warn_if_credential_unresolved


def check_collection(config: Mapping) -> None:
    """
    Check the collection (index) name against Pinecone's naming rules.

    Every violation is reported together, with ``warning()``; never raises:
    the user is still editing the node.

    Args:
        config: The resolved node config (``collection``).
    """
    collection = config.get('collection')
    # The schema types the name as text; anything else is reported, never raised out of the save
    if collection is not None and not isinstance(collection, str):
        warning('Collection name must be text')
        return
    violations: list[str] = []
    if not collection:
        violations.append('is missing')
    else:
        if not re.match(r'^[a-z0-9-]+$', collection):
            violations.append('must use only lowercase letters, numbers, and hyphens')
        if collection.startswith('-') or collection.endswith('-'):
            violations.append('cannot start or end with a hyphen')
        if '--' in collection:
            violations.append("cannot contain consecutive hyphens ('--')")
        if len(collection) > 45:
            violations.append('is too long (max 45 characters)')
    if violations:
        warning(f"Collection name '{collection or '<empty>'}' is invalid: " + '; '.join(violations))


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the checks that need no provider."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config: its shape, then, unless ``syntaxOnly``, the local checks.

        Nothing here leaves the process (R418): a save runs on the server's
        event loop. A blank key is named here; whether Pinecone takes the key,
        and the index type, are checked by the store's first call to Pinecone.
        A stored value of the wrong type is a warning, never an exception.

        Args:
            syntaxOnly (bool): True checks the shape only.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        # The stored values, parameters included: a save-time check reads what
        # the form holds (the collection a call may override is one of them)
        config = self._resolved()
        if syntaxOnly:
            return
        # An unfilled reference is reported as such, naming the missing variable
        apikey = config.get('apikey')
        warn_if_credential_unresolved(self.config.node.provider, 'apikey', apikey)
        # The schema refuses an empty key, but a key of spaces passes it; the start
        # refuses it in these words (IGlobal.beginGlobal), so the save names it first
        if not isinstance(apikey, str) or not apikey.strip():
            warning("Pinecone: no API key: set the node's API key.")
        check_collection(config)
