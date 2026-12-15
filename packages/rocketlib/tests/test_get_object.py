# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""getObject builds the Entry a pipe opens from the caller's object info (objinfo).

These run the real engine bindings. A name the engine sets used to fail with
``property of 'Entry' object has no setter``, and ``path`` was read through its
engine getter first, which aborts the process on a ``null://`` entry.
"""

import pytest
from rocketlib.types import getObject


@pytest.mark.parametrize('key', ['version', 'instanceId', 'metadata', 'path', 'componentId', 'toDict'])
def test_engine_field_is_refused_by_name(key):
    with pytest.raises(ValueError, match=f"objinfo field '{key}' is set by the engine"):
        getObject(obj={'name': 'a.txt', key: 1})


def test_wrong_type_names_the_field():
    with pytest.raises(ValueError, match="objinfo field 'size' has the wrong type"):
        getObject(obj={'name': 'a.txt', 'size': 'big'})


def test_key_that_is_not_a_field_is_ignored():
    # Clients send keys of their own here (the MCP client sends filepath)
    entry = getObject(obj={'name': 'a.txt', 'filepath': '/home/me/a.txt'})
    assert entry.name == 'a.txt'
    assert 'filepath' not in entry.toDict()


def test_custom_metadata_rides_the_entry():
    fields = {'owner': 'alice', 'sensitivity': 'high', 'labels': ['hr', 'eu']}
    entry = getObject(obj={'name': 'a.txt', 'customMetadata': fields})
    assert entry.customMetadata == fields
    assert entry.toDict()['customMetadata'] == fields


def test_entry_without_custom_metadata_has_none():
    assert getObject(obj={'name': 'a.txt'}).customMetadata is None


def test_custom_metadata_must_be_an_object():
    with pytest.raises(ValueError, match="objinfo field 'customMetadata' has the wrong type"):
        getObject(obj={'name': 'a.txt', 'customMetadata': ['owner']})
