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
Deploy lifecycle commands: ``deploy add/list/get/versions/history/
failures/publish/run/artifact/enable/disable/remove/delete/source-config/log``
plus the ``deploy schedule`` subgroup.

CLI verbs follow the platform vocabulary — deploy = version to server,
publish = bind to a rung — regardless of SDK method names. Every verb
here targets the DEPLOYMENT connection (ROCKETRIDE_DEPLOY_* pair) and
hard-stops when it is absent: the development connection is never a
deploy fallback. Kept in exact parity with the TypeScript CLI's
``src/cli/commands/deploy.ts``.
"""

import json
import os
import sys
from typing import Any, Dict, Optional, Sequence

from ...deploy_helpers import resolve_team_arg
from ..utils.common import connect_client, prompt_line, run_cli_command
from ..utils.env import NO_DEPLOY_APIKEY_MESSAGE, NO_DEPLOY_TARGET_MESSAGE
from ..utils.formatters import format_when
from ..utils.output import Output
from .agent import ask_params

#: Trace levels a source can run at.
TRACE_LEVELS = ('none', 'metadata', 'summary', 'full')


def stored_params(
    given: Optional[Sequence[str]], given_json: Optional[Sequence[str]], clear: Optional[bool]
) -> Dict[str, Any]:
    """
    The parameter values ``deploy source-config`` stores, from its options.

    ``--param`` and ``--param-json`` replace the stored map with the one
    they give; ``--clear-params`` replaces it with an empty one and takes
    neither of the others; none of the three leaves the stored map as it is.

    Args:
        given: The raw ``--param`` values, or None when not given.
        given_json: The raw ``--param-json`` values, or None.
        clear: Whether ``--clear-params`` was given.

    Returns:
        ``{'params': <map, or None to keep what is stored>}``, or
        ``{'problem': ...}``.
    """
    if clear:
        if given is not None or given_json is not None:
            return {'problem': '--clear-params cannot be combined with --param or --param-json'}
        return {'params': {}}
    if given is None and given_json is None:
        return {'params': None}
    return ask_params(given, given_json)


def _first_set(*values: Any) -> Any:
    """
    The first value that is not None (the TypeScript CLI's ``??`` chain).

    Args:
        *values: The candidates, in order.

    Returns:
        The first one that is not None, or None.
    """
    return next((value for value in values if value is not None), None)


def _with_team_name(deployment: Dict[str, Any]) -> Dict[str, Any]:
    """
    A deployment row with ``teamName`` beside its ``teamId``, as the TypeScript CLI's ``withTeamName`` writes it.

    Args:
        deployment: The row.

    Returns:
        The row, with ``teamName`` (its handle, else its team id) when it has a team.
    """
    if not deployment.get('teamId'):
        return deployment
    return {**deployment, 'teamName': deployment.get('handle') or deployment['teamId']}


def _print_deployment(out: Output, deployment: Dict[str, Any]) -> None:
    """
    Print one deployment row as a compact human line block.

    Args:
        out: The output channel.
        deployment: The row to print.
    """
    line = f'{deployment.get("projectId", "?")}  v{deployment.get("version", "?")}  {deployment.get("state", "?")}  {deployment.get("pipelineName", "")}'
    out.line(line.rstrip())
    if deployment.get('teamId'):
        out.line(f'  Team: {deployment["teamId"]}')
    if deployment.get('deployedAt'):
        out.line(f'  Deployed: {format_when(deployment["deployedAt"])}')


def _print_history_entry(out: Output, entry: Dict[str, Any]) -> None:
    """
    Print one history row; rows are self-describing by contract.

    Args:
        out: The output channel.
        entry: The audit-trail row.
    """
    actor = entry.get('actor') or {}
    who = actor.get('name') or actor.get('email') or ''
    version = f' v{entry["version"]}' if entry.get('version') is not None else ''
    team = f' team {entry["teamId"]}' if entry.get('teamId') else ''
    by = f'  by {who}' if who else ''
    out.line(f'{format_when(entry.get("at"))}  {entry.get("action", "?")}{version}{team}{by}')
    data = entry.get('data') or {}
    if data.get('comment'):
        out.line(f'  {data["comment"]}')
    if data.get('message'):
        out.line(f'  {data["message"]}')


def _print_failure(out: Output, entry: Dict[str, Any]) -> None:
    """
    Print one failure row: when, version, kind and sentence, then the real text or who started the engine.

    Args:
        out: The output channel.
        entry: The failure row (a history row with its ``data`` record).
    """
    data = entry.get('data') or {}
    version = f'  v{entry["version"]}' if entry.get('version') is not None else ''
    more = f'  (and {data["repeated"]} more)' if data.get('repeated') else ''
    out.line(f'{format_when(entry.get("at"))}{version}  {data.get("kind") or "?"}  {data.get("sentence") or ""}{more}')
    if data.get('text'):
        out.line(f'  {data["text"]}')
    elif data.get('startedBy'):
        out.line(f'  Started by {data["startedBy"]}')


async def _connect_deploy(args, out: Output):
    """
    Connect to the deployment target, enforcing the hard stop.

    Args:
        args: Parsed argparse namespace.
        out: The command's output channel.

    Returns:
        The connected client, or None after reporting the stop.
    """
    if not args.uri:
        out.fail(NO_DEPLOY_TARGET_MESSAGE)
        return None
    if not (args.apikey or '').strip():
        out.fail(NO_DEPLOY_APIKEY_MESSAGE)
        return None
    return await connect_client(args.uri, args.apikey)


async def run_deploy(args) -> int:
    """
    Execute one ``deploy`` subcommand.

    Args:
        args: Parsed argparse namespace (deploy_subcommand + verb args).

    Returns:
        Exit code.
    """

    async def action(out: Output) -> int:
        subcommand = args.deploy_subcommand

        # deploy add: push a pipe/node artifact as the next registry version
        if subcommand == 'add':
            if args.kind not in ('pipe', 'node'):
                return out.fail(
                    f"Unknown artifact kind '{args.kind}'",
                    "use 'pipe' or 'node' (apps deploy via 'rocketride app deploy')",
                )
            if not os.path.exists(args.file):
                return out.fail(f'Artifact path not found: {args.file}')
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            if args.kind == 'pipe':
                # A pipeline publishes PER PIPE (plan 9): the .pipe itself,
                # plus the readme, icon and README-referenced files its store
                # block names. The argument names the file, never a folder.
                if os.path.isdir(args.file):
                    return out.fail(
                        f'{args.file} is a folder',
                        'name the pipeline file: rocketride deploy add pipelines/<id>/<id>.pipe',
                    )
                result = await client.deploy.add_pipe(args.file, comment=args.comment, deploy_to=args.deploy_to)
            else:
                with open(args.file, 'rb') as f:
                    data = f.read()
                result = await client.deploy.add(
                    None, kind='node', data=data, comment=args.comment, deploy_to=args.deploy_to
                )
            artifact = result.get('artifact') or {}
            name = f' ({artifact["name"]})' if artifact.get('name') else ''
            out.line(f'Deployed {args.kind} version v{artifact.get("version", "?")}{name}')
            if artifact.get('projectId'):
                out.line(f'Project: {artifact["projectId"]}')
            out.line('Deploying activates nothing - publish a rung to serve it.')
            payload = {key: artifact[key] for key in ('projectId', 'version', 'name') if key in artifact}
            out.result(payload)
            return 0

        if subcommand == 'list':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            envelope = await client.deploy.list(team_id=args.team)
            rows = envelope.get('rows', [])
            if not rows:
                out.line('No deployments found')
            else:
                out.line(f'Found {len(rows)} deployment(s) (of {envelope.get("total", len(rows))}):')
                out.line('')
                for row in rows:
                    _print_deployment(out, row)
                    out.line('')
            out.result({'deployments': rows, 'total': envelope.get('total', len(rows))})
            return 0

        if subcommand == 'get':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            deployment = await client.deploy.get(args.project, args.team or '')
            _print_deployment(out, deployment)
            for source_id, schedule in (deployment.get('schedules') or {}).items():
                state = 'paused' if schedule.get('paused') else ('active' if schedule.get('cron') else 'none')
                trace, debug = schedule.get('traceLevel'), 'on' if schedule.get('debugOut') else 'off'
                detail = f'trace {"full" if trace is None else trace}, debug output {debug}'
                cron = schedule.get('cron')
                out.line(f'  Schedule {source_id}: {"-" if cron is None else cron} ({state}); {detail}')
            out.result({'deployment': deployment})
            return 0

        if subcommand == 'versions':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            envelope = await client.deploy.versions(args.project)
            rows = envelope.get('rows', [])
            if not rows:
                out.line('No versions found')
            else:
                out.line(f'Found {len(rows)} version(s) (of {envelope.get("total", len(rows))}):')
                for row in rows:
                    published_by = row.get('publishedBy') or {}
                    who = published_by.get('name') or published_by.get('email') or ''
                    by = f'  by {who}' if who else ''
                    comment = f'  {row["comment"]}' if row.get('comment') else ''
                    out.line(f'v{row.get("version", "?")}  {format_when(row.get("publishedAt"))}{by}{comment}')
            out.result({'versions': rows, 'total': envelope.get('total', len(rows))})
            return 0

        if subcommand == 'history':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            envelope = await client.deploy.history(args.project, team_id=args.team)
            rows = envelope.get('rows', [])
            if not rows:
                out.line('No history found')
            else:
                for row in rows:
                    _print_history_entry(out, row)
            out.result({'history': rows, 'total': envelope.get('total', len(rows))})
            return 0

        # deploy failures: why a deployed engine failed or a schedule was refused
        if subcommand == 'failures':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            envelope = await client.deploy.failures(args.project, args.version)
            rows = envelope.get('rows', [])
            if not rows:
                out.line('No failures found')
            else:
                for row in rows:
                    _print_failure(out, row)
            out.result({'failures': rows, 'total': envelope.get('total', len(rows))})
            return 0

        # deploy publish: the rung bind. The SDK method is named
        # deploy.deploy for legacy reasons; the CLI verb follows the
        # platform vocabulary.
        if subcommand == 'publish':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            deployment = await client.deploy.deploy(args.project, args.version, args.team or '')
            target = f' to team {args.team}' if args.team else ''
            out.line(f'Published {args.project} v{args.version}{target}.')
            _print_deployment(out, deployment)
            out.result({'deployment': deployment})
            return 0

        if subcommand == 'run':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            result = await client.deploy.run(args.project, args.source, args.team or '')
            token = f' (token {result["token"]})' if result.get('token') else ''
            out.line(f'Run started for {args.project}/{args.source}{token}.')
            out.result(result)
            return 0

        if subcommand == 'artifact':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            artifact = await client.deploy.artifact(args.project, args.version)
            if not out.json_requested:
                sys.stdout.write(json.dumps(artifact, indent=2) + '\n')
            out.result(artifact)
            return 0

        # deploy interfaces: what the publication that answers an address
        # offers a front end — its callable nodes by address and catalog
        # classType (plan 3.6). A pure read on the server; nothing starts.
        if subcommand == 'interfaces':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            answer = await client.interfaces(args.address)
            if not out.json_requested:
                rung = answer.get('rung')
                where = f'@team {answer.get("teamId")}' if rung == 'team' else f'@{rung}'
                version = answer.get('version')
                out.line(
                    f'{answer.get("address")}  {"v" + str(version) if version is not None else "(your run)"}  {where}'
                )
                for pipe_address, by_class in (answer.get('interfaces') or {}).items():
                    out.line(f'  {pipe_address}')
                    for class_type, nodes in by_class.items():
                        names = ', '.join(
                            n['nodeId'] if n.get('name') in (None, '', n['nodeId']) else f'{n["nodeId"]} ({n["name"]})'
                            for n in nodes
                        )
                        out.line(f'    {class_type}: {names}')
            out.result(answer)
            return 0

        if subcommand in ('enable', 'disable', 'remove'):
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            method = getattr(client.deploy, subcommand)
            deployment = await method(args.project, args.team or '')
            out.line(f'Deployment {args.project} {subcommand}d.')
            out.result({'deployment': deployment})
            return 0

        # deploy delete: one deployed version's storage leaves the server.
        # Destructive and final (the number is never reused), so it is
        # confirmed on a terminal and needs --yes anywhere else; the server
        # refuses while a rung pins the version, it is in review, or it builds.
        if subcommand == 'delete':
            return await _run_delete(args, out)

        # deploy source-config: one source's execution settings, and the
        # dispatch a dispatched source's every firing carries
        if subcommand == 'source-config':
            return await _run_source_config(args, out)

        # deploy log: fronts the build.log read verb — error detail for a
        # failed app build lives in the scrubbed build.log beside the artifact
        if subcommand == 'log':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            result = await client.build_log(args.app_id, args.version)
            if not out.json_requested:
                sys.stdout.write((result.get('log') or '') + '\n')
            out.result(result)
            return 0

        if subcommand == 'schedule':
            return await _run_schedule(args, out)

        return out.fail(f'Unknown deploy subcommand: {subcommand}')

    return await run_cli_command(args, action)


async def _run_delete(args, out: Output) -> int:
    """
    Execute ``deploy delete <project> <version>``.

    Confirms on a terminal unless ``--yes`` was given; off a terminal (CI,
    bare ``--json``) ``--yes`` is required, so a script can never delete
    by accident. The server owns the refusals (pinned, in review, building)
    and states them by name.

    Args:
        args: Parsed argparse namespace (project, version, yes).
        out: The command's output channel.

    Returns:
        Exit code.
    """
    label = f'{args.project} v{args.version}'
    if not args.yes:
        if not out.interactive:
            return out.fail(
                f'Deleting {label} needs confirmation',
                'pass --yes to delete without a prompt',
            )
        answer = prompt_line(
            f'Delete {label} from the server? Its storage is removed and the number is never reused [y/N]',
        )
        if answer.strip().lower() not in ('y', 'yes'):
            out.line('Cancelled.')
            out.result({'deleted': False, 'cancelled': True})
            return 1
    client = await _connect_deploy(args, out)
    if client is None:
        return 1
    result = await client.deploy.delete(args.project, args.version)
    out.line(f'Deleted {label} from the server.')
    out.result(result)
    return 0


async def _run_source_config(args, out: Output) -> int:
    """
    Execute ``deploy source-config <project> <source>``: persist one source's trace level and debug output.

    The server stores both settings on every call, so a setting not passed
    keeps the source's current value rather than resetting to its default.
    The stored dispatch (``--payload``, ``--param``, ``--param-json``,
    ``--clear-params``) is written only when given. Kept in exact parity
    with the TypeScript CLI's ``executeDeploySourceConfig``.

    Args:
        args: Parsed argparse namespace (project, source, team, trace_level,
            debug_out, payload, param, param_json, clear_params).
        out: The command's output channel.

    Returns:
        Exit code.
    """
    trace_level = args.trace_level
    if trace_level is not None and trace_level not in TRACE_LEVELS:
        return out.fail(f"Unknown trace level '{trace_level}'", f'use one of: {", ".join(TRACE_LEVELS)}')
    # The DISPATCH a dispatched source's every firing carries (the question,
    # and the parameter values to ask it with). Given means written; absent
    # leaves what is stored, as every other setting here does
    dispatch = stored_params(args.param, args.param_json, args.clear_params)
    if 'problem' in dispatch:
        return out.fail(str(dispatch['problem']))
    params = dispatch['params']

    client = await _connect_deploy(args, out)
    if client is None:
        return 1
    team_id = resolve_team_arg(args.team or '', [])
    # Carry over the setting the user did not pass
    current: Dict[str, Any] = {}
    if trace_level is None or args.debug_out is None:
        deployment = await client.deploy.get(args.project, team_id)
        current = ((deployment or {}).get('schedules') or {}).get(args.source) or {}
    dispatch_kwargs: Dict[str, Any] = {}
    if args.payload is not None:
        dispatch_kwargs['payload'] = args.payload
    if params is not None:
        dispatch_kwargs['params'] = params
    deployment = await client.deploy.set_source_config(
        args.project,
        args.source,
        team_id,
        # An empty level is the deploy default, which the SDKs send as no level
        trace_level=_first_set(trace_level, current.get('traceLevel')) or None,
        debug_out=bool(_first_set(args.debug_out, current.get('debugOut'), False)),
        **dispatch_kwargs,
    )
    config = ((deployment or {}).get('schedules') or {}).get(args.source)
    config = config if isinstance(config, dict) else {}
    shown_trace = _first_set(config.get('traceLevel'), trace_level, 'full')
    shown_debug = 'on' if _first_set(config.get('debugOut'), args.debug_out) else 'off'
    out.line(f'Source {args.project}/{args.source}: trace {shown_trace}, debug output {shown_debug}.')
    if 'payload' in config or 'params' in config:
        names = list((config.get('params') or {}).keys())
        payload = config.get('payload')
        asks = json.dumps(payload, ensure_ascii=False) if payload else '(nothing stored)'
        out.line(f'Each firing asks: {asks}{", with " + ", ".join(names) if names else ""}.')
    out.result({'deployment': _with_team_name(deployment or {})})
    return 0


async def _run_schedule(args, out: Output) -> int:
    """
    Execute one ``deploy schedule`` subcommand.

    Args:
        args: Parsed argparse namespace (schedule_subcommand + verb args).
        out: The command's output channel.

    Returns:
        Exit code.
    """
    subcommand = args.schedule_subcommand

    if subcommand == 'set':
        client = await _connect_deploy(args, out)
        if client is None:
            return 1
        schedule = None if args.cron == 'none' else args.cron
        deployment = await client.deploy.set_schedule(
            args.project, args.source, schedule, args.team or '', ttl=args.ttl
        )
        if schedule:
            out.line(f'Schedule set for {args.project}/{args.source}: {schedule}')
        else:
            out.line(f'Schedule cleared for {args.project}/{args.source}.')
        out.result({'deployment': deployment})
        return 0

    if subcommand in ('pause', 'resume'):
        client = await _connect_deploy(args, out)
        if client is None:
            return 1
        method = client.deploy.pause_schedule if subcommand == 'pause' else client.deploy.resume_schedule
        deployment = await method(args.project, args.source, args.team or '')
        out.line(f'Schedule {subcommand}d for {args.project}/{args.source}.')
        out.result({'deployment': deployment})
        return 0

    if subcommand == 'preview':
        client = await _connect_deploy(args, out)
        if client is None:
            return 1
        preview = await client.deploy.preview(args.cron, args.count)
        if preview.get('valid') is False:
            out.line(f'Invalid: {preview.get("error", "unknown reason")}')
            out.result(preview)
            return 1
        occurrences = preview.get('next') or []
        out.line(f'Valid. Next {len(occurrences)} occurrence(s):')
        for when in occurrences:
            out.line(f'  {format_when(when)}')
        out.result(preview)
        return 0

    out.fail(f'Unknown schedule subcommand: {subcommand}')
    return 1
