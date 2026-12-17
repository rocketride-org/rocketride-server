# =============================================================================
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
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
# FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
# DEALINGS IN THE SOFTWARE.
# =============================================================================

"""
``rocketride agent ask`` — one prompt in, the answer out.

The command line's door to an agent: a question to a published pipeline by
address, or to a local ``.pipe`` under the caller's own ``@spec`` control.
Both go through ``submit``, the server's one-request door, so neither form
starts a run and tears it down: the control it answers on expires on its own
idle ttl, and a second ask reuses it.

What the prompt is sent AS comes from the source itself: one that declares
the ``questions`` lane is sent a question, one that declares ``text`` is sent
the text, and one that declares neither is refused by name. A source that is
not caller-driven (a scan, a listener) is refused too, saying what it is,
whether it is published or in a local ``.pipe``.

Kept in exact parity with the TypeScript CLI's ``src/cli/commands/agent.ts``.
"""

import json
from typing import Any, Dict, List, Optional, Sequence, Union

from ..utils.common import connect_client, run_cli_command
from ..utils.config import load_pipeline_config
from ..utils.output import Output

# ==== Constants ===============================================================

#: The kinds a caller may send to: the work arrives through the server.
CALLER_DRIVEN = frozenset({'request', 'dispatched'})

#: The lane a prompt prefers, and what each is sent as.
QUESTION_LANE = 'questions'
TEXT_LANE = 'text'

#: The MIME type that puts a prompt on the ``questions`` lane.
QUESTION_MIME = 'application/rocketride-question'

#: What a source that reads neither lane is told.
NO_LANE = 'reads neither questions nor text, so there is nothing to ask it'

#: The ways work reaches a source, as a service declares them; any other
#: value, or none, is a scan (the server's ``interfaces.source_kind``).
SOURCE_KINDS = frozenset({'request', 'listener', 'scan', 'dispatched'})

#: The classType word of a tool: a source carrying it is entered by tool calls.
TOOL_CLASS_TYPE = 'tool'

#: Result types a response node writes as a base64 payload: named, not printed.
MEDIA_RESULTS = frozenset({'image', 'audio', 'video'})


# ==== The rules =================================================================


def prompt_body(lanes: Sequence[str], prompt: str) -> Dict[str, str]:
    """
    How a prompt reaches one source, or why it cannot.

    Args:
        lanes: The lanes the source declares on ``_source``.
        prompt: The question.

    Returns:
        ``{'data', 'mimetype'}`` to send, or ``{'problem'}``.
    """
    # A question is what an agent reads: preferred wherever it is offered
    if QUESTION_LANE in lanes:
        from ...schema.question import Question

        question = Question()
        question.addQuestion(prompt)
        return {'data': question.model_dump_json(), 'mimetype': QUESTION_MIME}
    if TEXT_LANE in lanes:
        return {'data': prompt, 'mimetype': 'text/plain'}
    return {'problem': NO_LANE}


def ask_refusal(source: Optional[Dict[str, Any]]) -> Optional[str]:
    """
    Why a source cannot be asked a question, or None.

    Args:
        source: The source as ``interfaces()`` describes it.

    Returns:
        The refusal, naming what the source is, or None.
    """
    if not source:
        return 'this pipeline has no source to ask'
    name = source.get('name') or 'the source'
    kind = str(source.get('kind') or '')
    if kind not in CALLER_DRIVEN:
        if kind == 'listener':
            return f'"{name}" is a listener source: it waits on its own channel, so a caller does not send to it'
        return f'"{name}" is a scan source: it reads its work itself, so a caller does not send to it'
    if source.get('entry') != 'data':
        return f'"{name}" is entered by tool calls, not by data: use the tool verbs against it'
    return None


def _reject_constant(text: str) -> Any:
    """
    Refuse ``NaN`` and ``Infinity``, which Python's JSON reader takes and JSON does not.

    Args:
        text: The constant as written.

    Raises:
        ValueError: Always.
    """
    raise ValueError(f'{text} is not JSON')


def ask_params(
    given: Optional[Sequence[str]], given_json: Optional[Sequence[str]] = None
) -> Union[Dict[str, Dict[str, Any]], Dict[str, str]]:
    """
    The ``--param name=value`` and ``--param-json name=<json>`` options as one values map.

    A ``--param`` value is the literal text. A ``--param-json`` value is
    parsed as JSON, so a number, a boolean, null, an array, an object or a
    quoted string reaches the pipeline as that type; nothing is guessed
    from the parameter's descriptor.

    Args:
        given: The raw ``--param`` values, in order.
        given_json: The raw ``--param-json`` values, in order.

    Returns:
        ``{'params': {...}}``, or ``{'problem': ...}`` for an entry that is
        not ``name=value``, a ``--param-json`` value that is not JSON, or a
        name both options give.
    """
    params: Dict[str, Any] = {}
    for entry in given or []:
        name, sep, value = str(entry).partition('=')
        if not sep or not name:
            return {'problem': f"--param takes name=value, got '{entry}'"}
        params[name] = value
    literal = set(params)
    for entry in given_json or []:
        name, sep, value = str(entry).partition('=')
        if not sep or not name:
            return {'problem': f"--param-json takes name=<json>, got '{entry}'"}
        if name in literal:
            return {'problem': f"'{name}' is given by both --param and --param-json"}
        try:
            params[name] = json.loads(value, parse_constant=_reject_constant)
        except ValueError:
            return {
                'problem': f"--param-json {name}: '{value}' is not JSON (a string goes in quotes, or through --param)"
            }
    return {'params': params}


def ask_operands(first: Optional[str], second: Optional[str]) -> Dict[str, Optional[str]]:
    """
    The address and the prompt from the command's one or two operands.

    One operand is the prompt (the ``--pipeline`` form); two are the
    address and the prompt.

    Args:
        first: The first operand, or None.
        second: The second operand, or None.

    Returns:
        ``{'address', 'prompt'}``; either may be None.
    """
    if second is None:
        return {'address': None, 'prompt': first}
    return {'address': first, 'prompt': second}


def address_source(target: str) -> Optional[str]:
    """
    The source segment a target names, or None.

    A target is ``[<root>/]developerId.pipelineId[.source][:<version>]``,
    or a control id ``=control/<hex>``, which names no source.

    Args:
        target: The target as typed.

    Returns:
        The third dotted segment, or None for a two-segment address.
    """
    address = str(target).rpartition('/')[2].partition(':')[0]
    segments = address.split('.')
    return segments[2] if len(segments) == 3 and segments[2] else None


def published_source(sources: Optional[Dict[str, Any]], target: str, source_id: Optional[str]) -> Dict[str, Any]:
    """
    The source of a published pipeline a prompt goes to, as ``interfaces()`` describes it.

    ``--source`` first, then the source segment of the address. With
    neither, the pipeline's default: the server's rule is the pipeline's
    own ``source``, else its one Source component, and ``interfaces()``
    lists the sources without marking a default, so only a pipeline with
    one source has a default the command can know.

    Args:
        sources: ``interfaces()``'s ``sources``, by address.
        target: The target as typed.
        source_id: ``--source``, or None.

    Returns:
        ``{'source': <source or None>}``, or ``{'problem', 'hint'}``.
    """
    listed = [s for s in (sources or {}).values() if isinstance(s, dict)]
    wanted = source_id or address_source(target)
    if wanted:
        found = next((s for s in listed if s.get('nodeId') == wanted), None)
        if found is None:
            return {'problem': f'"{wanted}" is not a source of {target}', 'hint': ''}
        return {'source': found}
    if len(listed) > 1:
        names = ', '.join(str(s.get('nodeId')) for s in listed)
        return {
            'problem': f'{target} has several sources ({names}), and which one is its default is not published',
            'hint': 'name one with --source <id>, or as <address>.<source>',
        }
    return {'source': listed[0] if listed else None}


def local_source_component(pipeline: Dict[str, Any], source_id: Optional[str]) -> Dict[str, Any]:
    """
    The component of a local pipeline a prompt goes to.

    ``--source``, then the pipeline's own ``source``, then its one component
    whose config mode is ``Source``: the rule the server applies to the
    same spec (``pipeline.resolve_implied_source``). Never the first
    component by position.

    Args:
        pipeline: The pipeline as loaded from the file.
        source_id: ``--source``, or None.

    Returns:
        ``{'component': {...}}``, or ``{'problem', 'hint'}``.
    """
    components = [c for c in (pipeline.get('components') or []) if isinstance(c, dict)]
    wanted = source_id or pipeline.get('source')
    if wanted:
        component = next((c for c in components if c.get('id') == wanted), None)
        if component is None:
            return {'problem': f'it has no component "{wanted}"', 'hint': ''}
    else:
        marked = [c for c in components if isinstance(c.get('config'), dict) and c['config'].get('mode') == 'Source']
        if len(marked) > 1:
            names = ', '.join(str(c.get('id')) for c in marked)
            return {'problem': f'it has several source components ({names})', 'hint': 'pass --source <id>'}
        if not marked:
            return {
                'problem': 'it names no source component',
                'hint': 'add "source": "<component id>" to the pipeline, or pass --source',
            }
        component = marked[0]
    if not isinstance(component.get('provider'), str) or not component['provider']:
        return {'problem': f'"{component.get("id")}" names no provider', 'hint': ''}
    return {'component': component}


def local_source(component: Dict[str, Any], definition: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    A local source component as ``interfaces()`` would describe it, from its service definition.

    The same reading as the server's ``pipe_sources``: the kind is the
    service's ``sourceKind`` (a scan when it declares none), a source
    whose service is a tool is entered by tool calls, and the lanes are
    those it declares on ``_source``.

    Args:
        component: The source component.
        definition: Its provider's service definition.

    Returns:
        ``{nodeId, name, kind, entry, lanes}``.
    """
    definition = definition if isinstance(definition, dict) else {}
    class_type = definition.get('classType')
    class_types = [class_type] if isinstance(class_type, str) else list(class_type or [])
    invoke = definition.get('invoke')
    tool = TOOL_CLASS_TYPE in class_types or (isinstance(invoke, dict) and TOOL_CLASS_TYPE in invoke)
    kind = definition.get('sourceKind')
    lanes = (definition.get('lanes') or {}).get('_source') if isinstance(definition.get('lanes'), dict) else None
    node_id = str(component.get('id') or '')
    return {
        'nodeId': node_id,
        'name': str(component.get('name') or node_id),
        'kind': kind if kind in SOURCE_KINDS else 'scan',
        'entry': 'tool' if tool else 'data',
        'lanes': [lane for lane in (lanes or []) if isinstance(lane, str) and lane],
    }


def _json_text(value: Any, indent: Optional[int] = None) -> str:
    """
    A value as JSON text, written as the TypeScript CLI's ``JSON.stringify`` writes it.

    Args:
        value: The value.
        indent: Spaces per level, or None for one line.

    Returns:
        The JSON text.
    """
    separators = (',', ': ') if indent else (',', ':')
    return json.dumps(value, indent=indent, separators=separators, ensure_ascii=False, default=str)


def _result_line(value: Any) -> str:
    """
    One result entry as a printed line: text as it is, anything else as JSON.

    Args:
        value: The entry.

    Returns:
        The line, without the blank lines a response node ends its text with.
    """
    return value.rstrip('\n') if isinstance(value, str) else _json_text(value, 2)


def answer_report(body: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    What a close body prints in human mode, and whether the run failed.

    ``answers`` is what an agent's response node returns and is printed
    alone when it is there. A body without answers prints the other
    results its response nodes wrote (``result_types`` names each key and
    its type, so a renamed lane is found too): text, tables, JSON and
    documents as they are, a media payload by name only. A body carrying
    ``error`` failed, whatever else it holds.

    Args:
        body: The close body ``submit`` returned.

    Returns:
        ``{'lines': [...], 'failure': <sentence or None>}``.
    """
    body = body if isinstance(body, dict) else {}
    # Any error value but none, false and '' is a failure: an empty object
    # counts, as it does in the TypeScript CLI, where it is truthy
    error = body.get('error')
    failed = error is not None and error is not False and error != ''
    failure = f'The run failed: {_json_text(error)}' if failed else None
    answers = body.get('answers')
    if isinstance(answers, list) and answers:
        return {'lines': [_result_line(one) for one in answers], 'failure': failure}
    lines: List[str] = []
    types = body.get('result_types')
    for key, kind in types.items() if isinstance(types, dict) else []:
        value = body.get(key)
        if key == 'answers' or value is None or value == [] or value == '':
            continue
        if kind in MEDIA_RESULTS:
            lines.append(f'({kind} result "{key}": see --json)')
            continue
        lines.extend(_result_line(one) for one in (value if isinstance(value, list) else [value]))
    return {'lines': lines, 'failure': failure}


# ==== The verb ==================================================================


async def run_agent(args) -> int:
    """
    Execute one ``agent`` subcommand.

    Args:
        args: Parsed argparse namespace (agent_subcommand + verb args).

    Returns:
        Exit code.
    """

    async def action(out: Output) -> int:
        if args.agent_subcommand != 'ask':
            return out.fail(f'Unknown agent subcommand: {args.agent_subcommand}')

        # One operand is the prompt (with --pipeline), two are the address
        # and the prompt: both are optional to the parser, so either form parses
        operands = ask_operands(getattr(args, 'address', None), getattr(args, 'prompt', None))
        prompt = str(operands['prompt'] or '')
        if not prompt.strip():
            return out.fail('A prompt is required', 'rocketride agent ask <address> "your question"')
        target = operands['address']
        if not target and not args.pipeline:
            return out.fail('Name the agent to ask', 'pass an address, or --pipeline ./pipelines/<id>/<id>.pipe')
        if target and args.pipeline:
            return out.fail('Pass an address or --pipeline, not both')

        parsed = ask_params(getattr(args, 'param', None), getattr(args, 'param_json', None))
        if 'problem' in parsed:
            return out.fail(str(parsed['problem']))
        params: Dict[str, Any] = dict(parsed.get('params') or {})

        # A local pipeline's source is chosen from the file before anything
        # is sent: --source, its own "source", else its one Source component
        pipeline: Optional[Dict[str, Any]] = None
        component: Dict[str, Any] = {}
        source_id = getattr(args, 'source', None)
        if args.pipeline:
            pipeline = load_pipeline_config(args.pipeline)
            picked = local_source_component(pipeline, source_id)
            if 'problem' in picked:
                return out.fail(f'Cannot ask {args.pipeline}: {picked["problem"]}', picked['hint'])
            component = picked['component']

        client = await connect_client(args.uri, args.apikey)

        # Step 1: the source asked, and what the prompt is sent AS — the
        # source's own declared lanes. A local one is described from its
        # service definition, a published one by interfaces(); either is
        # refused here when a caller does not send to it
        if args.pipeline:
            chosen: Optional[Dict[str, Any]] = local_source(
                component, await client.get_service(str(component['provider']))
            )
        else:
            answer = await client.interfaces(str(target))
            picked = published_source((answer or {}).get('sources'), str(target), source_id)
            if 'problem' in picked:
                return out.fail(f'Cannot ask {target}: {picked["problem"]}', picked['hint'])
            chosen = picked['source']
        asked = target or args.pipeline
        refusal = ask_refusal(chosen)
        if refusal:
            return out.fail(f'Cannot ask {asked}: {refusal}')
        body = prompt_body(list((chosen or {}).get('lanes') or []), prompt)
        if 'problem' in body:
            return out.fail(f'Cannot ask {asked}: "{(chosen or {}).get("name")}" {body["problem"]}')

        # Step 2: the request. It runs until the pipeline answers or fails —
        # the server adds no deadline and neither does this command
        streaming = not getattr(args, 'json', None) and not getattr(args, 'quiet', False)
        if streaming:
            out.line('Asking…')

        async def on_sse(event_type: str, data: Dict[str, Any]) -> None:
            """The run's own narration, as it happens: every frame that carries text."""
            text = data.get('text') if isinstance(data.get('text'), str) else data.get('message')
            if isinstance(text, str) and text and event_type != 'error':
                out.line(text)

        answer = await client.submit(
            **({'name': str(target)} if target else {'pipeline': pipeline}),
            **({'source': source_id} if source_id else {}),
            data=body['data'],
            mimetype=body['mimetype'],
            objinfo={'name': 'Prompt'},
            **({'params': params} if params else {}),
            **({'on_sse': on_sse} if streaming else {}),
        )

        # Step 3: the answer: its answers, else its other results. A close
        # body carrying an error is a failed run in every output mode; under
        # --json the whole body is still the result, so a script reads the
        # error from it and the failure from the exit status
        report = answer_report(answer)
        if not getattr(args, 'json', None):
            for line in report['lines']:
                out.line(line)
            if not report['lines'] and not report['failure']:
                out.line('The pipeline produced no answer.')
        if report['failure']:
            out.fail(report['failure'])
            out.result(answer)
            return 1
        out.result(answer)
        return 0

    return await run_cli_command(args, action)
