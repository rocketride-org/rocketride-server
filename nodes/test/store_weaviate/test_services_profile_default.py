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
What the Weaviate node's stored config resolves to.

The host type is one selector with one default, so an unconfigured node
reaches its own server the way it always did, and every branch the selector
offers resolves. Neither branch holds an address, a port or a key: those are
the fields of the node's Weaviate connection (test_connection.py), so the
resolved config carries the host type, the score, the collection, the tool
name and the two tool switches only.
"""

import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig

#: What a resolved config of either host type holds: the address and the key are the connection's.
_KEYS = {'profile', 'score', 'collection', 'serverName', 'expose_tools', 'allow_write'}


def _resolve(conn_config):
    """Resolve a node config exactly as IGlobal.beginGlobal() would."""
    schema = rocketlib.getServiceSchema('rocketride.weaviate')
    assert schema is not None, 'weaviate is not registered with the engine'
    return resolveConfig(schema, conn_config)


def test_an_unconfigured_node_connects_to_a_local_server():
    """The default branch is an own server; where it answers is the connection's, so nothing is left to fill in."""
    config = _resolve({})

    assert config['profile'] == 'local'
    assert config['collection'] == 'ROCKETRIDE'
    assert set(config.to_dict()) == _KEYS


def test_the_cloud_branch_resolves_with_no_host_or_key():
    """Weaviate Cloud's cluster and key are the connection's: the branch needs nothing more of the node."""
    config = _resolve({'profile': 'cloud'})

    assert config['profile'] == 'cloud'
    assert set(config.to_dict()) == _KEYS


def test_an_empty_block_of_either_branch_is_nothing_set():
    """A branch whose leaves are all shared still owns a block: an empty one stored for it is not an unknown key."""
    config = _resolve({'profile': 'local', 'cloud': {}, 'local': {}})

    assert config['profile'] == 'local'


def test_a_stale_branch_value_is_an_error():
    with pytest.raises(ConfigError, match='profile'):
        _resolve({'profile': 'hybrid'})
