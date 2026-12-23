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
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
Unit tests for the shared ``--json`` option of the Python CLI.

A bare ``--json`` asks for the result on stdout and never takes the next
argument as its file: only ``--json=FILE`` names a file. The JSON result is
never written over a file the command line names as an input. The command
runs through the CLI's parse + dispatch path with a fake client; no server.
"""

import importlib
import json
import sys
from typing import Any, Dict, List

import pytest

from rocketride._pipe_bundle import pack_pipe

cli_main = importlib.import_module('rocketride.cli.main')
cli_common = importlib.import_module('rocketride.cli.utils.common')
cli_validate = importlib.import_module('rocketride.cli.commands.validate')

PIPELINE = {
    'schema': 2,
    'project_id': 'test-project',
    'components': [{'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}}],
    'source': 'webhook_1',
}


class FakeClient:
    """A connected client whose every validation is clean; records what it validated."""

    def __init__(self):
        """Initialize the fake client."""
        self.connected = False
        self.validated: List[Dict[str, Any]] = []

    def is_connected(self) -> bool:
        """Report the fake connection state."""
        return self.connected

    async def connect(self) -> None:
        """Simulate connecting."""
        self.connected = True

    async def disconnect(self) -> None:
        """Simulate disconnecting."""
        self.connected = False

    async def validate(self, pipeline: Dict[str, Any], *, source=None) -> Dict[str, Any]:
        """Record the pipeline and answer clean."""
        self.validated.append(pipeline)
        return {'errors': [], 'warnings': []}


async def run_validate(monkeypatch, fake: FakeClient, argv: List[str]) -> int:
    """Run `rocketride validate <argv>` as the command line, with a fake client."""

    async def fake_connect_client(uri, apikey='', on_event=None):
        # Register for the runner's disconnect_all cleanup, as the real one does
        cli_common._active_clients.append(fake)
        await fake.connect()
        return fake

    monkeypatch.setattr(cli_validate, 'connect_client', fake_connect_client)
    monkeypatch.setattr(sys, 'argv', ['rocketride', 'validate', *argv])
    args = cli_main.setup_parser().parse_args(['validate', *argv])
    return await cli_main._dispatch(args)


def pipe_files(tmp_path, *names: str) -> List[str]:
    """Write one valid .pipe file per name and return their paths."""
    paths = []
    for name in names:
        path = tmp_path / name
        path.write_text(json.dumps(PIPELINE), encoding='utf-8')
        paths.append(str(path))
    return paths


class TestBareJson:
    def test_a_bare_json_takes_no_file_from_the_next_argument(self):
        args = cli_main.setup_parser().parse_args(['validate', '--json', 'a.pipe', 'b.pipe'])

        assert args.json == '-'
        assert args.files == ['a.pipe', 'b.pipe']

    def test_json_equals_names_the_file(self):
        args = cli_main.setup_parser().parse_args(['validate', '--json=out.json', 'a.pipe'])

        assert args.json == 'out.json'
        assert args.files == ['a.pipe']

    def test_a_bare_json_last_is_stdout(self):
        assert cli_main.setup_parser().parse_args(['validate', 'a.pipe', '--json']).json == '-'

    def test_json_followed_by_a_dash_is_stdout_and_the_dash_is_no_file(self):
        args = cli_main.setup_parser().parse_args(['validate', '--json', '-', 'a.pipe'])

        assert args.json == '-'
        assert args.files == ['a.pipe']

    def test_json_dash_at_the_end_is_stdout(self):
        args = cli_main.setup_parser().parse_args(['validate', 'a.pipe', '--json', '-'])

        assert args.json == '-'
        assert args.files == ['a.pipe']

    def test_a_nested_command_reads_a_bare_json_alike(self):
        args = cli_main.setup_parser().parse_args(['store', 'dir', '--json', 'docs'])

        assert args.json == '-'
        assert args.path == 'docs'

    def test_trailing_cli_flags_after_args_are_parsed_not_swallowed(self):
        parser = cli_main.setup_parser()
        args = parser.parse_args(
            ['start', '--pipeline', 'p.pipe', '--args', 'a', 'b', '--threads', '64', '--token', 'ov_1', '--json']
        )
        assert args.json == '-'
        assert args.threads == 64
        assert args.token == 'ov_1'
        assert args.pipeline_args == ['a', 'b']

        upload = parser.parse_args(
            ['upload', 'sample.txt', '--pipeline', 'p.pipe', '--args', 'a', '--json', '--args', 'b']
        )
        assert upload.json == '-'
        assert upload.pipeline_args == ['a', 'b']
        assert upload.files == ['sample.txt']

        with pytest.raises(SystemExit) as exc:
            parser.parse_args(['start', '--pipeline', 'p.pipe', '--args'])
        assert exc.value.code == 2

    def test_option_shaped_pipeline_args_preserved_alongside_cli_flags(self):
        parser = cli_main.setup_parser()
        args = parser.parse_args(
            ['start', '--pipeline', 'p.pipe', '--args', '--trace=debugOut', '-v', '--threads', '8', '--json']
        )
        assert args.pipeline_args == ['--trace=debugOut', '-v']
        assert args.threads == 8
        assert args.json == '-'

        upload = parser.parse_args(
            [
                'upload',
                'sample.txt',
                '--pipeline',
                'p.pipe',
                '--args',
                '--trace=debugOut',
                '--json',
                '--args',
                '--flag',
                'val',
            ]
        )
        assert upload.files == ['sample.txt']
        assert upload.pipeline_args == ['--trace=debugOut', '--flag', 'val']
        assert upload.json == '-'

        with pytest.raises(SystemExit) as exc:
            parser.parse_args(['start', '--pipeline', 'p.pipe', '--args', '--json'])
        assert exc.value.code == 2

    def test_the_diff_format_flag_is_untouched(self):
        args = cli_main.setup_parser().parse_args(['diff', '--json', 'old.pipe', 'new.pipe'])

        assert args.json is True
        assert args.paths == ['old.pipe', 'new.pipe']

    async def test_validate_json_before_the_files_validates_both_and_overwrites_neither(
        self, monkeypatch, capsys, tmp_path
    ):
        first, second = pipe_files(tmp_path, 'a.pipe', 'b.pipe')
        fake = FakeClient()

        code = await run_validate(monkeypatch, fake, ['--json', first, second])

        assert code == 0
        assert len(fake.validated) == 2
        assert json.loads(open(first, encoding='utf-8').read()) == PIPELINE
        assert json.loads(capsys.readouterr().out)['summary']['total'] == 2


class TestJsonFileNeverAnInput:
    async def test_the_result_is_not_written_over_an_input(self, monkeypatch, capsys, tmp_path):
        (first,) = pipe_files(tmp_path, 'a.pipe')
        fake = FakeClient()

        code = await run_validate(monkeypatch, fake, [f'--json={first}', first])

        assert code != 0
        assert json.loads(open(first, encoding='utf-8').read()) == PIPELINE
        assert fake.validated == []
        assert 'a.pipe' in capsys.readouterr().err

    async def test_the_result_goes_to_a_file_that_is_not_an_input(self, monkeypatch, capsys, tmp_path):
        (first,) = pipe_files(tmp_path, 'a.pipe')
        report = tmp_path / 'report.json'
        report.write_text('old report', encoding='utf-8')
        fake = FakeClient()

        code = await run_validate(monkeypatch, fake, [f'--json={report}', first])

        assert code == 0
        assert json.loads(report.read_text(encoding='utf-8'))['summary']['total'] == 1


class FakeStoreClient:
    """A connected client holding store files by path; records the handles it opens."""

    def __init__(self, files: Dict[str, str]):
        """
        Initialize the fake client.

        Args:
            files: The store's files, by path.
        """
        self.connected = False
        self.files = files
        self.opened: List[str] = []

    def is_connected(self) -> bool:
        """Report the fake connection state."""
        return self.connected

    async def connect(self) -> None:
        """Simulate connecting."""
        self.connected = True

    async def disconnect(self) -> None:
        """Simulate disconnecting."""
        self.connected = False

    async def fs_read_string(self, path: str) -> str:
        """Answer the store file's text."""
        return self.files[path]

    async def fs_open(self, path: str, mode: str = 'r') -> Dict[str, Any]:
        """Record the open and hand back a handle."""
        self.opened.append(path)
        return {'handle': 'h1'}

    async def fs_write(self, handle: str, data: bytes) -> int:
        """Take the bytes."""
        return len(data)

    async def fs_close(self, handle: str, mode: str = 'r') -> None:
        """Take the close."""


async def run_store(monkeypatch, fake: FakeStoreClient, argv: List[str]) -> int:
    """Run `rocketride store <argv>` as the command line, with a fake client."""
    cli_store = importlib.import_module('rocketride.cli.commands.store')

    async def fake_connect_client(uri, apikey='', on_event=None):
        # Register for the runner's disconnect_all cleanup, as the real one does
        cli_common._active_clients.append(fake)
        await fake.connect()
        return fake

    monkeypatch.setattr(cli_store, 'connect_client', fake_connect_client)
    monkeypatch.setattr(sys, 'argv', ['rocketride', 'store', *argv])
    args = cli_main.setup_parser().parse_args(['store', *argv])
    return await cli_main._dispatch(args)


class TestOnlyLocalInputsClash:
    async def test_a_store_path_named_like_the_json_file_is_no_input(self, monkeypatch, capsys, tmp_path):
        # The local data.json already holds an earlier run's result; the store path of the same name is remote
        monkeypatch.chdir(tmp_path)
        (tmp_path / 'data.json').write_text('{"earlier": true}', encoding='utf-8')
        fake = FakeStoreClient({'data.json': 'remote text'})

        code = await run_store(monkeypatch, fake, ['type', 'data.json', '--json=data.json'])

        assert code == 0
        assert json.loads((tmp_path / 'data.json').read_text(encoding='utf-8'))['content'] == 'remote text'

    async def test_the_local_file_a_store_write_uploads_is_an_input(self, monkeypatch, capsys, tmp_path):
        local = tmp_path / 'local.json'
        local.write_text('{"keep": true}', encoding='utf-8')
        fake = FakeStoreClient({})

        code = await run_store(monkeypatch, fake, ['write', 'docs/x.json', '--file', str(local), f'--json={local}'])

        assert code != 0
        assert fake.opened == []
        assert json.loads(local.read_text(encoding='utf-8')) == {'keep': True}


class FakeDeployClient:
    """A connected client whose ``deploy.add_pipe`` records the pipe it was given and answers a version."""

    def __init__(self):
        """Initialize the fake client; it is its own ``deploy`` namespace."""
        self.connected = False
        self.deploy = self
        self.added: List[str] = []

    def is_connected(self) -> bool:
        """Report the fake connection state."""
        return self.connected

    async def connect(self) -> None:
        """Simulate connecting."""
        self.connected = True

    async def disconnect(self) -> None:
        """Simulate disconnecting."""
        self.connected = False

    async def add_pipe(self, pipe_path: str, *, comment=None, deploy_to=None) -> Dict[str, Any]:
        """Pack the pipe as the real call does (so a pipe that cannot be packed raises), record it, answer its artifact."""
        pack_pipe(pipe_path)
        self.added.append(pipe_path)
        return {'artifact': {'projectId': 'acme.p', 'version': 1, 'name': 'p'}}


async def run_deploy_add(monkeypatch, fake: FakeDeployClient, argv: List[str]) -> int:
    """Run `rocketride deploy add <argv>` as the command line, with a fake client."""
    cli_deploy = importlib.import_module('rocketride.cli.commands.deploy')

    async def fake_connect_client(uri, apikey='', on_event=None):
        # Register for the runner's disconnect_all cleanup, as the real one does
        cli_common._active_clients.append(fake)
        await fake.connect()
        return fake

    monkeypatch.setattr(cli_deploy, 'connect_client', fake_connect_client)
    argv = ['deploy', 'add', '--uri', 'https://deploy.test', '--apikey', 'k', *argv]
    monkeypatch.setattr(sys, 'argv', ['rocketride', *argv])
    args = cli_main.setup_parser().parse_args(argv)
    return await cli_main._dispatch(args)


def pipe_bundle(tmp_path, store: Any = None):
    """Write p.pipe with a readme, an icon and one file the README references; returns the pipe path."""
    pipe = dict(PIPELINE)
    if store is not None:
        pipe['store'] = store
    (tmp_path / 'p.pipe').write_text(json.dumps(pipe), encoding='utf-8')
    (tmp_path / 'README.md').write_text('# P\n\n![shot](assets/shot.png)\n', encoding='utf-8')
    (tmp_path / 'icon.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding='utf-8')
    (tmp_path / 'assets').mkdir()
    (tmp_path / 'assets' / 'shot.png').write_bytes(b'png bytes')
    return tmp_path / 'p.pipe'


class TestPipeBundleFilesAreInputs:
    @pytest.mark.parametrize('relative', ['README.md', 'icon.svg', 'assets/shot.png'])
    async def test_a_file_packed_beside_the_pipe_is_an_input(self, monkeypatch, capsys, tmp_path, relative):
        """
        ``deploy add p.pipe --json=README.md`` is refused: the readme, icon and README-referenced
        files are read into the bundle.

        Failed first: only p.pipe was an input, so the deploy ran (``fake.added`` held the pipe)
        and the JSON result replaced the packed file.
        """
        pipe = pipe_bundle(tmp_path, {'readme': './README.md', 'icon': './icon.svg'})
        target = tmp_path / relative
        before = target.read_bytes()
        fake = FakeDeployClient()

        code = await run_deploy_add(monkeypatch, fake, [str(pipe), f'--json={target}'])

        assert code != 0
        assert fake.added == []
        assert target.read_bytes() == before
        assert 'names a file this command reads' in capsys.readouterr().err

    async def test_the_readme_the_packer_adds_by_default_is_an_input(self, monkeypatch, capsys, tmp_path):
        """
        A pipe with no ``store`` block is packed with the README.md beside it, so that file is an input too.

        Failed first: the deploy ran and the JSON result replaced README.md.
        """
        pipe = pipe_bundle(tmp_path)
        readme = tmp_path / 'README.md'
        before = readme.read_bytes()
        fake = FakeDeployClient()

        code = await run_deploy_add(monkeypatch, fake, [str(pipe), f'--json={readme}'])

        assert code != 0
        assert fake.added == []
        assert readme.read_bytes() == before

    async def test_a_file_beside_the_pipe_that_is_not_packed_takes_the_result(self, monkeypatch, capsys, tmp_path):
        """A JSON file in the pipe's folder that the bundle does not read stays allowed."""
        pipe = pipe_bundle(tmp_path, {'readme': './README.md', 'icon': './icon.svg'})
        report = tmp_path / 'report.json'
        report.write_text('old report', encoding='utf-8')
        fake = FakeDeployClient()

        code = await run_deploy_add(monkeypatch, fake, [str(pipe), f'--json={report}'])

        assert code == 0
        assert fake.added == [str(pipe)]
        assert json.loads(report.read_text(encoding='utf-8'))['projectId'] == 'acme.p'


def broken_bundle(tmp_path):
    """Write pipe/p.pipe whose README references a file that is not there; returns the pipe path."""
    folder = tmp_path / 'pipe'
    folder.mkdir()
    pipe = pipe_bundle(folder, {'readme': './README.md'})
    (folder / 'README.md').write_text('# P\n\n![gone](assets/missing.png)\n', encoding='utf-8')
    return pipe


class TestAPipeThatCannotBePacked:
    async def test_the_error_result_is_not_written_over_a_file_beside_the_pipe(self, monkeypatch, capsys, tmp_path):
        """
        ``deploy add p.pipe --json=README.md`` is refused when the README references a missing file.

        Failed first: a pipe that could not be packed named only itself as an
        input, so the command ran, the packer refused the missing file, and
        the error envelope replaced README.md.
        """
        pipe = broken_bundle(tmp_path)
        readme = pipe.parent / 'README.md'
        before = readme.read_bytes()
        fake = FakeDeployClient()

        code = await run_deploy_add(monkeypatch, fake, [str(pipe), f'--json={readme}'])

        assert code != 0
        assert fake.connected is False and fake.added == []
        assert readme.read_bytes() == before
        assert 'names a file this command reads' in capsys.readouterr().err

    async def test_a_result_file_outside_the_pipes_folder_takes_the_packers_refusal(
        self, monkeypatch, capsys, tmp_path
    ):
        """
        The same pipe with ``--json=../out.json``: the command runs, fails with the packer's own
        message, and the result file holds the error envelope.

        Nothing failed first: this holds the behaviour the refusal above must not widen (it fails
        if files outside the pipe's folder become inputs of a pipe that cannot be packed).
        """
        pipe = broken_bundle(tmp_path)
        report = tmp_path / 'out.json'
        report.write_text('old report', encoding='utf-8')
        fake = FakeDeployClient()

        code = await run_deploy_add(monkeypatch, fake, [str(pipe), f'--json={pipe.parent / ".." / "out.json"}'])

        assert code != 0
        assert fake.added == []
        assert 'assets/missing.png does not exist beside the pipe' in capsys.readouterr().err
        envelope = json.loads(report.read_text(encoding='utf-8'))
        assert 'assets/missing.png does not exist beside the pipe' in envelope['error']['message']
