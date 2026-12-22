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
Every setting a node's service scopes is refused when its connection does not allow the value: generated.

One case per scoped setting of every ``services*.json`` (``framework.scope_check``): the node starts on a
connection that allows one value and is asked for another. The check itself is proven on stub nodes: one that
follows its connection passes, one that skips the check fails.
"""

from types import SimpleNamespace

import pytest

from .framework import scope_check
from .framework.scope_check import ScopedSetting, check_refuses, run_case, scoped_settings

#: Every scoped setting the node sources declare, read once
SETTINGS = scoped_settings()


def test_the_declarations_are_found():
    """The model nodes, the stores, the databases and the object stores all declare a scoped setting."""
    found = {(setting.node, setting.setting) for setting in SETTINGS}

    assert {('llm_anthropic', 'model'), ('store_qdrant', 'collection'), ('db_postgres', 'database')} <= found
    assert {('store_chroma', 'tenant'), ('store_chroma', 'database'), ('objstore', 'buckets')} <= found


@pytest.mark.parametrize('setting', SETTINGS, ids=[setting.id for setting in SETTINGS])
def test_a_value_the_connection_does_not_allow_is_refused(setting):
    run_case(setting)


# ---------------------------------------------------------------------------
# The check, proven on stub nodes
# ---------------------------------------------------------------------------

#: A model node's scoped setting, as a services file would declare it
_MODEL = ScopedSetting(
    node='stub',
    service_file='services.json',
    logical_type='rocketride.stub',
    kind='openai',
    setting='model',
    choices=('gpt-allowed', 'gpt-other'),
    param=True,
)


def _stub_global(hands_its_connection: bool):
    """A stub LLM node's IGlobal, past beginGlobal: it builds its chat and hands it the connection, or forgets to."""
    from rocketlib.testing.credentials import StandInServer

    from ai.common.chat import ChatBase

    class _StubChat(ChatBase):
        def __init__(self):
            super().__init__('stub', {'model': 'gpt-allowed'}, {})

    class _StubGlobal:
        """Holds what an LLM node's IGlobal holds after beginGlobal."""

    connection = StandInServer({'openai': {'apikey': 'k'}}, scopes={'openai': {'model': ['gpt-allowed']}}).credentials(
        'openai'
    )
    glb = _StubGlobal()
    glb._chat = _StubChat()
    if hands_its_connection:
        glb._chat.connection = connection
    return glb


def test_the_check_passes_a_node_that_follows_its_connection():
    assert check_refuses(_stub_global(True), _MODEL, 'gpt-allowed', 'gpt-other') == 'chat'


def test_the_check_fails_a_node_that_skips_its_check():
    with pytest.raises(AssertionError, match="used 'gpt-other', which its connection does not allow"):
        check_refuses(_stub_global(False), _MODEL, 'gpt-allowed', 'gpt-other')


def test_the_check_fails_a_node_built_on_no_base_it_knows():
    with pytest.raises(AssertionError, match='does not know how this node takes its scoped setting'):
        check_refuses(SimpleNamespace(), _MODEL, 'gpt-allowed', 'gpt-other')


def test_a_node_written_in_cpp_passes_only_when_its_scoped_setting_is_configuration():
    configuration = ScopedSetting(
        node='objstore', service_file='s.json', logical_type='rocketride.s3', kind='s3', setting='buckets', python=False
    )
    assert run_case(configuration) == 'configuration'

    with pytest.raises(AssertionError, match='is a parameter'):
        scope_check.check_configuration_only(
            ScopedSetting(
                node='objstore',
                service_file='s.json',
                logical_type='rocketride.s3',
                kind='s3',
                setting='buckets',
                param=True,
                python=False,
            )
        )
