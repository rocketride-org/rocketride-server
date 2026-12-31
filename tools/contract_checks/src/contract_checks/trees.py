"""
Configuration of every Python tree the contract-check framework scans.

Adding a new tree = appending one `Tree` entry to `SCANNED_TREES`. Nothing else
in the framework needs touching.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path


# Repo root (= the rocketride-server checkout root). This file lives at
# tools/contract_checks/src/contract_checks/trees.py, so root is four
# parents up: contract_checks -> src -> contract_checks -> tools -> ROOT.
REPO_ROOT = Path(__file__).resolve().parents[4]


@dataclass(frozen=True)
class FromPyproject:
    """
    A requirements file the run writes from what a ``pyproject.toml`` declares.

    Attributes:
        pyproject: The ``pyproject.toml`` read.
        extras:    The extras taken after its ``dependencies``.
        target:    Where the file is written. The same path in the run and in the
                   processes it starts, as ``--own-folder`` needs.
    """

    pyproject: Path
    extras: tuple[str, ...]
    target: Path

    def write(self) -> Path:
        """
        Write the file, unless it already holds these lines.

        Returns:
            ``target``.
        """
        project = tomllib.loads(self.pyproject.read_text(encoding='utf-8'))['project']
        lines = list(project.get('dependencies', []))
        for extra in self.extras:
            lines += project['optional-dependencies'][extra]
        header = '# Written by check-externals from pyproject.toml on every run; do not edit.'
        text = ''.join(f'{line}\n' for line in [header, *lines]).encode('utf-8')
        if not self.target.is_file() or self.target.read_bytes() != text:
            self.target.parent.mkdir(parents=True, exist_ok=True)
            # Replaced whole: another run of this checkout never reads half a file
            partial = self.target.with_name(f'{self.target.name}.{os.getpid()}.tmp')
            partial.write_bytes(text)
            os.replace(partial, self.target)
        return self.target


@dataclass(frozen=True)
class Tree:
    """
    A Python source tree to scan for third-party import contracts.

    Attributes:
        name:              Short id used in test ids and error messages
                           (e.g., ``nodes``, ``ai``, ``client-python``, ``rocketlib``).
        root:              Absolute path to the tree's source root.
        internal_packages: Top-level import names that belong to this repo
                           (filtered out before contract checking).
        requirements:      Files outside ``root`` that the tree's code needs and no
                           file under ``root`` names. The run installs them like the
                           others, and every component of the tree holds them.
        from_pyproject:    One more such file, written by the run from a
                           ``pyproject.toml``.

    Note: the CLI's install hook (``cli._install_all_requirements``) recursively
    walks every ``requirement*.txt`` under each tree's ``root`` — matching the
    engine's own glob — plus the tree's ``requirements`` and ``from_pyproject``, and feeds each to
    ``depends()`` (honouring ``# contract-check: skip-install`` / ``disable``
    markers). There is no per-tree requirements finder.
    """

    name: str
    root: Path
    internal_packages: frozenset[str]
    requirements: tuple[Path, ...] = ()
    from_pyproject: FromPyproject | None = None


# Single source of truth for which trees the framework scans.
SCANNED_TREES: list[Tree] = [
    Tree(
        name='nodes',
        root=REPO_ROOT / 'nodes' / 'src' / 'nodes',
        internal_packages=frozenset({'rocketlib', 'ai', 'nodes', 'engLib', 'depends'}),
    ),
    Tree(
        name='ai',
        root=REPO_ROOT / 'packages' / 'ai' / 'src' / 'ai',
        internal_packages=frozenset({'ai', 'rocketlib', 'engLib', 'depends'}),
    ),
    Tree(
        name='client-python',
        root=REPO_ROOT / 'packages' / 'client-python' / 'src' / 'rocketride',
        internal_packages=frozenset({'rocketride'}),
        # No file under root names what the client needs at run time: pathspec, and the
        # OTLP/HTTP exporter of the [otel] extra that otelbridge imports. The run writes
        # pyproject's dependencies and that extra alone, so no test-only package can block them.
        from_pyproject=FromPyproject(
            pyproject=REPO_ROOT / 'packages' / 'client-python' / 'pyproject.toml',
            extras=('otel',),
            target=REPO_ROOT / 'build' / 'contract_checks' / 'requirements-client-python.txt',
        ),
    ),
    Tree(
        name='rocketlib',
        root=REPO_ROOT / 'packages' / 'rocketlib' / 'lib',
        internal_packages=frozenset({'rocketlib', 'engLib', 'depends', 'util', 'msauth', 'dbgconn'}),
    ),
]
