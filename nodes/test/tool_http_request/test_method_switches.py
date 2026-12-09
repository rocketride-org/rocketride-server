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

"""
The method switches as a control starts with them: through its resolved configuration, the real view.

A stored config that leaves a switch absent, or holds it as None, starts with the schema's default for it: GET,
POST, PUT, PATCH and DELETE default to on, HEAD and OPTIONS to off. An explicit false or true is read as written.
"""

import pytest

from test.framework.controls import control_config

#: The schema's default for each method's switch: what an absent or None switch starts with
SCHEMA_DEFAULTS = {
    'GET': True,
    'POST': True,
    'PUT': True,
    'PATCH': True,
    'DELETE': True,
    'HEAD': False,
    'OPTIONS': False,
}


@pytest.mark.parametrize('stored', ['absent', None, False, True], ids=['absent', 'none', 'false', 'true'])
# Every switch reads through the same loop: one default-on and one default-off method cover it
@pytest.mark.parametrize('method', ['DELETE', 'HEAD'])
def test_a_method_switch_reads_through_the_resolved_view(node_modules, method, stored):
    """Absent and None take the schema's default; false and true are read as written."""
    _http_client, iglobal, _iinstance = node_modules
    flag = f'allow{method}'
    config = {} if stored == 'absent' else {flag: stored}

    enabled = iglobal.IGlobal._build_methods(control_config('tool_http_request', config))

    expected = SCHEMA_DEFAULTS[method] if stored in ('absent', None) else stored
    assert (method in enabled) is expected


def test_a_stored_config_with_no_switch_enables_exactly_the_schemas_default_methods(node_modules):
    """A pipeline that never touched a switch (the editor writes none) starts with every default-on method."""
    _http_client, iglobal, _iinstance = node_modules

    enabled = iglobal.IGlobal._build_methods(control_config('tool_http_request', {}))

    assert enabled == {method for method, on in SCHEMA_DEFAULTS.items() if on}
