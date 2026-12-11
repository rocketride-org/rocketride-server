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
not caller-driven (a scan, a listener) is refused too, saying what it is.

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


def ask_params(given: Optional[Sequence[str]]) -> Union[Dict[str, Dict[str, Any]], Dict[str, str]]:
    """
    The ``--param name=value`` options as a values map.

    Args:
        given: The raw option values, in order.

    Returns:
        ``{'params': {...}}``, or ``{'problem': ...}`` for one that is not
        ``name=value``.
    """
    params: Dict[str, Any] = {}
    for entry in given or []:
        name, sep, value = str(entry).partition('=')
        if not sep or not name:
            return {'problem': f"--param takes name=value, got '{entry}'"}
        params[name] = value
    return {'params': params}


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

        prompt = str(args.prompt or '')
        if not prompt.strip():
            return out.fail('A prompt is required', 'rocketride agent ask <address> "your question"')
        target = getattr(args, 'address', None)
        if not target and not args.pipeline:
            return out.fail('Name the agent to ask', 'pass an address, or --pipeline ./pipelines/<id>/<id>.pipe')
        if target and args.pipeline:
            return out.fail('Pass an address or --pipeline, not both')

        parsed = ask_params(getattr(args, 'param', None))
        if 'problem' in parsed:
            return out.fail(str(parsed['problem']))
        params: Dict[str, Any] = dict(parsed.get('params') or {})

        client = await connect_client(args.uri, args.apikey)

        # Step 1: what the prompt is sent AS — the source's own declared
        # lanes. A local pipeline is read from the file; a published one from
        # interfaces(), which also says whether it may be sent to at all
        pipeline: Optional[Dict[str, Any]] = None
        source_id = getattr(args, 'source', None)
        if args.pipeline:
            pipeline = load_pipeline_config(args.pipeline)
            components: List[Dict[str, Any]] = [
                c for c in (pipeline.get('components') or []) if isinstance(c, dict) and c.get('provider')
            ]
            chosen_id = source_id or pipeline.get('source')
            component = (
                next((c for c in components if c.get('id') == chosen_id), None)
                if chosen_id
                else (components[0] if components else None)
            )
            if not component:
                return out.fail(
                    f'{args.pipeline} names no source component',
                    'add "source": "<component id>" to the pipeline, or pass --source',
                )
            definition = await client.get_service(str(component['provider']))
            lanes = list(((definition or {}).get('lanes') or {}).get('_source') or [])
            if not lanes:
                return out.fail(f'"{component.get("id")}" {NO_LANE}')
        else:
            answer = await client.interfaces(str(target))
            sources = list((answer or {}).get('sources', {}).values())
            chosen = (
                next((s for s in sources if s.get('nodeId') == source_id), None)
                if source_id
                else (sources[0] if sources else None)
            )
            refusal = ask_refusal(chosen)
            if refusal:
                return out.fail(f'Cannot ask {target}: {refusal}')
            lanes = list((chosen or {}).get('lanes') or [])

        body = prompt_body(lanes, prompt)
        if 'problem' in body:
            return out.fail(f'Cannot ask {target or args.pipeline}: {body["problem"]}')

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

        # Step 3: the answer. 'answers' is what a response node returns; a
        # pipeline that answers in another shape prints its close body
        answers = (answer or {}).get('answers')
        if not getattr(args, 'json', None):
            if isinstance(answers, list) and answers:
                for one in answers:
                    out.line(one if isinstance(one, str) else json.dumps(one, indent=2, default=str))
            elif (answer or {}).get('error'):
                return out.fail(f'The run failed: {json.dumps(answer["error"], default=str)}')
            else:
                out.line('The pipeline produced no answer.')
        out.result(answer)
        return 0

    return await run_cli_command(args, action)
