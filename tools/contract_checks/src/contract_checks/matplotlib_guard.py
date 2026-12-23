"""
Keeps the import of a name from ``matplotlib.ft2font`` from ending the process.

Since matplotlib 3.10 the module is built with pybind11 and has a ``__getattr__``
that answers a name it does not know with a C++ exception. Python asks a module
for such a name (``__path__``) each time a name is imported from it, and in the
builds that hand the module over complete, as soon as it is created. The Linux
engine does not turn that exception into a Python error, so the process aborts,
and the run ends before its summary line (#4523).

A module with no ``__getattr__`` gets that answer from Python itself, as an
ordinary AttributeError. So the guard removes the function while the module
loads. Everything else in the module stays matplotlib's own, and any other C++
exception the module throws still aborts that engine.
"""

from __future__ import annotations

import importlib.abc
import sys

_FT2FONT = 'matplotlib.ft2font'


def _drop_getattr(module) -> None:
    vars(module).pop('__getattr__', None)


class _Loader(importlib.abc.Loader):
    """Loads the module as its own loader does, and removes its ``__getattr__``."""

    def __init__(self, loader):
        self._loader = loader

    def __getattr__(self, name):
        # Whatever else a loader answers (get_filename, ...) is the wrapped loader's. Not _loader itself:
        # a copy is asked for it before it has one, and would ask without end
        if name == '_loader':
            raise AttributeError(name)
        return getattr(self._loader, name)

    def create_module(self, spec):
        module = self._loader.create_module(spec)
        # Some builds hand the module over complete, and Python asks it for names before exec_module
        if module is not None:
            _drop_getattr(module)
        return module

    def exec_module(self, module) -> None:
        self._loader.exec_module(module)
        _drop_getattr(module)


class _Finder(importlib.abc.MetaPathFinder):
    """Finds ``matplotlib.ft2font`` where the other finders find it, and loads it through ``_Loader``."""

    def find_spec(self, fullname, path=None, target=None):
        if fullname != _FT2FONT:
            return None
        for finder in sys.meta_path:
            find_spec = getattr(finder, 'find_spec', None)
            if finder is self or find_spec is None:
                continue
            spec = find_spec(fullname, path, target)
            if spec is None:
                continue
            if spec.loader is not None:
                spec.loader = _Loader(spec.loader)
            return spec
        return None


def install() -> None:
    """
    Guard this process, on every OS.

    Call it before the first third-party import. A module that is loaded already
    is guarded too, and a second call changes nothing.
    """
    if not any(isinstance(finder, _Finder) for finder in sys.meta_path):
        sys.meta_path.insert(0, _Finder())
    loaded = sys.modules.get(_FT2FONT)
    if loaded is not None:
        _drop_getattr(loaded)
