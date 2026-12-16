# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================
"""Verify the service connection using the engine credential parser."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
NODE = ROOT / 'nodes/src/nodes/tool_auth0'


@pytest.mark.parametrize(
    'filename, kind, fields',
    [
        ('services.json', 'auth0', ('domain', 'clientId', 'clientSecret')),
    ],
)
def test_connection_schema(monkeypatch, filename, kind, fields):
    """Keep credentials out of pipeline properties and seal the secret."""
    service = json.loads((NODE / filename).read_text(encoding='utf-8'))
    assert service['properties'] == ['type']
    form = service['credentials']
    assert form['type'] == kind
    assert form['properties'] == [f'tool_{kind}.{field}' for field in fields]
    props = [
        dict(service['propertyDefinitions'][key], name=field, path=field)
        for key, field in zip(form['properties'], fields, strict=True)
    ]
    snapshot = json.loads((ROOT / 'packages/ai/tests/ai/egress/credential_types.json').read_text(encoding='utf-8'))
    assert snapshot[kind] == {**form, 'properties': props}
    spec = importlib.util.spec_from_file_location(
        'auth0_credential_types', ROOT / 'packages/ai/src/ai/egress/credential_types.py'
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    connection = module.parse_type(kind, snapshot[kind])
    assert connection.fields == fields
    assert connection.required == set(fields)
    assert connection.secret == {'clientSecret'}
    assert 'clientSecret' in connection.untrimmed
