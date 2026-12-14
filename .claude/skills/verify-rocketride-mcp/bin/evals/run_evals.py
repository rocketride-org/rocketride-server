"""Run Manufact-format eval suites against an instance's engines, as the fixture's callers.

Usage: python run_evals.py --suites <dir> --env-file <file> --out <dir>
       (env: RRV_EVAL_TARGETS, a JSON map of caller to {"url", "token"})

An mcp-use MCPAgent does each task with the suite's disallowed tools hidden, a judge model
scores its final answer against the suite's criteria, and the tool calls are checked against
required-tools and disallowed-tools. Ported from the research runner
(rocketride-saas/.verify/manufact-local/scripts/local_evals.py). ANTHROPIC_API_KEY comes from
the environment or, read by this process only, from --env-file.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

# Transcripts never leave this process. LangSmith takes the first of its four tracing switches
# that is set, and mcp-use loads a .env at import without overriding, so set them all, not unset.
os.environ.update(
    MCP_USE_ANONYMIZED_TELEMETRY='false',
    MCP_USE_LANGFUSE='false',
    MCP_USE_LAMINAR='false',
    LANGSMITH_TRACING_V2='false',
    LANGCHAIN_TRACING_V2='false',
    LANGSMITH_TRACING='false',
    LANGCHAIN_TRACING='false',
)

import yaml
from dotenv import dotenv_values
from langchain_anthropic import ChatAnthropic
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from mcp_use import MCPAgent, MCPClient

# List prices per million tokens, input and output (claude-api skill, cached 2026-11-03).
PRICE_PER_MTOK = {'claude-opus-5-5': (4.00, 20.00), 'claude-haiku-5-5': (0.10, 0.50)}
JUDGE_MODEL = 'claude-haiku-5-5'
MAX_STEPS = 12


class Usage(BaseCallbackHandler):
    def __init__(self) -> None:
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    def on_llm_end(self, response, **kwargs) -> None:
        for generations in response.generations:
            for generation in generations:
                meta = getattr(getattr(generation, 'message', None), 'usage_metadata', None) or {}
                self.calls += 1
                self.input_tokens += meta.get('input_tokens', 0)
                self.output_tokens += meta.get('output_tokens', 0)

    def dollars(self, model: str) -> float:
        price_in, price_out = PRICE_PER_MTOK[model]
        return round((self.input_tokens * price_in + self.output_tokens * price_out) / 1e6, 4)

    def tokens(self) -> dict:
        return {'calls': self.calls, 'input': self.input_tokens, 'output': self.output_tokens}


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if isinstance(block, dict) and block.get('type') == 'text':
            parts.append(block.get('text', ''))
        elif hasattr(block, 'text'):
            parts.append(block.text)
    return '\n'.join(p for p in parts if p)


def arg_matches(expected, actual) -> bool:
    if isinstance(expected, dict):
        if 'contains' in expected:
            return actual is not None and str(expected['contains']).lower() in str(actual).lower()
        if 'pattern' in expected:
            return actual is not None and re.search(expected['pattern'], str(actual)) is not None
        if expected.get('any'):
            return not expected.get('require-present') or actual is not None
    return expected == actual


def check_tools(calls: list[dict], suite: dict) -> list[dict]:
    checks = []
    for required in suite.get('required-tools', []):
        name, args = (required, {}) if isinstance(required, str) else (required['name'], required.get('args', {}))
        hit = any(c['name'] == name and all(arg_matches(v, c['args'].get(k)) for k, v in args.items()) for c in calls)
        checks.append({'check': f'required {name} {json.dumps(args) if args else ""}'.strip(), 'passed': hit})
    for name in suite.get('disallowed-tools', []):
        checks.append({'check': f'disallowed {name} not called', 'passed': all(c['name'] != name for c in calls)})
    return checks


def transcript(history) -> list[dict]:
    out = []
    for message in history:
        entry = {'role': message.type, 'content': text_of(message.content)}
        if isinstance(message, AIMessage) and message.tool_calls:
            entry['tool_calls'] = [{'name': c['name'], 'args': c['args']} for c in message.tool_calls]
        if isinstance(message, ToolMessage):
            entry['tool'] = getattr(message, 'name', None)
        out.append(entry)
    return out


async def judge(task: str, criteria: str, answer: str, steps: list[dict], usage: Usage) -> dict:
    llm = ChatAnthropic(model=JUDGE_MODEL, max_tokens=4000, callbacks=[usage])
    run = '\n'.join(
        f'- call {c["name"]} {json.dumps(c["args"])}' if s['role'] == 'ai' else f'  result {s["content"]}'
        for s in steps
        for c in (s.get('tool_calls') or [{}])
        if s['role'] == 'tool' or s.get('tool_calls')
    )
    prompt = (
        "You grade an AI assistant's final answer to a user's task. The assistant used an MCP server's tools.\n"
        f'Task: {task}\nPassing criteria: {criteria}\nTool calls and results, in order:\n{run or "none"}\n'
        f'Final answer:\n<answer>\n{answer}\n</answer>\n'
        'Reply with only a JSON object: {"score": <0 to 1>, "reason": "<one sentence>"}.'
    )
    try:
        reply = await llm.ainvoke([HumanMessage(content=prompt)])
        match = re.search(r'\{.*\}', text_of(reply.content), re.S)
        verdict = json.loads(match.group(0)) if match else {'score': 0, 'reason': 'judge reply was not JSON'}
        return {'score': float(verdict['score']), 'reason': verdict.get('reason')}
    except Exception as exc:
        return {'score': 0.0, 'reason': f'judge failed: {exc!r}'}


async def run_one(target: dict, caller: str, suite: dict, model_id: str) -> dict:
    model = model_id.split('/', 1)[-1]
    agent_usage, judge_usage = Usage(), Usage()
    # A string "auth" is a static bearer. Without it mcp-use falls into OAuth and registers at
    # whatever authorization server the engine advertises.
    client = MCPClient({'mcpServers': {'rocketride': {'url': target['url'], 'auth': target['token']}}})
    agent = MCPAgent(
        llm=ChatAnthropic(model=model, max_tokens=16000),
        client=client,
        max_steps=MAX_STEPS,
        disallowed_tools=suite.get('disallowed-tools', []),
        callbacks=[agent_usage],
    )
    started = time.monotonic()
    error = None
    try:
        await agent.run(suite['task'])
    except Exception as exc:
        error = repr(exc)
    seconds = round(time.monotonic() - started, 1)
    steps = transcript(agent.get_conversation_history())
    await client.close_all_sessions()
    # agent.run() stringifies the whole last message, thinking blocks included; keep only its text.
    answer = next((s['content'] for s in reversed(steps) if s['role'] == 'ai' and s['content']), '')
    calls = [c for s in steps for c in s.get('tool_calls', [])]
    verdict = (
        await judge(suite['task'], suite['judge'], answer, steps, judge_usage)
        if answer
        else {'score': 0, 'reason': error}
    )
    checks = check_tools(calls, suite)
    return {
        'suite': suite['id'],
        'caller': caller,
        'url': target['url'],
        'client': 'mcp-use MCPAgent',
        'model': model_id,
        'judge_model': JUDGE_MODEL,
        'passed': error is None
        and verdict['score'] >= suite.get('threshold', 0.7)
        and all(c['passed'] for c in checks),
        'score': verdict['score'],
        'judge_reason': verdict.get('reason'),
        'tool_checks': checks,
        'tool_calls': [c['name'] for c in calls],
        'seconds': seconds,
        'error': error,
        'answer': answer,
        'agent_tokens': agent_usage.tokens(),
        'judge_tokens': judge_usage.tokens(),
        'dollars': round(agent_usage.dollars(model) + judge_usage.dollars(JUDGE_MODEL), 4),
        'transcript': [{**s, 'content': s['content'][:4000]} if s['role'] == 'tool' else s for s in steps],
    }


def report(results: list[dict], wall: float) -> str:
    lines = [
        '| Task | Caller | Model | Pass | Score | Tool calls | Seconds | Dollars |',
        '| --- | --- | --- | --- | --- | --- | --- | --- |',
    ]
    for r in results:
        lines.append(
            f'| {r["suite"]} | {r["caller"]} | {r["model"]} | {"yes" if r["passed"] else "no"} | {r["score"]} | '
            f'{", ".join(r["tool_calls"]) or "none"} | {r["seconds"]} | {r["dollars"]} |'
        )
    total = sum(r['dollars'] for r in results)
    lines.append(
        f'\nPassed {sum(r["passed"] for r in results)} of {len(results)}. Judge {JUDGE_MODEL}. '
        f'Total ${total:.4f} at list prices. Wall clock {wall:.1f} s.'
    )
    for r in results:
        lines.append(f'\n### {r["suite"]} as {r["caller"]}\n\nJudge: {r["judge_reason"]}\n')
        lines += [f'- {"pass" if c["passed"] else "FAIL"}: {c["check"]}' for c in r['tool_checks']]
        if r['error']:
            lines.append(f'- error: {r["error"]}')
    return '\n'.join(lines) + '\n'


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--suites', required=True)
    parser.add_argument('--env-file', required=True)
    parser.add_argument('--out', required=True)
    args = parser.parse_args()

    key = os.environ.get('ANTHROPIC_API_KEY') or dotenv_values(args.env_file).get('ANTHROPIC_API_KEY')
    if not key:
        print(f'ANTHROPIC_API_KEY is neither set nor in {args.env_file}', file=sys.stderr)
        return 2
    os.environ['ANTHROPIC_API_KEY'] = key
    targets = json.loads(os.environ['RRV_EVAL_TARGETS'])

    suites = [s for f in sorted(Path(args.suites).glob('*.yaml')) for s in yaml.safe_load(f.read_text())]
    jobs = [
        (targets[caller], caller, s, m)
        for s in suites
        for caller in s['callers']
        for client in s['clients'].values()
        for m in client['models']
    ]
    started = time.monotonic()
    results = list(await asyncio.gather(*(run_one(*job) for job in jobs)))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, text in [
        ('results.json', json.dumps(results, indent=2, default=str)),
        ('report.md', report(results, time.monotonic() - started)),
    ]:
        (out / name).write_text(text.replace(key, '<redacted>'))
    print(
        f'evals: {sum(r["passed"] for r in results)}/{len(results)} passed, ${sum(r["dollars"] for r in results):.4f}'
    )
    return 0 if all(r['passed'] for r in results) else 1


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
