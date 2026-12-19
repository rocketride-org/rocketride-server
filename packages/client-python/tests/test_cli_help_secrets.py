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
``--help`` never prints the value of an option read from the environment
(the TS twin is ``cli-help-secrets.test.ts``).

The connection options take their defaults from ROCKETRIDE_URI /
ROCKETRIDE_APIKEY / ROCKETRIDE_DEPLOY_* and the task options from
ROCKETRIDE_PIPELINE / ROCKETRIDE_TOKEN; a command run without the flag
still gets the variable's value.
"""

import argparse
import importlib
from typing import Iterator

cli_main = importlib.import_module('rocketride.cli.main')

#: Every variable an option default reads, each with a value help must never show
SECRETS = {
    'ROCKETRIDE_URI': 'https://dev-user:dev-password@dev.example.test',
    'ROCKETRIDE_APIKEY': 'dev-apikey-secret-value',
    'ROCKETRIDE_DEPLOY_URI': 'https://deploy-user:deploy-password@deploy.example.test',
    'ROCKETRIDE_DEPLOY_APIKEY': 'deploy-apikey-secret-value',
    'ROCKETRIDE_TOKEN': 'task-token-secret-value',
    'ROCKETRIDE_PIPELINE': 'pipelines/secret-path.pipe',
}


def _all_parsers(parser: argparse.ArgumentParser, name: str = 'rocketride') -> Iterator[tuple]:
    """Yield ``(name, parser)`` for the parser and every subcommand parser under it."""
    yield name, parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for child_name, child in action.choices.items():
                yield from _all_parsers(child, f'{name} {child_name}')


def _parser_with_secrets(monkeypatch) -> argparse.ArgumentParser:
    """Build the parser with every variable set: the defaults are read when the parser is built."""
    for key, value in SECRETS.items():
        monkeypatch.setenv(key, value)
    return cli_main.setup_parser()


def test_no_command_help_shows_a_value_read_from_the_environment(monkeypatch):
    parser = _parser_with_secrets(monkeypatch)
    leaks = [
        f'{name}: {key}'
        for name, sub in _all_parsers(parser)
        for key, value in SECRETS.items()
        if value in sub.format_help()
    ]
    assert leaks == []


def test_a_command_run_without_the_flag_still_gets_the_variable(monkeypatch):
    parser = _parser_with_secrets(monkeypatch)
    args = parser.parse_args(['stop'])
    assert (args.uri, args.apikey, args.token) == (
        SECRETS['ROCKETRIDE_URI'],
        SECRETS['ROCKETRIDE_APIKEY'],
        SECRETS['ROCKETRIDE_TOKEN'],
    )
