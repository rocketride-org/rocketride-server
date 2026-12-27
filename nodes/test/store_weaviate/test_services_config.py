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

The node's config is flat: the score, the collection and the tool name. The
host type (your own server or Weaviate Cloud), the address, the gRPC port and
the key are the fields of the node's Weaviate connection (test_connection.py),
so one config serves callers whose Weaviate is hosted either way, and a config
that still stores the former host type does not resolve.
"""

import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig

#: What a resolved config holds: the host type, the address and the key are the connection's.
_KEYS = {'score', 'collection', 'serverName'}


def _resolve(conn_config):
    """Resolve a node config exactly as IGlobal.beginGlobal() would."""
    schema = rocketlib.getServiceSchema('rocketride.weaviate')
    assert schema is not None, 'weaviate is not registered with the engine'
    return resolveConfig(schema, conn_config)


def test_an_unconfigured_node_resolves_to_its_defaults():
    """Nothing about the server is the node's, so nothing is left to fill in."""
    config = _resolve({})

    assert config['collection'] == 'ROCKETRIDE'
    assert config['serverName'] == 'weaviate'
    assert set(config.to_dict()) == _KEYS


@pytest.mark.parametrize(
    'stored, key',
    [
        ({'profile': 'local'}, 'profile'),
        ({'profile': 'cloud'}, 'profile'),
        ({'cloud': {}}, 'cloud'),
        ({'local': {}}, 'local'),
    ],
    ids=['profile-local', 'profile-cloud', 'cloud-block', 'local-block'],
)
def test_the_former_host_type_is_an_unknown_key(stored, key):
    """No conversion: the host type is the connection's, and a saved pipeline that still stores it is refused."""
    with pytest.raises(ConfigError, match=f'unknown config key "{key}'):
        _resolve(stored)
