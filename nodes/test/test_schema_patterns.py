# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Every ``pattern`` a node ships compiles, and every default it ships satisfies its own.

The resolver holds a value to the form its schema asks for. Two ways that check could be worth
nothing, and neither would announce itself:

* **a pattern that does not compile.** The resolver cannot refuse a save over a defect in the
  schema -- that would make a node unusable for a mistake its author made -- so it lets the value
  through. Which means an uncompilable pattern checks NOTHING, quietly, for as long as it is
  there. It is caught here, where it can be fixed.
* **a default its own pattern refuses.** Every new node of that type starts with that value, so
  the form check would refuse the node the editor just created.

These read the engine's own parse of each ``services.json`` (``getServiceDefinition``), not a
JSON parse of the file: the files carry comments, and a second parser would be a second answer to
what the schema says.
"""

import re
from pathlib import Path

import pytest

from .framework.discovery import _parse_service_json

#: The node packages, as the tree ships them.
NODES = Path(__file__).resolve().parents[1] / 'src' / 'nodes'


def _node_schemas():
    """Every node package that ships a services.json, by name."""
    return sorted(p.parent.name for p in NODES.glob('*/services.json'))


def _patterned_leaves(definition):
    """Every leaf carrying a ``pattern``, as ``(key, pattern, default)``.

    A node's properties are a mapping keyed by the stored path, so a leaf's name is the key its
    descriptor hangs under rather than a field inside it.
    """
    found = []

    def walk(obj, name=None):
        if isinstance(obj, dict):
            if isinstance(obj.get('pattern'), str) and name:
                found.append((name, obj['pattern'], obj.get('default')))
            for key, value in obj.items():
                walk(value, key if isinstance(key, str) else name)
        elif isinstance(obj, list):
            for value in obj:
                walk(value, name)

    walk(definition)
    return found


@pytest.mark.parametrize('logical_type', _node_schemas())
def test_every_pattern_compiles_and_its_default_fits_it(logical_type):
    """A node's schema patterns are usable, and its own defaults pass them."""
    definition = _parse_service_json(str(NODES / logical_type / 'services.json'))
    assert definition is not None, f'{logical_type}: its services.json could not be read at all'

    for key, pattern, default in _patterned_leaves(definition):
        try:
            compiled = re.compile(pattern)
        except re.error as e:
            pytest.fail(
                f'{logical_type}: the pattern on "{key}" does not compile ({e}), so it refuses '
                f'nothing and the form it describes is not enforced at all'
            )
        if isinstance(default, str) and default != '':
            assert compiled.search(default) is not None, (
                f'{logical_type}: the default of "{key}" does not satisfy the pattern on the same '
                f'leaf, so every new node of this type would be refused for its own default'
            )
