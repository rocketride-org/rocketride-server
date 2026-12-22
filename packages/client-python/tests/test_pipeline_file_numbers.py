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

"""The numbers in a pipeline file, read through json5 and through the standard library.

Two readers load a pipeline file -- the SDK's ``_read_pipeline_file`` and the CLI's
``load_pipeline_config`` -- and both preferred ``json5``, which takes neither of
the parse hooks the rest of this package's readers use. Measured, with json5
0.10.0 installed:

    json5.loads('{"a": Infinity}')  ->  {'a': inf}
    json5.loads('{"a": NaN}')       ->  {'a': nan}
    json5.loads('{"a": 1e-400}')    ->  {'a': 0.0}

So a file the TypeScript client cannot read at all was loaded here without a
word. The policy is applied after the parse on that path, and at the parse where
the standard library is used.

The two paths now agree on an underflow as well, which they did not when this
file was written: an underflowing literal is already ``0.0`` by the time a walk
sees it, so the json5 path reads the file's own text for it
(``refuse_underflowing_literals``) while the standard path catches it at the
parse. The forms that scan has to get right are a file of their own,
test_pipeline_file_literals.py.
"""

import json
import os
from pathlib import Path

import pytest

from rocketride.cli.utils import config as cli_config
from rocketride.mixins import execution as execution_module
from rocketride.mixins.execution import ExecutionMixin


# json5 is optional: both readers import it inside a try and fall back to the standard library, and
# nothing the client's test task installs declares it (tests/requirements.txt does now -- see the
# comment there -- but a developer's own environment may not have it). A case about the json5 path
# cannot assert its way out of that: it has to say it did not run. The forced standard-library cases
# below do not use this marker, and must not: they patch json5 to None themselves, so they run the
# same whether or not it is installed, and they are what covers the policy on an interpreter without
# it.
needs_json5 = pytest.mark.skipif(
    execution_module.json5 is None or cli_config.json5 is None,
    reason='json5 is not importable here, so the json5 reader path does not exist to be tested; '
    'the forced standard-library cases cover the policy itself',
)


def _written(tmp_path: Path, text: str) -> str:
    """A pipeline file holding exactly ``text``."""
    path = tmp_path / 'pipeline.pipe'
    path.write_text(text, encoding='utf-8')
    return str(path)


async def _sdk_read(path: str):
    """What ``use()`` and a spec ``submit()`` go through."""
    return await ExecutionMixin._read_pipeline_file(object.__new__(ExecutionMixin), path)


# ---------------------------------------------------------------------------
# json5, the path that actually runs: judged after the parse
# ---------------------------------------------------------------------------


@needs_json5
@pytest.mark.asyncio
async def test_the_sdk_refuses_an_infinity_a_json5_read_turns_into_inf(tmp_path):
    """`Infinity` is JSON5 syntax, so json5 returns it as a value rather than refusing it."""
    path = _written(tmp_path, '{"components": [], "timeout": Infinity}')

    with pytest.raises(ValueError, match='non-finite'):
        await _sdk_read(path)


@needs_json5
@pytest.mark.asyncio
async def test_the_refusal_names_the_file_then_the_place_inside_it(tmp_path):
    """A pipeline is nested, so "somewhere there is an inf" would not be much help.

    Two parts, from two places: the walk knows where in the DOCUMENT the number was and says only
    that, and the reader puts the FILE in front of it. Starting the walk at the file name instead
    would join a dot onto it and read as one address ("pipeline.pipe.components[0]...").
    """
    path = _written(tmp_path, '{"components": [{"id": "a", "config": {"retries": NaN}}]}')

    with pytest.raises(ValueError) as refused:
        await _sdk_read(path)

    message = str(refused.value)
    assert message.startswith(f'Invalid pipeline file {path!r}: '), message
    assert 'components[0].config.retries holds the non-finite number' in message, message
    assert f'{path}.components' not in message, 'the file name was joined to the document path'


@needs_json5
@pytest.mark.asyncio
async def test_the_cli_reader_says_it_the_same_way(tmp_path):
    """The two readers speak alike: the file named, then the place inside the document."""
    path = _written(tmp_path, '{"components": [{"id": "a", "config": {"retries": NaN}}]}')

    with pytest.raises(ValueError) as refused:
        cli_config.load_pipeline_config(path)

    message = str(refused.value)
    assert f'Invalid JSON5 format in {path}: ' in message, message
    assert 'components[0].config.retries holds the non-finite number' in message, message
    assert f'{path}.components' not in message, 'the file name was joined to the document path'


@needs_json5
@pytest.mark.asyncio
async def test_a_non_finite_number_at_the_top_of_the_document_is_named_as_that(tmp_path):
    """With nothing above it, the walk has no path to give, so it says what it does know."""
    path = _written(tmp_path, '{"timeout": Infinity}')

    with pytest.raises(ValueError, match='timeout holds the non-finite number'):
        await _sdk_read(path)


@needs_json5
@pytest.mark.asyncio
async def test_an_ordinary_pipeline_still_loads_through_json5(tmp_path):
    """The control. json5 is there for comments and trailing commas, and still is."""
    path = _written(
        tmp_path,
        '{\n  // a comment json5 allows\n  "components": [{"id": "a", "config": {"retries": 3, "ratio": 0.5}}],\n}',
    )

    loaded = await _sdk_read(path)

    assert loaded['components'][0]['config'] == {'retries': 3, 'ratio': 0.5}


@needs_json5
@pytest.mark.asyncio
async def test_a_zero_that_is_really_zero_is_not_refused(tmp_path):
    """`0.0` and `-0.0` are legitimate, and a walk that refused them would break real files."""
    path = _written(tmp_path, '{"components": [], "a": 0.0, "b": -0.0, "c": 0e-9999}')

    loaded = await _sdk_read(path)

    assert loaded['a'] == 0.0 and loaded['b'] == 0.0 and loaded['c'] == 0.0


@needs_json5
@pytest.mark.asyncio
async def test_the_json5_path_now_refuses_an_underflow_too(tmp_path):
    """The gap this case used to pin is closed, and it was this case's failure that said so.

    It read: "If someone closes this -- by scanning the file's text, as the TypeScript client does
    -- this case is the one to update, and its failure is the reminder." That is what happened. No
    walk can see the underflow, because `1e-400` is `0.0` by the time the parse returns and `0.0`
    is what a plain `0` gives; the file's own digits are the only evidence left, so the json5 path
    now scans the text as well (`refuse_underflowing_literals`), and the two readers refuse the same
    literals. The forms that scan has to get right have their own file,
    tests/test_pipeline_file_literals.py.
    """
    path = _written(tmp_path, '{"components": [], "tiny": 1e-400}')

    with pytest.raises(ValueError) as refused:
        await _sdk_read(path)

    message = str(refused.value)
    assert message.startswith(f'Invalid pipeline file {path!r}: '), message
    assert '1e-400' in message, 'the message names the literal the file was written with'
    assert 'underflows to zero' in message, message


@needs_json5
@pytest.mark.asyncio
async def test_the_cli_reader_refuses_an_underflow_through_json5_as_well(tmp_path):
    """The other reader, same policy, and the file named once rather than twice.

    The scan does not name the file -- the reader does, as it does for a syntax error -- so this
    also pins that the two do not both name it.
    """
    path = _written(tmp_path, '{"components": [], "tiny": 1e-400}')

    with pytest.raises(ValueError) as refused:
        cli_config.load_pipeline_config(path)

    message = str(refused.value)
    assert f'Invalid JSON5 format in {path}: ' in message, message
    assert 'underflows to zero' in message, message
    assert message.count(str(path)) == 1, f'the file is named {message.count(str(path))} times: {message}'


# ---------------------------------------------------------------------------
# the standard library, when json5 is not installed: judged at the parse
# ---------------------------------------------------------------------------


@pytest.fixture
def without_json5(monkeypatch):
    """The reader as it behaves where json5 is absent, which is a supported install."""
    monkeypatch.setattr(execution_module, 'json5', None)
    monkeypatch.setattr(cli_config, 'json5', None)


@pytest.mark.asyncio
@pytest.mark.parametrize('literal', ['Infinity', '-Infinity', 'NaN'])
async def test_the_stdlib_path_refuses_the_named_constants(tmp_path, without_json5, literal):
    """These are Python's extensions to JSON, and no other reader of ours takes them."""
    path = _written(tmp_path, f'{{"components": [], "timeout": {literal}}}')

    with pytest.raises(ValueError, match='non-JSON numeric constant'):
        await _sdk_read(path)


@pytest.mark.asyncio
async def test_the_stdlib_path_refuses_an_overflow(tmp_path, without_json5):
    """`1e400` is spelled finitely and arrives as inf, which is why the hook exists."""
    path = _written(tmp_path, '{"components": [], "big": 1e400}')

    with pytest.raises(ValueError, match='outside the supported finite float range'):
        await _sdk_read(path)


@pytest.mark.asyncio
async def test_the_stdlib_path_refuses_an_underflow_at_the_parse(tmp_path, without_json5):
    """The same refusal from the other path, where the hook sees the literal before it is a value.

    Its twin above is the json5 path, which gets there by reading the text. Both are kept because
    they fail for different reasons: this one if the hook is dropped, that one if the scan is.
    """
    path = _written(tmp_path, '{"components": [], "tiny": 1e-400}')

    with pytest.raises(ValueError, match='underflows'):
        await _sdk_read(path)


@pytest.mark.asyncio
async def test_a_zero_that_is_really_zero_is_not_refused_without_json5(tmp_path, without_json5):
    """The zero control on the path that HAS an underflow rule, which is where it can go wrong.

    `0e-9999` is the case the rule has to get right: it underflows nothing, because its mantissa is
    zero, so a hook that only looked at the parsed result being 0.0 would refuse a legitimate
    literal. Its twin above runs through json5, where no hook sees the literal at all.
    """
    path = _written(tmp_path, '{"components": [], "a": 0.0, "b": -0.0, "c": 0e-9999}')

    loaded = await _sdk_read(path)

    assert loaded['a'] == 0.0 and loaded['b'] == 0.0 and loaded['c'] == 0.0


@pytest.mark.asyncio
async def test_an_ordinary_pipeline_still_loads_without_json5(tmp_path, without_json5):
    """The control for the other path."""
    path = _written(tmp_path, json.dumps({'components': [{'id': 'a', 'config': {'ratio': 0.5}}]}))

    loaded = await _sdk_read(path)

    assert loaded['components'][0]['config']['ratio'] == 0.5


@pytest.mark.asyncio
async def test_a_filepath_that_is_not_a_path_is_refused_before_it_is_opened():
    """An int would be opened as a file descriptor, read, and closed under its owner."""
    read_fd, write_fd = os.pipe()
    try:
        for value in (write_fd, True):
            with pytest.raises(ValueError, match='filepath must be a path'):
                await _sdk_read(value)
        os.fstat(write_fd)
    finally:
        os.close(read_fd)
        os.close(write_fd)


# ---------------------------------------------------------------------------
# the CLI's reader, which the row did not name and which had the same hole
# ---------------------------------------------------------------------------


@needs_json5
def test_the_cli_reader_refuses_a_non_finite_number_through_json5(tmp_path):
    """`rocketride start` and `upload` read a pipeline file through this one."""
    path = _written(tmp_path, '{"components": [], "timeout": Infinity}')

    with pytest.raises(ValueError, match='non-finite'):
        cli_config.load_pipeline_config(path)


def test_the_cli_reader_refuses_an_underflow_without_json5(tmp_path, without_json5):
    """Same policy, same words, at the parse."""
    path = _written(tmp_path, '{"components": [], "tiny": 1e-400}')

    with pytest.raises(ValueError, match='underflows'):
        cli_config.load_pipeline_config(path)


@needs_json5
def test_the_cli_reader_still_loads_an_ordinary_file(tmp_path):
    """The control, through json5."""
    path = _written(tmp_path, '{"components": [{"id": "a"}], "ratio": 0.5}')

    assert cli_config.load_pipeline_config(path)['ratio'] == 0.5


def test_the_cli_reader_still_loads_an_ordinary_file_without_json5(tmp_path, without_json5):
    """The same control where the reader falls back, so the marker above costs no coverage."""
    path = _written(tmp_path, '{"components": [{"id": "a"}], "ratio": 0.5}')

    assert cli_config.load_pipeline_config(path)['ratio'] == 0.5
