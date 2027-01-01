# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================
"""
The list of nodes that take the outbound setting, as the self-hosting page states it, is the tree's.

scripts/outbound-nodes.py reads it from the imports. These tests hold the page to it, hold each helper the script
counts to the outbound module it is counted for, and read the script's own rules on fixture trees.
"""

import ast
import importlib.util
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / 'scripts' / 'outbound-nodes.py'
SPEC = importlib.util.spec_from_file_location('outbound_nodes', SCRIPT)
NODES = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(NODES)

UTILS = ROOT / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils'


def test_the_pages_list_is_the_trees():
    page = (ROOT / NODES.PAGE).read_text(encoding='utf-8')
    present = NODES.current_block(page)
    assert present is not None, 'the outbound-nodes markers are missing from the page'
    assert present == NODES.rendered(NODES.outbound_nodes(ROOT)), 'run python scripts/outbound-nodes.py --write'


def test_each_helper_counted_reaches_the_outbound_module():
    # A helper counted as applying the setting uses a name from the outbound module, or another counted helper,
    # in its own body or in a function or class of its own file that its body reaches
    found = {}
    for path in sorted(UTILS.glob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        outbound_names = {
            alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module in ('outbound', 'ai.common.utils.outbound')
            for alias in node.names
        }
        local = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        for name in NODES.CARRIER_HELPERS & set(local):
            seen, todo, used = {name}, [name], set()
            while todo:
                names = {sub.id for sub in ast.walk(local[todo.pop()]) if isinstance(sub, ast.Name)}
                used |= names
                for other in names & set(local) - seen:
                    seen.add(other)
                    todo.append(other)
            found[name] = (bool(used & outbound_names), used & (NODES.CARRIER_HELPERS - {name}))
    assert set(found) == NODES.CARRIER_HELPERS, 'a counted helper is no longer defined in ai.common.utils'

    for name in found:
        assert _reaches_outbound(found, name), f'{name} no longer reaches ai.common.utils.outbound'


def _reaches_outbound(found: dict, name: str, seen: frozenset = frozenset()) -> bool:
    """
    Whether a counted helper reaches the outbound module: itself, or through a chain of counted helpers ending in one.

    Two helpers naming each other, and neither the outbound module, reach nothing: a helper met again on the chain
    is a cycle, never a proof.

    Args:
        found: {helper: (whether it names an outbound name itself, the other counted helpers it names)}.
        name: The helper.
        seen: The helpers already on the chain.
    """
    direct, others = found[name]
    return direct or any(_reaches_outbound(found, other, seen | {name}) for other in others - seen - {name})


def test_a_helper_counts_only_through_a_chain_that_ends_at_the_outbound_module():
    # Two helpers that name each other, neither the outbound module: neither counts
    cycle = {'a': (False, {'b'}), 'b': (False, {'a'})}
    assert not _reaches_outbound(cycle, 'a') and not _reaches_outbound(cycle, 'b')
    # One that delegates to a helper reaching it counts, through any length of chain
    chain = {'a': (False, {'b'}), 'b': (False, {'c'}), 'c': (True, set())}
    assert all(_reaches_outbound(chain, name) for name in chain)


def _tree(tmp_path, files):
    """A fixture repository: {relative path: source}."""
    for rel, source in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source), encoding='utf-8')
    (tmp_path / 'packages' / 'ai' / 'src' / 'ai' / 'common').mkdir(parents=True, exist_ok=True)
    (tmp_path / 'nodes' / 'src' / 'nodes' / 'core').mkdir(parents=True, exist_ok=True)
    return tmp_path


def test_a_node_takes_it_directly_through_a_helper_or_through_a_shared_module(tmp_path):
    root = _tree(
        tmp_path,
        {
            'nodes/src/nodes/direct/client.py': 'from ai.common.utils.outbound import httpx_kwargs\n',
            'nodes/src/nodes/module/client.py': 'from ai.common.utils import outbound\n',
            'nodes/src/nodes/helper/client.py': 'from ai.common.utils import no_cookie_session\n',
            'nodes/src/nodes/shared/client.py': 'from ai.common.database.tls import context\n',
            'nodes/src/nodes/twice/client.py': 'from nodes.core.store import Base\n',
            'nodes/src/nodes/plain/client.py': 'from ai.common.utils import no_cookies, safe_str\n',
            'nodes/src/nodes/relative/client.py': 'from .outbound import httpx_kwargs\n',
            'packages/ai/src/ai/common/database/tls.py': 'from ai.common.utils.outbound import current\n',
            'nodes/src/nodes/core/store.py': 'from ai.common.database.tls import context\n',
        },
    )
    assert NODES.outbound_nodes(root) == ['direct', 'helper', 'module', 'shared', 'twice']


def test_a_node_takes_it_from_a_shared_module_only_through_a_name_whose_code_reaches_the_helpers(tmp_path):
    # The media router builds a client in one function: a node importing its link helpers builds none
    router = """
        LINK_SECONDS = 300

        def link_expiry(seconds):
            return seconds

        def _open_url(url):
            from ai.common.utils.outbound import httpx_kwargs
            return httpx_kwargs()

        def route(part):
            return _open_url(part)

        ROUTES = {'url': route}
    """
    root = _tree(
        tmp_path,
        {
            'packages/ai/src/ai/common/media/router.py': router,
            'nodes/src/nodes/links/IInstance.py': 'from ai.common.media.router import LINK_SECONDS, link_expiry\n',
            'nodes/src/nodes/fetches/IInstance.py': 'from ai.common.media.router import route\n',
            'nodes/src/nodes/table/IInstance.py': 'from ai.common.media.router import ROUTES\n',
            'nodes/src/nodes/whole/IInstance.py': 'import ai.common.media.router\n',
            'nodes/src/nodes/package/IInstance.py': 'from ai.common.media import router\n',
            'nodes/src/nodes/deferred/IInstance.py': 'def go():\n    from ai.common.media.router import _open_url\n',
        },
    )
    assert NODES.outbound_nodes(root) == ['deferred', 'fetches', 'package', 'table', 'whole']


_OPENS = """
    LINK_SECONDS = 300

    def _open_url(url):
        from ai.common.utils.outbound import httpx_kwargs
        return httpx_kwargs()
"""


@pytest.mark.parametrize(
    'runs_at_load',
    [
        "READY = _open_url('example')\n",
        "class Opened:\n    ready = _open_url('example')\n",
        "def handler(url=_open_url('example')):\n    return url\n",
        '@_open_url\ndef decorated():\n    return 1\n',
    ],
    ids=['an assignment that calls it', 'a class body', 'a default', 'a decorator'],
)
def test_a_carrier_called_as_the_shared_module_loads_carries_it_through_every_name(tmp_path, runs_at_load):
    # Importing any name loads the module, and loading it runs the call
    root = _tree(
        tmp_path,
        {
            'packages/ai/src/ai/common/media/router.py': textwrap.dedent(_OPENS) + runs_at_load,
            'nodes/src/nodes/links/IInstance.py': 'from ai.common.media.router import LINK_SECONDS\n',
        },
    )
    assert NODES.outbound_nodes(root) == ['links']


def test_a_wildcard_import_from_a_module_that_carries_it_takes_it(tmp_path):
    root = _tree(
        tmp_path,
        {
            'packages/ai/src/ai/common/media/router.py': _OPENS
            + '\n    def route(part):\n        return _open_url(part)\n',
            'nodes/src/nodes/star/IInstance.py': 'from ai.common.media.router import *\n',
            'nodes/src/nodes/links/IInstance.py': 'from ai.common.media.router import LINK_SECONDS\n',
        },
    )
    assert NODES.outbound_nodes(root) == ['star']


def test_a_shared_module_that_imports_the_helpers_as_it_loads_carries_them_through_every_name(tmp_path):
    root = _tree(
        tmp_path,
        {
            'packages/ai/src/ai/common/net.py': 'from ai.common.utils.outbound import httpx_kwargs\n\nLIMIT = 3\n',
            'nodes/src/nodes/limit/IInstance.py': 'from ai.common.net import LIMIT\n',
        },
    )
    assert NODES.outbound_nodes(root) == ['limit']


def test_a_node_whose_clients_take_neither_setting_is_not_listed_though_it_imports_the_helpers(tmp_path):
    # The Git tool imports the helpers for a check before libgit2, which takes neither setting; a node that takes
    # the CA only (the HTTP Request tool's DNS-pinned session) is listed, and the page names it as CA-only
    root = _tree(
        tmp_path,
        {
            'nodes/src/nodes/tool_git/IGlobal.py': 'from ai.common.utils import outbound\n',
            'nodes/src/nodes/tool_http_request/IGlobal.py': 'from ai.common.utils.outbound import roots_pem\n',
        },
    )
    assert NODES.outbound_nodes(root) == ['tool_http_request']


def test_the_page_names_each_node_left_out_and_why():
    page = (ROOT / NODES.PAGE).read_text(encoding='utf-8')
    for name in NODES.NOT_COVERED:
        assert f'`{name}`' in page.split(NODES.END, 1)[1], f'the page does not say why {name} is not listed'


def test_check_and_write_keep_the_page_and_the_tree_together(tmp_path, monkeypatch, capsys):
    root = _tree(tmp_path, {'nodes/src/nodes/direct/client.py': 'from ai.common.utils.outbound import roots_pem\n'})
    page = root / NODES.PAGE
    page.parent.mkdir(parents=True)
    page.write_text(f'Intro.\n\n{NODES.BEGIN}\n{NODES.END}\n\nAfter.\n', encoding='utf-8')

    monkeypatch.setattr('sys.argv', ['outbound-nodes.py', '--check', str(root)])
    with pytest.raises(SystemExit) as stop:
        NODES.main()
    assert stop.value.code == 1

    monkeypatch.setattr('sys.argv', ['outbound-nodes.py', '--write', str(root)])
    NODES.main()
    text = page.read_text(encoding='utf-8')
    assert '1 node: `direct`.' in text and text.startswith('Intro.') and text.endswith('After.\n')

    monkeypatch.setattr('sys.argv', ['outbound-nodes.py', '--check', str(root)])
    NODES.main()
    assert 'is current' in capsys.readouterr().out
