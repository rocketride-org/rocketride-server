"""Unit tests for ai.common.opencv: the shim refuses a cv2 that lacks the contrib build's functions.

The four opencv wheels unpack into one cv2 folder and the last one installed
owns it, so the shim checks the imported cv2 itself. Nothing is installed and
no real cv2 is imported: ``depends`` and ``cv2`` are doubles, and the shim is
imported afresh for each test (its checks run at import).
"""

import importlib
import os
import sys
import types

import pytest

import ai.common


def _cv2_double(ximgproc=None, contrib=True, headless=False):
    """A cv2 stand-in: an optional ``ximgproc`` and the ``version`` flags of the build that owns the folder."""
    module = types.ModuleType('cv2')
    module.__file__ = '/site-packages/cv2/__init__.py'
    module.version = types.SimpleNamespace(opencv_version='4.13.0.92', contrib=contrib, headless=headless)
    if ximgproc is not None:
        module.ximgproc = ximgproc
    return module


def _import_shim(monkeypatch, cv2):
    """
    Import ai.common.opencv afresh over ``cv2`` with a recording ``depends``.

    Returns:
        ``(module, installed)``: the shim and the requirements files it installed, in order.
    """
    # 1. The doubles: depends records instead of installing, and cv2 is the given build
    installed = []
    depends = types.ModuleType('depends')
    depends.__file__ = '/engine/lib/depends.py'
    depends.depends = installed.append
    monkeypatch.setitem(sys.modules, 'depends', depends)
    monkeypatch.setitem(sys.modules, 'cv2', cv2)

    # 2. The shim's cache entry is recorded as the test found it, there or not, so teardown puts
    #    back exactly that: setitem records an absent entry too (delitem records nothing for one,
    #    and the shim imported below, holding this test's cv2 double, would outlive the test).
    #    The placeholder goes at once, because a None entry would refuse the import
    monkeypatch.setitem(sys.modules, 'ai.common.opencv', None)
    del sys.modules['ai.common.opencv']

    # 3. The package attribute likewise, then a fresh import over the doubles
    monkeypatch.setattr(ai.common, 'opencv', None, raising=False)
    return importlib.import_module('ai.common.opencv'), installed


def _contrib_ximgproc():
    """The ``cv2.ximgproc`` of a contrib build: niBlackThreshold is a function."""
    return types.SimpleNamespace(niBlackThreshold=lambda *args, **kwargs: None)


def test_a_contrib_build_imports_after_the_one_install(monkeypatch):
    """A cv2 with niBlackThreshold is handed out, after the one install of the contrib wheel."""
    cv2 = _cv2_double(ximgproc=_contrib_ximgproc(), headless=True)
    shim, installed = _import_shim(monkeypatch, cv2)
    assert shim.cv2 is cv2
    assert [path.rsplit('/', 1)[-1] for path in installed] == ['requirements.txt']


def test_the_one_install_names_only_the_contrib_wheel():
    """The shim's requirements file installs opencv-contrib-python and no other opencv wheel."""
    # The file beside the shim is the only place an opencv wheel is asked for by the engine itself
    path = os.path.join(list(ai.common.__path__)[0], 'opencv', 'requirements.txt')
    with open(path, encoding='utf-8') as f:
        named = [line.split('#', 1)[0].strip() for line in f]
    assert [line.split('==')[0] for line in named if line] == ['opencv-contrib-python']


def test_a_plain_build_is_refused_with_its_name_and_the_repair(monkeypatch):
    """A plain headless build owning cv2 fails the import, naming itself, the need and the reinstall command."""
    # The plain headless wheel's files won: no ximgproc at all
    with pytest.raises(ImportError) as refused:
        _import_shim(monkeypatch, _cv2_double(contrib=False, headless=True))
    message = str(refused.value)

    # The message names the build, what OCR needs from it, and the command that repairs it
    assert 'is opencv-python-headless 4.13.0.92' in message
    assert 'cv2.ximgproc.niBlackThreshold' in message and 'img2table' in message
    assert '"/engine/lib/depends.py" install --reinstall-package opencv-contrib-python' in message
    assert '"opencv-contrib-python==' in message and 'Stop every engine' in message


@pytest.mark.parametrize('present', [False, True], ids=['absent at the start', 'present at the start'])
def test_teardown_leaves_the_shim_cache_entry_as_the_test_found_it(monkeypatch, present):
    """After a test imports the shim over its doubles, sys.modules holds what it held before: the old shim, or none."""
    # 1. This test's own record of the real entry and attribute, so whatever happens here is undone
    monkeypatch.setitem(sys.modules, 'ai.common.opencv', None)
    del sys.modules['ai.common.opencv']
    monkeypatch.setattr(ai.common, 'opencv', None, raising=False)

    # 2. The state a test meets: an earlier shim cached, or none
    earlier = types.ModuleType('ai.common.opencv')
    if present:
        sys.modules['ai.common.opencv'] = earlier

    # 3. One test's import of the shim over a cv2 double, then its teardown
    cv2 = _cv2_double(ximgproc=_contrib_ximgproc())
    with pytest.MonkeyPatch.context() as inner:
        shim, _ = _import_shim(inner, cv2)
        assert shim.cv2 is cv2

    # 4. The double's shim is gone, and the entry is the one found: the earlier shim, or none at all
    #    (the checks are reduced to booleans so a failure does not print the whole module cache)
    absent = object()
    found = sys.modules.get('ai.common.opencv', absent)
    assert found is (earlier if present else absent), 'the shim imported over the cv2 double is still cached'
    double_left = sys.modules.get('cv2') is cv2
    assert not double_left, 'the cv2 double is still cached'


def test_an_empty_ximgproc_left_by_the_contrib_stubs_is_refused(monkeypatch):
    """A plain build over a contrib one keeps the stub folder, which cv2 imports as an empty ximgproc."""
    # cv2's loader imported the leftover cv2/ximgproc folder: the name exists, the function does not
    empty = types.ModuleType('cv2.ximgproc')
    with pytest.raises(ImportError, match='is opencv-python 4.13.0.92, which has no cv2.ximgproc.niBlackThreshold'):
        _import_shim(monkeypatch, _cv2_double(ximgproc=empty, contrib=False, headless=False))
