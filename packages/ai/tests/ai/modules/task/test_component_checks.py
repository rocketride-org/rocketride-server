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

"""What a start refuses in a pipeline's components, refused alike at validate and at publish (component_checks)."""

import sys
import types

import pytest
from rocketlib import IJson, validatePipeline

from ai.modules.task import component_checks
from ai.modules.task.component_checks import component_problems


def _engine_errors(component):
    """The engine's own validate errors for a pipeline of one webhook and ``component``."""
    pipeline = {
        'schema': 2,
        'source': 'webhook_1',
        'components': [
            {
                'id': 'webhook_1',
                'provider': 'webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'webhook'},
            },
            component,
        ],
    }
    data = IJson.toDict(validatePipeline({'pipeline': pipeline}, []))
    return [str(entry.get('message')) for entry in data.get('errors') or []]


@pytest.mark.parametrize(
    'component',
    [
        pytest.param({'id': 'node_1', 'config': {}}, id='no provider'),
        pytest.param({'id': 'node_1', 'provider': 'remote', 'config': {}}, id='a removed provider'),
        pytest.param({'id': 'node_1', 'provider': 'no_such_node', 'config': {}}, id='an unknown provider'),
        pytest.param('not a component', id='a component that is not an object'),
    ],
)
def test_publish_refuses_a_structural_problem_in_the_engines_own_words(component):
    """
    Validate names it through the engine; publish, which runs no engine, names it in the same sentence.

    Every sentence component_problems writes as the engine's own is compared here with the engine's validate, so a
    change of the engine's wording turns this red rather than leaving publish's message stale.
    """
    published = [entry['message'] for entry in component_problems([component], structural=True)]
    assert len(published) == 1
    assert any(published[0] in message for message in _engine_errors(component)), (published, _engine_errors(component))
    # Validate leaves it to the engine, so it is never named twice there
    assert component_problems([component], structural=False) == []


def test_a_component_with_no_config_is_read_as_an_empty_one_as_a_start_reads_it():
    """
    A start writes every component an empty config when it has none, so neither check refuses a missing one.

    The engine itself refuses a component without a config object, but a start never hands it one: the task file
    gives each component ``{}``. Publish refusing it would refuse a pipeline every start accepts.
    """
    component = {'id': 'node_1', 'provider': 'webhook'}

    assert component_problems([component], structural=True) == []
    assert component_problems([component], structural=False) == []


def test_the_engines_missing_marker_sentence_is_the_servers():
    """
    A pipeline without its format marker is refused in one sentence, the server's or the engine's.

    The server refuses it first on every path it owns; the engine refuses it too, where it validates a pipeline the
    server never saw. Both say FORMAT_MARKER_MISSING, word for word.
    """
    from ai.modules.task.pipeline import FORMAT_MARKER_MISSING

    # old shape on purpose: the engine's own refusal of a pipeline without its marker
    unmarked = {
        'source': 'webhook_1',
        'components': [
            {
                'id': 'webhook_1',
                'provider': 'webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'webhook'},
            }
        ],
    }
    data = IJson.toDict(validatePipeline({'pipeline': unmarked}, []))
    messages = [str(entry.get('message')) for entry in data.get('errors') or []]
    if not any('"schema": 2' in message for message in messages):
        pytest.skip('this engine predates its format-marker rule: it refuses no pipeline for a missing marker')
    # Contained, not equal: the engine's error wrapper may put its own text (the code's location or kind) before the
    # sentence it was given, and the sentence is what both sides share
    assert any(FORMAT_MARKER_MISSING in message for message in messages), messages


def test_the_type_an_older_engine_wrote_is_ignored_at_validate_and_publish_and_another_is_refused():
    """A non-source node carrying its own provider (or null) as "type" passes; another value is an unknown key."""
    for value in (None, 'chunker'):
        # old shape on purpose: the root type an older engine wrote, which the resolver skips
        component = {'id': 'chunk_1', 'provider': 'chunker', 'config': {'type': value}}
        assert component_problems([component], structural=True) == []
        assert component_problems([component], structural=False) == []
    # old shape on purpose: any other root type, which is refused as an unknown key
    other = {'id': 'chunk_1', 'provider': 'chunker', 'config': {'type': 'webhook'}}
    [problem] = component_problems([other], structural=True)
    assert 'unknown config key "type"' in problem['message']


def test_a_config_the_schema_refuses_is_refused_at_validate_and_publish_alike():
    # old shape on purpose: the refusal of a key the node does not declare
    component = {'id': 'node_1', 'provider': 'webhook', 'config': {'notASetting': 1}}
    at_validate = component_problems([component], structural=False)
    at_publish = component_problems([component], structural=True)
    assert at_validate == at_publish
    assert len(at_validate) == 1 and 'unknown config key "notASetting"' in at_validate[0]['message']


def test_a_component_id_a_run_cannot_address_is_refused_at_validate_and_publish_alike():
    component = {
        'id': 'node.1',
        'provider': 'webhook',
        'config': {'hideForm': True, 'mode': 'Source', 'type': 'webhook'},
    }
    at_validate = component_problems([component], structural=False)
    assert at_validate == component_problems([component], structural=True)
    assert len(at_validate) == 1 and 'is not a valid address segment' in at_validate[0]['message']


def test_a_node_installed_from_the_store_is_checked_by_its_store_schema(monkeypatch):
    """The lookup a start uses: a node the engine does not register, served by the node store, still passes."""
    from ai.common.node_config import node_schema

    webhook = node_schema('webhook')
    store = types.SimpleNamespace(schema=lambda provider: webhook if provider == 'store_only_node' else None)
    monkeypatch.setitem(sys.modules, 'ai.modules.task.node_store', store)
    component = {
        'id': 'node_1',
        'provider': 'store_only_node',
        'config': {'hideForm': True, 'mode': 'Source', 'type': 'webhook'},
    }
    assert component_problems([component], structural=True) == []
    # And its config is still held to that schema
    refused = component_problems([{**component, 'config': {'notASetting': 1}}], structural=True)
    assert len(refused) == 1 and 'unknown config key' in refused[0]['message']
    assert component_checks.node_schema is node_schema
