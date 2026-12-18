# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""The connection a node runs on, asked of the keyring only once no node is missing a credential.

A file keyring whose key cannot be read cannot say a row's connection id.
That is the run's own failure, and never hides the refusal that names the
nodes that cannot run on the connection the ladder gives them.
"""

from __future__ import annotations

import pytest

from ai.credentials.credentials_file import CredentialsFileError
from ai.credentials.keyring import keyring_backend
from ai.modules.task.task_credentials import REASON_NEEDS_ACCESS
from ai.modules.task.types import TaskError

# The credentialed catalog's fixtures, used by name
from .test_credentials import _node, _proxied, _start_told, _stored, catalog, engines, keyring, stores  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.usefixtures('catalog', 'engines', 'stores', 'keyring')
async def test_a_keyring_that_cannot_say_a_connection_id_never_hides_a_node_that_cannot_run():
    """store_1 runs on a row of a keyring whose key cannot be read; store_2 needs a collection it lacks: the refusal names store_2."""
    ring = keyring_backend()
    ring.everyone = None
    ring.choose('user', 'user-a', 'store_1', 'row-1')

    def connection_id(row_id):
        raise CredentialsFileError('The key file cannot be read')

    ring.connection_id = connection_id
    ts = _proxied()

    with pytest.raises(TaskError) as refused:
        await _start_told(ts, _stored(_node('store_1'), _node('store_2', collection='absent')))

    assert refused.value.code == TaskError.AUTH_REQUIRED
    assert [(entry['node'], entry['reason']) for entry in refused.value.wire_fields()['missing']] == [
        ('store_2', REASON_NEEDS_ACCESS)
    ]
