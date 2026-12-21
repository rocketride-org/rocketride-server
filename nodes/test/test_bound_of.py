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

"""Every ``exclusiveMaximumOf`` a node ships names a number beside it, and the chunker's holds in both strategies.

A rule naming a setting that is not there judges nothing, quietly (the resolver cannot refuse a node over its
author's typo), so the typo is caught here, on the engine's own resolve of each schema.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig

from test.framework.discovery import _parse_service_json

_NODES = Path(__file__).resolve().parents[1] / 'src' / 'nodes'


def _bounded_types() -> list:
    """The logical type of every node whose services.json carries an exclusiveMaximumOf."""
    found = []
    for path in sorted(_NODES.glob('*/services*.json')):
        if 'exclusiveMaximumOf' in path.read_text(encoding='utf-8'):
            service = _parse_service_json(str(path))
            found.append(service['protocol'].split(':', 1)[0])
    return found


def _levels(properties, found):
    """Each list of sibling leaves (the root, every group, every selector branch) of a resolved schema."""
    leaves = [prop for prop in properties or [] if isinstance(prop, dict)]
    found.append(leaves)
    for prop in leaves:
        if isinstance(prop.get('enum'), dict):
            for branch in prop['enum'].values():
                _levels(branch.get('properties'), found)
        elif isinstance(prop.get('properties'), list):
            _levels(prop['properties'], found)
    return found


def test_the_chunker_is_found():
    assert 'rocketride.chunker' in _bounded_types()


@pytest.mark.parametrize('logical_type', _bounded_types())
def test_every_bound_names_a_number_beside_it(logical_type):
    schema = rocketlib.getServiceSchema(logical_type)
    assert schema is not None, f'{logical_type} is not registered with the engine'
    rules = 0
    for level in _levels(schema.get('properties'), []):
        by_name = {prop.get('name'): prop for prop in level}
        for prop in level:
            other = prop.get('exclusiveMaximumOf')
            if other is None:
                continue
            rules += 1
            assert prop.get('type') in ('integer', 'number'), f'{prop.get("path")}: a bound on a non-number'
            assert other in by_name and other != prop.get('name'), f'{prop.get("path")}: names no setting beside it'
            assert by_name[other].get('type') in ('integer', 'number'), f'{prop.get("path")}: bounded by a non-number'
    assert rules, f'{logical_type}: the services.json names exclusiveMaximumOf but the engine resolved none'


@pytest.mark.parametrize(
    ('stored', 'refusal'),
    [
        ({}, None),
        ({'sentence': {'chunk_size': 50, 'chunk_overlap': 49}}, None),
        (
            {'sentence': {'chunk_size': 50, 'chunk_overlap': 60}},
            '"sentence.chunk_overlap" must be < the value of "sentence.chunk_size"',
        ),
        ({'sentence': {'chunk_size': 150}}, '"sentence.chunk_overlap" must be < the value of "sentence.chunk_size"'),
        ({'strategy': 'token'}, None),
        (
            {'strategy': 'token', 'token': {'chunk_overlap': 512}},
            '"token.chunk_overlap" must be < the value of "token.chunk_size"',
        ),
        ({'strategy': 'token', 'sentence': {'chunk_overlap': 5000}}, None),
    ],
)
def test_the_chunker_overlap_must_be_below_the_size_of_its_strategy(stored, refusal):
    schema = rocketlib.getServiceSchema('rocketride.chunker')
    if refusal is None:
        resolveConfig(schema, stored)
        return
    with pytest.raises(ConfigError) as refused:
        resolveConfig(schema, stored)
    assert str(refused.value) == refusal


@pytest.mark.parametrize(
    ('admitted', 'names'),
    [
        ({'overlap': 5000}, ['overlap']),
        ({'size': 100}, ['size']),
        ({'size': 100, 'overlap': 99}, []),
    ],
)
def test_a_refused_call_names_the_public_parameter(admitted, names):
    """resolve_call_params reports each refusal by the caller's public name, the bound's included."""
    from ai.common.parameters import resolve_call_params

    pipeline = {'schema': 2, 'components': [{'id': 'chunker_1', 'provider': 'rocketride.chunker', 'config': {}}]}
    parameters = {'overlap': 'chunker_1.sentence.chunk_overlap', 'size': 'chunker_1.sentence.chunk_size'}
    _, errors = resolve_call_params(pipeline, parameters, admitted)
    assert [error['name'] for error in errors] == names, errors
