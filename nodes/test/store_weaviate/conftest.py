# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Weaviate driver loaded against the node tests' weaviate mock, installing nothing.

``store_weaviate/weaviate.py`` installs its requirements as it loads
(``depends()`` at its top). They do not resolve with the engine's packages,
so the real ``depends`` would install the Weaviate client into a folder of
this process's own, first on ``sys.path``, ahead of the mock, and the driver
would load the real client. A unit test installs nothing: while the driver
loads, ``depends()`` does nothing (the stand-in the node tests give the
``depends`` name with ``monkeypatch.setitem``) and nodes/test/mocks is first
on ``sys.path``, so ``weaviate`` is the mock in nodes/test/mocks/weaviate. The
test ends with ``sys.path``, ``depends`` and the ``weaviate`` modules as it
found them.
"""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_TEST_ROOT = Path(__file__).resolve().parents[1]
_MOCKS_DIR = _TEST_ROOT / 'mocks'
_DRIVER = _TEST_ROOT.parent / 'src' / 'nodes' / 'store_weaviate' / 'weaviate.py'


def _is_weaviate(name: str) -> bool:
    """Whether a ``sys.modules`` name is the Weaviate client's (or its mock's)."""
    return name == 'weaviate' or name.startswith('weaviate.')


@pytest.fixture
def weaviate_driver():
    """
    The driver module, loaded from its source file against the weaviate mock.

    Yields:
        The driver. Its ``weaviate`` is the mock package, whose modules stay
        loaded until the test ends; then they go, and any ``weaviate`` module
        loaded before the test is put back.
    """
    # Step 1: set aside any weaviate already loaded (the real client, or a module another test left), so the mock loads
    found = {name: sys.modules.pop(name) for name in [name for name in sys.modules if _is_weaviate(name)]}
    try:
        # Step 2: load the driver; depends() does nothing and the mock comes first on sys.path, both only for the load
        with pytest.MonkeyPatch.context() as loading:
            loading.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda _requirements: None))
            loading.syspath_prepend(str(_MOCKS_DIR))
            spec = importlib.util.spec_from_file_location('test_weaviate_store_module', _DRIVER)
            driver = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(driver)
        yield driver
    finally:
        # Step 3: the mock's modules go, and what was set aside comes back
        for name in [name for name in sys.modules if _is_weaviate(name)]:
            del sys.modules[name]
        sys.modules.update(found)
