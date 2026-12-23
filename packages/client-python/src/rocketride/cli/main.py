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
RocketRide CLI entry point.

Command surface (kept in exact parity with the TypeScript client's CLI):

    init                       Initialize the workspace (login + provision)
    login                      (Re-)authenticate and save .env credentials
    status                     Check the server, the API key and the account
    list                       List active tasks
    start / stop / upload      Task lifecycle
    validate <files...>        Validate pipeline files (CI-friendly exit codes)
    otel                       OpenTelemetry bridge: traces + metrics over OTLP
    diff <old> <new>           Semantic .pipe diff (fully local; no server)
    store dir/type/write/...   File store operations
    app create/deploy/verify   App lifecycle
    pipe new                   Pipeline scaffold (no connection)
    deploy add/list/publish/.. Deploy lifecycle (deployment target)
    profile run/start/tree/..  Profile the server process or a pipeline

All output is plain, line-oriented text; every command also accepts
``--json`` / ``--json=<file>`` for a machine-readable result. Continuous
live monitoring is deliberately absent — the platform's event monitor
and server monitor apps own that job.

Configuration comes from flags or the workspace ``.env``
(ROCKETRIDE_URI/ROCKETRIDE_APIKEY for development,
ROCKETRIDE_DEPLOY_URI/ROCKETRIDE_DEPLOY_APIKEY for deploy verbs), which
``rocketride init`` writes.
"""

import argparse
import asyncio
import os
import re
import sys
from typing import List, Set

from .utils.common import positive_count
from .utils.env import (
    ENV_DEPLOY_APIKEY,
    ENV_DEPLOY_URI,
    ENV_DEV_APIKEY,
    ENV_DEV_URI,
    load_dot_env,
)


#: The shared ``--json`` option, and its file-less form: a bare ``--json`` is read as ``--json=-`` (stdout).
_JSON_FLAG = '--json'
_JSON_TO_STDOUT = '--json=-'


class _Parser(argparse.ArgumentParser):
    """
    The parser every command uses (subparsers get this class too).

    It refuses an abbreviated flag (``--ur`` is not ``--uri``), and on a
    parser that carries the shared ``--json`` option it reads a bare
    ``--json`` as ``--json=-``: the option's file is named only as
    ``--json=FILE``, so ``--json a.pipe b.pipe`` never takes ``a.pipe`` as
    the file to write the result to.
    """

    def __init__(self, *args, **kwargs):
        """Build the parser with abbreviated flags refused."""
        super().__init__(*args, **{**kwargs, 'allow_abbrev': False})

    def parse_known_args(self, args=None, namespace=None):
        """
        Parse this parser's part of the command line, a bare shared ``--json`` read as stdout.

        argparse hands a subcommand's parser the arguments after its name
        through this method, so each parser rewrites only its own part.

        Args:
            args: The arguments to parse (None: the process's command line).
            namespace: The namespace to fill.

        Returns:
            The (namespace, unparsed arguments) pair argparse returns.
        """
        # Only a parser carrying the shared option (an optional value) rewrites: diff's own --json is a plain flag
        shared_json = any(
            _JSON_FLAG in action.option_strings and action.nargs == argparse.OPTIONAL for action in self._actions
        )
        if args is not None:
            args = list(args)
            if (
                '--args' in self._option_string_actions
                and self._option_string_actions['--args'].dest == 'pipeline_args'
            ):
                args = _pack_pipeline_args(args, self._option_string_actions)
            if shared_json:
                # Everything after a REMAINDER option belongs to another command, not this CLI
                remainder = {
                    flag
                    for action in self._actions
                    if action.nargs == argparse.REMAINDER
                    for flag in action.option_strings
                }
                args = _bare_json_to_stdout(args, remainder)
        return super().parse_known_args(args, namespace)


def _pack_pipeline_args(args: List[str], option_actions: dict) -> List[str]:
    """Bind option-shaped tokens after ``--args`` to ``--args=<token>`` until a recognized CLI flag.

    ``--args`` uses ``action='extend', nargs='+'`` so trailing CLI flags like
    ``--threads`` or ``--json`` are parsed normally instead of swallowed by
    ``REMAINDER``. Without this step, argparse rejects option-shaped pipeline
    arguments such as ``--args --trace=debugOut`` because they start with ``-``.
    """

    def is_known(tok: str) -> bool:
        if tok == '--' or tok in option_actions:
            return True
        if '=' in tok:
            return tok.split('=', 1)[0] in option_actions
        return False

    rewritten: List[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == '--':
            rewritten.extend(args[index:])
            break
        if arg == '--args':
            j = index + 1
            while j < len(args) and not is_known(args[j]):
                j += 1
            if j == index + 1:
                rewritten.append(arg)
                index += 1
            else:
                for tok in args[index + 1 : j]:
                    rewritten.append(f'--args={tok}')
                index = j
            continue
        rewritten.append(arg)
        action = option_actions.get(arg)
        if action is not None and action.nargs in (None, 1) and index + 1 < len(args):
            rewritten.append(args[index + 1])
            index += 2
            continue
        index += 1
    return rewritten


def _bare_json_to_stdout(args: List[str], remainder_flags: Set[str]) -> List[str]:
    """
    Rewrite every bare ``--json`` in a command line to ``--json=-``.

    The option takes an optional value, and argparse would read the next
    argument as that value even when it is a positional (a file to
    validate). ``--json -`` names stdout as ``--json=-`` does, so the pair
    is rewritten to ``--json=-`` and the ``-`` is never left as a positional.
    The rewrite stops at ``--`` and at an option that takes the rest of the
    line, whose arguments are not the CLI's.

    Args:
        args: One parser's part of the command line.
        remainder_flags: The option strings of options that take every argument after them.

    Returns:
        The command line with each bare ``--json`` (and a ``-`` right after it) before those stops rewritten.
    """
    rewritten: List[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        # Past here every argument is a positional or another program's: kept as they are
        if arg == '--' or arg in remainder_flags:
            rewritten.extend(args[index:])
            break
        if arg == _JSON_FLAG:
            # A bare --json is stdout; a '-' right after it names stdout too, and is taken with it
            rewritten.append(_JSON_TO_STDOUT)
            index += 2 if index + 1 < len(args) and args[index + 1] == '-' else 1
            continue
        rewritten.append(arg)
        index += 1
    return rewritten


def _add_connection_args(parser: argparse.ArgumentParser, *, json_arg: bool = True) -> None:
    """
    Add the development-connection options (``--uri``, ``--apikey``,
    ``--json``) with defaults from the (already loaded) environment.

    Args:
        parser: The subcommand parser to extend.
        json_arg: Whether to add the shared ``--json[=FILE]`` option. Pass
            False for a command that defines its own ``--json`` as a plain
            format flag rather than the shared result envelope (argparse
            would otherwise reject the duplicate option string), or for one
            that produces no JSON result at all.
    """
    from ..core.constants import CONST_DEFAULT_WEB_LOCAL

    parser.add_argument(
        '--uri',
        default=os.getenv(ENV_DEV_URI) or CONST_DEFAULT_WEB_LOCAL,
        help=f'RocketRide server URI (can use {ENV_DEV_URI} in .env or env var)',
    )
    parser.add_argument(
        '--apikey',
        default=os.getenv(ENV_DEV_APIKEY),
        help=f'API key for server authentication (can use {ENV_DEV_APIKEY} in .env or env var)',
    )
    if json_arg:
        _add_json_arg(parser)


def _add_deploy_connection_args(parser: argparse.ArgumentParser) -> None:
    """
    Add the deployment-target options (``--uri``, ``--apikey``,
    ``--json``). Lifecycle verbs hard-stop when the pair is absent — the
    development connection is never a deploy fallback.

    Args:
        parser: The subcommand parser to extend.
    """
    parser.add_argument(
        '--uri',
        default=os.getenv(ENV_DEPLOY_URI),
        help=f'Deployment target URI (can use {ENV_DEPLOY_URI} env var)',
    )
    parser.add_argument(
        '--apikey',
        default=os.getenv(ENV_DEPLOY_APIKEY),
        help=f'Deployment target API key (can use {ENV_DEPLOY_APIKEY} env var)',
    )
    _add_json_arg(parser)


def _registry_version(text: str) -> int:
    """
    Parse a registry version argument: the WHOLE value is digits, with an optional ``v``.

    ``int()`` would accept ``'0'`` and the TypeScript CLI's ``parseInt`` once
    read ``'3.5'`` as 3: a typo must never address a neighbouring version.
    Mirrors ``versionArgument`` in the TypeScript CLI (``3`` and ``v3``).

    Args:
        text: The argument as typed.

    Returns:
        The positive registry version.

    Raises:
        argparse.ArgumentTypeError: Anything else.
    """
    match = re.fullmatch(r'v?(\d+)', text.strip(), re.IGNORECASE)
    if match is None or int(match.group(1)) < 1:
        raise argparse.ArgumentTypeError(f"invalid version '{text}': name the registry version number, e.g. 3")
    return int(match.group(1))


def _add_json_arg(parser: argparse.ArgumentParser) -> None:
    """
    Add the shared ``--json`` option: bare for JSON on stdout, ``--json=FILE`` for a file.

    The value is optional, so argparse alone would take the next argument as
    the file; ``_Parser.parse_known_args`` reads a bare ``--json`` as
    ``--json=-`` before argparse sees it.

    Args:
        parser: The subcommand parser to extend.
    """
    parser.add_argument(
        _JSON_FLAG,
        nargs='?',
        const='-',
        default=None,
        metavar='FILE',
        help='Output the result as a JSON value: --json on stdout, --json=FILE to FILE',
    )


def setup_parser() -> argparse.ArgumentParser:
    """
    Build the argument parser with every command group registered.

    Returns:
        The configured root parser.
    """
    parser = _Parser(
        description='RocketRide Unified Pipeline and File Management CLI',
        epilog='Use "rocketride <command> --help" for command-specific help',
    )
    # __version__ is read from the installed package metadata ('' when not installed).
    # Resolved here, not at import, so tooling that loads this module through a
    # bare stub package (scripts/validate-cli-docs.py) can still build the parser.
    try:
        from .. import __version__
    except ImportError:
        __version__ = ''
    parser.add_argument('--version', action='version', version=f'%(prog)s {__version__ or "unknown"}')
    subparsers = parser.add_subparsers(dest='command', help='Available commands', metavar='COMMAND')

    # ── init ─────────────────────────────────────────────────────────────
    init_parser = subparsers.add_parser(
        'init', help='Initialize this workspace: sign in, vendor platform packages, install agent docs and skills'
    )
    _add_connection_args(init_parser)
    init_parser.add_argument(
        '--no-deploy', dest='deploy', action='store_false', help='Do not configure a deploy target'
    )
    init_parser.add_argument(
        '--no-install', dest='install', action='store_false', help='Skip the workspace install after vendoring'
    )
    init_parser.add_argument(
        '--no-skills',
        dest='skills',
        action='store_false',
        help='Do not install the agent skills into .claude/skills and .agents/skills',
    )

    # ── login ────────────────────────────────────────────────────────────
    login_parser = subparsers.add_parser(
        'login', help='(Re-)authenticate against a server and save credentials to .env'
    )
    _add_connection_args(login_parser)
    login_parser.add_argument(
        '--deploy',
        dest='deploy_pair',
        action='store_true',
        help='Re-authenticate the deployment pair (ROCKETRIDE_DEPLOY_*) instead',
    )
    login_parser.add_argument(
        '--no-deploy', dest='deploy', action='store_false', help='Do not mirror the credentials into the deploy pair'
    )

    # ── status ───────────────────────────────────────────────────────────
    status_parser = subparsers.add_parser(
        'status',
        help='Check the development connection: server, API key and signed-in account (exit 1 when one fails)',
        description=(
            'Check the development connection (ROCKETRIDE_URI / ROCKETRIDE_APIKEY): the server, the API key '
            'and the account it signs in as; changes nothing and exits 1 when a check fails.'
        ),
    )
    _add_connection_args(status_parser)

    # ── list ─────────────────────────────────────────────────────────────
    list_parser = subparsers.add_parser('list', help='List all active tasks')
    _add_connection_args(list_parser)

    # ── start ────────────────────────────────────────────────────────────
    start_parser = subparsers.add_parser('start', help='Start a new pipeline')
    _add_connection_args(start_parser)
    start_parser.add_argument(
        '--pipeline',
        default=os.getenv('ROCKETRIDE_PIPELINE'),
        help='Path to pipeline configuration file (can use ROCKETRIDE_PIPELINE in .env or env var)',
    )
    start_parser.add_argument(
        '--token',
        help=(
            "Override the pipeline-id segment of the run's address (the pipeline's project_id): "
            'the run is addressed developerId.<token>.source; not a credential'
        ),
    )
    start_parser.add_argument(
        '--threads', type=positive_count, default=4, help='Number of threads (default: %(default)s)'
    )
    start_parser.add_argument(
        '--args', dest='pipeline_args', action='extend', nargs='+', help='Additional pipeline arguments'
    )

    # ── stop ─────────────────────────────────────────────────────────────
    stop_parser = subparsers.add_parser('stop', help='Stop a running task')
    _add_connection_args(stop_parser)
    stop_parser.add_argument(
        '--token',
        default=os.getenv('ROCKETRIDE_TOKEN'),
        help='Task token to stop (can use ROCKETRIDE_TOKEN in .env or env var)',
    )

    # ── upload ───────────────────────────────────────────────────────────
    upload_parser = subparsers.add_parser('upload', help='Upload files using --pipeline or an existing task token')
    _add_connection_args(upload_parser)
    upload_parser.add_argument('files', nargs='+', help='Files, wildcards, or directories to upload')
    upload_parser.add_argument(
        '--pipeline',
        default=os.getenv('ROCKETRIDE_PIPELINE'),
        help='Pipeline file to start new task (can use ROCKETRIDE_PIPELINE in .env or env var)',
    )
    upload_parser.add_argument(
        '--token',
        default=os.getenv('ROCKETRIDE_TOKEN'),
        help='Existing task token to use for uploads (can use ROCKETRIDE_TOKEN in .env or env var)',
    )
    upload_parser.add_argument(
        '--threads', type=positive_count, default=4, help='Number of threads (default: %(default)s)'
    )
    upload_parser.add_argument(
        '--max-concurrent',
        dest='max_concurrent',
        type=positive_count,
        default=5,
        help='Maximum number of concurrent file uploads (default: %(default)s)',
    )
    upload_parser.add_argument(
        '--args', dest='pipeline_args', action='extend', nargs='+', help='Additional pipeline arguments'
    )

    # ── validate ─────────────────────────────────────────────────────────
    validate_parser = subparsers.add_parser(
        'validate',
        help='Validate pipeline files without executing them',
        epilog=(
            'Exit codes: 0 = all files valid; 1 = at least one file failed validation; '
            '2 = usage error, connection failure, or no file could be processed at all '
            '(no file received a server validation verdict).'
        ),
    )
    _add_connection_args(validate_parser)
    validate_parser.add_argument('files', nargs='+', help='Pipeline .pipe files or glob patterns to validate')
    validate_parser.add_argument('--source', default=None, help='Override source component ID for validation')

    # ── otel ─────────────────────────────────────────────────────────────
    # A long-running foreground bridge: it streams to an OTLP collector and
    # emits no JSON result, so it takes the connection args without the
    # shared --json[=FILE] option.
    otel_parser = subparsers.add_parser(
        'otel',
        help='Export pipeline traces and metrics to an OpenTelemetry collector',
        epilog=(
            "Requires the OpenTelemetry extra: pip install 'rocketride[otel]'. "
            'Exit codes: 0 = graceful shutdown; 1 = unexpected failure; 2 = missing extra, '
            'refused cleartext credential transport, or startup connection failure.'
        ),
    )
    _add_connection_args(otel_parser, json_arg=False)

    # OTLP endpoint base URL (signal paths are appended automatically)
    otel_parser.add_argument(
        '--endpoint',
        default=None,
        help='OTLP endpoint base URL (default: OTEL_EXPORTER_OTLP_ENDPOINT or http://localhost:4318)',
    )

    # OTLP transport protocol
    otel_parser.add_argument(
        '--protocol',
        choices=['http', 'grpc'],
        default='http',
        help='OTLP transport protocol (default: %(default)s)',
    )

    # service.name resource attribute
    otel_parser.add_argument(
        '--service-name',
        dest='service_name',
        default=None,
        help='service.name resource attribute (default: OTEL_SERVICE_NAME or rocketride-engine)',
    )

    # OTLP headers for collector authentication (Langfuse, LangSmith, ...)
    otel_parser.add_argument(
        '--headers',
        default=None,
        help='OTLP headers as comma-separated key=value pairs (default: OTEL_EXPORTER_OTLP_HEADERS)',
    )

    # Privacy gate: payload content is excluded from spans by default
    otel_parser.add_argument(
        '--include-content',
        dest='include_content',
        action='store_true',
        help='Include pipeline payload content in spans, size-capped (default: content excluded)',
    )

    # Transport-security opt-out for the cleartext-credential guard
    otel_parser.add_argument(
        '--insecure',
        action='store_true',
        help='Allow exporting OTLP credentials (headers or endpoint-URL credentials) over cleartext transport to a '
        'non-loopback collector (default: refuse; also ROCKETRIDE_OTEL_ALLOW_INSECURE=1)',
    )

    # Metrics toggle: traces-only export
    otel_parser.add_argument(
        '--no-metrics',
        dest='no_metrics',
        action='store_true',
        help='Disable metrics export; export traces only',
    )

    # Informational only: the bridge cannot set the trace level of runs
    # it did not start (pipelineTraceLevel is an execute-time argument)
    otel_parser.add_argument(
        '--trace-level',
        dest='trace_level',
        choices=['none', 'metadata', 'summary', 'full'],
        default=None,
        help='Informational only: FLOW spans require runs started with pipelineTraceLevel; '
        'the bridge cannot change the trace level of running tasks',
    )

    # ── diff ─────────────────────────────────────────────────────────────
    # This command is intentionally *local only*: it never contacts the engine
    # or the network, so it does NOT take the shared --uri/--apikey connection
    # arguments (_add_connection_args) that every other command uses, and its
    # --json is a plain format flag rather than the shared --json[=FILE].
    diff_parser = subparsers.add_parser(
        'diff',
        help='Semantic diff of two .pipe pipeline files (local; no server)',
        description=(
            'Compare two RocketRide .pipe pipeline files semantically, surfacing node, '
            'edge, and config changes while ignoring canvas layout noise (the per-node '
            '"ui" block and top-level "viewport"). This command runs entirely locally '
            'and never connects to the engine or network, so it takes no '
            '--uri/--apikey arguments.'
        ),
        epilog=(
            'Exit codes: 0 = no semantic changes (or --exit-zero); 1 = semantic changes found; '
            '2 = usage error, or an unreadable/unparseable file or bad git ref.'
        ),
    )
    diff_parser.add_argument(
        'paths',
        nargs='*',
        metavar='FILE',
        help='Two pipe files to compare (old new), or a single FILE when using --git',
    )
    diff_parser.add_argument(
        '--git',
        metavar='REF',
        help='Diff the working-tree FILE against this git ref (via "git show REF:FILE")',
    )
    diff_parser.add_argument(
        '--include-layout',
        action='store_true',
        help='Include layout churn (per-node "ui" blocks and top-level "viewport") ignored by default',
    )

    # --json and --markdown select mutually exclusive output formats.
    diff_format_group = diff_parser.add_mutually_exclusive_group()
    diff_format_group.add_argument(
        '--json',
        action='store_true',
        help='Emit the diff as a single JSON document to stdout',
    )
    diff_format_group.add_argument(
        '--markdown',
        action='store_true',
        help='Emit the diff as compact, PR-comment-friendly Markdown to stdout',
    )

    diff_parser.add_argument(
        '--exit-zero',
        action='store_true',
        help='Always exit 0 on a successful run, even when changes are found (non-gating)',
    )

    # ── profile ──────────────────────────────────────────────────────────
    # Number options stay strings here: profile.py validates them, with the
    # same messages and exit code as the TypeScript CLI (argparse would exit 2)
    profile_parser = subparsers.add_parser('profile', help='Profile the server process or a pipeline')
    profile_subparsers = profile_parser.add_subparsers(
        dest='profile_subcommand', help='Profile commands', metavar='COMMAND'
    )
    # Unlike the task commands, no ROCKETRIDE_TOKEN default: a missing --token
    # means the server process, and the environment must not switch that silently
    token_help = 'Task token of the pipeline to profile (default: the server process)'
    session_help = 'Session name shown in the report (default: session_<timestamp>)'

    p_start = profile_subparsers.add_parser(
        'start', help='Start profiling a pipeline and return; stop it with profile stop'
    )
    _add_connection_args(p_start)
    p_start.add_argument('--token', help='Task token of the pipeline to profile (required)')
    p_start.add_argument('--session', help=session_help)

    p_stop = profile_subparsers.add_parser('stop', help='Stop profiling a pipeline')
    _add_connection_args(p_stop)
    p_stop.add_argument('--token', help='Task token of the pipeline being profiled (required)')

    p_run = profile_subparsers.add_parser(
        'run', help='Profile until Ctrl+C or --duration, then stop; the way to profile the server process'
    )
    _add_connection_args(p_run)
    p_run.add_argument('--token', help=token_help)
    p_run.add_argument('--session', help=session_help)
    p_run.add_argument('--duration', help='Stop after this many seconds (default: at Ctrl+C)')

    p_status = profile_subparsers.add_parser('status', help='Show whether a profiling session is active')
    _add_connection_args(p_status)
    p_status.add_argument('--token', help=token_help)

    p_list = profile_subparsers.add_parser(
        'list', help='Show the profiling status of the server process and of every task'
    )
    _add_connection_args(p_list)
    p_list.add_argument('--active', action='store_true', help='Only the processes being profiled')

    p_report = profile_subparsers.add_parser('report', help='Print the text report of the last session')
    _add_connection_args(p_report)
    p_report.add_argument('--token', help=token_help)

    p_threads = profile_subparsers.add_parser('threads', help='List the threads of the last session, busiest first')
    _add_connection_args(p_threads)
    p_threads.add_argument('--token', help=token_help)

    p_tree = profile_subparsers.add_parser('tree', help='Print the call tree of the last session')
    _add_connection_args(p_tree)
    p_tree.add_argument('--token', help=token_help)
    p_tree.add_argument('--thread', help="Thread id from the ID column of 'profile threads' (default: all threads)")
    p_tree.add_argument(
        '--min-pct',
        dest='min_pct',
        default='0.1',
        help='Hide calls below this share of the total time (default: %(default)s)',
    )
    p_tree.add_argument('--max-depth', dest='max_depth', default='50', help='Maximum tree depth (default: %(default)s)')
    p_tree.add_argument(
        '--include-system',
        dest='include_system',
        action=argparse.BooleanOptionalAction,
        default=True,
        help='Keep stdlib and other system functions; --no-include-system hides them, keeping the project code they call',
    )

    # ── store ────────────────────────────────────────────────────────────
    store_parser = subparsers.add_parser('store', help='File store operations')
    store_subparsers = store_parser.add_subparsers(dest='store_subcommand', help='Store commands', metavar='COMMAND')

    dir_parser = store_subparsers.add_parser('dir', help='List directory contents')
    _add_connection_args(dir_parser)
    dir_parser.add_argument('path', nargs='?', default='', help='Directory path (default: root)')

    type_parser = store_subparsers.add_parser('type', help='Display file contents')
    _add_connection_args(type_parser)
    type_parser.add_argument('path', help='File path')

    write_parser = store_subparsers.add_parser('write', help='Write a file')
    _add_connection_args(write_parser)
    write_parser.add_argument('path', help='File path')
    write_group = write_parser.add_mutually_exclusive_group(required=True)
    write_group.add_argument('--file', help='Local file to upload')
    write_group.add_argument('--content', help='Inline text content')

    rm_parser = store_subparsers.add_parser('rm', help='Delete a file')
    _add_connection_args(rm_parser)
    rm_parser.add_argument('path', help='File path')

    mkdir_parser = store_subparsers.add_parser('mkdir', help='Create a directory')
    _add_connection_args(mkdir_parser)
    mkdir_parser.add_argument('path', help='Directory path')

    stat_parser = store_subparsers.add_parser('stat', help='Get file/directory metadata')
    _add_connection_args(stat_parser)
    stat_parser.add_argument('path', help='File or directory path')

    # ── app ──────────────────────────────────────────────────────────────
    app_parser = subparsers.add_parser('app', help='App lifecycle operations')
    app_subparsers = app_parser.add_subparsers(dest='app_subcommand', help='App commands', metavar='COMMAND')

    app_deploy_parser = app_subparsers.add_parser(
        'deploy', help="Pack an app folder's source and deploy it as the next registry version"
    )
    _add_deploy_connection_args(app_deploy_parser)
    app_deploy_parser.add_argument('folder', help='App folder to pack and deploy')
    app_deploy_parser.add_argument(
        '--workspace', help='Workspace root the zip is rooted at (default: current directory)'
    )
    app_deploy_parser.add_argument('--comment', help='What-changed note kept in the registry')
    app_deploy_parser.add_argument(
        '--publish',
        metavar='TARGET',
        help='After the server build finishes, publish to @me, @<team>, =team/<tid>, @org or @public',
    )
    app_deploy_parser.add_argument('--verbose', action='store_true', help='Narrate every pack step')

    app_create_parser = app_subparsers.add_parser(
        'create', help='Scaffold a new app under ./apps/<slug>-ui (same templates as the App Builder wizard)'
    )
    _add_connection_args(app_create_parser)
    app_create_parser.add_argument('slug', help='App slug')
    app_create_parser.add_argument('--template', default='Blank', help='Template: Blank or Dashboard')
    app_create_parser.add_argument('--name', help='Display name (default: title-cased slug)')
    app_create_parser.add_argument('--sidebar', action='store_true', help='Two-column layout with a navigation sidebar')
    app_create_parser.add_argument(
        '--no-status-footer', dest='status_footer', action='store_false', help='Omit the bottom status bar'
    )
    app_create_parser.add_argument(
        '--doc-tabs', dest='doc_tabs', action='store_true', help='Document tab strip (Documents + DocTabs)'
    )
    app_create_parser.add_argument('--workspace', help='Workspace root (default: current directory)')
    app_create_parser.add_argument(
        '--no-install', dest='install', action='store_false', help='Skip the workspace pnpm install'
    )

    app_verify_parser = app_subparsers.add_parser(
        'verify', help='Pre-check an app folder for deploy: manifest, id grammar, assets, includes, pack dry run'
    )
    _add_json_arg(app_verify_parser)
    app_verify_parser.add_argument('folder', help='App folder to verify')
    app_verify_parser.add_argument(
        '--workspace', help='Workspace root the pack would be rooted at (default: current directory)'
    )

    # ── pipe ─────────────────────────────────────────────────────────────
    pipe_parser = subparsers.add_parser('pipe', help='Pipeline workspace operations (deploying: rocketride deploy)')
    pipe_subparsers = pipe_parser.add_subparsers(dest='pipe_subcommand', help='Pipe commands', metavar='COMMAND')

    pipe_new_parser = pipe_subparsers.add_parser(
        'new',
        help='Scaffold a new pipeline under ./pipelines/<id>/: the .pipe with its store block, README.md and assets/',
    )
    _add_json_arg(pipe_new_parser)
    pipe_new_parser.add_argument('id', help='Pipeline id: one dot-free segment of letters, digits, _ or -')
    pipe_new_parser.add_argument('--name', help='Display name (default: the id)')
    pipe_new_parser.add_argument('--dir', help='Pipelines directory, relative to the workspace (default: pipelines)')
    pipe_new_parser.add_argument('--workspace', help='Workspace root (default: current directory)')

    # ── deploy ───────────────────────────────────────────────────────────
    deploy_parser = subparsers.add_parser('deploy', help='Deploy lifecycle operations (deployment target)')
    deploy_subparsers = deploy_parser.add_subparsers(
        dest='deploy_subcommand', help='Deploy commands', metavar='COMMAND'
    )

    d_add = deploy_subparsers.add_parser(
        'add',
        help='Deploy a pipeline (.pipe) or a node package as the next registry version (activates nothing without --deploy-to)',
    )
    _add_deploy_connection_args(d_add)
    d_add.add_argument('file', help='The .pipe file, or a node package JSON')
    d_add.add_argument('--kind', default='pipe', help='Artifact kind: pipe or node (default: %(default)s)')
    d_add.add_argument('--comment', help='What-changed note kept in the registry')
    d_add.add_argument('--deploy-to', dest='deploy_to', help='Also point this team at the new version in the same call')

    d_list = deploy_subparsers.add_parser('list', help='List deployments')
    _add_deploy_connection_args(d_list)
    d_list.add_argument('--team', help='Scope to one team')

    d_get = deploy_subparsers.add_parser('get', help="Show one deployment's state")
    _add_deploy_connection_args(d_get)
    d_get.add_argument('project', help='Project id')
    d_get.add_argument('--team', default='', help='Team the deployment belongs to')

    d_versions = deploy_subparsers.add_parser('versions', help="List a project's registry versions")
    _add_deploy_connection_args(d_versions)
    d_versions.add_argument('project', help='Project id')

    d_history = deploy_subparsers.add_parser('history', help="Show a project's deploy/publish audit trail")
    _add_deploy_connection_args(d_history)
    d_history.add_argument('project', help='Project id')
    d_history.add_argument('--team', help='Scope to one team')

    # The version is positional, as on 'artifact' and 'delete': the TypeScript
    # CLI's program takes --version anywhere on the line (it prints the CLI's own)
    d_failures = deploy_subparsers.add_parser(
        'failures', help="Show why a project's deployed engine failed or its schedule was refused"
    )
    _add_deploy_connection_args(d_failures)
    d_failures.add_argument('project', help='Project id')
    d_failures.add_argument(
        'version', nargs='?', type=_registry_version, help='Registry version to read (3 or v3; default: every version)'
    )

    d_publish = deploy_subparsers.add_parser(
        'publish', help='Bind a team to a registry version (first publish, update, promote, rollback)'
    )
    _add_deploy_connection_args(d_publish)
    d_publish.add_argument('project', help='Project id')
    d_publish.add_argument('version', type=_registry_version, help='Registry version number')
    d_publish.add_argument('--team', default='', help='Team to bind')

    d_run = deploy_subparsers.add_parser('run', help="Trigger a deployment's source to run now")
    _add_deploy_connection_args(d_run)
    d_run.add_argument('project', help='Project id')
    d_run.add_argument('source', help='Source component id')
    d_run.add_argument('--team', default='', help='Team whose deployment runs')

    d_artifact = deploy_subparsers.add_parser('artifact', help="Fetch one registry version's artifact JSON")
    _add_deploy_connection_args(d_artifact)
    d_artifact.add_argument('project', help='Project id')
    d_artifact.add_argument('version', type=_registry_version, help='Registry version number')

    d_interfaces = deploy_subparsers.add_parser(
        'interfaces',
        help='The callable nodes of the publication that answers an address, by classType (no engine started)',
    )
    _add_deploy_connection_args(d_interfaces)
    d_interfaces.add_argument(
        'address',
        help='Pipe address: [<root>/]developerId.pipelineId[.source]; a root (@<team>/, =team/<tid>/) reads one rung',
    )

    for verb, help_text in (
        ('enable', 'Enable a disabled deployment'),
        ('disable', 'Disable a deployment (whole-deployment kill switch)'),
        ('remove', 'Remove a deployment (registry versions and audit history survive)'),
    ):
        verb_parser = deploy_subparsers.add_parser(verb, help=help_text)
        _add_deploy_connection_args(verb_parser)
        verb_parser.add_argument('project', help='Project id')
        verb_parser.add_argument('--team', default='', help='Team the deployment belongs to')

    d_delete = deploy_subparsers.add_parser(
        'delete',
        help='Delete one deployed version from the server (refused while a rung pins it, in review, or building)',
    )
    _add_deploy_connection_args(d_delete)
    d_delete.add_argument('project', help='Project id (a pipe id or an app id)')
    d_delete.add_argument('version', type=_registry_version, help='Registry version to delete (3 or v3)')
    d_delete.add_argument('--yes', action='store_true', help='Skip the confirmation (required when not on a terminal)')

    d_log = deploy_subparsers.add_parser('log', help="Read an app version's build log")
    _add_deploy_connection_args(d_log)
    d_log.add_argument('app_id', help='App id')
    d_log.add_argument('version', type=_registry_version, help='Registry version number')

    d_schedule = deploy_subparsers.add_parser('schedule', help='Per-source schedule operations')
    schedule_subparsers = d_schedule.add_subparsers(
        dest='schedule_subcommand', help='Schedule commands', metavar='COMMAND'
    )

    s_set = schedule_subparsers.add_parser('set', help="Set a source's schedule (5-field cron), or 'none' to clear it")
    _add_deploy_connection_args(s_set)
    s_set.add_argument('project', help='Project id')
    s_set.add_argument('source', help='Source component id')
    s_set.add_argument('cron', help="5-field cron expression, or 'none'")
    s_set.add_argument('--team', default='', help='Team the deployment belongs to')
    s_set.add_argument('--ttl', type=positive_count, help='Run window in seconds (fixed window)')

    for verb, help_text in (
        ('pause', "Pause a source's schedule (cron/ttl kept, never fires)"),
        ('resume', "Resume a source's paused schedule"),
    ):
        verb_parser = schedule_subparsers.add_parser(verb, help=help_text)
        _add_deploy_connection_args(verb_parser)
        verb_parser.add_argument('project', help='Project id')
        verb_parser.add_argument('source', help='Source component id')
        verb_parser.add_argument('--team', default='', help='Team the deployment belongs to')

    s_preview = schedule_subparsers.add_parser(
        'preview', help='Validate a cron expression and show its next occurrences'
    )
    _add_deploy_connection_args(s_preview)
    s_preview.add_argument('cron', help='5-field cron expression')
    s_preview.add_argument(
        '--count', type=positive_count, default=5, help='Number of occurrences to show (default: %(default)s)'
    )

    return parser


async def _dispatch(args) -> int:
    """
    Route the parsed arguments to the command implementation.

    Args:
        args: Parsed argparse namespace.

    Returns:
        Exit code.
    """
    # Imported here so `rocketride --help` stays fast and .env is loaded
    from .commands.app import run_app
    from .commands.auth import run_init, run_login, run_status
    from .commands.deploy import run_deploy
    from .commands.diff import run_diff
    from .commands.otel import run_otel
    from .commands.pipe import run_pipe
    from .commands.profile import run_profile
    from .commands.store import run_store
    from .commands.tasks import run_list, run_start, run_stop, run_upload
    from .commands.validate import run_validate

    if args.command == 'init':
        return await run_init(args)
    if args.command == 'login':
        return await run_login(args)
    if args.command == 'status':
        return await run_status(args)
    if args.command == 'list':
        return await run_list(args)
    if args.command == 'start':
        return await run_start(args)
    if args.command == 'stop':
        return await run_stop(args)
    if args.command == 'upload':
        return await run_upload(args)
    if args.command == 'validate':
        return await run_validate(args)
    if args.command == 'otel':
        return await run_otel(args)
    if args.command == 'diff':
        return await run_diff(args)
    if args.command == 'profile':
        if not getattr(args, 'profile_subcommand', None):
            print(
                'Error: Profile subcommand is required (start, stop, run, status, list, report, threads, tree)',
                file=sys.stderr,
            )
            return 2
        return await run_profile(args)
    if args.command == 'store':
        if not getattr(args, 'store_subcommand', None):
            print('Error: Store subcommand is required (dir, type, write, rm, mkdir, stat)', file=sys.stderr)
            return 2
        return await run_store(args)
    if args.command == 'app':
        if not getattr(args, 'app_subcommand', None):
            print('Error: App subcommand is required (create, deploy, verify)', file=sys.stderr)
            return 2
        return await run_app(args)
    if args.command == 'pipe':
        if not getattr(args, 'pipe_subcommand', None):
            print('Error: Pipe subcommand is required (new)', file=sys.stderr)
            return 2
        return await run_pipe(args)
    if args.command == 'deploy':
        if not getattr(args, 'deploy_subcommand', None):
            print(
                'Error: Deploy subcommand is required (add, list, get, versions, history, failures, publish, run, artifact, enable, disable, remove, delete, log, schedule)',
                file=sys.stderr,
            )
            return 2
        if args.deploy_subcommand == 'schedule' and not getattr(args, 'schedule_subcommand', None):
            print('Error: Schedule subcommand is required (set, pause, resume, preview)', file=sys.stderr)
            return 2
        return await run_deploy(args)
    print(f'Unknown command: {args.command}', file=sys.stderr)
    return 1


# Commands that never connect to the engine and read no configuration.
_LOCAL_ONLY_COMMANDS = frozenset({'diff'})


def _is_local_only_command(argv: list) -> bool:
    """
    Report whether ``argv`` (without the program name) runs a local-only command.

    The top-level parser defines no options that take a value, so the first
    argument that is not an option is the command name.
    """
    command = next((arg for arg in argv if not arg.startswith('-')), None)
    return command in _LOCAL_ONLY_COMMANDS


def main() -> None:
    """
    Entry point for the CLI application.

    Loads the workspace ``.env`` (real environment wins) unless the command
    is local-only, parses the command line, dispatches, and exits with the
    command's code.
    """
    # Tolerate Unicode output on non-Unicode consoles, which would otherwise
    # abort the command with UnicodeEncodeError.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='replace')
        except (AttributeError, ValueError, OSError):
            # Stream is not a reconfigurable text wrapper; nothing to relax
            pass

    # The workspace .env must be in os.environ BEFORE the parser is
    # built — argparse defaults read it at construction time. Local-only
    # commands take no configuration, so they skip it: a .env they would not
    # use must not be able to change what they compare or break them. That
    # includes a NO_COLOR set only in the .env, which `diff` therefore ignores
    # (a NO_COLOR in the shell still applies).
    if not _is_local_only_command(sys.argv[1:]):
        load_dot_env()

    parser = setup_parser()
    args = parser.parse_args()

    if not args.command:
        parser.print_help(sys.stderr)
        sys.exit(2)

    try:
        exit_code = asyncio.run(_dispatch(args))
        sys.exit(exit_code)
    except KeyboardInterrupt:
        print('\nOperation interrupted by user', file=sys.stderr)
        sys.exit(130)


if __name__ == '__main__':
    main()
