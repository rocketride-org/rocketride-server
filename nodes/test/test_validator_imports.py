# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Every node's validator runs with none of the node's requirements installed.

The engine imports ``IValidator.py`` alone, in CONFIG mode, where a node's third-party
requirements are **not** installed. Every validator is written for that -- ``tool_github``'s says
so outright: "The readers import the node's HTTP and JWT clients, which CONFIG mode does not
install, so they are imported inside the check and a missing requirement skips it with a note
instead of failing the save."

A static rule cannot see whether that holds. It can see an import at the top of the file; it
cannot see one reached through a helper the validator imports inside its own check, and it cannot
see one reached only on some branch. So this runs each validator with the requirements really
absent and asks whether anything raises ``ImportError`` out of it.

**The blocker refuses what the nodes themselves declare, and that order matters.** An allow-list
of "whatever is on the engine's disk" cannot work, and the first version of this file learned it
the hard way: a node's requirements are pip-installed into the engine's OWN site-packages
(``depends._get_site_packages()`` returns ``<engine>/lib/site-packages`` on Windows), so on any
engine that has ever run a node, ``requests``, ``redis`` and the rest are sitting in the very
folder the allow-list was read from. The blocker then refused nothing and all forty cases passed
whatever the validators imported -- a check that passes because it stopped checking, which is
worse than no check. The same went for allowing everything already in ``sys.modules``: in a
whole-suite run that is most of the world.

So the question is asked the other way round. A node's ``requirements.txt`` is the node saying
"CONFIG mode does not have this", and that declaration is the one authority on the matter, whoever
has installed what. Every name declared by any node is refused, and the refusal wins over both the
engine's folder and ``sys.modules``.

The distribution-to-module mapping that makes this awkward (``opensearch-py`` imports as
``opensearchpy``, ``python-docx`` as ``docx``) is read from each distribution's installed
``top_level.txt`` rather than guessed. Where a distribution is NOT installed the mapping is
unavailable -- and there it does not matter, because the module is not there either and the import
fails on its own, which this test already reports. A missed mapping therefore cannot hide an
installed requirement, which was the real objection to doing it this way.

``test_the_blocker_refuses_a_requirement_a_node_declares`` is the canary. If the blocker ever goes
toothless again, that case fails and the forty beside it stop meaning anything in the same breath.

The engine's OWN runtime requirements are subtracted from that list, and the subtraction matters:
``packages/ai/src/ai/requirements.txt`` declares ``requests``, so the engine ships it and CONFIG
mode has it even though several nodes name it too. The files subtracted are the ones
``packages/server/scripts/tasks.js`` installs with the server, the engine's baseline
``packages/server/engine-lib/rocketlib-python/requirements.txt`` among them. Refusing too much
accuses working code as surely as refusing too little passes broken code.

Platforms: nothing here depends on where a requirement is installed, which is the point of asking
the declarations instead. The installed metadata is read only to map a distribution to its import
roots, and it is looked for under both layouts -- ``lib/site-packages`` on Windows,
``lib/python3.X/site-packages`` elsewhere -- plus whatever is on this interpreter's path.

What the blocker does NOT see, each loud rather than silent if it ever matters:

* a module fetched with ``importlib.import_module`` or ``__import__`` directly, since only the
  ``import`` statement's hook is replaced;
* a requirement imported at the top of a module a validator reaches only through
  ``importlib`` at call time.


What this proves: a validator module imports, and a shape-only validation runs, with no node
requirement present. What it does NOT prove: that the credential readers behind
``syntaxOnly=False`` are safe, since reaching those needs a plausible stored config per node. The
report below says, per node, how far it got, so the count cannot be mistaken for more than it is.
"""

import builtins
import importlib.util
import re
import sys
import types
from pathlib import Path

import pytest

NODES_ROOT = Path(__file__).resolve().parents[1] / 'src' / 'nodes'


def _site_packages_dirs():
    """Wherever a distribution's installed metadata may be found, on either platform.

    ``depends._get_site_packages()`` is ``<engine>/lib/site-packages`` on Windows and
    ``<engine>/lib/python3.X/site-packages`` elsewhere; both are read, plus whatever this
    interpreter already has on its path, so the mapping below works wherever the suite runs.
    """
    found = []
    lib = Path(sys.executable).resolve().parent / 'lib'
    found.append(lib / 'site-packages')
    found.extend(sorted(lib.glob('python3.*/site-packages')))
    found.extend(Path(p) for p in sys.path if p.endswith('site-packages'))
    return [d for d in found if d.is_dir()]


def _roots_of_distribution(name):
    """The import roots a distribution provides, read from its installed metadata.

    ``opensearch-py`` imports as ``opensearchpy`` and ``python-docx`` as ``docx``: the mapping is
    real, it is not derivable from the name, and guessing it wrong is how a blocker goes silent.
    It is read from the distribution's own ``top_level.txt``.

    Where the distribution is NOT installed there is nothing to read -- and nothing to refuse
    either, because the module is absent too and the import fails on its own, which this test
    reports anyway. So the fallback is only the spellings of the name itself, and a mapping missed
    here cannot hide an installed requirement.
    """
    normalized = name.lower().replace('-', '_')
    roots = {normalized, name.lower().replace('-', '')}
    for directory in _site_packages_dirs():
        for info in directory.glob('*.dist-info'):
            if info.name.lower().split('-')[0].replace('-', '_') != normalized:
                continue
            top = info / 'top_level.txt'
            if top.is_file():
                roots.update(line.strip() for line in top.read_text(encoding='utf-8').splitlines() if line.strip())
    return roots


#: The repository root. NODES_ROOT is ``<repo>/nodes/src/nodes``, so the root is three up.
_REPO_ROOT = NODES_ROOT.parents[2]

#: The requirement files that install WITH THE SERVER, so CONFIG mode has them. Named by
#: ``packages/server/scripts/tasks.js``, which is what actually installs them -- including the
#: engine's Python baseline, which ships at the engine root and belongs to no node.
_ENGINE_REQUIREMENT_FILES = (
    Path('packages') / 'server' / 'build-requirements.txt',
    Path('packages') / 'server' / 'engine-lib' / 'rocketlib-python' / 'requirements.txt',
    Path('packages') / 'ai' / 'src' / 'ai' / 'requirements.txt',
    Path('packages') / 'ai' / 'src' / 'ai' / 'web' / 'requirements.txt',
)


def _roots_declared_in(requirements):
    """The import roots a requirements file declares, by reading each distribution's metadata."""
    roots = set()
    if not requirements.is_file():
        return roots
    for line in requirements.read_text(encoding='utf-8').splitlines():
        line = line.split('#', 1)[0].strip()
        if not line or line.startswith('-'):
            continue
        # `redis>=7.1,<8`, `opensearch-py==3.2.0`, `numpy`, `pkg[extra]>=1`
        name = re.split(r'[\[<>=!~;\s]', line, maxsplit=1)[0].strip()
        if name:
            roots |= _roots_of_distribution(name)
    return roots


def _node_requirement_roots():
    """What a node declares for a RUN and the server does not install for a config.

    A ``requirements.txt`` beside a node is that node saying "this is installed for a run, not for
    a config", and that declaration is the one authority on what CONFIG mode lacks -- whoever has
    pip-installed what into the engine's folder since.

    The engine's OWN runtime requirements are then subtracted, and that subtraction is not a
    detail: ``packages/ai/src/ai/requirements.txt`` declares ``requests``, so the engine ships it
    and CONFIG mode has it, even though several nodes also name it. Without the subtraction this
    test refused ``requests`` and reported ``scraper_beautifulsoup`` -- which reaches it through a
    sibling -- as needing something absent, when it is there. Refusing too much accuses working
    code just as surely as refusing too little passes broken code.
    """
    declared = set()
    for requirements in sorted(NODES_ROOT.glob('*/requirements.txt')):
        declared |= _roots_declared_in(requirements)
    shipped = set()
    for relative in _ENGINE_REQUIREMENT_FILES:
        shipped |= _roots_declared_in(_REPO_ROOT / relative)
    return frozenset(declared - shipped)


#: What the nodes declare and the server does not install: what CONFIG mode does not have. Refused
#: whatever is on disk and whatever is already imported -- that precedence is the point of it.
_REQUIREMENT_ROOTS = _node_requirement_roots()


def _validator_dirs():
    """Every node package that has a validator, at any depth.

    Scanning one level found 40 of the 52 and called it "every node". The 12 it missed are the
    nested ones -- ``landing_ai/extract``, ``tool_google_workspace/gmail``,
    ``tool_microsoft_365/outlook_mail`` and the rest -- which are registered node types in their
    own right. They are also why their parents looked like they held nothing to instantiate: the
    parent's ``IValidator.py`` is the family's shared BASE and the concrete validators are one
    level down, so the dozen that most needed this check were the dozen not getting it.
    """
    return sorted(p.parent for p in NODES_ROOT.rglob('IValidator.py') if p.is_file())


def _label(node):
    """How this node is named in a message: its path under the node root, nesting included."""
    return '/'.join(node.relative_to(NODES_ROOT).parts)


def _dotted_name(node):
    """The real dotted module name of a node's validator, nested or not.

    ``nodes.tool_microsoft_365.outlook_mail.IValidator``, not ``nodes.outlook_mail.IValidator``:
    the name is what a relative import inside the module resolves against, so a nested validator
    given its parent's name would look for its siblings in the wrong package.
    """
    parts = node.relative_to(NODES_ROOT).parts
    return '.'.join(('nodes', *parts, 'IValidator'))


class _MissingRequirement(ImportError):
    """What a refused import raises: an ImportError, because that is what a validator must survive."""


def _install_blocker(monkeypatch, extra_refused=()):
    """Refuse every import of a name a node declares as its requirement, and record which.

    Returns the list the refusals are recorded in. A validator is allowed to TRY an import and
    handle the failure -- that is the documented behaviour -- so a refusal is not itself a defect;
    the defect is an ImportError escaping the validator.

    Only ``builtins.__import__`` is replaced, which is what an ``import`` statement calls. A
    validator that fetches a module through ``importlib.import_module`` goes around this, and is
    named as a known limit in the module docstring rather than silently covered.
    """
    refused: list = []
    real_import = builtins.__import__
    blocked = _REQUIREMENT_ROOTS | frozenset(extra_refused)

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        # level > 0 is a relative import inside the node's own package, which is present
        if level == 0:
            root = name.split('.')[0]
            if root in blocked:
                refused.append(name)
                raise _MissingRequirement(f"No module named '{root}' (refused: CONFIG mode has no requirements)")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, '__import__', guarded_import)
    return refused


def _exec_validator(path, dotted, monkeypatch):
    """Execute one ``IValidator.py`` under the blocker, passing on whatever it raises.

    Loaded under its REAL dotted name, and put in ``sys.modules`` before it executes. A synthetic
    name (``_tool_redis_validator_under_blocker``) has no package, so a validator's own
    ``from .redis_client import ...`` raised "attempted relative import with no known parent
    package" -- which this test then reported as the node needing a requirement, a false accusation
    of working code. It is the same defect that stopped three ``tool_github`` files collecting
    until the loader fix, where ``_stubs.py`` loaded a package module by path.

    Loading from the FILE rather than importing the name keeps the module fresh: an import of
    ``nodes.<node>.IValidator`` that an earlier test had already cached would run no imports at
    all, and the blocker would have nothing to refuse -- a case that passes by doing nothing.

    Every module the execution ADDED is then removed. monkeypatch restores the one name it was
    given, but a validator's relative imports pull in siblings, and one of those left behind with a
    ``None`` fallback -- bound while its requirement was refused -- would be handed to every later
    test in the session as though the library were missing there too.
    """
    spec = importlib.util.spec_from_file_location(dotted, path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    before = frozenset(sys.modules)
    try:
        spec.loader.exec_module(module)
    finally:
        for name in frozenset(sys.modules) - before:
            del sys.modules[name]
    return module


def test_the_blocker_refuses_a_requirement_a_node_declares(tmp_path, monkeypatch):
    """The canary. Without it, the forty cases below can all pass while refusing nothing.

    That is not hypothetical: the first version of this file built an allow-list from the engine's
    site-packages, which is the directory a node's requirements are pip-installed INTO. On this
    machine every requirement was therefore allowed, the blocker refused nothing, and forty cases
    reported success without testing anything. A blocker that has gone toothless looks exactly
    like a suite that passes, so one case asks it directly.

    The requirement is taken from what the nodes declare rather than named here, so this cannot
    drift from the list it is checking.
    """
    assert _REQUIREMENT_ROOTS, 'no node requirements were read, so the blocker would refuse nothing'

    # A real declared root, and a validator that imports it the way a careless one would
    root = sorted(_REQUIREMENT_ROOTS)[0]
    canary = tmp_path / 'canary'
    canary.mkdir()
    (canary / 'IValidator.py').write_text(f'import {root}\n', encoding='utf-8')

    _install_blocker(monkeypatch)
    with pytest.raises(_MissingRequirement):
        _exec_validator(canary / 'IValidator.py', 'canary_validator', monkeypatch)


@pytest.mark.parametrize('node', _validator_dirs(), ids=lambda p: '/'.join(p.relative_to(NODES_ROOT).parts))
def test_a_validator_survives_its_requirements_being_absent(node, monkeypatch):
    """Importing the validator and validating the shape raises no ImportError."""
    refused = _install_blocker(monkeypatch)
    warned: list = []

    try:
        module = _exec_validator(node / 'IValidator.py', _dotted_name(node), monkeypatch)
    except ImportError as e:
        pytest.fail(
            f'{_label(node)}: importing IValidator.py needs a requirement that CONFIG mode does not '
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
            f'{_label(node)}: IValidator.py defines neither an IValidator nor a shared '
            f'*ValidatorBase, so nothing in it can serve as the node validator'
        )
        return

    validator = concrete()
    validator.glb = types.SimpleNamespace(logicalType='.'.join(node.relative_to(NODES_ROOT).parts), connConfig={})

    try:
        validator.validateConfig(syntaxOnly=True)
    except ImportError as e:
        pytest.fail(
            f'{_label(node)}: validateConfig(syntaxOnly=True) reached a requirement that CONFIG mode '
            f'does not install ({e}). Imports refused: {refused}'
        )
    except Exception:  # noqa: BLE001 - any other complaint is about the config, which is empty here
        # A ConfigError (or a reader's own ValueError) on an empty config is the expected answer and
        # says nothing about imports. What this test is about is the ImportError above.
        pass
