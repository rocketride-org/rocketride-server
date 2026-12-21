# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The node upload refuses a package that could never run as the node it names.

A name with nothing after the developer id, the name of a node the platform
provides, an entry no file system can write, and a Python file that imports
another node are each refused, naming the rule; the packages next to them that
keep the rule are accepted.
"""

import pytest

from ai.account import node_deploy
from tests.ai.account.test_node_deploy import _package


def _inspect(data, developer_id='acme'):
    return node_deploy.inspect_package(data, developer_id)


# =============================================================================
# THE NODE'S NAME
# =============================================================================


@pytest.mark.parametrize('module', ['acme__', 'acme___x', 'acme__1x', 'acme__9'])
def test_a_node_whose_name_is_empty_or_does_not_start_with_a_letter_is_refused(module):
    with pytest.raises(node_deploy.NodePackageInvalid, match=r'must be acme\.<name>, in lowercase: the name a letter'):
        _inspect(_package(module=module))


@pytest.mark.parametrize('module', ['acme__e', 'acme__echo_2', 'acme__a__b'])
def test_a_node_whose_name_starts_with_a_letter_is_accepted(module):
    assert _inspect(_package(module=module))['nodeId'] == module.replace('__', '.', 1)


@pytest.mark.parametrize('name', ['null', 'filesys', 'zip', 'core'])
def test_an_upload_may_not_take_the_name_of_a_node_the_platform_provides_and_never_seeds(name):
    """The shared core's types and its own name: no version of them is ever seeded, so no seed mark guards them."""
    with pytest.raises(node_deploy.NodePackageInvalid, match=f'rocketride.{name} is a node the platform provides'):
        _inspect(_package(module=f'rocketride__{name}'), developer_id='rocketride')


def test_an_upload_may_not_take_the_name_of_a_node_the_build_ships_before_it_is_seeded(monkeypatch):
    from ai.account import seed_nodes

    monkeypatch.setattr(seed_nodes, 'load_manifest_entries', lambda: [{'id': 'rocketride.qa_shipped'}])

    with pytest.raises(node_deploy.NodePackageInvalid, match='rocketride.qa_shipped is a node the platform provides'):
        _inspect(_package(module='rocketride__qa_shipped'), developer_id='rocketride')


def test_a_server_with_no_seed_manifest_still_refuses_the_engines_own_nodes_and_takes_any_other(monkeypatch):
    from ai.account import seed_nodes

    def missing():
        raise FileNotFoundError('nodes.json not found')

    monkeypatch.setattr(seed_nodes, 'load_manifest_entries', missing)

    with pytest.raises(node_deploy.NodePackageInvalid, match='is a node the platform provides'):
        _inspect(_package(module='rocketride__null'), developer_id='rocketride')
    assert _inspect(_package(module='rocketride__qa_own'), developer_id='rocketride')['nodeId'] == 'rocketride.qa_own'


def test_a_name_the_platform_does_not_provide_is_accepted_in_its_namespace_and_a_platform_name_in_another():
    assert _inspect(_package(module='rocketride__qa_own'), developer_id='rocketride')['nodeId'] == 'rocketride.qa_own'
    # The rule guards the platform's namespace: another developer's acme.null is their own node
    assert _inspect(_package(module='acme__null'))['nodeId'] == 'acme.null'


# =============================================================================
# ENTRIES A RUN COULD NOT UNPACK
# =============================================================================


@pytest.mark.parametrize(
    'entry, refusal',
    [
        ('a' * 252 + '.txt', 'a name over 255 bytes'),
        # 128 characters, 256 bytes: the limit is the file system's, in bytes
        ('\u00e9' * 128, 'a name over 255 bytes'),
        ('d' * 200 + '/' + 'd' * 200 + '/' + 'x' * 100, 'a path over 512 bytes'),
    ],
    ids=['name-256-bytes', 'name-256-utf8-bytes', 'path-over-512-bytes'],
)
def test_an_entry_whose_name_or_path_no_file_system_takes_is_refused(entry, refusal):
    with pytest.raises(node_deploy.NodePackageInvalid, match=refusal):
        _inspect(_package(files={f'acme__echo/{entry}': 'x'}))


def test_the_longest_name_and_path_a_run_can_unpack_are_accepted():
    name = 'a' * 251 + '.txt'
    # acme__echo/ is 11 bytes: the whole path is 512
    path = 'd' * 250 + '/' + 'x' * 250
    assert len(f'acme__echo/{path}'.encode()) == node_deploy.MAX_ENTRY_PATH_BYTES

    inspected = _inspect(_package(files={f'acme__echo/{name}': 'x', f'acme__echo/{path}': 'x'}))
    assert inspected['nodeId'] == 'acme.echo'


def test_a_long_entry_is_named_cut_short():
    with pytest.raises(node_deploy.NodePackageInvalid) as refused:
        _inspect(_package(files={'acme__echo/' + 'a' * 300: 'x'}))

    assert len(str(refused.value)) < 160


# =============================================================================
# A NODE THAT IMPORTS ANOTHER NODE
# =============================================================================


@pytest.mark.parametrize(
    'files, named',
    [
        ({'IInstance.py': 'from nodes.llm_openai.IGlobal import IGlobal as _Other\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'import nodes.llm_openai\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'from nodes import llm_openai\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'from ..llm_openai import IGlobal\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'from ..llm_openai.IGlobal import IGlobal\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'from .. import (\n    llm_openai,\n)\n'}, 'nodes.llm_openai'),
        (
            {'IInstance.py': 'class IInstance:\n    def f(self):\n        from nodes.webhook import x\n'},
            'nodes.webhook',
        ),
        (
            {'acme__echo/IInstance/__init__.py': 'from ...llm_openai import IGlobal\n', 'IInstance.py': None},
            'nodes.llm_openai',
        ),
        ({'acme__echo/helpers/client.py': 'from ...llm_openai import IGlobal\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'from nodes import core, llm_openai\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'import nodes.core, nodes.llm_openai\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'import os, nodes.llm_openai\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'from .. import core, llm_openai\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'from nodes \\\n    .llm_openai import x\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'from nodes import *\n'}, 'nodes.\\*'),
        ({'IInstance.py': 'from .. import *\n'}, 'nodes.\\*'),
        # A helper that does not parse is read as the build reads it
        ({'helper.py': 'def broken(:\nfrom nodes.llm_openai import x\n'}, 'nodes.llm_openai'),
    ],
    ids=[
        'from-absolute',
        'import-absolute',
        'from-nodes-import',
        'relative-module',
        'relative-submodule',
        'relative-names-in-parentheses',
        'inside-a-function',
        'from-the-instance-package',
        'from-a-helper-in-a-folder',
        'from-nodes-import-a-list',
        'import-a-list',
        'import-a-list-after-another-module',
        'relative-names-a-list',
        'line-continuation',
        'star-from-nodes',
        'star-relative',
        'helper-that-does-not-parse',
    ],
)
def test_a_python_file_that_imports_another_node_is_refused(files, named):
    with pytest.raises(node_deploy.NodePackageInvalid, match=f'imports another node \\({named}'):
        _inspect(_package(files=files))


def test_a_relative_import_above_the_nodes_folder_is_refused():
    with pytest.raises(node_deploy.NodePackageInvalid, match='imports from above the nodes folder'):
        _inspect(_package(files={'IInstance.py': 'from ... import anything\n'}))


@pytest.mark.parametrize(
    'files',
    [
        {'IInstance.py': 'from nodes.core.helpers import x\nimport nodes.core\nfrom nodes import core\n'},
        {'IInstance.py': 'from nodes.acme__echo.helper import h\n', 'helper.py': 'h = 1\n'},
        {'IInstance.py': 'from .helper import h\nfrom . import helper\n', 'helper.py': 'h = 1\n'},
        {'IInstance.py': 'from ..core import helpers\nfrom .. import core\n'},
        {'acme__echo/helpers/client.py': 'from .. import IGlobal\nfrom ..IGlobal import x\n'},
        {'acme__echo/IInstance/__init__.py': 'from ..IGlobal import IGlobal\n', 'IInstance.py': None},
        {'IInstance.py': 'import os\nfrom typing import Any\n# from nodes.llm_openai import x\nx = "from nodes.y"\n'},
        {'IInstance.py': '"""Use it like this:\n\n    from nodes.llm_openai import IGlobal\n"""\n'},
        {'helper.py': 'TEMPLATE = """\nfrom nodes.other import thing\n"""\n'},
        # Not Python: read by no one as an import
        {'notes.txt': 'from nodes.llm_openai import x\n'},
    ],
    ids=[
        'shared-core',
        'own-folder-absolute',
        'own-folder-relative',
        'shared-core-relative',
        'helper-up-to-its-node',
        'instance-package-up-to-its-node',
        'library-comment-and-text',
        'docstring-example',
        'string-template',
        'not-python',
    ],
)
def test_a_node_that_imports_only_its_own_folder_and_the_shared_core_is_accepted(files):
    assert _inspect(_package(files=files))['nodeId'] == 'acme.echo'
