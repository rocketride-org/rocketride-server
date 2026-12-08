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

#: The node packages, and the engine's own, which CONFIG mode does have.
_ENGINE_ROOTS = frozenset({'rocketlib', 'ai', 'nodes', 'engLib', 'depends'})

NODES_ROOT = Path(__file__).resolve().parents[1] / 'src' / 'nodes'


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

    spec = importlib.util.spec_from_file_location(f'_{node.name}_validator_under_blocker', node / 'IValidator.py')
    module = importlib.util.module_from_spec(spec)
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

    validator = module.IValidator()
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
