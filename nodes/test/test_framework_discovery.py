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
The node test framework's lookup of a node's test configuration when one folder holds several service files.

``llm_openai_api`` holds its own service file and Nebius's. The runner asks for a node by its provider, and
the answer must be that provider's file whatever order the file system lists the folder in.
"""

import json

from .framework.discovery import get_node_test_config


def _service(folder, name, provider, credential_type):
    """Write one Python node's service file declaring a credential of ``credential_type``."""
    data = {
        'node': 'python',
        'protocol': f'{provider}://',
        'credentials': {'type': credential_type},
        'test': {'profiles': ['default']},
    }
    (folder / name).write_text(json.dumps(data), encoding='utf-8')


def test_a_provider_sharing_its_folder_gets_its_own_service_file(tmp_path):
    """A folder named after one provider also holding another's: each provider gets its own credential type."""
    folder = tmp_path / 'svc'
    folder.mkdir()
    # 'services.b.json' sorts before 'services.json', so a folder match answers with it first where the
    # file system lists names in order
    _service(folder, 'services.json', 'svc', 'type_a')
    _service(folder, 'services.b.json', 'svc_b', 'type_b')

    own = get_node_test_config('svc', str(tmp_path))
    other = get_node_test_config('svc_b', str(tmp_path))

    assert (own.provider, own.credentials) == ('svc', {'type': 'type_a'})
    assert (other.provider, other.credentials) == ('svc_b', {'type': 'type_b'})


def test_a_folder_name_that_is_no_provider_still_finds_its_node(tmp_path):
    """A caller naming the folder (no provider of that name) gets the folder's node, as before."""
    folder = tmp_path / 'folder_only'
    folder.mkdir()
    _service(folder, 'services.json', 'svc_c', 'type_c')

    config = get_node_test_config('folder_only', str(tmp_path))

    assert (config.provider, config.credentials) == ('svc_c', {'type': 'type_c'})
