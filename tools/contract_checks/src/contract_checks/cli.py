"""
Command-line runner for the check-externals framework.

This is the implementation of ``builder check-externals:run``. It walks the
configured trees, extracts each component's contract, and runs the verifier
functions against the engine's installed package versions.

Invoked via the wrapper at ``tools/contract_checks/cli.py``:

    engine tools/contract_checks/cli.py [--tree=NAME] [--package=NAME]
                                        [--pattern=SUBSTR] [--no-install]

Exit code: 0 if there are no failures (skipped checks don't count as failures),
1 otherwise. Skipped status (yellow) is used when a third-party package isn't
installed in the engine env — the framework's job is to flag interface drift,
not absence.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

from contract_checks import matplotlib_guard
from contract_checks.engine_env import (
    DoesNotResolve,
    depends,
    ensure_constraints,
    installed_version,
    requirements_file_disabled,
    requirements_file_skipped,
    use_constraints_of,
    version_matches,
)
from contract_checks.extractor import (
    ComponentContract,
    extract_component,
    iter_components,
)
from contract_checks.runner import (
    verify_any_of,
    verify_constraint_match,
    verify_heavy_class,
    verify_import,
)
from contract_checks.trees import SCANNED_TREES, Tree


# --------------------------------------------------------------------------- #
# Per-package check dispatch
# --------------------------------------------------------------------------- #


def _check_applies(applies_when: Optional[str], package: str) -> tuple[bool, str]:
    """
    Decide whether an entry's ``applies_when`` matches the installed version.

    Args:
        applies_when: PEP 440 specifier from the entry (``None`` = no
                      constraint, always applies).
        package:      Top-level package name whose installed version to
                      compare against the spec.

    Returns:
        ``(True, '')`` when the check should run (no constraint, or spec
        matches the installed version). ``(False, reason)`` when the check
        should be skipped — reason is a human-readable string the dispatch
        loop puts in the ``[SKIP]`` row.
    """
    if not applies_when:
        return True, ''
    installed = installed_version(package)
    if installed is None:
        return False, f'applies_when={applies_when!r}, package not installed'
    try:
        if version_matches(applies_when, installed):
            return True, ''
        return False, f'applies_when={applies_when!r}, installed={installed}'
    except Exception as e:
        return False, f'malformed applies_when={applies_when!r}: {e}'


def _checks_for_package(contract: ComponentContract, package: str):
    """
    Yield one ``(status, where, message)`` triple per check touching ``package``.

    Each entry's ``applies_when`` is consulted first; entries that don't
    apply to the installed version yield ``('skip', where, reason)`` without
    running the underlying verifier.

    Args:
        contract: The component's resolved contract (AST + manifest overlay).
        package:  Top-level package name (e.g., ``"twelvelabs"``).

    Yields:
        Tuples of ``(status, where, message)`` where ``status`` is one of
        ``'ok'``, ``'skip'``, ``'fail'``; ``where`` names the symbol or
        chain that was checked; ``message`` is a short explanation for the
        output row.
    """

    def _top(name: str) -> str:
        """Return the top-level package name from a dotted module/qualname."""
        return name.split('.', 1)[0]

    def _emit_result(r) -> tuple[str, str, str]:
        """Map a :class:`CheckResult` to a ``(status, where, message)`` triple."""
        return ('ok' if r.ok else 'fail', r.where, r.message)

    for req in contract.imports:
        if _top(req.module) != package:
            continue
        applies, reason = _check_applies(req.applies_when, package)
        if not applies:
            yield ('skip', req.module, reason)
            continue
        yield _emit_result(verify_import(req))

    for group in contract.any_of_imports:
        if not any(_top(alt.module) == package for alt in group.alternatives):
            continue
        applies, reason = _check_applies(group.applies_when, package)
        if not applies:
            where = ' | '.join(alt.module for alt in group.alternatives)
            yield ('skip', where, reason)
            continue
        yield _emit_result(verify_any_of(group))

    for hc in contract.heavy_classes:
        if _top(hc.qualname) != package:
            continue
        applies, reason = _check_applies(hc.applies_when, package)
        if not applies:
            yield ('skip', hc.qualname, reason)
            continue
        result = verify_heavy_class(hc)
        if not result.ok and hc.source:
            # Auto-extracted heavy_class (hc.source is set by the extractor).
            # The AST guessed at a (construct, chain) pair; if construction
            # fails, that's a guess that didn't pan out — not a real upstream
            # drift signal. Demote to SKIP so it doesn't block CI. A
            # maintainer who wants to enforce this chain should declare the
            # HeavyClass in a manifest (where it would stay a hard FAIL).
            yield (
                'skip',
                result.where,
                f'auto-extracted heavy_class could not be verified ({result.message})',
            )
            continue
        yield _emit_result(result)

    yield _emit_result(verify_constraint_match(package))


# --------------------------------------------------------------------------- #
# Requirements-file filter
# --------------------------------------------------------------------------- #


# PEP 508 line-shape: pull the distribution name from the start of a
# non-comment requirement line. Strips version specifiers, environment
# markers, and extras. Insensitive to leading whitespace.
_REQUIREMENT_LINE = re.compile(r'^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)')


def _normalize_distribution_name(name: str) -> str:
    """
    Apply PEP 503 normalization to a distribution name.

    Args:
        name: Raw distribution name (e.g., ``"PyYAML"``, ``"langchain_core"``).

    Returns:
        Lowercase form with runs of ``-``, ``_``, ``.`` collapsed to a
        single ``-`` (e.g., ``"pyyaml"``, ``"langchain-core"``).
    """
    return re.sub(r'[-_.]+', '-', name).lower()


def parse_requirements_distributions(req_file: Path) -> set[str]:
    """
    Read a ``requirements.txt`` and return the set of distribution names.

    Recognises the common subset of PEP 508 / pip requirements grammar:
    blank lines and ``#`` comments are skipped; lines beginning with ``-``
    (``-r other.txt``, ``-e .``, ``--extra-index-url ...``) are skipped;
    everything else has its leading distribution name extracted via
    :data:`_REQUIREMENT_LINE`, then normalised via
    :func:`_normalize_distribution_name`.

    Args:
        req_file: Path to a requirements.txt file.

    Returns:
        Set of PEP 503-normalized distribution names found in the file.

    Raises:
        FileNotFoundError: When ``req_file`` doesn't exist.
    """
    distributions: set[str] = set()
    for raw in req_file.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or line.startswith('-'):
            continue
        match = _REQUIREMENT_LINE.match(line)
        if match:
            distributions.add(_normalize_distribution_name(match.group(1)))
    return distributions


def resolve_distributions_to_modules(distributions: set[str]) -> set[str]:
    """
    Map a set of pip distribution names to their top-level Python module names.

    Some packages have a different module name than their pip name
    (``Pillow`` → ``PIL``, ``PyYAML`` → ``yaml``, ``langchain-core`` →
    ``langchain_core``). ``importlib.metadata.packages_distributions``
    knows the true mapping for any installed distribution; fall back to a
    name-mangle heuristic (lowercase, ``-`` → ``_``) when a distribution
    isn't installed in the engine env.

    Args:
        distributions: PEP 503-normalized distribution names.

    Returns:
        Set of top-level Python module names. May contain more than one
        entry per distribution when the distribution provides multiple
        top-level modules.
    """
    # Build the inverted lookup: normalized-dist-name -> [module names].
    dist_to_modules: dict[str, list[str]] = {}
    for module_name, dists in importlib.metadata.packages_distributions().items():
        for dist in dists:
            dist_to_modules.setdefault(_normalize_distribution_name(dist), []).append(module_name)

    modules: set[str] = set()
    for dist in distributions:
        if dist in dist_to_modules:
            modules.update(dist_to_modules[dist])
        else:
            # Distribution not installed — guess the module name from the
            # pip name. Works for the common case (langchain-core →
            # langchain_core) but misses outliers (Pillow → PIL).
            modules.add(dist.replace('-', '_'))
    return modules


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #


#: Names the file that also gets every ``[FAIL]`` and ``[install-failed]`` row, one per line. CI makes its
#: warnings from it: the builder puts a prefix before each line of the output, and can cut one in two. A
#: process of its own inherits the variable and adds its rows to the same file.
ROWS_FILE_ENV = 'CHECK_EXTERNALS_ROWS_FILE'


@functools.lru_cache(maxsize=None)
def _note_unwritable_rows_file(rows_file: str, error: str) -> None:
    """Say on stderr that the rows file cannot be written; the cache keeps it to one note per file and error."""
    print(f'check-externals: cannot write {rows_file}, CI will not list every failed row: {error}', file=sys.stderr)


def _print_failure(row: str, file=None) -> None:
    """
    Print one ``[FAIL]`` or ``[install-failed]`` row, and add it to the rows file when CI names one.

    The row holds names and error texts of third parties, so its line breaks are
    escaped: one row is one line, and no part of it can start a line of its own.
    A rows file that cannot be written is noted once on stderr: the report must
    not change the result of the run.

    Args:
        row:  The row, tag included.
        file: The stream to print to; stdout when not given.
    """
    row = '\\n'.join(row.splitlines())
    print(row, file=file)
    rows_file = os.environ.get(ROWS_FILE_ENV)
    if rows_file:
        # A file name can hold bytes that are not UTF-8: the row is written all the same
        try:
            with open(rows_file, 'a', encoding='utf-8', errors='backslashreplace', newline='\n') as rows:
                rows.write(f'{row}\n')
        except OSError as e:
            _note_unwritable_rows_file(rows_file, f'{type(e).__name__}: {e}')


def _emit(triple_id: str, where: str, status: str, message: str, verbose: bool) -> None:
    """
    Print one result row, respecting verbosity.

    Non-verbose mode prints only ``FAIL`` rows. Verbose mode prints
    ``OK``, ``SKIP``, and ``FAIL`` — full transparency for debugging.

    Args:
        triple_id: ``<tree>/<component>/<package>`` identifier.
        where:     Dotted name of the symbol or class the check targeted.
        status:    One of ``'ok'``, ``'skip'``, ``'fail'``.
        message:   Short human-readable explanation.
        verbose:   When ``False``, OK and SKIP rows are suppressed.
    """
    if status != 'fail' and not verbose:
        return
    tag = {'ok': 'OK  ', 'skip': 'SKIP', 'fail': 'FAIL'}[status]
    suffix = f': {where}' if where else ''
    row = f'[{tag}] {triple_id}{suffix}: {message}'
    if status == 'fail':
        _print_failure(row)
    else:
        print(row)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #


def _find_tree(name: str) -> Optional[Tree]:
    """Return the :class:`Tree` in :data:`SCANNED_TREES` whose name matches, or None."""
    for tree in SCANNED_TREES:
        if tree.name == name:
            return tree
    return None


def _build_parser() -> argparse.ArgumentParser:
    """Construct the argparse parser for the ``check-externals:run`` CLI."""
    parser = argparse.ArgumentParser(
        prog='check-externals',
        description='Verify 3rd-party Python module interfaces used by the engine.',
    )
    parser.add_argument(
        '--tree',
        action='append',
        help='Limit checks to these trees. Repeat for multiple: '
        '--tree=nodes --tree=ai. Valid names: nodes, ai, client-python, '
        'rocketlib.',
    )
    parser.add_argument(
        '--package',
        action='append',
        help='Limit checks to these third-party packages (top-level names). '
        'Repeat for multiple: --package=requests --package=img2table. '
        'OR semantics within the flag.',
    )
    parser.add_argument(
        '--pattern',
        '-k',
        action='append',
        help='Substring filter applied to each triple id '
        '"<tree>/<component>/<package>". Repeat for multiple patterns '
        'with OR semantics: --pattern=img --pattern=twelve.',
    )
    parser.add_argument(
        '--no-install',
        action='store_true',
        help='Skip per-component depends() install; rely on whatever is already in the engine env.',
    )
    parser.add_argument(
        '--fail-on-missing',
        action='store_true',
        help='Treat missing packages as failures instead of skips (off by default).',
    )
    parser.add_argument(
        '--requirements',
        metavar='FILE',
        action='append',
        help='Limit checks to packages listed in the given requirements.txt file. '
        'Pip distribution names are mapped to top-level Python module names '
        'via importlib.metadata.packages_distributions; repeat for multiple '
        'files (the resolved package sets are unioned). Combine with '
        '--tree, --package, and --pattern as needed.',
    )
    parser.add_argument(
        '--verbose',
        '-v',
        action='store_true',
        help='Print OK and SKIP rows in addition to FAIL. Default prints only '
        'FAIL rows; the summary line ("N passed, M skipped, K failed") '
        'always prints regardless.',
    )
    parser.add_argument(
        '--install-all',
        action='store_true',
        help='Ignore `# contract-check: skip-install` markers in requirements '
        'files and install everything. PR lanes respect markers (fast); '
        'nightly lanes use this flag for full coverage.',
    )
    parser.add_argument(
        '--own-folder',
        metavar='FILE',
        help='Check only the components FILE belongs to, after installing FILE as '
        'a process with no folder of its own does: into a folder of its own when '
        "FILE does not resolve under the engine's versions. A run starts one such "
        'process for each such file whose component holds a selected check; the '
        'other filters apply too. FILE must be a file the run would install: a '
        'requirement*.txt under a tree --tree selects, the file such a link points '
        'to, or a file such a tree names.',
    )
    # With --own-folder: the counts go to this JSON file, for the run that started the process
    parser.add_argument('--counts-file', metavar='FILE', help=argparse.SUPPRESS)
    # With --own-folder: the modules --requirements selected in that run, as a JSON list
    parser.add_argument('--modules-file', metavar='FILE', help=argparse.SUPPRESS)
    # With --own-folder: the components that run handed on with FILE, as a JSON object of
    # tree/component to {"packages": [the packages selected there], "contract": its digest}
    parser.add_argument('--components-file', metavar='FILE', help=argparse.SUPPRESS)
    # With --own-folder: the sha256 of the bytes of FILE the engine refused in that run
    parser.add_argument('--refused-digest', metavar='SHA256', help=argparse.SUPPRESS)
    return parser


# The wrapper the engine runs (tools/contract_checks/cli.py): a process of its own starts it again
_ENTRY_SCRIPT = Path(__file__).resolve().parents[2] / 'cli.py'


def _owns(component_dir: Path, places: list[Path]) -> bool:
    """
    Whether a component holds a requirements file, by the folders the file applies to.

    A file applies to the folder it was found in (where a link to another name
    stands, not where its target lies) and to every folder below it. A file a
    tree names applies to the tree's root. So a component holds the files in
    its folder, and those of a folder above it; a flat tree's root holds them all.
    """
    folder = component_dir.resolve()
    return any(place.is_relative_to(folder) or folder.is_relative_to(place) for place in places)


def _contract_digest(contract: ComponentContract) -> str:
    """What a component's contract checks, as a digest: the same digest, the same checks."""
    return hashlib.sha256(repr(contract).encode('utf-8')).hexdigest()


def _check_in_own_process(
    requirements_file: Path,
    argv: list[str],
    allowed_modules: Optional[set[str]] = None,
    components: Optional[dict[str, dict]] = None,
    refused_digest: Optional[str] = None,
) -> tuple[int, int, int]:
    """
    Check the components of one requirements file in an engine process of its own, with its own folder.

    The process gets this run's arguments, so the same filters apply. Its rows
    reach the same output; its counts come back through a file.

    Args:
        requirements_file: A file that does not resolve under the engine's versions.
        argv: This run's own arguments.
        allowed_modules: The modules this run's ``--requirements`` selected, if given. The
                         process takes them as they are: after this run's installs, the
                         same files could map to other modules.
        components:      The components (``tree/component``) this run handed on with the
                         file, each with the packages selected there and the digest of the
                         contract it selected them from (:func:`_contract_digest`). The
                         process checks those packages and no others, and refuses to start
                         when a component no longer holds the file or its contract changed.
        refused_digest:  The sha256 of the bytes of the file the engine refused in this run, if
                         given: the process installs the file only while it holds them.

    Returns:
        ``(passed, skipped, failed)``. A process that ends with a code other
        than 0 or 1 (killed, aborted, a bad argument), or without counts it
        wrote, is one failure, reported as a row; so is one that could not be
        started (its folder, its files or the process itself).
    """
    try:
        with tempfile.TemporaryDirectory(prefix='rr-check-externals-', ignore_cleanup_errors=True) as folder:
            counts_file = Path(folder) / 'counts.json'
            command = [
                sys.executable,
                str(_ENTRY_SCRIPT),
                *argv,
                '--own-folder',
                str(requirements_file),
                '--counts-file',
                str(counts_file),
            ]
            if allowed_modules is not None:
                modules_file = Path(folder) / 'modules.json'
                modules_file.write_text(json.dumps(sorted(allowed_modules)), encoding='utf-8')
                command += ['--modules-file', str(modules_file)]
            if components is not None:
                components_file = Path(folder) / 'components.json'
                components_file.write_text(json.dumps(components), encoding='utf-8')
                command += ['--components-file', str(components_file)]
            if refused_digest is not None:
                command += ['--refused-digest', refused_digest]
            # The rows printed so far come before the other process's
            sys.stdout.flush()
            sys.stderr.flush()
            code = subprocess.run(command, check=False).returncode
            if code in (0, 1):
                try:
                    counts = json.loads(counts_file.read_text(encoding='utf-8'))
                    return int(counts['passed']), int(counts['skipped']), int(counts['failed'])
                except (OSError, ValueError, KeyError, TypeError):
                    pass
        ending = f'ended with code {code}' + (' without counts' if code in (0, 1) else '')
    except OSError as e:
        # Nothing of the file was checked, and the run goes on to its other files
        ending = f'could not be started: {type(e).__name__}: {e}'
    _emit(str(requirements_file), '', 'fail', f'the process that checks it in its own folder {ending}', False)
    return 0, 0, 1


def _still_admitted(path: Path, admitted_bytes: bytes) -> bool:
    """Whether ``path`` still holds the bytes the run admitted it with; False when it is gone or unreadable."""
    try:
        return path.read_bytes() == admitted_bytes
    except OSError:
        return False


def _scanned_requirements(trees) -> dict[Path, list[Path]]:
    """
    Every requirements file the run installs, resolved, each once, in the order the run installs them.

    Each maps to the folders it applies to (see :func:`_owns`): each
    ``requirement*.txt`` under a tree's root, by the folder it was found in,
    and each file a tree names (``Tree.requirements``), by the tree's root.
    """
    found: dict[Path, list[Path]] = {}
    for tree in trees:
        if not tree.root.exists():
            continue
        for req in sorted(tree.root.rglob('requirement*.txt')):
            if req.is_file():
                found.setdefault(req.resolve(), []).append(req.parent.resolve())
        for req in tree.requirements:
            if req.is_file():
                found.setdefault(req.resolve(), []).append(tree.root.resolve())
    return found


def _install_all_requirements(
    trees,
    *,
    install_all: bool,
    verbose: bool,
    scan: Optional[dict[Path, list[Path]]] = None,
    admitted: Optional[set[Path]] = None,
    withheld: Optional[set[Path]] = None,
) -> dict[Path, str]:
    """
    Walk every ``requirement*.txt`` under each scanned tree and install via
    ``depends()``, honouring ``# contract-check: skip-install`` markers
    unless ``install_all`` is set.

    Matches the engine's own ``requirement*.txt`` glob in
    ``packages/rocketlib/lib/depends.py``. Recursive,
    so model-bundle files like
    ``packages/ai/src/ai/common/models/audio/requirements_kokoro.txt``
    get picked up (they were invisible to the previous per-component finder).

    Each file is fed to ``depends()`` exactly once across the session,
    deduped by absolute path. The engine's ``depends._processed`` set
    further dedupes inside the engine.

    Each file goes into the engine's packages or not at all (``shared``): a
    folder of this process's own would hold other versions, and every later
    check would read them. A file that does not resolve under the engine's
    versions is returned, for a process of its own (``--own-folder``), while it still holds the
    bytes the run read; one that no longer does is ``withheld``.

    Args:
        trees:       Iterable of :class:`Tree` configs to walk.
        install_all: When True, install every file regardless of marker.
                     When False, skip files carrying
                     ``# contract-check: skip-install`` and emit a stderr
                     line naming the file + reason.
        verbose:     When True, also emit one stderr line per file
                     ``depends()`` is called on (for trace visibility).
        scan:        The trees' files, as :func:`_scanned_requirements` gives them;
                     scanned here when not given.
        admitted:    Gets each file the markers let through to ``depends()``, whatever
                     came of it: the record of what this run installs.
        withheld:    Gets each file the engine refused that changed or went away before it
                     could be handed on.

    Returns:
        The files that do not resolve under the engine's versions and still hold the bytes the run
        read, in the order found, each with the sha256 of those bytes.
    """
    unresolved: dict[Path, str] = {}
    for req in _scanned_requirements(trees) if scan is None else scan:
        # `disable` is checked FIRST and is strictly stronger than
        # `skip-install` — disabled files are never installed by the
        # framework, even under --install-all. Use it for fundamental
        # incompatibilities (e.g., surya/trocr's opencv conflict) where
        # attempting install just produces a guaranteed [install-failed]
        # line and wastes CI time. Paired with `# contract-check: ignore`
        # on the consuming imports so the contract isn't checked either.
        #
        # Install-layer status lines ([disable], [skip-install],
        # [install-all], [install], [own-folder]) go to STDOUT alongside the contract
        # check output ([OK]/[SKIP]/[FAIL]) so a single redirect
        # captures the full transcript. Only [install-failed] goes to
        # STDERR since it's a real failure event.
        try:
            # The bytes the markers below and the install judge: depends() skips a file it cannot find, so
            # only a file that still holds them after its install was installed as admitted. The engine reads
            # the file again to install it: a marker written after this read takes effect on the next run
            admitted_bytes = req.read_bytes()
        except OSError as e:
            _print_failure(f'[install-failed] {req}: {type(e).__name__}: {e}', file=sys.stderr)
            continue
        disabled, disable_reason = requirements_file_disabled(req, admitted_bytes)
        if disabled:
            msg = f'[disable] {req}'
            if disable_reason:
                msg += f': {disable_reason}'
            print(msg)
            continue

        skipped, reason = requirements_file_skipped(req, admitted_bytes)
        if skipped and not install_all:
            msg = f'[skip-install] {req}'
            if reason:
                msg += f': {reason}'
            print(msg)
            continue
        if skipped and install_all:
            print(f'[install-all] {req}: bypassing skip-install marker')

        if admitted is not None:
            admitted.add(req)
        if verbose:
            print(f'[install] {req}')
        try:
            depends(str(req))
            if not req.is_file() or req.read_bytes() != admitted_bytes:
                raise RuntimeError('the file changed or went away during its install')
        except DoesNotResolve as e:
            # The refusal is of the file as the engine read it: one that no longer holds the admitted bytes
            # (a marker written meanwhile) is no file to hand on, as after an install
            if not _still_admitted(req, admitted_bytes):
                _print_failure(
                    f'[install-failed] {req}: RuntimeError: the file changed or went away during its install',
                    file=sys.stderr,
                )
                if withheld is not None:
                    withheld.add(req)
                continue
            print(f"[own-folder] {req}: does not resolve under the engine's versions: {e}")
            unresolved[req] = hashlib.sha256(admitted_bytes).hexdigest()
        except Exception as e:
            # Don't abort the run — a single failing file shouldn't
            # cost coverage of every other file. Make the failure
            # visible in CI logs so it can be triaged (e.g., a
            # previously installable file starting to conflict).
            # Files with fundamental incompatibilities should use the
            # stronger `# contract-check: disable` marker so they never
            # reach this branch.
            _print_failure(
                f'[install-failed] {req}: {type(e).__name__}: {e}',
                file=sys.stderr,
            )
    return unresolved


def main(argv: Optional[list[str]] = None) -> int:
    """Entry point. Returns 0 on success, 1 on any failure, 2 on bad arg."""
    # Every process that checks starts here, and nothing third-party is imported before this line
    matplotlib_guard.install()
    args = _build_parser().parse_args(argv)

    # --tree: list[str] when supplied (action='append'); resolve every name
    # to a Tree object, dedupe (preserving first occurrence), fail loudly on
    # any unknown name. Empty/None means "all scanned trees".
    trees: list[Tree]
    if args.tree:
        trees = []
        seen_names: set[str] = set()
        for name in args.tree:
            if name in seen_names:
                continue
            tree = _find_tree(name)
            if tree is None:
                print(f'unknown tree: {name!r}', file=sys.stderr)
                return 2
            trees.append(tree)
            seen_names.add(name)
    else:
        trees = list(SCANNED_TREES)

    # --requirements: list[str] when supplied; union the resolved module set
    # across every file. Restricts the per-package loop below.
    allowed_modules: Optional[set[str]] = None
    if args.modules_file:
        # The run that started this process resolved them already
        allowed_modules = set(json.loads(Path(args.modules_file).read_text(encoding='utf-8')))
    elif args.requirements:
        allowed_modules = set()
        for req_str in args.requirements:
            req_path = Path(req_str)
            if not req_path.exists():
                print(f'error: requirements file not found: {req_path}', file=sys.stderr)
                return 2
            distributions = parse_requirements_distributions(req_path)
            allowed_modules |= resolve_distributions_to_modules(distributions)
        if not allowed_modules:
            print(
                'warning: --requirements parsed to 0 packages; nothing will run',
                file=sys.stderr,
            )

    # --package / --pattern: list[str] when supplied; treated as OR within
    # the flag (any match accepts the row).
    package_filter: Optional[set[str]] = set(args.package) if args.package else None
    pattern_filter: Optional[list[str]] = args.pattern if args.pattern else None

    # The one file this process checks, in a folder of its own; else the files
    # that do not resolve under the engine's versions, each for a process of its own
    only: Optional[Path] = Path(args.own_folder).resolve() if args.own_folder else None
    # The components, listed once before any install: the ones admitted are the ones checked. Listed
    # before the scan, so each one's files are in it: one that comes after is one that appeared
    listed = [(tree, component_dir) for tree in trees for component_dir in iter_components(tree)]
    # The files the run installs, and the folders each applies to: one scan for the install,
    # for the file a process of its own takes, and for the components that hold a file
    scan = _scanned_requirements(trees)
    unresolved: dict[Path, str] = {}
    # The files the run let through to an install: the guard below reads this record, not the markers again
    admitted: set[Path] = set()
    # The refused files that changed before they could be handed on: their components' packages are not checked
    withheld: set[Path] = set()
    # The components (tree/component) the process of its own checks
    owners: set[str] = set()
    # In a process its run started: each component its run handed on, with the packages selected
    # there, and the contracts read once to admit them, which it then checks
    handed: Optional[dict[str, dict]] = None
    contracts: dict[str, ComponentContract] = {}
    # Its file was not installed: its packages are reported as not installed, never checked
    not_installed = False
    if only is not None:
        if args.no_install:
            print('error: --own-folder installs its file; it cannot be combined with --no-install', file=sys.stderr)
            return 2
        try:
            # The bytes the markers, the admission of its components and the install below all judge:
            # depends() skips a file it cannot find, so only a file that still holds them after its
            # install was installed as admitted. The engine reads the file again to install it, into
            # this process's own folder: a marker written after this read takes effect on the next run
            admitted_bytes = only.read_bytes()
        except OSError as e:
            print(f'error: requirements file not found: {only} ({type(e).__name__})', file=sys.stderr)
            return 2
        # Only a file the run would install, as the run finds and installs it: it never hands another on
        if only not in scan:
            print(f'error: {only} is not a requirements file the run installs (see --tree)', file=sys.stderr)
            return 2
        # Its run handed on the file the engine refused there: one changed since is neither judged nor
        # installed here, whatever it holds now (a marker takes effect on the next run)
        changed_since_refused = (
            args.refused_digest is not None and hashlib.sha256(admitted_bytes).hexdigest() != args.refused_digest
        )
        if not changed_since_refused and (
            requirements_file_disabled(only, admitted_bytes)[0]
            or (requirements_file_skipped(only, admitted_bytes)[0] and not args.install_all)
        ):
            print(
                f'error: {only} is marked not to be installed (disable, or skip-install without --install-all)',
                file=sys.stderr,
            )
            return 2
        owners = {
            f'{tree.name}/{component_dir.name}' for tree, component_dir in listed if _owns(component_dir, scan[only])
        }
        # Those its run handed on, and no others: each must still hold the file, with the contract it was selected from
        if args.components_file:
            try:
                handed = json.loads(Path(args.components_file).read_text(encoding='utf-8'))
                if not isinstance(handed, dict) or not all(
                    isinstance(given, dict)
                    and isinstance(given.get('packages'), list)
                    and isinstance(given.get('contract'), str)
                    for given in handed.values()
                ):
                    raise ValueError('each component needs its packages and the digest of its contract')
            except (OSError, ValueError) as e:
                print(f'error: {args.components_file} is not a selection handed on by a run: {e}', file=sys.stderr)
                return 2
            gone = sorted(set(handed) - owners)
            if gone:
                print(
                    f'error: {only} is no longer held by {", ".join(gone)}, which the run handed on with it',
                    file=sys.stderr,
                )
                return 2
            for tree, component_dir in listed:
                if f'{tree.name}/{component_dir.name}' in handed:
                    contracts[f'{tree.name}/{component_dir.name}'] = extract_component(tree, component_dir)
            changed = sorted(c for c, given in handed.items() if _contract_digest(contracts[c]) != given['contract'])
            if changed:
                print(
                    f'error: the contract of {", ".join(changed)} changed after the run that handed on {only} '
                    'selected its checks',
                    file=sys.stderr,
                )
                return 2
            owners = set(handed)
        try:
            if changed_since_refused:
                raise RuntimeError('the file changed after the engine refused it in the run that handed it on')
            depends(str(only), shared=False)
            if not only.is_file() or only.read_bytes() != admitted_bytes:
                raise RuntimeError('the file changed or went away during its install')
            # Its versions are that resolve's: the engine's own pins hold only for what it did not move
            use_constraints_of(str(only))
        except Exception as e:
            _print_failure(f'[install-failed] {only}: {type(e).__name__}: {e}', file=sys.stderr)
            not_installed = True
    elif not args.no_install:
        ensure_constraints()
        # Recursive install hook: walks every requirement*.txt under each
        # tree (matching the engine's own glob) and feeds each to depends().
        # Files carrying `# contract-check: skip-install` are bypassed unless
        # --install-all is set. This subsumes the old per-component
        # requirements_finder mechanism (which only saw the exact filename
        # `requirements.txt` and only at the tree-root immediate subdir).
        unresolved = _install_all_requirements(
            trees, install_all=args.install_all, verbose=args.verbose, scan=scan, admitted=admitted, withheld=withheld
        )

    def selected(triple_id: str, package: str) -> bool:
        """Whether --package, --requirements and --pattern let this check through."""
        if package_filter is not None and package not in package_filter:
            return False
        if allowed_modules is not None and package not in allowed_modules:
            return False
        return pattern_filter is None or any(p in triple_id for p in pattern_filter)

    def let_through(component_dir: Path) -> set[Path]:
        """The files the component holds that the run let through to an install."""
        return {other for other, places in scan.items() if _owns(component_dir, places) and other in admitted}

    passed = skipped = failed = 0
    # The run checks the components it listed before it installed. One that appeared while it installed
    # holds checks that did not run, and one whose folder went away leaves nothing to read its checks
    # from, so none can be selected or passed over: the run is incomplete. Its processes of their own
    # check what it handed on
    if only is None:
        for tree, component_dir in listed:
            if not component_dir.is_dir():
                _emit(
                    f'{tree.name}/{component_dir.name}',
                    '',
                    'fail',
                    'went away while the run installed; none of its checks ran (run again once the tree holds still)',
                    False,
                )
                failed += 1
        known = {(tree.name, component_dir) for tree, component_dir in listed}
        for tree in trees:
            for component_dir in iter_components(tree):
                if (tree.name, component_dir) in known:
                    continue
                component = f'{tree.name}/{component_dir.name}'
                contract = extract_component(tree, component_dir)
                if any(selected(f'{component}/{package}', package) for package in contract.packages):
                    _emit(
                        component,
                        '',
                        'fail',
                        'appeared while the run installed; none of its checks ran (run again once the tree holds still)',
                        False,
                    )
                    failed += 1
    # The refused files whose component holds a selected check, each for a process of its own,
    # with the components it checks and the packages selected in each
    hand_on: dict[Path, dict[str, dict]] = {}
    # The refused files some component holds, selected or not
    held: set[Path] = set()

    for tree, component_dir in listed:
        component = f'{tree.name}/{component_dir.name}'
        if only is not None and component not in owners:
            continue
        delegated = [req for req in unresolved if _owns(component_dir, scan[req])]
        held.update(delegated)
        if delegated:
            # Checked by the process of that file, with the versions the engine gives it. That
            # process holds that file's resolve alone: any other file of the component goes unchecked
            contract = extract_component(tree, component_dir)
            chosen = [package for package in contract.packages if selected(f'{component}/{package}', package)]
            if not chosen:
                continue
            for req in delegated:
                hand_on.setdefault(req, {})[component] = {
                    'packages': chosen,
                    'contract': _contract_digest(contract),
                }
            # The files it holds that the run installed: a refused one, and any other it let through
            files = set(delegated) | let_through(component_dir)
            if len(files) > 1:
                _emit(
                    component,
                    '',
                    'fail',
                    "holds more than one requirements file, and one does not resolve under the engine's "
                    "versions; a process of its own checks it against that file's resolve alone",
                    False,
                )
                failed += 1
            continue
        contract = contracts[component] if component in contracts else extract_component(tree, component_dir)
        # A withheld file never went into the engine's packages, and its node runs with other versions
        holds_withheld = any(_owns(component_dir, scan[req]) for req in withheld)
        file_not_installed = not_installed or holds_withheld
        # Its other files' packages read as not installed with it: their checks do not run
        if (
            holds_withheld
            and len(let_through(component_dir)) > 1
            and any(selected(f'{component}/{package}', package) for package in contract.packages)
        ):
            _emit(
                component,
                '',
                'fail',
                'holds more than one requirements file, and one changed after the engine refused it; '
                'none of its packages is checked',
                False,
            )
            failed += 1

        for package in contract.packages:
            triple_id = f'{tree.name}/{component_dir.name}/{package}'
            if handed is not None and package not in handed[component]['packages']:
                continue
            if not selected(triple_id, package):
                continue

            # Mirror pytest.importorskip: a missing top-level package is
            # SKIP, not FAIL — we report interface drift, not absence.
            missing = 'its requirements file could not be installed' if file_not_installed else None
            if missing is None and importlib.util.find_spec(package) is None:
                missing = 'package not installed in engine env'
            if missing is not None:
                if args.fail_on_missing:
                    _emit(triple_id, package, 'fail', missing, args.verbose)
                    failed += 1
                else:
                    _emit(triple_id, package, 'skip', missing, args.verbose)
                    skipped += 1
                continue

            for status, where, message in _checks_for_package(contract, package):
                _emit(triple_id, where, status, message, args.verbose)
                if status == 'ok':
                    passed += 1
                elif status == 'skip':
                    skipped += 1
                else:
                    failed += 1

    if only is not None and args.counts_file:
        Path(args.counts_file).write_text(
            json.dumps({'passed': passed, 'skipped': skipped, 'failed': failed}), encoding='utf-8'
        )
        return 0 if failed == 0 else 1

    # A refused file no component holds is checked by no process; a filtered run selects no file
    if package_filter is None and allowed_modules is None and pattern_filter is None:
        for req in unresolved:
            if req not in held:
                _emit(
                    str(req),
                    '',
                    'fail',
                    "does not resolve under the engine's versions, and no component holds it: "
                    'no process of its own checks it',
                    False,
                )
                failed += 1

    run_argv = list(sys.argv[1:] if argv is None else argv)
    for req, components in hand_on.items():
        own_passed, own_skipped, own_failed = _check_in_own_process(
            req, run_argv, allowed_modules, components, unresolved[req]
        )
        passed += own_passed
        skipped += own_skipped
        failed += own_failed

    total = passed + skipped + failed
    print(f'\n{passed} passed, {skipped} skipped, {failed} failed ({total} checks total)')
    return 0 if failed == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
