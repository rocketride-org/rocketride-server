# =============================================================================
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
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================


"""
No node reads the process environment (R427).

Rod's rule: a node reads its connection and its config, never an environment
variable. A credential or an endpoint comes from the node's connection or
config; an operator setting (the OAuth broker, the ffmpeg path) reaches a task
as a flag on its command line, read through rocketlib's ``hosting`` module; a
test switch lives in the tests. This test reads every node's source and fails
on any read of the environment, so a new one cannot land unnoticed.

Python is read by its syntax tree, so a comment or a string that names a
variable is no read: ``os.environ`` and ``os.getenv`` (and ``environb``,
``getenvb``, ``putenv``, ``unsetenv``) through any name ``os`` is imported as,
those names imported from ``os``, and any import of ``dotenv``. C and C++ are
read as text with their comments removed: ``getenv`` and its platform forms.

The exemptions are few and named, each with its reason; one that no longer
reads the environment fails the test too, so the list only shrinks.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pytest

# ==== Constants ==================================================================

#: The nodes' source tree.
NODES = Path(__file__).resolve().parents[1] / 'src' / 'nodes'

#: Each read allowed: its file (under ``NODES``) and the read exactly as written, and why. An exemption
#: covers that one read, never its file: any other read in the same file fails.
EXEMPT: Dict[Tuple[str, str], str] = {
    # A test instrument, not a node a pipe uses: it lists the NAMES (never the values) of the engine
    # process's environment, so the rung tests can check what the server leaves there
    ('test_doors/IInstance.py', 'os.environ'): 'the doors probe lists the environment variable names a task can see',
    # The RR_TEST_MS_* stand-in for the engine-mod tests; T4 (named-pipes/298) moves the node to the
    # egress proxy and removes the seam with it
    ('msservices/src/msConnector/MsConnector.hpp', 'std::getenv(variable)'): 'the Graph stand-in seam, removed by T4',
    # TWELVELABS_BASE_URL; the TwelveLabs assets-API change (R305, named-pipes/341) removes the read
    ('twelvelabs/IGlobal.py', 'os.getenv(BASE_URL_ENV)'): 'TWELVELABS_BASE_URL, removed by R305',
}
# Outside this tree, and so outside this test: packages/ai's common/rocketride_db.py reads ROCKETRIDE_DB_DSNS
# (a DSN the server hands the task) for rocketride_sql, rocketride_vector and rocketride_graph; the doors
# replace those nodes and that read with them (Proxy's doors PR).

#: The ``os`` names that read or change the environment.
_OS_ENVIRONMENT = frozenset({'environ', 'environb', 'getenv', 'getenvb', 'putenv', 'unsetenv'})

#: Libraries whose only job is to read the environment or a ``.env`` file: importing one is a read.
_ENVIRONMENT_LIBRARIES = frozenset({'dotenv', 'environs', 'decouple', 'pydantic_settings'})

#: The path modules whose ``expandvars`` expands ``$NAME`` from the environment.
_PATH_MODULES = frozenset({'os.path', 'posixpath', 'ntpath'})

#: C and C++ calls that read the environment, with their arguments when they are on the same line.
_NATIVE_READ = re.compile(
    r'\b(?:std::)?(?:getenv|secure_getenv|_wgetenv|_dupenv_s|_wdupenv_s|GetEnvironmentVariable\w*)\s*\([^)\n]*\)?'
)

#: C and C++ comments, line and block.
_NATIVE_COMMENT = re.compile(r'//[^\n]*|/\*.*?\*/', re.DOTALL)

# ==== Readers ====================================================================


def _python_reads(source: str) -> List[Tuple[int, str]]:
    """
    The reads of the environment in a Python source: each one's line and its text as written.

    A read is ``os.environ`` (and the other ``os`` names) through any name the
    module is bound to (``import os``, ``import os as o``, ``import os.path``),
    ``getattr(os, 'environ')``, those names imported from ``os``, an
    ``expandvars`` (``$NAME`` from the environment), pydantic's ``BaseSettings``,
    and any import of a library whose job is to read the environment
    (``dotenv``, ``environs``, ``decouple``, ``pydantic_settings``). The text is
    the whole call when the read is called (``os.getenv(NAME)``), else the read
    itself, so an exemption names one read.

    Args:
        source: The file's text.

    Returns:
        Each read's line and text, in order (empty when none).
    """
    tree = ast.parse(source)
    called = {id(node.func): node for node in ast.walk(tree) if isinstance(node, ast.Call)}

    def text(node: ast.AST) -> str:
        return ast.get_source_segment(source, called.get(id(node), node)) or ''

    # Step 1: every name the os module is bound to: import os, import os as o, import os.path (which binds os)
    bound = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == 'os' or (alias.asname is None and alias.name.split('.')[0] == 'os'):
                    bound.add(alias.asname or 'os')

    # Step 2: the reads
    reads = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if node.attr in _OS_ENVIRONMENT and isinstance(node.value, ast.Name) and node.value.id in bound:
                reads.append((node.lineno, text(node)))
            elif node.attr == 'expandvars':
                reads.append((node.lineno, text(node)))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'getattr':
            target, *rest = node.args or [None]
            name = rest[0] if rest else None
            if (
                isinstance(target, ast.Name)
                and target.id in bound
                and isinstance(name, ast.Constant)
                and name.value in _OS_ENVIRONMENT
            ):
                reads.append((node.lineno, text(node)))
        elif isinstance(node, ast.ImportFrom):
            names = {alias.name for alias in node.names}
            module = node.module or ''
            if (
                (module == 'os' and names & _OS_ENVIRONMENT)
                or (module in _PATH_MODULES and 'expandvars' in names)
                or (module == 'pydantic' and 'BaseSettings' in names)
                or module.split('.')[0] in _ENVIRONMENT_LIBRARIES
            ):
                reads.append((node.lineno, text(node)))
        elif isinstance(node, ast.Import):
            if any(alias.name.split('.')[0] in _ENVIRONMENT_LIBRARIES for alias in node.names):
                reads.append((node.lineno, text(node)))
    return sorted(reads)


def _native_reads(source: str) -> List[Tuple[int, str]]:
    """
    The reads of the environment in a C or C++ source, comments removed: each one's line and text.

    Args:
        source: The file's text.

    Returns:
        Each read's line and text (the call, with its arguments when they are on its line), in order.
    """
    # A removed comment keeps its newlines, so every line number stays the file's own
    code = _NATIVE_COMMENT.sub(lambda match: '\n' * match.group(0).count('\n'), source)
    return [(code.count('\n', 0, match.start()) + 1, match.group(0)) for match in _NATIVE_READ.finditer(code)]


def _reads() -> Dict[str, List[Tuple[int, str]]]:
    """Every node file that reads the environment (its path under ``NODES``), with each read's line and text."""
    found = {}
    for path in sorted(NODES.rglob('*')):
        if path.suffix == '.py':
            reads = _python_reads(path.read_text(encoding='utf-8'))
        elif path.suffix in ('.c', '.cc', '.cpp', '.h', '.hpp'):
            reads = _native_reads(path.read_text(encoding='utf-8', errors='replace'))
        else:
            continue
        if reads:
            found[path.relative_to(NODES).as_posix()] = reads
    return found


# ==== Tests ======================================================================


def test_no_node_reads_the_environment():
    """Every read outside the named exemptions fails, with its file, line and text."""
    reads = {
        name: [(line, text) for line, text in found if (name, text) not in EXEMPT] for name, found in _reads().items()
    }
    reads = {name: found for name, found in reads.items() if found}
    assert reads == {}, (
        'A node reads the environment (R427: a node reads its connection and its config, never an '
        'environment variable): ' + '; '.join(f'{name}: {found}' for name, found in reads.items())
    )


def test_every_exemption_still_reads_the_environment():
    """An exemption whose read is gone goes from the list, so the list only shrinks."""
    reads = {(name, text) for name, found in _reads().items() for _, text in found}
    stale = [exemption for exemption in EXEMPT if exemption not in reads]
    assert stale == [], f'These exemptions read nothing any more: remove them from EXEMPT: {stale}'


# ==== Validators load no vendor SDK ==============================================
#
# A validator runs in the SERVER process, with the server's whole environment (cmd_misc's validatePipeline;
# the engine imports IValidator in config mode), so a vendor client built there with a blank key falls back to
# the server's own identity (an AWS role, Google ADC, an OPENAI_API_KEY). A validator checks its config's
# syntax; it reaches no provider. Read statically: the validator file imports nothing but the standard
# library, rocketlib, ai (but its egress clients and chat module), hosting, depends and nodes at any depth of
# it, and each module of the repository it loads imports nothing else at module scope (function bodies are
# not read: a helper shared with the run path may import its SDK inside the function that uses it). What
# this cannot see: a validator calling such a helper function, which imports its SDK only then.

#: The import roots a validator, and what it loads, may import.
_VALIDATOR_ROOTS = frozenset(sys.stdlib_module_names) | {'__future__', 'rocketlib', 'ai', 'hosting', 'depends', 'nodes'}

#: Modules under ``ai`` that build a provider client: no validator loads them.
_VALIDATOR_FORBIDDEN = ('ai.egress', 'ai.common.chat')

#: Each validator allowed to load a vendor SDK (its path under ``NODES``), and why.
EXEMPT_VALIDATORS: Dict[str, str] = {
    # The R418 change (named-pipes/341) removes these validators' probes: no client, no SDK
    'graph_arango/IValidator.py': 'probe removed by R418',
    'llm_baidu_qianfan/IValidator.py': 'probe removed by R418',
    'llm_bedrock/IValidator.py': 'probe removed by R418',
    'llm_glm/IValidator.py': 'probe removed by R418',
    'llm_gmi_cloud/IValidator.py': 'probe removed by R418',
    'llm_kimi/IValidator.py': 'probe removed by R418',
    'llm_minimax/IValidator.py': 'probe removed by R418',
    'store_elasticsearch/IValidator.py': 'probe removed by R418',
    'store_pinecone/IValidator.py': 'probe removed by R418',
    'store_postgres/IValidator.py': 'probe removed by R418',
    'store_weaviate/IValidator.py': 'probe removed by R418',
    # psycopg2 for the server-delivered DSN (common/rocketride_db.py); the doors replace these nodes
    'rocketride_graph/IValidator.py': 'the doors replace this node',
    'rocketride_sql/IValidator.py': 'the doors replace this node',
    'rocketride_vector/IValidator.py': 'the doors replace this node',
    # requests is loaded with the URL-pattern helper (scrape_fetch); the validator sends nothing
    'scraper_beautifulsoup/IValidator.py': 'requests loads with scrape_fetch; nothing is sent',
}


def _imports(path: Path, any_depth: bool) -> List[str]:
    """
    The absolute module names a file imports (relative ones resolved), at any depth or at module scope only.

    Args:
        path: The file.
        any_depth: True for every import in the file; False for those that run when the module loads
            (module scope, its ``if`` and ``try`` blocks, class bodies), not inside a function.

    Returns:
        The module names, ``nodes.``-qualified for an import relative to the file.
    """
    tree = ast.parse(path.read_text(encoding='utf-8'))
    package = path.parent.relative_to(NODES.parent).as_posix().split('/')
    found = []

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if not any_depth and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(child, ast.Import):
                found.extend(alias.name for alias in child.names)
            elif isinstance(child, ast.ImportFrom):
                if child.level:
                    base = package[: len(package) - (child.level - 1)]
                    found.append('.'.join(base + ([child.module] if child.module else [])))
                else:
                    found.append(child.module or '')
            visit(child)

    visit(tree)
    return found


def _module_file(module: str) -> Optional[Path]:
    """The repository file a ``nodes.`` module name loads, or None for a module outside the nodes tree."""
    if not module.startswith('nodes.'):
        return None
    target = NODES.parent.joinpath(*module.split('.'))
    for candidate in (target.with_suffix('.py'), target / '__init__.py'):
        if candidate.exists():
            return candidate
    return None


def _validator_loads(validator: Path) -> List[str]:
    """Every import a validator makes that it may not: a vendor SDK, or a client-building ``ai`` module."""
    bad, seen, todo = set(), set(), [(validator, True)]
    while todo:
        path, any_depth = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        for module in _imports(path, any_depth):
            root = module.split('.')[0]
            if root not in _VALIDATOR_ROOTS or module.startswith(_VALIDATOR_FORBIDDEN):
                bad.add(module)
            loaded = _module_file(module)
            if loaded is not None:
                todo.append((loaded, False))
    return sorted(bad)


def _validators() -> Dict[str, List[str]]:
    """Every validator that loads what it may not (its path under ``NODES``), with what."""
    found = {}
    for path in sorted(NODES.rglob('IValidator.py')):
        bad = _validator_loads(path)
        if bad:
            found[path.relative_to(NODES).as_posix()] = bad
    return found


def test_no_validator_loads_a_vendor_sdk():
    """A validator reaches no provider: it loads no vendor SDK and no client-building ``ai`` module."""
    loads = {name: bad for name, bad in _validators().items() if name not in EXEMPT_VALIDATORS}
    assert loads == {}, (
        'A validator loads a vendor SDK; it runs in the server with the server identity, so it checks '
        'syntax only: ' + '; '.join(f'{name}: {bad}' for name, bad in loads.items())
    )


def test_every_validator_exemption_still_loads_one():
    """An exemption whose validator loads no vendor SDK any more goes from the list, so the list only shrinks."""
    stale = [name for name in EXEMPT_VALIDATORS if name not in _validators()]
    assert stale == [], f'These validator exemptions load no SDK any more: remove them from EXEMPT_VALIDATORS: {stale}'


@pytest.mark.parametrize(
    'source, lines',
    [
        ('import os\nx = os.environ.get("A")\n', [2]),
        ('import os as o\nx = o.getenv("A")\n', [2]),
        ('from os import environ\n', [1]),
        ('from os import getenv as g\n', [1]),
        ('import os\nos.environ["A"] = "1"\n', [2]),
        ('from dotenv import load_dotenv\n', [1]),
        ('import dotenv\n', [1]),
        # import os.path binds os too; getattr; expandvars; the settings libraries
        ('import os.path\nx = os.environ["A"]\n', [2]),
        ('import os\nx = getattr(os, "environ")\n', [2]),
        ('import os\nx = os.path.expandvars("$A")\n', [2]),
        ('from os.path import expandvars\n', [1]),
        ('from pydantic import BaseSettings\n', [1]),
        ('from pydantic_settings import BaseSettings\n', [1]),
        ('import environs\n', [1]),
        ('from decouple import config\n', [1]),
        # Not reads: a string, a comment, a path, another module's attribute of the same name
        ('x = "os.environ"\n# os.getenv("A")\nimport os\np = os.path.join("a", "b")\n', []),
        ('import other\nx = other.environ\n', []),
        ('import os.path as p\nx = p.join("a")\n', []),
        ('from pydantic import BaseModel\n', []),
    ],
)
def test_the_python_reader_finds_reads_and_only_reads(source, lines):
    assert [line for line, _ in _python_reads(source)] == lines


def test_a_read_is_named_by_its_text_so_an_exemption_covers_one_read_only():
    source = 'import os\na = os.getenv("A")\nb = os.getenv("B")\nc = sorted(os.environ)\n'
    assert _python_reads(source) == [(2, 'os.getenv("A")'), (3, 'os.getenv("B")'), (4, 'os.environ')]
    assert _native_reads('auto *v = std::getenv(variable);\n') == [(1, 'std::getenv(variable)')]


@pytest.mark.parametrize(
    'source, lines',
    [
        ('auto *v = std::getenv("A");\n', [1]),
        ('int main() {\n  char *v = getenv("A");\n}\n', [2]),
        ('// std::getenv("A") in a comment\n/* getenv("B")\n */ int x;\n', []),
        ('/* a\n b */\nauto v = _dupenv_s(&p, &n, "A");\n', [3]),
    ],
)
def test_the_native_reader_finds_reads_and_only_reads(source, lines):
    assert [line for line, _ in _native_reads(source)] == lines
