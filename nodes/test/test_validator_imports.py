# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Every node's validator runs with none of the node's requirements installed (R452).

The engine imports ``IValidator.py`` alone, in CONFIG mode, where a node's third-party
requirements are **not** installed. Every validator is written for that -- ``tool_github``'s says
so outright: "The readers import the node's HTTP and JWT clients, which CONFIG mode does not
install, so they are imported inside the check and a missing requirement skips it with a note
instead of failing the save."

A static rule cannot see whether that holds. It can see an import at the top of the file; it
cannot see one reached through a helper the validator imports inside its own check, and it cannot
see one reached only on some branch. So this runs each validator with the requirements really
absent and asks whether anything raises ``ImportError`` out of it.

**The blocker is an allow-list, and that is the point.** Reading each node's
``requirements.txt`` and blocking those names needs a distribution-to-module mapping that does not
exist in general -- ``google-re2`` imports as ``re2``, ``PyJWT`` as ``jwt`` -- and wherever the
mapping were wrong the blocker would block nothing, leaving a check that passes because it stopped
checking. CONFIG mode is better described the other way round: only the engine's own packages are
there. So the standard library, the engine's own packages and whatever is already imported are
allowed, and every other top-level name is refused.

What this proves: a validator module imports, and a shape-only validation runs, with no node
requirement present. What it does NOT prove: that the credential readers behind
``syntaxOnly=False`` are safe, since reaching those needs a plausible stored config per node. The
report below says, per node, how far it got, so the count cannot be mistaken for more than it is.
"""

import builtins
import importlib.util
import sys
import types
from pathlib import Path

import pytest

NODES_ROOT = Path(__file__).resolve().parents[1] / 'src' / 'nodes'

#: Roots that are the ENGINE's own, not a node's requirements: present in CONFIG mode, so an
#: import of one must not be refused here.
_PACKAGE_ROOTS = frozenset({'ai', 'nodes', 'engLib'})


def _engine_lib_roots():
    """The top-level modules the engine itself ships, read from the engine rather than listed here.

    The first version of this named five roots by hand and was wrong on its first run: validators
    import ``hosting`` (the engine's own ``lib/hosting.py``), which was not among them, so three
    nodes were reported as needing a requirement that CONFIG mode lacks when they need nothing of
    the kind. A hand-written list of someone else's directory is wrong the moment that directory
    changes, and the failure it produces accuses the wrong code -- so the list is derived.

    Read from beside the interpreter, as ``nodes/test/conftest.py`` derives its own paths, and
    falls back to the source tree so the file is still meaningful when run another way.
    """
    roots = set(_PACKAGE_ROOTS)
    candidates = [
        Path(sys.executable).resolve().parent / 'lib',
        NODES_ROOT.parents[1] / 'packages' / 'server' / 'engine-lib' / 'rocketlib-python' / 'lib',
    ]
    for lib in candidates:
        if not lib.is_dir():
            continue
        # The engine's own modules (hosting, depends, rocketlib, ...) and the libraries it SHIPS
        # in its interpreter. Both are present in CONFIG mode: json5 is bundled there, and eight
        # validators read a services file through it. What CONFIG mode lacks is a NODE's own
        # requirements, installed per node for a run, and that is all this test is about.
        for directory in (lib, lib / 'site-packages'):
            if not directory.is_dir():
                continue
            for entry in directory.iterdir():
                if entry.name.startswith('__') or entry.suffix in ('.dist-info', '.pth', '.chm', '.md', '.txt'):
                    continue
                if entry.is_dir():
                    roots.add(entry.name)
                else:
                    # foo.py, and an extension module such as _cffi_backend.cp312-win_amd64.pyd
                    roots.add(entry.name.split('.')[0])
        break
    return frozenset(roots)


#: The node packages, and the engine's own, which CONFIG mode does have.
_ENGINE_ROOTS = _engine_lib_roots()


def _validator_dirs():
    """Every node package that has a validator, by name."""
    return sorted(p for p in NODES_ROOT.iterdir() if p.is_dir() and (p / 'IValidator.py').is_file())


class _MissingRequirement(ImportError):
    """What a refused import raises: an ImportError, because that is what a validator must survive."""


def _install_blocker(monkeypatch, allowed_extra=()):
    """Refuse every absolute import that CONFIG mode would not have, and say which were refused.

    Returns the list the refusals are recorded in. A validator is allowed to TRY an import and
    handle the failure -- that is the documented behaviour -- so a refusal is not itself a defect;
    the defect is an ImportError escaping the validator.
    """
    refused: list = []
    real_import = builtins.__import__
    # Everything already imported stays importable: the harness's own modules, pytest's, and
    # anything a previous test left behind. Only names that would have to come off disk are new.
    already = frozenset(name.split('.')[0] for name in list(sys.modules))
    allowed = already | _ENGINE_ROOTS | frozenset(sys.stdlib_module_names) | frozenset(allowed_extra)

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        # level > 0 is a relative import inside the node's own package, which is present
        if level == 0:
            root = name.split('.')[0]
            if root and root not in allowed:
                refused.append(name)
                raise _MissingRequirement(f"No module named '{root}' (refused: CONFIG mode has no requirements)")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, '__import__', guarded_import)
    return refused


@pytest.mark.parametrize('node', _validator_dirs(), ids=lambda p: p.name)
def test_a_validator_survives_its_requirements_being_absent(node, monkeypatch):
    """Importing the validator and validating the shape raises no ImportError."""
    refused = _install_blocker(monkeypatch)
    warned: list = []

    # Loaded under its REAL dotted name, and put in sys.modules before it executes.
    #
    # A synthetic name (`_tool_redis_validator_under_blocker`) has no package, so a validator's own
    # `from .redis_client import ...` raised "attempted relative import with no known parent
    # package" -- and this test reported that as the node needing a requirement, which is a false
    # accusation of working code. It is the same defect that stops three tool_github files
    # collecting on the tip, where _stubs.py loads a package module by path.
    #
    # The real name resolves the sibling through the actual `nodes.<node>` package. monkeypatch's
    # setitem restores sys.modules afterwards, which the suite's sys.modules guard requires, and
    # loading from the file rather than importing the name keeps the module FRESH: an import of
    # `nodes.<node>.IValidator` that a previous test had already cached would run no imports at
    # all, and the blocker would have nothing to refuse -- a test that passes by doing nothing.
    spec = importlib.util.spec_from_file_location(f'nodes.{node.name}.IValidator', node / 'IValidator.py')
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    try:
        spec.loader.exec_module(module)
    except ImportError as e:
        pytest.fail(
            f'{node.name}: importing IValidator.py needs a requirement that CONFIG mode does not '
            f'install ({e}). Imports refused so far: {refused}'
        )

    # The validator's own note, when it chooses to skip a check, is a pass -- not a failure
    if hasattr(module, 'warning'):
        monkeypatch.setattr(module, 'warning', warned.append)

    # Some IValidator.py files hold only a shared BASE for a family of nodes --
    # tool_microsoft_365 defines MicrosoftToolValidatorBase and no IValidator, and the sibling
    # nodes that inherit it bring their own. Importing such a file is still exactly what this test
    # is about, and it has already been proved above; there is simply nothing to instantiate. It is
    # read from the module rather than listed here, so a family gained or renamed later needs no
    # edit, and asserting the file holds ONE or the OTHER keeps a file that exports neither (a
    # typo'd class name) from passing quietly.
    concrete = getattr(module, 'IValidator', None)
    if concrete is None:
        bases = [
            value
            for name, value in vars(module).items()
            if isinstance(value, type) and name.endswith('ValidatorBase') and name != 'IValidatorBase'
        ]
        assert bases, (
            f'{node.name}: IValidator.py defines neither an IValidator nor a shared '
            f'*ValidatorBase, so nothing in it can serve as the node validator'
        )
        return

    validator = concrete()
    validator.glb = types.SimpleNamespace(logicalType=node.name, connConfig={})

    try:
        validator.validateConfig(syntaxOnly=True)
    except ImportError as e:
        pytest.fail(
            f'{node.name}: validateConfig(syntaxOnly=True) reached a requirement that CONFIG mode '
            f'does not install ({e}). Imports refused: {refused}'
        )
    except Exception:  # noqa: BLE001 - any other complaint is about the config, which is empty here
        # A ConfigError (or a reader's own ValueError) on an empty config is the expected answer and
        # says nothing about imports. What this test is about is the ImportError above.
        pass
