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
Regression tests for R13-C07-01-b1: lazy store provider imports.

Importing ``ai.account.store_providers`` or a local provider such as
``ai.account.store_providers.filesystem`` must not eagerly import ``.s3`` or
``.azure`` (which trigger ``depends()`` on cloud SDK requirements files).
"""

import contextlib
import importlib
import sys

import pytest

_PKG = 'ai.account.store_providers'
_PARENT = 'ai.account'
_MISSING = object()


class _BlockImports:
    """Meta-path finder that fails loudly if any forbidden module prefix is imported."""

    def __init__(self, blocked_prefixes: tuple[str, ...]):
        self._blocked = blocked_prefixes

    def find_spec(self, fullname: str, path=None, target=None):
        if any(fullname == p or fullname.startswith(p + '.') for p in self._blocked):
            raise ImportError(f'Unexpected eager import of {fullname}')
        return None


@contextlib.contextmanager
def _fresh_store_providers(blocked_prefixes: tuple[str, ...] = ()):
    """Temporarily clear store_providers modules from sys.modules and optionally block imports."""
    saved = {n: m for n, m in list(sys.modules.items()) if n == _PKG or n.startswith(_PKG + '.')}
    parent = sys.modules.get(_PARENT)
    saved_attr = parent.__dict__.get('store_providers', _MISSING) if parent is not None else _MISSING

    for name in saved:
        sys.modules.pop(name, None)
    if parent is not None:
        parent.__dict__.pop('store_providers', None)

    blocker = _BlockImports(blocked_prefixes) if blocked_prefixes else None
    if blocker is not None:
        sys.meta_path.insert(0, blocker)
    try:
        yield
    finally:
        if blocker is not None and blocker in sys.meta_path:
            sys.meta_path.remove(blocker)
        for name in list(sys.modules):
            if name == _PKG or name.startswith(_PKG + '.'):
                sys.modules.pop(name, None)
        sys.modules.update(saved)
        parent = sys.modules.get(_PARENT)
        if parent is not None:
            if saved_attr is _MISSING:
                parent.__dict__.pop('store_providers', None)
            else:
                parent.__dict__['store_providers'] = saved_attr


def test_filesystem_subpackage_import_does_not_load_cloud_providers():
    """Importing FilesystemStore must not import s3, azure, or memory."""
    blocked = (f'{_PKG}.s3', f'{_PKG}.azure', f'{_PKG}.memory')
    with _fresh_store_providers(blocked_prefixes=blocked):
        mod = importlib.import_module(f'{_PKG}.filesystem')
        assert mod.FilesystemStore.__name__ == 'FilesystemStore'
        for prefix in blocked:
            assert prefix not in sys.modules


def test_package_getattr_lazily_loads_only_requested_provider():
    """Top-level ``from ai.account.store_providers import FilesystemStore`` skips s3/azure."""
    blocked = (f'{_PKG}.s3', f'{_PKG}.azure')
    with _fresh_store_providers(blocked_prefixes=blocked):
        pkg = importlib.import_module(_PKG)
        assert f'{_PKG}.filesystem' not in sys.modules
        assert f'{_PKG}.memory' not in sys.modules

        fs_cls = pkg.FilesystemStore
        assert fs_cls.__name__ == 'FilesystemStore'
        assert f'{_PKG}.filesystem' in sys.modules
        assert f'{_PKG}.s3' not in sys.modules
        assert f'{_PKG}.azure' not in sys.modules
        # Resolved class is cached in module globals on first access
        assert pkg.__dict__['FilesystemStore'] is fs_cls

        mem_cls = pkg.MemoryStore
        assert mem_cls.__name__ == 'MemoryStore'
        assert f'{_PKG}.s3' not in sys.modules
        assert f'{_PKG}.azure' not in sys.modules


def test_store_create_filesystem_does_not_load_cloud_providers(tmp_path):
    """Store.create('filesystem://...') works with s3 and azure completely blocked."""
    from ai.account.store import Store

    blocked = (f'{_PKG}.s3', f'{_PKG}.azure')
    with _fresh_store_providers(blocked_prefixes=blocked):
        store = Store.create(f'filesystem://{tmp_path}')
        assert store is not None
        assert f'{_PKG}.s3' not in sys.modules
        assert f'{_PKG}.azure' not in sys.modules


def test_s3_and_azure_lazy_exports_remain_accessible_independently():
    """Accessing S3Store does not load azure, and accessing AzureBlobStore does not load s3."""
    with _fresh_store_providers(blocked_prefixes=(f'{_PKG}.azure',)):
        pkg = importlib.import_module(_PKG)
        s3_cls = pkg.S3Store
        assert s3_cls.__name__ == 'S3Store'
        assert f'{_PKG}.azure' not in sys.modules

    with _fresh_store_providers(blocked_prefixes=(f'{_PKG}.s3',)):
        pkg = importlib.import_module(_PKG)
        az_cls = pkg.AzureBlobStore
        assert az_cls.__name__ == 'AzureBlobStore'
        assert f'{_PKG}.s3' not in sys.modules


def test_dir_all_and_unknown_attribute():
    """__all__, __dir__, and unknown attribute AttributeError behave as standard PEP 562 exports."""
    with _fresh_store_providers(blocked_prefixes=(f'{_PKG}.s3', f'{_PKG}.azure')):
        pkg = importlib.import_module(_PKG)
        expected = {'FilesystemStore', 'MemoryStore', 'S3Store', 'AzureBlobStore'}
        assert set(pkg.__all__) == expected
        assert expected.issubset(set(dir(pkg)))
        with pytest.raises(AttributeError, match='NonExistentStore'):
            _ = pkg.NonExistentStore
