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
The node test framework's profile check: a test profile must be a branch the node's schema declares.

A profile is a value of the node's root selector. One the schema has no branch for used to run the node on
its default branch under the profile's name, so a test block naming a branch the node no longer has passed
without testing it. The pipeline builder now refuses such a profile. The literal ``default`` on a node that
declares no selector is accepted: that node has one shape, and its test blocks name it that way.

Every test block in the tree is checked here too, read through discovery as the runner reads it, so a block
that names a missing branch fails without an engine.
"""

from types import SimpleNamespace

import pytest

from .framework import pipeline
from .framework.discovery import discover_testable_nodes

#: A node with a root selector (model) whose branches are 'small' and 'large'.
SELECTOR_PROPERTIES = [
    {
        'name': 'model',
        'type': 'string',
        'default': 'small',
        'enum': {'small': {'properties': []}, 'large': {'properties': []}},
    }
]

#: A node with one plain setting and no selector.
PLAIN_PROPERTIES = [{'name': 'host', 'type': 'string'}]


@pytest.fixture(autouse=True)
def _no_shared(monkeypatch):
    """No shared definitions: each schema here is the node's own."""
    monkeypatch.setattr(pipeline, '_global_definitions', lambda: {})


def _paths(properties):
    return pipeline.SchemaPaths({}, properties)


def test_a_branch_of_the_selector_is_accepted():
    assert _paths(SELECTOR_PROPERTIES).profile_problem('large') is None


def test_no_profile_is_accepted():
    assert _paths(SELECTOR_PROPERTIES).profile_problem(None) is None
    assert _paths(PLAIN_PROPERTIES).profile_problem(None) is None


def test_a_value_the_selector_lacks_is_refused_with_its_branches():
    problem = _paths(SELECTOR_PROPERTIES).profile_problem('medium')
    assert problem and "'medium'" in problem and "'small'" in problem and "'large'" in problem


def test_default_is_refused_when_the_node_has_a_selector():
    # 'default' is no branch here: the node has a selector, so the profile must name one of its values
    assert _paths(SELECTOR_PROPERTIES).profile_problem('default')


def test_default_is_accepted_on_a_node_with_no_selector():
    assert _paths(PLAIN_PROPERTIES).profile_problem('default') is None


def test_any_other_name_is_refused_on_a_node_with_no_selector():
    problem = _paths(PLAIN_PROPERTIES).profile_problem('custom')
    assert problem and 'declares no selector' in problem


def test_the_builder_raises_on_a_profile_with_no_branch():
    config = SimpleNamespace(
        provider='demo',
        config={},
        requires=[],
        avoid_mocks=False,
        credentials=None,
        property_definitions={},
        properties=SELECTOR_PROPERTIES,
    )
    builder = pipeline.PipelineBuilder(config, 'medium')
    with pytest.raises(ValueError, match="demo: test profile 'medium'"):
        builder._get_node_config('demo', 'medium')
    assert builder._get_node_config('demo', 'large')['model'] == 'large'


def _blocks():
    """(test id, profile) for every profile of every test and fulltest block, as discovery reads them."""
    found = []
    for key in ('test', 'fulltest'):
        for config in discover_testable_nodes(test_key=key):
            paths = pipeline.SchemaPaths(config.property_definitions, config.properties)
            found += [(f'{key}:{config.get_test_id()}', profile, paths) for profile in config.profiles]
    return found


@pytest.mark.parametrize(
    'test_id, profile, paths', _blocks(), ids=lambda value: value if isinstance(value, str) else ''
)
def test_every_test_block_names_a_declared_branch(test_id, profile, paths):
    assert paths.profile_problem(profile) is None, f'{test_id}: {paths.profile_problem(profile)}'


def test_a_test_config_is_found_by_provider_before_directory_name(monkeypatch):
    """llm_openai_api/ holds two service files; neither listing order picks the Nebius one for its name."""
    from .framework import discovery

    listed = discovery.discover_testable_nodes()
    # The file system lists them in one order per platform: try both
    for order in (listed, listed[::-1]):
        monkeypatch.setattr(discovery, 'discover_testable_nodes', lambda *_args, order=order: order)
        assert discovery.get_node_test_config('rocketride.llm_openai_api').credentials['type'] == 'openai_compatible'
        assert discovery.get_node_test_config('rocketride.llm_nebius').provider == 'rocketride.llm_nebius'
