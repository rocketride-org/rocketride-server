# =============================================================================
# MIT License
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
No node's ``beginGlobal`` fetches a credential: the run-time half of the node lint's credential-scope rule.

Rod: nothing credentialed at module scope or on the IGlobal. The lint
(scripts/lint-node-code.py, credential-scope / credential-hold) refuses the
pattern statically; this test runs it. Each node's IGlobal is imported from
this tree (its package loaded under a name of its own, its ``depends`` calls
made no-ops so nothing is installed) and its ``beginGlobal`` runs on an empty
config with a server whose ``credentials`` / ``credentials_async`` record the
call and raise. The test fails when either was called, however the node
handled the raise.

What it reaches, stated plainly: a node runs only as far as an empty config
and an engine with no server let it. Most stop at their first required
setting or their first network call, and anything after that point is not
exercised; that remainder is the lint's. A node whose IGlobal does not import
in this interpreter (a vendor package missing) is skipped, naming the
package. Each ``beginGlobal`` runs on a worker thread with a time limit, so a
node that waits on the network cannot hang the run. No engine is needed
beyond the interpreter the node tests already run in.
"""

import importlib
import importlib.util
import json
import sys
import threading
import types
from pathlib import Path

import pytest

NODES = Path(__file__).resolve().parents[1] / 'src' / 'nodes'

#: The package each node is loaded under, so this tree's source is what runs (not an installed copy)
PACKAGE = '_rr_nodes_global_fetch_check'

#: How long one node's beginGlobal may run before it is left behind (a daemon thread)
BEGIN_TIMEOUT = 20.0


def _load_lint():
    """The node lint, for its JSONC reader (a services.json read as the engine reads it)."""
    spec = importlib.util.spec_from_file_location(
        '_lint_for_global_fetch', NODES.parents[2] / 'scripts' / 'lint-node-code.py'
    )
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    return lint


_LINT = _load_lint()


def _strip_jsonc(text: str) -> str:
    """A services.json with its comments and trailing commas dropped."""
    return _LINT.strip_jsonc(text)


def _provider(node_dir: Path) -> str:
    """The node's first provider (its services*.json protocol up to the ':'), else its folder name."""
    for path in sorted(node_dir.glob('services*.json')):
        try:
            protocol = json.loads(_strip_jsonc(path.read_text(encoding='utf-8'))).get('protocol', '')
        except (OSError, ValueError, AttributeError):
            continue
        if protocol.split(':', 1)[0]:
            return protocol.split(':', 1)[0]
    return node_dir.name


def _nodes_with_a_global() -> list:
    """Every node folder with an IGlobal.py (the test_doors probe included: it fetches nothing either)."""
    return sorted(p for p in NODES.iterdir() if p.is_dir() and (p / 'IGlobal.py').is_file())


class _Fetched(Exception):
    """Raised by the stand-in server's credential calls."""


class _RecordingServer:
    """A node server whose credential calls are recorded and refused; every other member is absent."""

    def __init__(self):
        self.calls = []

    def credentials(self, *args, **kwargs):
        self.calls.append(('credentials', args, kwargs))
        raise _Fetched('credentials() called from a global')

    async def credentials_async(self, *args, **kwargs):
        self.calls.append(('credentials_async', args, kwargs))
        raise _Fetched('credentials_async() called from a global')


def _load_global_class(node_dir: Path):
    """
    Import the node's IGlobal from this tree, under a package of its own, with its ``depends`` calls made no-ops.

    Returns:
        The IGlobal class.
    """
    package = types.ModuleType(f'{PACKAGE}.{node_dir.name}')
    package.__path__ = [str(node_dir)]
    sys.modules.setdefault(PACKAGE, types.ModuleType(PACKAGE)).__path__ = []
    sys.modules[package.__name__] = package
    return importlib.import_module(f'{package.__name__}.IGlobal').IGlobal


def _forget(node_dir: Path) -> None:
    """Drop the node's modules loaded under the test package, so nothing of it outlives its test."""
    prefix = f'{PACKAGE}.{node_dir.name}'
    for name in [n for n in sys.modules if n == prefix or n.startswith(prefix + '.')]:
        sys.modules.pop(name, None)


def _begin_global_fetches(node_dir: Path, monkeypatch) -> list:
    """
    Run the node's ``beginGlobal`` on an empty config with the recording server; return the fetches it made.

    Skips the test when the node's IGlobal does not import in this interpreter.
    """
    depends = pytest.importorskip('depends')
    # Nothing is installed: a node's requirements are the engine's business, not this test's
    monkeypatch.setattr(depends, 'depends', lambda *a, **k: None, raising=False)
    monkeypatch.setattr(depends, 'load_depends', lambda *a, **k: None, raising=False)

    try:
        try:
            cls = _load_global_class(node_dir)
        except ImportError as error:
            pytest.skip(f'{node_dir.name}: its IGlobal does not import here ({error.name or error})')
        except Exception as error:  # a module that fails at import for any other reason imports nothing
            pytest.skip(f'{node_dir.name}: its IGlobal does not import here ({type(error).__name__})')

        server = _RecordingServer()
        monkeypatch.setattr(cls, 'server', property(lambda self: server), raising=False)
        iglobal = cls.__new__(cls)
        iglobal.glb = types.SimpleNamespace(
            id='global-fetch-check', name='global-fetch-check', logicalType=_provider(node_dir), connConfig={}
        )

        def begin():
            try:
                iglobal.beginGlobal()
            except BaseException:  # noqa: BLE001 - an empty config stops most nodes; the calls are what count
                pass

        worker = threading.Thread(target=begin, name=f'begin-{node_dir.name}', daemon=True)
        worker.start()
        worker.join(BEGIN_TIMEOUT)
        return list(server.calls)
    finally:
        _forget(node_dir)


@pytest.mark.parametrize('node_dir', _nodes_with_a_global(), ids=lambda p: p.name)
def test_begin_global_never_fetches_a_credential(node_dir, monkeypatch):
    fetches = _begin_global_fetches(node_dir, monkeypatch)

    assert fetches == [], f'{node_dir.name}.beginGlobal fetched a credential: {fetches}'


def test_the_check_sees_a_fetch_even_when_the_node_swallows_its_refusal(tmp_path, monkeypatch):
    """The harness itself: a global that fetches, and hides the refusal, is still caught."""
    node_dir = tmp_path / 'fetching_global_fixture'
    node_dir.mkdir()
    (node_dir / 'IGlobal.py').write_text(
        'from rocketlib import IGlobalBase\n'
        '\n'
        '\n'
        'class IGlobal(IGlobalBase):\n'
        '    def beginGlobal(self):\n'
        '        try:\n'
        "            self.creds = self.server.credentials('qdrant', scopes=['collection'])\n"
        '        except Exception:\n'
        '            self.creds = None\n',
        encoding='utf-8',
    )

    fetches = _begin_global_fetches(node_dir, monkeypatch)

    assert [name for name, _, _ in fetches] == ['credentials']
