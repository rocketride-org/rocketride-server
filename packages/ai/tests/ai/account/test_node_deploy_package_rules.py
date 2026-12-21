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

import io
import os
import sys
import time
import zipfile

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


def test_an_upload_may_not_take_the_name_of_a_node_the_build_ships_before_it_is_seeded(monkeypatch, tmp_path):
    from ai.account import seed_nodes

    (tmp_path / 'nodes.json').write_text('{"nodes": [{"id": "rocketride.qa_shipped"}]}', encoding='utf-8')
    monkeypatch.setattr(seed_nodes, 'seed_root', lambda: str(tmp_path))

    with pytest.raises(node_deploy.NodePackageInvalid, match='rocketride.qa_shipped is a node the platform provides'):
        _inspect(_package(module='rocketride__qa_shipped'), developer_id='rocketride')


def test_a_server_with_no_seed_manifest_still_refuses_the_engines_own_nodes_and_takes_any_other(monkeypatch, tmp_path):
    from ai.account import seed_nodes

    monkeypatch.setattr(seed_nodes, 'seed_root', lambda: str(tmp_path / 'no-seed'))

    with pytest.raises(node_deploy.NodePackageInvalid, match='is a node the platform provides'):
        _inspect(_package(module='rocketride__null'), developer_id='rocketride')
    assert _inspect(_package(module='rocketride__qa_own'), developer_id='rocketride')['nodeId'] == 'rocketride.qa_own'


@pytest.mark.parametrize(
    'manifest',
    [b'{"nodes": [', b'\xff\xfe', b'[]', b'"nodes"', b'{"nodes": {"id": "rocketride.qa_own"}}', b'{}', None],
    ids=['not-json', 'not-utf-8', 'a-list', 'a-string', 'nodes-not-a-list', 'no-nodes-list', 'unreadable'],
)
def test_a_seed_manifest_that_cannot_be_read_refuses_a_platform_name_and_no_other(monkeypatch, tmp_path, manifest):
    from ai.account import seed_nodes

    path = tmp_path / 'nodes.json'
    path.write_bytes(manifest if manifest is not None else b'{"nodes": []}')
    monkeypatch.setattr(seed_nodes, 'seed_root', lambda: str(tmp_path))
    if manifest is None:
        real_open = open

        def denied(file, *args, **kwargs):
            if str(file) == str(path):
                raise PermissionError(13, 'Permission denied', str(file))
            return real_open(file, *args, **kwargs)

        monkeypatch.setattr('builtins.open', denied)

    with pytest.raises(
        node_deploy.NodePackageInvalid,
        match='seed manifest cannot be read, so whether the platform provides rocketride.qa_own',
    ):
        _inspect(_package(module='rocketride__qa_own'), developer_id='rocketride')
    # Another developer's namespace is not checked against the manifest
    assert _inspect(_package(module='acme__qa_own'))['nodeId'] == 'acme.qa_own'


@pytest.mark.skipif(
    sys.platform == 'win32' or os.geteuid() == 0,
    reason='a folder the owner may not enter needs POSIX modes and no root',
)
def test_a_seed_manifest_in_a_folder_the_server_may_not_enter_refuses_a_platform_name(monkeypatch, tmp_path):
    from ai.account import seed_nodes

    seed = tmp_path / 'seed'
    seed.mkdir()
    (seed / 'nodes.json').write_text('{"nodes": []}', encoding='utf-8')
    monkeypatch.setattr(seed_nodes, 'seed_root', lambda: str(seed))
    seed.chmod(0o600)
    try:
        # The loader reports this manifest as not found
        with pytest.raises(FileNotFoundError):
            seed_nodes.load_manifest_entries()
        with pytest.raises(node_deploy.NodePackageInvalid, match='seed manifest cannot be read'):
            _inspect(_package(module='rocketride__qa_own'), developer_id='rocketride')
    finally:
        seed.chmod(0o700)


@pytest.mark.skipif(sys.platform == 'win32', reason='a symbolic link needs a privilege on Windows')
def test_a_seed_manifest_that_links_to_nothing_refuses_a_platform_name(monkeypatch, tmp_path):
    from ai.account import seed_nodes

    (tmp_path / 'nodes.json').symlink_to(tmp_path / 'gone.json')
    monkeypatch.setattr(seed_nodes, 'seed_root', lambda: str(tmp_path))

    with pytest.raises(node_deploy.NodePackageInvalid, match='seed manifest cannot be read'):
        _inspect(_package(module='rocketride__qa_own'), developer_id='rocketride')


def test_python_s_own_tokenizer_error_text_is_not_shown():
    # The engine's Python 3.12 raises SystemError here, its text naming a memory address
    with pytest.raises(node_deploy.NodePackageInvalid) as refused:
        _inspect(_package(files={'helper.py': 'def f():\n    return 1\n\x00'}))
    assert 'helper.py does not compile (Python cannot tokenize it)' in str(refused.value)
    assert ' at 0x' not in str(refused.value)


def test_a_readable_seed_manifest_on_disk_reserves_its_names(monkeypatch, tmp_path):
    from ai.account import seed_nodes

    (tmp_path / 'nodes.json').write_text('{"nodes": [{"id": "rocketride.qa_shipped"}]}', encoding='utf-8')
    monkeypatch.setattr(seed_nodes, 'seed_root', lambda: str(tmp_path))

    with pytest.raises(node_deploy.NodePackageInvalid, match='rocketride.qa_shipped is a node the platform provides'):
        _inspect(_package(module='rocketride__qa_shipped'), developer_id='rocketride')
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
        ({'IInstance.py': 'import os; import nodes.llm_openai\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'import nodes.core as c, nodes.llm_openai as o\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'from .. import core as c, llm_openai as o\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'from .. import (\n    core,  # the shared core\n    llm_openai,\n)\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'if True: import nodes.llm_openai\n'}, 'nodes.llm_openai'),
        # Python reads an identifier in its compatibility form (NFKC): this is nodes.llm_openai
        ({'IInstance.py': 'import \uff4e\uff4f\uff44\uff45\uff53.llm_openai\n'}, 'nodes.llm_openai'),
        # A helper that tokenizes but does not parse is read all the same
        ({'helper.py': 'def broken(:)\nfrom nodes.llm_openai import x\n'}, 'nodes.llm_openai'),
        ({'helper.py': 'import os import nodes.llm_openai\n'}, 'nodes.llm_openai'),
        # Python reads \r\n and a lone \r as a line end
        ({'IInstance.py': 'x = 1\r\r\nfrom nodes.llm_openai import y\n'}, 'nodes.llm_openai'),
        ({'IInstance.py': '# note\rfrom nodes.llm_openai import y\r'}, 'nodes.llm_openai'),
        ({'IInstance.py': 'from .. import core\r\rfrom .. import llm_openai\n'}, 'nodes.llm_openai'),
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
        'import-after-a-semicolon',
        'import-a-list-with-aliases',
        'relative-names-a-list-with-aliases',
        'relative-names-with-a-comment',
        'inside-a-one-line-if',
        'compatibility-characters',
        'helper-that-does-not-parse',
        'helper-with-two-imports-on-a-line',
        'after-a-carriage-return-and-line-feed',
        'after-a-carriage-return-in-a-comment',
        'relative-after-carriage-returns',
    ],
)
@pytest.mark.parametrize('large', [False, True], ids=['small', 'over-1-mib'])
def test_a_python_file_that_imports_another_node_is_refused(files, named, large):
    files = _large(files) if large else files
    with pytest.raises(node_deploy.NodePackageInvalid, match=f'imports another node \\({named}') as refused:
        _inspect(_package(files=files))
    if large:
        _assert_names_a_large_file(str(refused.value), files)


@pytest.mark.parametrize('large', [False, True], ids=['small', 'over-1-mib'])
def test_a_relative_import_above_the_nodes_folder_is_refused(large):
    files = {'IInstance.py': 'from ... import anything\n'}
    files = _large(files) if large else files
    with pytest.raises(node_deploy.NodePackageInvalid, match='imports from above the nodes folder') as refused:
        _inspect(_package(files=files))
    if large:
        _assert_names_a_large_file(str(refused.value), files)


@pytest.mark.parametrize(
    'text',
    [
        'import os\nx = (\n',
        'def broken(:\nfrom nodes.llm_openai import x\n',
        'x = """\nfrom nodes.llm_openai import x\n',
        'if x:\n        a = 1\n    b = 2\n',
        '# -*- coding: no-such-codec -*-\nx = 1\n',
        'x = 1\x00\n',
        'def f():\n    return 1\n\x00',
        'f"{:\n=!r',
    ],
    ids=[
        'unclosed-bracket',
        'unclosed-bracket-before-an-import',
        'unclosed-string',
        'bad-dedent',
        'bad-encoding',
        'null-byte',
        'null-byte-after-a-dedent',
        'broken-fstring',
    ],
)
def test_a_python_file_python_cannot_tokenize_is_refused(text):
    with pytest.raises(node_deploy.NodePackageInvalid, match=r'helper.py does not compile \('):
        _inspect(_package(files={'helper.py': text}))


def test_a_line_over_the_limit_is_refused_and_one_at_it_accepted():
    limit = node_deploy.MAX_PYTHON_LINE_BYTES
    at = "x = '" + 'a' * (limit - len("x = ''")) + "'"
    assert len(at.encode()) == limit
    assert _inspect(_package(files={'helper.py': at + '\n'}))['nodeId'] == 'acme.echo'
    with pytest.raises(node_deploy.NodePackageInvalid, match='helper.py has a line over 16 KiB'):
        _inspect(_package(files={'helper.py': at + 'a\n'}))


def _with_fields(count):
    """Python holding ``count`` f-string replacement fields, a nested one and a dict literal outside f-strings."""
    lines = ['d = {1: {2: 3}}\n', 'x = f"{x:{y}}"\n']
    count -= 2
    while count:
        step = min(250, count)
        lines.append('x = f"' + '{x}' * step + '"\n')
        count -= step
    return ''.join(lines) + 'd = {1: {2: 3}}\n'


def test_a_file_at_the_fstring_field_limit_is_accepted_and_one_over_refused():
    limit = node_deploy.MAX_PYTHON_FSTRING_FIELDS
    assert _inspect(_package(files={'helper.py': _with_fields(limit)}))['nodeId'] == 'acme.echo'
    with pytest.raises(node_deploy.NodePackageInvalid, match=f'helper.py holds {limit + 1} braces inside f-strings'):
        _inspect(_package(files={'helper.py': _with_fields(limit + 1)}))


def test_the_fstring_limit_counts_the_braces_of_a_literal_inside_a_field():
    # One replacement field holding a list of 2,000 dicts: 2,001 braces inside the f-string
    source = 'x = f"{[' + '{},' * node_deploy.MAX_PYTHON_FSTRING_FIELDS + ']}"\n'
    with pytest.raises(node_deploy.NodePackageInvalid, match='helper.py holds 2001 braces inside f-strings'):
        _inspect(_package(files={'helper.py': source}))


def test_a_module_over_the_fstring_field_limit_is_refused_before_it_is_compiled(monkeypatch):
    compiled = []
    real_compile = compile
    monkeypatch.setattr('builtins.compile', lambda *a, **k: compiled.append(a[1]) or real_compile(*a, **k))
    package = _package(files={'IInstance.py': _with_fields(node_deploy.MAX_PYTHON_FSTRING_FIELDS + 1)})
    with pytest.raises(node_deploy.NodePackageInvalid, match='IInstance.py holds .* braces inside f-strings'):
        _inspect(package)
    assert compiled == []


def test_lines_ended_by_carriage_returns_are_each_held_to_the_limit():
    text = ('x = 1\r' * node_deploy.MAX_PYTHON_LINE_BYTES) + ('y = 2\r\n' * node_deploy.MAX_PYTHON_LINE_BYTES)
    assert _inspect(_package(files={'helper.py': text}))['nodeId'] == 'acme.echo'


def test_the_compile_check_holds_a_module_to_the_line_limit():
    text = "x = '" + 'a' * node_deploy.MAX_PYTHON_LINE_BYTES + "'\n"
    archive = zipfile.ZipFile(io.BytesIO(_package(files={'IInstance.py': text})))
    with pytest.raises(node_deploy.NodePackageInvalid, match='IInstance.py has a line over 16 KiB'):
        node_deploy._check_compiles(archive, archive.getinfo('acme__echo/IInstance.py'), 'IInstance.py')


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
        {'IInstance.py': 'from nodes.core import x\r\nimport os\r\n', 'helper.py': 'h = 1\rfrom . import x\r'},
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
        'carriage-return-line-ends',
    ],
)
@pytest.mark.parametrize('large', [False, True], ids=['small', 'over-1-mib'])
def test_a_node_that_imports_only_its_own_folder_and_the_shared_core_is_accepted(files, large):
    assert _inspect(_package(files=_large(files) if large else files))['nodeId'] == 'acme.echo'


def _large(files):
    """
    The same files, each .py over 1 MiB. A module the engine imports is compiled, which holds it under 1 MiB:
    it is left empty, and its text, padded, goes beside it at the same depth.
    """
    padding = ('# ' + 'x' * 60 + '\n') * (node_deploy.MAX_PYTHON_SOURCE_BYTES // 63 + 1)
    large = {}
    for name, text in files.items():
        large[name] = text
        if text is None or not name.endswith('.py'):
            continue
        folder, _, base = name.rpartition('/')
        inside = name.split('/', 1)[1] if name.startswith('acme__echo/') else name
        if inside in node_deploy._ENGINE_IMPORTED_MODULES:
            large[name] = ''
            large[f'{folder}/large_{base}' if folder else f'large_{base}'] = padding + text
        else:
            large[name] = padding + text
    return large


def _assert_names_a_large_file(refusal, files):
    """The refusal names a file over 1 MiB: the padded file, not a small one beside it, is what is refused."""
    inside = {name.split('/', 1)[1] if name.startswith('acme__echo/') else name: text for name, text in files.items()}
    named = refusal.split(' ', 1)[0]
    assert len(inside[named]) > node_deploy.MAX_PYTHON_SOURCE_BYTES, refusal


def test_a_package_over_the_python_source_budget_is_refused():
    half = node_deploy.MAX_PACKAGE_PYTHON_BYTES // 2
    files = {'a.py': "_ = '" + 'x' * half + "'\n", 'b.py': "_ = '" + 'x' * half + "'\n"}
    with pytest.raises(node_deploy.NodePackageInvalid, match='over 4 MiB of Python source'):
        _inspect(_package(files=files))


def test_a_package_at_the_python_source_budget_is_accepted():
    # The test package's own IInstance.py, then one file filling the rest
    room = node_deploy.MAX_PACKAGE_PYTHON_BYTES - len('class IInstance:\n    pass\n')
    line = '# ' + 'x' * 60 + '\n'
    rest = room % len(line)
    files = {'a.py': line * (room // len(line)) + ('#' * (rest - 1) + '\n' if rest else '')}
    assert len(files['a.py']) == room
    assert _inspect(_package(files=files))['nodeId'] == 'acme.echo'


# =============================================================================
# WHAT THE UPLOAD READS TAKES TIME IN THE PACKAGE'S SIZE
# =============================================================================


def _seconds(work):
    """The time one run of ``work`` takes."""
    started = time.perf_counter()
    work()
    return time.perf_counter() - started


def _assert_grows_linearly(work_on):
    """
    ``work_on(n)`` for an input 8 times as large (doubled three times) takes at most 16 times as long: linear
    time is 8 times, quadratic 64.

    Each large run is compared with the small run made just before it, up to five pairs: a machine that turns
    busy with other work during the test slows both runs of a pair, where a baseline timed once, before the
    work arrived, would fail a linear reading.
    """
    for _ in range(5):
        small = _seconds(lambda: work_on(1))
        big = _seconds(lambda: work_on(8))
        if big < 16 * small + 0.05:
            return
    pytest.fail(f'8 times the input took {big:.3f} s, against {small:.3f} s for the input just before it')


@pytest.mark.parametrize(
    'head, unit, tail',
    [
        # Blank lines, then a line Python cannot parse
        (b'', b'\n', b'x = = 1\n'),
        (b'', b'\r', b''),
        (b'', b'#' * 100 + b'\n', b''),
        (b'', b'a;', b'\n'),
        (b'', b'import nodes.core\n', b''),
        (b'from . import (', b'a,\n', b')\n'),
        (b'', b'"x" ', b'\n'),
        (b'', b' \t\n', b''),
        (b'', b'x = f"' + b'{x}' * 300 + b'"\n', b''),
        (b'', b'x = f"{x}"\n', b''),
    ],
    ids=[
        'blank-lines-then-a-syntax-error',
        'carriage-returns',
        'comment-lines',
        'statements',
        'imports',
        'one-bracketed-import-list',
        'strings',
        'whitespace',
        'f-string-lines',
        'one-f-string-field-a-line',
    ],
)
@pytest.mark.full
def test_reading_a_source_for_its_imports_takes_time_in_its_size(head, unit, tail):
    def read(times):
        # The whole source is read before a count over the f-string field limit is refused
        try:
            node_deploy._imports_of(head + unit * (times * size // len(unit)) + tail, 0)
        except node_deploy._TooManyFields:
            pass

    size = 8 * 1024
    _assert_grows_linearly(read)


@pytest.mark.full
def test_checking_entry_names_takes_time_in_their_number():
    names = [f'acme__echo/{"d" * 200}/{i}.txt' for i in range(250)]
    _assert_grows_linearly(lambda times: node_deploy._unwritable_entry(names * times))
