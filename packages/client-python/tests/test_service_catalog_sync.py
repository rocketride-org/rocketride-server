# =============================================================================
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
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
# FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
# DEALINGS IN THE SOFTWARE.
# =============================================================================

"""
What a workspace's vendored catalog carries (plan package 6a).

Everything that writes a ``.pipe`` without a server — a generator, a builder,
an agent in a workspace — reads `.rocketride/`: the catalog index to choose a
component, and `.rocketride/schema/<provider>.json` to know what it takes.
The index is built here, and the schema file is the definition VERBATIM, so
what provisioning asks the server for decides whether a workspace can answer
"what does this component take" at all.
"""

from __future__ import annotations

import json
from pathlib import Path

from rocketride_common.provision import sync_service_catalog

# ==== Fixtures =================================================================

#: Two components as ``get_services(definitions=True)`` serves them: the
#: display fields, and the configuration schema the summary form leaves out.
DEFINITIONS = {
    'agent_source': {
        'title': 'Agent',
        'classType': ['source'],
        'description': 'The entry point of an agent. It takes a prompt from whoever starts it. More text.',
        'lanes': {'_source': ['questions', 'text']},
        'sourceKind': 'dispatched',
        'capabilities': 5,
        'invoke': {'onComplete': {'min': 0, 'max': 1}},
        'properties': [{'name': 'type', 'path': 'type', 'type': 'constant', 'default': 'agent_source'}],
        'params': [],
    },
    'depth_estimate': {
        'title': 'Depth Estimation',
        'classType': ['filter'],
        'description': 'Estimates depth.',
        'lanes': {'image': ['image']},
        'properties': [{'name': 'max_edge', 'path': 'max_edge', 'type': 'integer', 'default': 640}],
        'params': [{'field': 'max_edge', 'type': 'integer', 'default': 640, 'minimum': 1}],
    },
}


def _synced(tmp_path: Path, services=None) -> tuple[list, dict]:
    """Sync ``services`` into a workspace and read back the index and the schema files."""
    sync_service_catalog(str(tmp_path), services if services is not None else DEFINITIONS)
    catalog = json.loads((tmp_path / '.rocketride' / 'services-catalog.json').read_text(encoding='utf-8'))
    schemas = {
        path.stem: json.loads(path.read_text(encoding='utf-8'))
        for path in (tmp_path / '.rocketride' / 'schema').glob('*.json')
    }
    return catalog, schemas


# ==== The index ================================================================


def test_the_index_names_each_component_with_what_a_chooser_reads(tmp_path):
    """The index is how a component is CHOSEN: its name, what it is, what it takes and produces."""
    catalog, _ = _synced(tmp_path)

    agent = next(entry for entry in catalog if entry['name'] == 'agent_source')
    assert agent['classType'] == ['source']
    assert agent['lanes'] == {'_source': ['questions', 'text']}
    # The first sentence only: the index is read whole, by a person or a model
    assert agent['description'] == 'The entry point of an agent.'
    assert agent['invoke'] == {'onComplete': {'min': 0, 'max': 1}}


def test_the_index_says_how_work_reaches_a_source_and_what_flags_it_declares(tmp_path):
    """Neither can be derived from the fields beside them, and a builder choosing a source needs both."""
    catalog, _ = _synced(tmp_path)
    by_name = {entry['name']: entry for entry in catalog}

    assert by_name['agent_source']['sourceKind'] == 'dispatched'
    assert by_name['agent_source']['capabilities'] == 5
    # A component that declares neither carries neither: an absent field is
    # not the same claim as a zero or a default kind
    assert 'sourceKind' not in by_name['depth_estimate']
    assert 'capabilities' not in by_name['depth_estimate']


# ==== The schema files =========================================================


def test_the_schema_file_is_the_definition_verbatim_so_the_settings_ride_along(tmp_path):
    """Provisioning asks for the FULL definitions: without them a workspace knows no component's settings."""
    _, schemas = _synced(tmp_path)

    depth = schemas['depth_estimate']
    # Every leaf with its path, and the per-call parameters with their bounds:
    # what a builder sets, and what it refuses
    assert depth['properties'] == DEFINITIONS['depth_estimate']['properties']
    assert depth['params'] == DEFINITIONS['depth_estimate']['params']
    assert depth == DEFINITIONS['depth_estimate'], 'the file is the definition as served, not a projection of it'


def test_a_component_the_server_no_longer_has_leaves_the_workspace(tmp_path):
    """A stale schema file would offer a component no server can run."""
    _synced(tmp_path)
    assert (tmp_path / '.rocketride' / 'schema' / 'depth_estimate.json').exists()

    _, schemas = _synced(tmp_path, {'agent_source': DEFINITIONS['agent_source']})

    assert sorted(schemas) == ['agent_source']
