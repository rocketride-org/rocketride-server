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

"""ai.eaas — ``--base_port`` and ``--port_window`` must leave a usable task-port range at start."""

import asyncio

import pytest

from ai import eaas
from ai.eaas import create_parser


@pytest.mark.parametrize(
    ('argv', 'expected_arg'),
    [
        (['--port_window=0'], '--port_window'),
        (['--port_window=-5'], '--port_window'),
        (['--base_port=0'], '--base_port'),
        (['--base_port=-1'], '--base_port'),
        (['--base_port=65536'], '--base_port'),
        (['--base_port=70000'], '--base_port'),
    ],
)
def test_parser_refuses_unusable_task_port_args(argv, expected_arg, capsys):
    """Unusable --base_port / --port_window values fail CLI parsing and name the argument."""
    with pytest.raises(SystemExit) as exc:
        create_parser().parse_args(argv)
    assert exc.value.code != 0
    assert expected_arg in capsys.readouterr().err


@pytest.mark.parametrize(
    ('argv', 'base_port', 'port_window'),
    [
        ([], 20000, 10000),
        (['--base_port=1', '--port_window=1'], 1, 1),
        (['--base_port=65535', '--port_window=1'], 65535, 1),
        (['--base_port=65500', '--port_window=200'], 65500, 200),
    ],
)
def test_parser_accepts_valid_task_port_args(argv, base_port, port_window):
    """Valid --base_port and --port_window bounds parse cleanly."""
    args = create_parser().parse_args(argv)
    assert args.base_port == base_port
    assert args.port_window == port_window


@pytest.mark.parametrize(
    ('config', 'expected_arg'),
    [
        ({'port': 5565, 'base_port': 0}, '--base_port'),
        ({'port': 5565, 'base_port': 70000}, '--base_port'),
        ({'port': 5565, 'base_port': True}, '--base_port'),
        ({'port': 5565, 'port_window': 0}, '--port_window'),
        ({'port': 5565, 'port_window': -5}, '--port_window'),
        ({'port': 5565, 'port_window': False}, '--port_window'),
    ],
)
def test_run_refuses_unusable_task_port_config(config, expected_arg):
    """Programmatic eaas.run(config=...) also refuses invalid task-port settings before startup."""
    with pytest.raises(SystemExit) as exc:
        asyncio.run(eaas.run(config))
    assert expected_arg in str(exc.value)
