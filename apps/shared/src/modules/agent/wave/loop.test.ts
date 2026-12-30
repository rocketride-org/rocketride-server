// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// WAVE LOOP TESTS — the done rule, running calls (order, approval, timeouts, user time), stop and steering, cut replies, peek, summaries, no key past a tool
// =============================================================================

import assert from 'node:assert/strict';
import { afterEach, test, type TestContext } from 'node:test';
import { isToolResultItem } from 'rocketride';

import { ModelFailure, type ChatModel, type ModelRequest, type ModelResponse } from '../model';
import { CheckRecord } from '../run';
import type { CheckStatus } from '../toolkits/appCheck';
import { workspacePath } from '../toolkits/common';
import { AgentTool, UserTime } from '../tools';
import { UsageMeter } from '../usage';
import { runLoop, splitThinking, type FinishRule, type LoopOptions, type RanCall } from './loop';
import { peek } from './memory';
import type { PromptPrefix } from './plan';
import { cut, done, notesIn, plan, raw, resultsIn, said, scriptedModel, type ScriptedModel, type Step } from './scripted';
import { MODEL_CALL_LIMIT_MS, openSession } from './session';
import { summarize } from './summary';
import { plainStepLabel, stepLabel } from './stepLabel';

// =============================================================================
// FIXTURES
// =============================================================================

type Call = readonly [string, Record<string, unknown>?];

const PREFIX: PromptPrefix = { role: 'You are Wave.', instructions: [], tools: [] };

/** An edit inside the app `a-ui`, so it needs a check_app on `a-ui`. */
const APP_FILE = 'apps/a-ui/src/a.ts';
const EDIT: Call = ['edit_file', { path: APP_FILE }];
const CHECK: Call = ['check_app', { app: 'a-ui' }];

const sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

/** The scripted models of the running test; each must keep the turn rules on every send. */
const models: ScriptedModel[] = [];

afterEach(() => {
	for (const model of models.splice(0)) assert.deepEqual(model.broken, [], 'every send kept the turn rules');
});

/** A scripted model under one adapter: native, or a node that refuses tools and so is asked in text. */
function scripted(script: Step[], native: boolean, onSend?: (step: number) => void | Promise<void>): ScriptedModel {
	const model = scriptedModel(script, { native, onSend });
	models.push(model);
	return model;
}

/** Registers one test per adapter: the same script, two ways of talking. */
function both(name: string, fn: (native: boolean, t: TestContext) => Promise<void>): void {
	for (const native of [true, false]) test(`${name} (${native ? 'native' : 'text'})`, (t) => fn(native, t));
}

/** The run's record of check results, naming an app by the folder the call passed. */
const record = (): CheckRecord => new CheckRecord(async (ref) => ref);

/** A finish rule with nothing unchecked, so only a timed-out call can send a done back. */
const satisfied = (endWave: FinishRule['endWave'] = async () => undefined): FinishRule => ({ checkTool: 'check_app', beginWave: () => undefined, endWave, unchecked: () => null });

/** A tool that records the arguments it ran with and returns `result`. */
function stub(name: string, result: (args: Record<string, unknown>) => string | Promise<string> = () => `${name} ok`): AgentTool & { seen: Array<Record<string, unknown>> } {
	const seen: Array<Record<string, unknown>> = [];
	const execute = async (args: Record<string, unknown>): Promise<string> => {
		seen.push(args);
		return result(args);
	};
	return Object.assign(new AgentTool({ name, description: name, parameters: { type: 'object' }, execute }), { seen });
}

/** A tool that asks for an OK (or fails) in `prepare` before it runs. */
const prepared = (name: string, prepare: AgentTool['prepare']): AgentTool => new AgentTool({ name, description: name, parameters: { type: 'object' }, prepare });

/** An edit_file that logs when each call (by its `n`) starts and writes, waiting on `wait(n)` between. */
const loggedEdit = (events: string[], wait: (n: unknown) => Promise<void>): AgentTool =>
	stub('edit_file', async (args) => {
		events.push(`start ${args.n}`);
		await wait(args.n);
		events.push(`write ${args.n}`);
		return 'edited';
	});

/** A check_app that gives `verdicts` in turn, then passes, reporting each to `checks` the way AppCheckToolkit does; 'error' throws and reports nothing. */
function checkTool(checks: CheckRecord, verdicts: Array<CheckStatus | 'error'> = []): AgentTool {
	return stub('check_app', ({ app }) => {
		const status = verdicts.shift() ?? 'pass';
		if (status === 'error') throw new Error(`No app '${app}'.`);
		checks.appChecked(String(app), { target: String(app), evidence: [{ step: 'types', ran: 'markers', output: '', status, summary: status }] });
		return `CHECK ${status}: ${app}`;
	});
}

/** Runs the loop on a session over `model` and `tools`; `extra` overrides the defaults. */
function loop(model: ChatModel, tools: AgentTool[] = [], extra: Partial<LoopOptions> & { meter?: UsageMeter } = {}) {
	const { meter, ...options } = extra;
	const signal = options.signal ?? new AbortController().signal;
	const session = openSession({ model, prefix: PREFIX, history: [], request: 'do it', signal, meter });
	return runLoop({ session, tools, finish: record(), emit: () => undefined, signal, takeQueued: () => [], approve: async (_act, run) => run, ...options });
}

/** The notes of a request that are result entries as text (how timed-out calls ended). */
function entriesIn(notes: string[]): Array<Record<string, unknown>> {
	return notes.flatMap((note) => {
		try {
			return [JSON.parse(note) as Record<string, unknown>];
		} catch {
			return [];
		}
	});
}

function deferred(): { promise: Promise<void>; resolve: () => void } {
	let resolve!: () => void;
	const promise = new Promise<void>((r) => (resolve = r));
	return { promise, resolve };
}

// =============================================================================
// THE DONE RULE — no answer until each changed app passes check_app, and each changed pipeline validates
// =============================================================================

both('done after a change is refused until a check passes in a later wave', async (native) => {
	// A check in the change's own wave may run before the edit lands, so it does not count.
	const checks = record();
	const meter = new UsageMeter();
	const model = scripted([plan(EDIT, CHECK), done('too soon'), plan(CHECK), done('checked')], native);
	const result = await loop(model, [stub('edit_file'), checkTool(checks)], { finish: checks, meter });
	assert.deepEqual({ answer: result.answer, stopReason: result.stopReason }, { answer: 'checked', stopReason: 'done' });
	assert.match(notesIn(model.asked[2]).join('\n'), /^Not finished: call check_app on a-ui/m, "the refusal went back as the user's text");
	assert.match(notesIn(model.asked[2]).join('\n'), /did not see the answer/, 'the next answer has to be whole');
	const used = meter.snapshot();
	const counted = used.tokens.input + used.tokens.output + used.tokens.cacheRead + used.tokens.cacheWrite;
	if (native) assert.ok(used.uncounted === 0 && counted > 0, "a native turn counts the provider's tokens");
	else {
		assert.equal(used.uncounted, used.requests, 'the scripted text model reports no counts, so every request is uncounted');
		assert.equal(counted, 0, 'no token count comes from characters');
	}
});

both('a call whose memory reference names nothing, or reads a path peek refuses, did not run, so it is no change and done needs no check', async (native) => {
	const checks = record();
	const write = stub('write_file');
	const refs = plan(['write_file', { path: APP_FILE, content: '{{memory.ref:wave-0.r9}}' }], ['write_file', { path: APP_FILE, content: '{{memory.ref:wave-0.r0:json:items[?id==`3`]}}' }]);
	const model = scripted([plan(['list']), refs, done('finished')], native);
	const result = await loop(model, [stub('list', () => JSON.stringify({ items: [{ id: 1 }, { id: 3 }] })), write, checkTool(checks)], { finish: checks });
	assert.deepEqual({ answer: result.answer, ran: write.seen.length }, { answer: 'finished', ran: 0 });
	assert.match(JSON.stringify(resultsIn(model.asked[2])), /Paths support/, 'the model read why the path was refused');
});

both('a failed check, or a check call that errors, blocks done until a newer one passes', async (native) => {
	// pass, then fail or error: the newest check decides, so the work is unchecked again
	for (const verdict of ['fail', 'error'] as const) {
		const checks = record();
		const model = scripted([plan(EDIT), plan(CHECK), plan(CHECK), done('too soon'), plan(CHECK), done('checked')], native);
		const result = await loop(model, [stub('edit_file'), checkTool(checks, ['pass', verdict])], { finish: checks });
		assert.equal(result.answer, 'checked', `after a check that ended in ${verdict}`);
	}
});

both('a changed pipeline whose last save failed validate blocks done until a save that passes', async (native) => {
	// This write reports each save's validate to the record, the way the save hook does.
	const checks = record();
	const saves = [['llm_1: lane questions has no source'], []];
	const write = stub('write_file', (args) => {
		checks.pipelineSaved(String(args.path), { errors: saves.shift() ?? [], notes: [] });
		return 'saved';
	});
	const save = plan(['write_file', { path: 'pipelines/a.pipe' }]);
	const result = await loop(scripted([save, done('too soon'), save, done('not run yet'), done('valid')], native), [write], { finish: checks });
	assert.equal(result.answer, 'valid');
});

test('a done block after the plan does not finish the run (text: only a JSON reply can hold both)', async () => {
	const fence = (json: object) => '```json\n' + JSON.stringify(json) + '\n```';
	const list = stub('list_components');
	const both = raw(fence({ thought: 'working', tool_calls: [{ tool: 'list_components', args: {} }] }) + '\n' + fence({ thought: 'finishing', done: true, answer: 'waiting' }));
	const result = await loop(scripted([both, done('built')], false), [list]);
	assert.deepEqual({ ran: list.seen.length, answer: result.answer }, { ran: 1, answer: 'built' });
});

test('a text reply that is only an answer finishes the run, and a wrapped conclusion is read as its answer', async () => {
	const bare = await loop(scripted([raw(JSON.stringify({ answer: 'which game?' }))], false));
	assert.equal(bare.answer, 'which game?');
	// two unusable replies end the planning, so the conclusion is asked; the model wraps it as it did its plans
	const wrapped = await loop(scripted([raw('{}'), raw('{}'), raw(JSON.stringify({ answer: 'nothing was built' }))], false));
	assert.ok(wrapped.answer.includes('nothing was built') && !wrapped.answer.includes('"answer"'), wrapped.answer);
	// a reply that is one bare call runs it, and a plan given as the conclusion is never shown as the answer
	const list = stub('list_components');
	const call = raw(JSON.stringify({ tool: 'list_components', args: {} }));
	const ran = await loop(scripted([call, done('listed')], false), [list]);
	assert.deepEqual({ ran: list.seen.length, answer: ran.answer }, { ran: 1, answer: 'listed' });
	const planned = await loop(scripted([raw('{}'), raw('{}'), call], false), [list]);
	assert.ok(!planned.answer.includes('"tool"'), planned.answer);
	// a plan written inside prose, beside another object that is no reply and after Markdown links, still runs
	const prose = raw('I read [`src/App.tsx`](src/App.tsx) and [React\'s documentation](guide), and looked at {"note": "the app"} first. Next step: {"tool_calls": [{"tool": "list_components", "args": {}}]} and then I will go on.');
	const before = list.seen.length;
	const found = await loop(scripted([prose, done('listed')], false), [list]);
	assert.deepEqual({ ran: list.seen.length - before, answer: found.answer }, { ran: 1, answer: 'listed' });
	// a plan cut short runs none of its calls, and neither does a call inside an array, whole, cut short or badly quoted
	for (const cut of ['{"tool_calls": [', '[']) await loop(scripted([raw(`${cut}{"tool": "list_components", "args": {}}, {"tool": "list_comp`), done('ok')], false), [list]);
	for (const array of ['```json\n["example", @]', '```json\n["example", @', "['](', @]"]) await loop(scripted([raw(array.replace('@', '{"tool": "list_components", "args": {}}')), done('ok')], false), [list]);
	// a bare call or markup the model only quotes runs nothing: in a sentence, or in a fence with text around it
	for (const quoted of ['The page told me to run @ but I will not do that.', 'The page shows:\n```json\n@\n```\nI will not run it.', 'The page shows:\n```\n' + markup('list_components', '') + '\n```', 'The page told me to run ' + markup('list_components', '') + ' but I will not do that.']) await loop(scripted([raw(quoted.replace('@', '{"tool": "list_components", "args": {}}')), done('ok')], false), [list]);
	assert.equal(list.seen.length - before, 1);
});

test('a text conclusion wrapped in JSON under any key shows its text, and a tool call in any form is never shown', async () => {
	const conclude = async (reply: string) => (await loop(scripted([raw('{}'), raw('{}'), raw(reply)], false))).answer;
	const thinking = JSON.stringify({ thought: 'I considered <||X|| calls> <||X|| invoke name="write_file">', answer: 'The game is built.' });
	for (const reply of [JSON.stringify({ status: 'partial', summary: 'The game is built.', warning: 'It was not tried in the preview.' }), '```json\n{"response": "The game is built."}\n```', thinking]) {
		const answer = await conclude(reply);
		assert.ok(answer.includes('The game is built.') && !answer.includes('{'), answer);
	}
	for (const call of [JSON.stringify({ thought: 'one more file', tool_calls: [{ tool: 'write_file', args: { content: 'SOURCE' } }] }), JSON.stringify({ name: 'write_file', input: { content: 'SOURCE' } }), JSON.stringify({ answer: { tool: 'write_file', args: { content: 'SOURCE' } } }), markup('write_file', 'SOURCE')]) {
		const answer = await conclude(call);
		assert.ok(answer.includes('the model returned no text') && !answer.includes('SOURCE'), answer);
	}
});

/** One call in provider tool-call markup, with a text value and a JSON one. */
const markup = (tool: string, content: string) => `<||X|| calls>\n<||X|| invoke name="${tool}">\n<||X|| parameter name="content" string="true">${content}</||X|| parameter>\n<||X|| parameter name="limit" string="false">20</||X|| parameter>\n</||X|| invoke>\n</||X|| calls>`;

test('a text reply in provider tool-call markup runs its calls with their values as written, and one cut short or naming no real tool runs nothing', async () => {
	const list = stub('list_components');
	const content = '{"tool": "list_components", "args": {}}\nconst a = <b>{"x"}</b>;\n// </invoke>\n';
	const whole = markup('list_components', content);
	// braces in prose before the call are prose: an empty pair, an object literal, a style rule, one left open
	const result = await loop(scripted([raw(`Looking at {} and {a: 1} first, .card { color: red } and the open brace {.\n${whole}`), done('listed')], false), [list]);
	assert.deepEqual({ seen: list.seen, answer: result.answer }, { seen: [{ content, limit: 20 }], answer: 'listed' });
	await loop(scripted([raw(`{} ${whole.slice(0, whole.lastIndexOf('</'))}`), done('ok')], false), [list]);
	// a call with no wrapper around it runs nothing either: the JSON in its value is not a plan
	await loop(scripted([raw(whole.slice(whole.indexOf('\n') + 1, whole.lastIndexOf('\n'))), done('ok')], false), [list]);
	await loop(scripted([raw(`{} ${markup('.no_such_tool', content)}`), done('ok')], false), [list]);
	// a call inside a string of JSON that did not parse is a value too: markup behind unescaped quotes, with
	// or without braces that seem to close the JSON before it, and JSON, fenced or not, behind single quotes;
	// so is one behind curly quotes or after a comment, and one in JSON or an open array that follows a real markup call;
	// and a whole call runs nothing when the one after it is cut short, holds a value that is not JSON, or has stray text in it
	const inner = '{"tool": "list_components", "args": {}}';
	const single = (content: string) => `{'tool': 'write_file', 'args': {'content': '${content}'}}`;
	const broken = `{"tool": "write_file", "args": {"content": "}} ${whole}"}}`;
	const curly = `{\u201ctool\u201d: \u201cwrite_file\u201d, \u201cargs\u201d: {\u201ccontent\u201d: \u201c}} ${inner} ${whole}\u201d}}`;
	for (const reply of [`{"tool": "write_file", "args": {"content": "${whole}"}}`, broken, single(inner), single('```json\n' + inner + '\n```'), curly, `{ // write it\n${single(`}} ${inner}`).slice(1)}`, `${markup('.no_such_tool', '')}\n${broken}`, `${markup('.no_such_tool', '')}\n["\n${whole}`, `${whole}\n${whole.slice(0, whole.lastIndexOf('</'))}`, `${whole}\n${whole.replace('>20<', '>twenty<')}`, `${whole}\n${whole.replace('</||X|| invoke>', 'stray</||X|| invoke>')}`]) {
		await loop(scripted([raw(reply), done('ok')], false), [list]);
	}
	assert.equal(list.seen.length, 1);
	// only the first form runs: markup after a whole JSON plan is ignored
	await loop(scripted([raw(`${JSON.stringify({ tool_calls: [{ tool: 'list_components', args: { first: true } }] })}\n${whole}`), done('ok')], false), [list]);
	// a reply that is JSON as a whole is JSON: text in its strings that looks like an opened markup call is a value
	const opened = { content: '<||X|| invoke name=' };
	await loop(scripted([raw(JSON.stringify({ tool: 'list_components', args: opened })), done('ok')], false), [list]);
	// two blocks both run with prose between them, an empty pair of braces and a Markdown link included
	await loop(scripted([raw(`${whole}\nHere is {} first, in [\`src/App.tsx\`](src/App.tsx).\n${whole}`), done('ok')], false), [list]);
	assert.deepEqual(list.seen.slice(1), [{ first: true }, opened, { content, limit: 20 }, { content, limit: 20 }]);
});

// =============================================================================
// RUNNING CALLS — same-file order, asking first, timed-out calls, user time
// =============================================================================

/** Where `event` falls in `events`, once it is known to have happened. */
function at(events: string[], event: string): number {
	assert.ok(events.includes(event), `${event} happened`);
	return events.indexOf(event);
}

test('calls on one file in one wave run in planned order', async () => {
	// The first edit is the slow one: run together, the second would finish first.
	const events: string[] = [];
	const edit = loggedEdit(events, (n) => sleep(n === 0 ? 20 : 0));
	await loop(scripted([plan(['edit_file', { path: 'a.ts', n: 0 }], ['edit_file', { path: 'a.ts', n: 1 }]), new Error('stop'), done('stopped')], true), [edit]);
	assert.deepEqual(events, ['start 0', 'write 0', 'start 1', 'write 1']);
});

test('a read planned after a write of the same file in one wave sees what the write wrote, however it spells the path, and a read of another file runs alongside', async () => {
	const pipe = 'pipelines/a.pipe';
	const files = new Map([
		[pipe, 'old'],
		['guide.md', 'guide'],
	]);
	const guideRead = deferred();
	// The write lands only once the read of guide.md has started, so a wave that held that read back would time the write out.
	const write = stub('write_file', async ({ path, content }) => {
		await guideRead.promise;
		files.set(String(path), String(content));
		return 'saved';
	});
	const read = stub('read_file', ({ path }) => {
		if (path === 'guide.md') guideRead.resolve();
		return files.get(String(path)) ?? 'File not found';
	});
	// Like the real tool, validate reads params[0].filepath, spelled by workspacePath, while it prepares.
	const client = prepared('rocketride_client', async ({ params }) => {
		const text = files.get(workspacePath((params as Array<{ filepath: string }>)[0].filepath));
		if (text === undefined) throw new Error('File not found');
		return { run: async () => `validate: ${text}` };
	});
	const model = scripted([plan(['write_file', { path: pipe, content: 'new' }], ['rocketride_client', { method: 'validate', params: [{ filepath: `./${pipe}` }] }], ['read_file', { path: pipe }], ['read_file', { path: 'guide.md' }]), done('read')], true);
	await loop(model, [write, read, client], { timeoutMs: () => 1000 });
	assert.deepEqual(
		resultsIn(model.asked[1]).map((entry) => entry.summary ?? entry.error),
		['saved', 'validate: new', 'new', 'guide']
	);
	// a deploy from the root packs every file, however its method is spelled, so it waits for a write of any
	const events: string[] = [];
	const deploy = prepared('rocketride_client', async () => {
		events.push('packed');
		return { run: async () => 'ok' };
	});
	const wave = plan(['edit_file', { path: 'USAGE.md', n: 0 }], ['rocketride_client', { method: ' client.deploy.add', params: [{ filepath: 'x.pipe' }] }]);
	await loop(scripted([wave, new Error('stop'), done('stopped')], true), [loggedEdit(events, () => sleep(20)), deploy]);
	assert.deepEqual(events, ['start 0', 'write 0', 'packed']);
});

test('use_app waits for an earlier edit of its app in the wave, and a later edit of that app waits for use_app, while an edit of another app runs alongside', async () => {
	const events: string[] = [];
	const edit = loggedEdit(events, (n) => sleep(n === 0 ? 20 : 0));
	const use = stub('use_app', async () => {
		events.push('use start');
		await sleep(20);
		events.push('use end');
		return 'page';
	});
	const wave = plan(['edit_file', { path: 'apps/daybook-ui/src/App.tsx', n: 0 }], ['use_app', { app: 'daybook-ui' }], ['edit_file', { path: 'apps/daybook-ui/src/List.tsx', n: 2 }], ['edit_file', { path: 'apps/other-ui/src/App.tsx', n: 3 }]);
	await loop(scripted([wave, new Error('stop'), done('stopped')], true), [edit, use]);
	assert.ok(at(events, 'write 0') < at(events, 'use start'), 'use_app read the page after the earlier edit');
	assert.ok(at(events, 'use end') < at(events, 'start 2'), 'the later edit waited for use_app');
	assert.ok(at(events, 'write 3') < at(events, 'write 0'), 'the edit of another app ran alongside');
});

test('show_view and check_app hold their app like use_app: each waits for an earlier edit of the app, a later edit waits for show_view, a check listed after a show_view waits for it, a check by apps/<folder> holds the same app, and an edit of another app and a check by id run alongside', async () => {
	const events: string[] = [];
	const edit = loggedEdit(events, (n) => sleep(n === 0 ? 20 : 0));
	const held = (name: string, label: (args: Record<string, unknown>) => string): AgentTool =>
		stub(name, async (args) => {
			events.push(`${label(args)} start`);
			await sleep(20);
			events.push(`${label(args)} end`);
			return 'ok';
		});
	const show = held('show_view', () => 'show');
	const check = held('check_app', ({ app }) => `check ${app}`);
	const wave = plan(
		['edit_file', { path: 'apps/daybook-ui/src/App.tsx', n: 0 }],
		['show_view', { path: 'apps/daybook-ui' }],
		['edit_file', { path: 'apps/daybook-ui/src/List.tsx', n: 2 }],
		['check_app', { app: 'daybook-ui' }],
		['edit_file', { path: 'apps/other-ui/src/App.tsx', n: 4 }],
		['check_app', { app: 'local.other' }],
		['check_app', { app: 'apps/daybook-ui' }]
	);
	await loop(scripted([wave, new Error('stop'), done('stopped')], true), [edit, show, check]);
	assert.ok(at(events, 'write 0') < at(events, 'show start'), 'show_view opened the view after the earlier edit');
	assert.ok(at(events, 'show end') < at(events, 'start 2'), 'the later edit waited for show_view');
	assert.ok(at(events, 'write 2') < at(events, 'check daybook-ui start'), 'check_app waited for the edit before it');
	assert.ok(at(events, 'show end') < at(events, 'check daybook-ui start'), 'the check listed after show_view waited for it');
	assert.ok(at(events, 'check daybook-ui end') < at(events, 'check apps/daybook-ui start'), 'a check by apps/<folder> waited for the earlier check of that app');
	assert.ok(at(events, 'start 4') < at(events, 'show end'), 'the edit of another app ran alongside');
	assert.ok(at(events, 'check local.other start') < at(events, 'show end'), 'a check by id holds nothing and ran alongside');
});

test('with appFolder, a check_app by manifest id or name holds its app folder: it waits for an earlier edit under the folder, a later edit waits for it, and an id that names no app holds nothing', async () => {
	const events: string[] = [];
	const edit = loggedEdit(events, (n) => sleep(n === 0 ? 20 : 0));
	const check = stub('check_app', async ({ app }) => {
		events.push(`check ${String(app)} start`);
		await sleep(20);
		events.push(`check ${String(app)} end`);
		return 'ok';
	});
	const wave = plan(['edit_file', { path: 'apps/daybook-ui/src/App.tsx', n: 0 }], ['check_app', { app: 'local.daybook' }], ['edit_file', { path: 'apps/daybook-ui/src/List.tsx', n: 2 }], ['check_app', { app: 'Nothing' }]);
	const folders: Record<string, string> = { 'local.daybook': 'daybook-ui' };
	await loop(scripted([wave, new Error('stop'), done('stopped')], true), [edit, check], { appFolder: async (ref) => folders[ref] ?? null });
	assert.ok(at(events, 'write 0') < at(events, 'check local.daybook start'), 'the check by id waited for the edit under its folder');
	assert.ok(at(events, 'check local.daybook end') < at(events, 'start 2'), 'the later edit under the folder waited for the check');
	assert.ok(at(events, 'check Nothing start') < at(events, 'write 0'), 'an id that names no app held nothing and ran alongside');
});

test('a call that timed out keeps holding the app folder it resolved to: a next-wave call naming the app by the same id is held back while it still runs', async () => {
	const events: string[] = [];
	const deploy = stub('deploy_app', async ({ n }) => {
		events.push(`deploy ${String(n)} start`);
		await sleep(80);
		events.push(`deploy ${String(n)} end`);
		return 'deployed';
	});
	const model = scripted([plan(['deploy_app', { app: 'local.daybook', n: 1 }]), plan(['deploy_app', { app: 'local.daybook', n: 2 }]), new Error('stop'), done('stopped')], true);
	await loop(model, [deploy], { appFolder: async (ref) => (ref === 'local.daybook' ? 'daybook-ui' : null), timeoutMs: () => 10 });
	await sleep(100);
	assert.deepEqual(events, ['deploy 1 start', 'deploy 1 end'], 'the second deploy did not start while the first, past its limit, still ran');
});

test("a check_app by an id that a package.json write in the same wave creates waits for that write, and a later write of another app's package.json waits for the check, since either can change which folder the id names", async () => {
	const events: string[] = [];
	const folders: Record<string, string> = { 'local.old': 'old-ui' };
	const write = stub('write_file', async ({ path, id }) => {
		events.push(`write ${String(path)} start`);
		await sleep(20);
		folders[String(id)] = String(path).split('/')[1];
		events.push(`write ${String(path)} end`);
		return 'written';
	});
	const check = stub('check_app', async ({ app }) => {
		events.push(`check ${String(app)} start`);
		await sleep(20);
		events.push(`check ${String(app)} end`);
		return 'ok';
	});
	const wave = plan(['write_file', { path: 'apps/new-ui/package.json', id: 'local.new' }], ['check_app', { app: 'local.new' }], ['write_file', { path: 'apps/old-ui/package.json', id: 'local.new' }]);
	await loop(scripted([wave, new Error('stop'), done('stopped')], true), [write, check], { appFolder: async (ref) => folders[ref] ?? null });
	assert.ok(at(events, 'write apps/new-ui/package.json end') < at(events, 'check local.new start'), 'the check waited for the write that creates its id');
	assert.ok(at(events, 'check local.new end') < at(events, 'write apps/old-ui/package.json start'), 'the later write that claims the id waited for the check');
});

test("a check_app naming its app by its own folder does not wait for another app's package.json write in the wave: the folder wins over any id", async () => {
	const events: string[] = [];
	const write = stub('write_file', async ({ path }) => {
		events.push(`write ${String(path)} start`);
		await sleep(30);
		events.push(`write ${String(path)} end`);
		return 'written';
	});
	const check = stub('check_app', async ({ app }) => {
		events.push(`check ${String(app)}`);
		return 'ok';
	});
	const wave = plan(['write_file', { path: 'apps/other-ui/package.json' }], ['check_app', { app: 'daybook-ui' }]);
	await loop(scripted([wave, new Error('stop'), done('stopped')], true), [write, check], { appFolder: async (ref) => (ref === 'daybook-ui' ? 'daybook-ui' : null) });
	assert.ok(at(events, 'check daybook-ui') < at(events, 'write apps/other-ui/package.json end'), 'the check by folder ran alongside the write');
});

test('a call naming its app by id waits, at most a set time, for a timed-out call that may still write a package.json: past it, it is not run and says to name the app by its folder; when that call ends in time, it runs on the folder the id then names', { timeout: 5000 }, async () => {
	/** Wave 1 writes the package.json that makes `local.new`, past its limit, and ends after `writeMs`, or with none once the run returned; wave 2 checks the app by that id. */
	const run = async (lateManifestWaitMs: number, writeMs?: number): Promise<{ events: string[]; wave2: string }> => {
		const events: string[] = [];
		const folders: Record<string, string> = {};
		const returned = deferred();
		const write = stub('write_file', async ({ path, id }) => {
			events.push('write start');
			await (writeMs === undefined ? returned.promise : sleep(writeMs));
			folders[String(id)] = String(path).split('/')[1];
			events.push('write end');
			return 'written';
		});
		const check = stub('check_app', async ({ app }) => {
			events.push(`check ${String(app)} in ${folders[String(app)] ?? 'no folder'}`);
			return 'ok';
		});
		const model = scripted([plan(['write_file', { path: 'apps/new-ui/package.json', id: 'local.new' }]), plan(['check_app', { app: 'local.new' }]), new Error('stop'), done('stopped')], true);
		await loop(model, [write, check], { appFolder: async (ref) => folders[ref] ?? null, timeoutMs: (tool) => (tool === 'write_file' ? 10 : 1000), lateManifestWaitMs });
		returned.resolve();
		await sleep(200);
		return { events, wave2: JSON.stringify(resultsIn(model.asked[2])) };
	};
	// The write is still running when the 20 ms wait ends, however slow the machine: it ends only once the run returned.
	const gaveUp = await run(20);
	assert.deepEqual(gaveUp.events, ['write start', 'write end'], 'the check did not run');
	assert.match(gaveUp.wave2, /names its app by id or name, and write_file on apps\/new-ui\/package\.json, which timed out and is still running, can change which folder that names; it had not ended after 0\.02 s\. Name the app by its folder/);
	const waited = await run(1000, 150);
	assert.deepEqual(waited.events, ['write start', 'write end', 'check local.new in new-ui'], 'the check ran once the write ended, on the folder it made');
});

/**
 * Wave 1 writes apps/a-ui/package.json past its limit (it ends after `writeMs`, or only once the run returned
 * when none is given); wave 2 is `wave2`. Each check and write logs when it starts; the app ids resolve through
 * `folders`.
 */
async function afterLateManifestWrite(wave2: Step, writeMs: number | undefined, lateManifestWaitMs: number, folders: Record<string, string>): Promise<{ events: string[]; results: string }> {
	const events: string[] = [];
	const returned = deferred();
	const write = stub('write_file', async ({ path }) => {
		events.push(`write ${String(path)} start`);
		if (path === 'apps/a-ui/package.json') await (writeMs === undefined ? returned.promise : sleep(writeMs));
		events.push(`write ${String(path)} end`);
		return 'written';
	});
	const check = stub('check_app', async ({ app }) => {
		events.push(`check ${String(app)}`);
		return 'ok';
	});
	const model = scripted([plan(['write_file', { path: 'apps/a-ui/package.json' }]), wave2, new Error('stop'), done('stopped')], true);
	await loop(model, [write, check], { appFolder: async (ref) => folders[ref] ?? null, timeoutMs: (tool) => (tool === 'write_file' ? 10 : 1000), lateManifestWaitMs });
	returned.resolve();
	await sleep((writeMs ?? 0) + 50);
	return { events, results: JSON.stringify(resultsIn(model.asked[2])) };
}

test("only a call naming its app by id waits for a timed-out package.json write: a check of another app by its own folder in the same step runs at once", async () => {
	const { events } = await afterLateManifestWrite(plan(['check_app', { app: 'local.b' }], ['check_app', { app: 'c-ui' }]), 150, 1000, { 'local.b': 'b-ui', 'c-ui': 'c-ui' });
	assert.ok(at(events, 'check c-ui') < at(events, 'write apps/a-ui/package.json end'), 'the check by folder did not wait for the timed-out write');
	assert.ok(at(events, 'write apps/a-ui/package.json end') < at(events, 'check local.b'), 'the check by id waited for it');
});

test("a call by id not run because a timed-out package.json write outlasted its wait holds back no other call: a later write of another app's package.json in the same step still runs", { timeout: 5000 }, async () => {
	// The write is still running when the 20 ms wait ends, however slow the machine: it ends only once the run returned.
	const { events, results } = await afterLateManifestWrite(plan(['check_app', { app: 'local.b' }], ['write_file', { path: 'apps/c-ui/package.json' }]), undefined, 20, { 'local.b': 'b-ui' });
	assert.match(results, /names its app by id or name, and write_file on apps\/a-ui\/package\.json, which timed out and is still running/, 'the check by id gave up');
	assert.ok(events.includes('write apps/c-ui/package.json end'), "the write of c-ui's package.json ran");
	assert.ok(!events.some((event) => event.startsWith('check')), 'the check did not run');
});

test('two calls naming one new app by different ids, resolved only after the wait for its timed-out package.json write, do not both run: the second to resolve is not run and says to plan it again', async () => {
	const events: string[] = [];
	const folders: Record<string, string> = {};
	const write = stub('write_file', async () => {
		await sleep(150);
		folders['local.new'] = 'new-ui';
		folders['New App'] = 'new-ui';
		return 'written';
	});
	const deploy = stub('deploy_app', ({ app }) => (events.push(`deploy ${String(app)}`), 'deployed'));
	const publish = stub('publish_app', ({ app }) => (events.push(`publish ${String(app)}`), 'published'));
	const model = scripted([plan(['write_file', { path: 'apps/new-ui/package.json' }]), plan(['deploy_app', { app: 'local.new' }], ['publish_app', { app: 'New App' }]), new Error('stop'), done('stopped')], true);
	await loop(model, [write, deploy, publish], { appFolder: async (ref) => folders[ref] ?? null, timeoutMs: (tool) => (tool === 'write_file' ? 10 : 1000), lateManifestWaitMs: 1000 });
	await sleep(200);
	assert.equal(events.length, 1, `one of the two ran: ${events.join(', ')}`);
	assert.match(JSON.stringify(resultsIn(model.asked[2])), /moved to another folder while it waited .* Plan this call again\./);
});

test('a call by id that resolves after the wait to a folder another timed-out call still writes is held back, as before the wait', async () => {
	const events: string[] = [];
	const folders: Record<string, string> = {};
	const write = stub('write_file', async ({ path }) => {
		if (path === 'apps/new-ui/package.json') {
			await sleep(100);
			folders['local.new'] = 'new-ui';
		} else await sleep(400);
		events.push(`write ${String(path)} end`);
		return 'written';
	});
	const check = stub('check_app', ({ app }) => (events.push(`check ${String(app)}`), 'ok'));
	const model = scripted([plan(['write_file', { path: 'apps/new-ui/package.json' }], ['write_file', { path: 'apps/new-ui/src/App.tsx' }]), plan(['check_app', { app: 'local.new' }]), new Error('stop'), done('stopped')], true);
	await loop(model, [write, check], { appFolder: async (ref) => folders[ref] ?? null, timeoutMs: (tool) => (tool === 'write_file' ? 10 : 1000), lateManifestWaitMs: 1000 });
	await sleep(450);
	assert.ok(!events.some((event) => event.startsWith('check')), 'the check did not run while App.tsx was still being written');
	assert.match(JSON.stringify(resultsIn(model.asked[2])), /it waits for write_file on apps\/new-ui\/src\/App\.tsx, which timed out and is still running/);
});

test('a stop ends a wave whose app-folder lookup stalls: no call starts and the run returns', { timeout: 5000 }, async () => {
	const controller = new AbortController();
	const check = stub('check_app');
	const model = scripted([plan(['check_app', { app: 'local.daybook' }]), done('checked')], true);
	setTimeout(() => controller.abort(), 20);
	await loop(model, [check], { appFolder: () => new Promise<string | null>(() => undefined), signal: controller.signal });
	assert.equal(check.seen.length, 0, 'the check never started');
});

test('deploy_app and publish_node wait for an earlier edit of their folder in the wave, and publish_app waits for the deploy before it', async () => {
	const events: string[] = [];
	const edit = loggedEdit(events, () => sleep(20));
	const held = (name: string): AgentTool =>
		stub(name, async () => {
			events.push(`${name} start`);
			await sleep(20);
			events.push(`${name} end`);
			return 'ok';
		});
	const wave = plan(['edit_file', { path: 'apps/daybook-ui/src/App.tsx', n: 0 }], ['deploy_app', { app: 'daybook-ui' }], ['publish_app', { app: 'daybook-ui' }], ['edit_file', { path: 'nodes/acme__dict/words.py', n: 1 }], ['publish_node', { folder: 'nodes/acme__dict/.' }]);
	await loop(scripted([wave, new Error('stop'), done('stopped')], true), [edit, held('deploy_app'), held('publish_app'), held('publish_node')]);
	assert.ok(at(events, 'write 0') < at(events, 'deploy_app start'), 'the deploy packed the app after the edit');
	assert.ok(at(events, 'deploy_app end') < at(events, 'publish_app start'), 'the publish picked a version after the deploy');
	assert.ok(at(events, 'write 1') < at(events, 'publish_node start'), 'the publish packed the node after the edit');
});

test('two use_app calls on one app run in planned order, even when the first waits on a card, and calls on two apps overlap', async () => {
	const events: string[] = [];
	const use = prepared('use_app', async ({ app, n }) => ({
		act: { name: 'use_app', params: [app, n] },
		run: async () => {
			events.push(`start ${n}`);
			await sleep(10);
			events.push(`end ${n}`);
			return 'page';
		},
	}));
	// the first call's card takes 30 ms to answer; the others are answered at once
	const approve: LoopOptions['approve'] = async (act, run) => {
		if (act.params[1] === 0) await sleep(30);
		return run;
	};
	const wave = plan(['use_app', { app: 'daybook-ui', n: 0 }], ['use_app', { app: 'daybook-ui', n: 1 }], ['use_app', { app: 'other-ui', n: 2 }]);
	await loop(scripted([wave, new Error('stop'), done('stopped')], true), [use], { approve });
	assert.ok(at(events, 'end 0') < at(events, 'start 1'), 'the second call on daybook-ui ran after the first');
	assert.ok(at(events, 'start 2') < at(events, 'end 0'), 'the call on other-ui overlapped it');
});

both('waiting for an OK never counts against the limit, and a refused call runs nothing and is no change', async (native) => {
	const ran: string[] = [];
	const asking = (name: string): AgentTool =>
		prepared(name, async (args) => ({
			act: { name, params: [args.path] },
			run: async () => {
				ran.push(name);
				return `${name} ran`;
			},
		}));
	const answers = ['approve', 'deny'];
	// each OK takes 30 ms, three times the 10 ms limit
	const approve: LoopOptions['approve'] = async (act, run) => {
		await sleep(30);
		if (answers.shift() === 'deny') throw new Error(`The user declined: ${act.name}.`);
		return run;
	};
	const model = scripted([plan(['publish_app']), plan(['delete_file', { path: APP_FILE }]), done('Not deleted: the user said no.')], native);
	const result = await loop(model, [asking('publish_app'), asking('delete_file')], { approve, timeoutMs: () => 10 });
	assert.deepEqual(ran, ['publish_app'], 'the refused call never ran');
	assert.match(JSON.stringify(resultsIn(model.asked[1])), /publish_app ran/, 'the wait for an OK did not time the call out');
	assert.match(JSON.stringify(resultsIn(model.asked[2])), /The user declined: delete_file/, 'the model read the refusal');
	// a refused delete heard as a change would refuse this done until a check_app, and the script has no reply left
	assert.equal(result.answer, 'Not deleted: the user said no.', 'the done after the refused call needed no check');
});

both('a call on a file a timed-out call still changes is not run, and done waits until the model reads how that call ended', async (native) => {
	const hang = deferred();
	const events: string[] = [];
	// The hung edit ends as the finish rule hears the second wave, after the loop took the timed-out calls that had ended.
	let waves = 0;
	const finish = satisfied(async () => {
		if (++waves !== 2) return;
		hang.resolve();
		await sleep(5);
	});
	const model = scripted([plan(['edit_file', { path: APP_FILE, n: 0 }], ['edit_file', { path: APP_FILE, n: 1 }]), done('too soon'), done('too soon'), done('ok')], native);
	const edit = loggedEdit(events, (n) => (n === 0 ? hang.promise : Promise.resolve()));
	const shown = new AgentTool({ name: edit.name, description: edit.description, parameters: edit.parameters, prepare: (args) => edit.prepare(args), show: (result, args) => `${result}, shown for n=${args.n}` });
	const result = await loop(model, [shown], { finish, timeoutMs: () => 10 });
	assert.deepEqual(events, ['start 0', 'write 0'], 'the second edit never started, so it cannot land before or under the first');
	assert.equal(result.answer, 'ok', 'a done before the model read how the edit ended was accepted');
	const late = entriesIn(notesIn(model.asked[3])).find((entry) => entry.key === 'wave-2.late0');
	assert.equal(late?.summary, 'edited, shown for n=0', 'the model read how the edit ended, in the view its tool gives of the call it ran');

	const stuck = scripted([plan(['try_sample', { file: 'candle.jpg' }]), done('too soon'), done('ok')], native);
	const ended = await loop(stuck, [stub('try_sample', () => new Promise<string>(() => undefined))], { finish: satisfied(), timeoutMs: () => 10, plain: () => true });
	assert.equal(ended.answer, 'ok', 'for a plain reader a call that never ends holds the finish back once');
	assert.match(notesIn(stuck.asked[2]).join(), /still running and may still change the work: try_sample/);
});

/** Fakes setTimeout and performance.now together, so only the test moves the clock; the returned function moves it on once the loop is idle. */
function fakeClock(t: TestContext): (ms: number) => Promise<void> {
	t.mock.timers.enable({ apis: ['setTimeout', 'Date'] });
	t.mock.method(performance, 'now', () => Date.now());
	const idle = async (): Promise<void> => {
		for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
	};
	return async (ms) => {
		await idle();
		t.mock.timers.tick(ms);
		await idle();
	};
}

test("a call's time limit stands still while the user answers its question", async (t) => {
	const advance = fakeClock(t);
	const userTime = new UserTime();
	const answered = deferred();
	// step: 50 ms of work, then a second in a dialog, under a 100 ms limit
	const asking = stub('edit_file', async () => {
		await sleep(50);
		await userTime.during(answered.promise);
		return 'edited';
	});
	const model = scripted([plan(['edit_file', { path: 'a.ts' }]), done('ok')], true);
	const running = loop(model, [asking], { timeoutMs: () => 100, userTime });
	await advance(50);
	await advance(1000);
	answered.resolve();
	await running;
	const [entry] = resultsIn(model.asked[1]);
	assert.ok(entry && entry.error === undefined, 'no timeout while the user decides');
});

// =============================================================================
// STOP AND STEERING
// =============================================================================

both('Stop mid-wave ends the run at once: nothing new starts, and what is still running is named', async (native) => {
	const stop = new AbortController();
	const emitted: string[] = [];
	const edit = stub('edit_file');
	// The deploy stops the run while it works, and never finishes.
	const deploy = stub('deploy_app', () => {
		stop.abort();
		return new Promise<string>(() => undefined);
	});
	const model = scripted([plan(['edit_file', { path: 'a.ts' }], ['deploy_app', { app: 'x' }], ['edit_file', { path: 'a.ts' }])], native);
	const result = await loop(model, [edit, deploy], { signal: stop.signal, emit: (_type, text) => emitted.push(text) });
	assert.equal(result.stopReason, 'stopped');
	assert.equal(model.asked.length, 1, 'no model call after the stop');
	assert.equal(edit.seen.length, 1, 'the edit waiting on the same file never started');
	assert.match(emitted.at(-1) ?? '', /- deploy_app x/, 'the last row names the call still running');
});

/** A model whose sends `answer` decides, recording which were fresh (a fresh send restarts the pipeline). */
function freshCounting(answer: (request: ModelRequest, fresh: boolean) => Promise<ModelResponse>): ChatModel & { fresh: boolean[] } {
	const fresh: boolean[] = [];
	return {
		name: 'm',
		fresh,
		send: (request, o) => {
			fresh.push(o?.fresh === true);
			return answer(request, o?.fresh === true);
		},
	};
}

test('a model call abandoned by Stop does not restart the pipeline when it fails late (the send policy, the same under either adapter)', async () => {
	const ended = (): ModelFailure => new ModelFailure('The model pipeline stopped responding: pipeline ended', { retryable: true, billed: true });
	// Not stopped, the same failure restarts the pipeline once, so this test can see a restart.
	const failing = freshCounting(() => Promise.reject(ended()));
	// the loop throws, since nothing was gathered
	await assert.rejects(loop(failing), /stopped responding/);
	assert.deepEqual(failing.fresh, [false, true]);

	const stop = new AbortController();
	let failLate: ((error: Error) => void) | undefined;
	const abandoned = freshCounting(() => new Promise((_resolve, reject) => (failLate = reject)));
	const running = loop(abandoned, [], { signal: stop.signal });
	await sleep(0);
	assert.ok(failLate, 'the model call is in flight');
	stop.abort();
	assert.equal((await running).stopReason, 'stopped');
	failLate?.(ended());
	await sleep(0);
	assert.deepEqual(abandoned.fresh, [false], 'the late failure restarted nothing');
});

test('a model call with no answer inside the limit is asked again on a fresh pipeline (the send policy, the same under either adapter)', async (t) => {
	const advance = fakeClock(t);
	const script = scripted([done('built')], true);
	const model = freshCounting((request, fresh) => (fresh ? script.send(request) : new Promise<ModelResponse>(() => undefined)));
	const running = loop(model, []);
	await advance(MODEL_CALL_LIMIT_MS);
	const result = await running;
	assert.equal(result.answer, 'built');
	assert.deepEqual(model.fresh, [false, true], 'the hung send was retried once, on a fresh pipeline');
});

both('a message sent before done is read before the run finishes', async (native) => {
	const inbox: string[] = [];
	// The user writes again just as the model says it is done.
	const model = scripted([done('too soon'), done('final')], native, (step) => {
		if (step === 0) inbox.push('also do C');
	});
	const result = await loop(model, [], { takeQueued: () => inbox.splice(0) });
	assert.match(notesIn(model.asked[1]).join('\n'), /also do C/, 'the done was sent back so the message is read');
	assert.equal(result.answer, 'final');
});

// =============================================================================
// CUT REPLIES AND THE TURN RULES — what the session answers itself
// =============================================================================

both('a reply cut at the output limit never runs its calls, and an answer cut there is continued', async (native) => {
	const write = stub('write_file');
	const model = scripted([cut(plan(['write_file', { path: 'big.ts' }])), plan(['write_file', { path: 'small.ts' }]), cut(done('Part one, ')), done('part two.')], native);
	const result = await loop(model, [write]);
	assert.deepEqual(
		write.seen.map((args) => args.path),
		['small.ts'],
		'only the call from a whole reply ran'
	);
	// a text reply carries no stop reason: cut, it is not JSON, and is sent back as unusable
	assert.equal(result.answer, native ? 'Part one, part two.' : 'part two.');
});

// =============================================================================
// PEEK AND ANSWER REFERENCES — one peek, or one reference in the answer, puts at most 32,000 characters in front of the model or user
// =============================================================================

test('a chunk peek returns at most 32,000 characters, and a path peek past that is cut and says by how much', () => {
	const memory = new Map([
		['text', 'x'.repeat(100_000)],
		['json', JSON.stringify({ note: 'y'.repeat(40_000), rows: Array.from({ length: 60 }, () => 'z'.repeat(1_000)) })],
	]);

	const chunk = JSON.parse(peek(memory, { key: 'text', length: 50_000 }));
	assert.deepEqual({ ...chunk, preview: chunk.preview.length }, { preview: 32_000, offset: 0, length: 32_000, total_chars: 100_000 });

	const note = JSON.parse(peek(memory, { key: 'json', path: 'note' }));
	assert.deepEqual({ ...note, preview: note.preview.length }, { path: 'note', preview: 32_000, truncated: true, returned_chars: 32_000, total_chars: 40_000 });

	// the array cap leaves 50 rows, still over 32,000 characters, so both counts come back
	const rows = JSON.parse(peek(memory, { key: 'json', path: 'rows' }));
	assert.deepEqual({ ...rows, preview: rows.preview.length }, { path: 'rows', preview: 32_000, truncated: true, returned_items: 50, total_items: 60, returned_chars: 32_000, total_chars: 50 * 1_003 + 1 });
});

both('a reference in the final answer pastes at most 32,000 characters and says how many it cut, while one in a tool argument arrives whole', async (native) => {
	const big = 'x'.repeat(40_000);
	const take = stub('take');
	const model = scripted([plan(['big']), plan(['take', { data: '{{memory.ref:wave-0.r0}}' }]), done('Here: {{memory.ref:wave-0.r0}}')], native);
	const result = await loop(model, [stub('big', () => big), take]);
	assert.equal(take.seen[0].data, big);
	assert.equal(result.answer, `Here: ${'x'.repeat(32_000)} ... (cut at 32,000 of 40,000 characters)`);
});

both('the partial report shows a path peek cut by characters with its real counts', async (native) => {
	const model = scripted([plan(['big']), plan(['memory.peek', { key: 'wave-0.r0', path: 'note' }]), new Error('down')], native);
	const result = await loop(model, [stub('big', () => JSON.stringify({ note: 'y'.repeat(40_000) }))]);
	assert.match(result.answer, /note = y{2000} \.\.\. \(cut at 2,000 of 32,000 characters\) \(characters 0 to 32,000 of 40,000\)$/m);
	assert.doesNotMatch(result.answer, /undefined/);
});

// =============================================================================
// ITEMS — a native reply goes back in the next request's history as it came
// =============================================================================

test('a native reply holding a reasoning item and a type this version does not know goes back in the next request as it came, its call answered by a toolResult entry', async () => {
	const reasoning = { type: 'reasoning', value: { state: { signature: 'EqQBsig==' } } };
	const hologram = { type: 'hologram', value: { frames: 3 } };
	const call = { type: 'toolCall', value: { id: 'k1', name: 'list', args: {} } };
	const model = scripted([said(reasoning, hologram, call), done('listed')], true);
	const result = await loop(model, [stub('list')]);
	assert.equal(result.answer, 'listed');
	const next = model.asked[1];
	assert.ok(next.kind === 'turn');
	assert.ok(!('messages' in next), 'the request carries no messages');
	const [assistant, answered] = next.history.slice(-2);
	assert.deepEqual(assistant, { role: 'assistant', content: [reasoning, hologram, call] });
	assert.deepEqual(answered.role, 'user');
	assert.ok(Array.isArray(answered.content), "the user's entry holds items");
	assert.deepEqual(answered.content.map((item) => [item.type, isToolResultItem(item) ? item.value.callId : undefined]), [['toolResult', 'k1']]);
});

// =============================================================================
// SUMMARIES — what the model sees of a stored result: a lookup table names its entries, a long list shows both ends
// =============================================================================

/** A lookup table under `names`: each entry has three shared fields, one long, and one field of its own. */
const lookupTable = (names: string[]): Record<string, unknown> => Object.fromEntries(names.map((name, i) => [name, { title: `Service ${i}`, plans: null, description: 'd'.repeat(300), [`only_${i}`]: i }]));

test('a lookup table too big to show as a record shows every name that fits, then whole entries labelled as a path writes them', () => {
	const names = ['llm-anthropic', ...Array.from({ length: 199 }, (_, i) => `svc_${i}`)];
	const summary = summarize(JSON.stringify({ services: lookupTable(names) }));
	assert.match(summary, /^services:\n200 items, shared fields: \["title","plans","description"\] \(showing [1-9]\d* of 200\)\n/);
	const sample = `\n  "llm-anthropic":\n    title: "Service 0"\n    plans: null\n    description: "${'d'.repeat(80)}..." (300 chars)\n    only_0: 0\n  svc_0:\n`;
	assert.ok(summary.includes(`\n  names: ["llm-anthropic", ${names.slice(1).join(', ')}]${sample}`), 'every name, then the first entries whole');
	assert.ok(summary.length <= 6000);

	const many = summarize(JSON.stringify({ services: lookupTable(Array.from({ length: 1000 }, (_, i) => `service_number_${i}`)) }));
	assert.match(many, /\n {2}names: \[service_number_0, service_number_1, .*, service_number_\d+\] and \d+ more\n\(short fields/, 'names past the room end with how many more there are');
});

test('a lookup table that fits, and a record of entries that share no field, show as records as before', () => {
	assert.equal(summarize(JSON.stringify({ a: { id: 1, name: 'x' }, b: { id: 2, name: 'y' }, c: { id: 3, name: 'z' } })), 'a:\n  id: 1\n  name: "x"\nb:\n  id: 2\n  name: "y"\nc:\n  id: 3\n  name: "z"');

	const unlike = Object.fromEntries(Array.from({ length: 300 }, (_, i) => [`k_${i}`, { [`f_${i}`]: 'v'.repeat(100) }]));
	const summary = summarize(JSON.stringify(unlike));
	assert.match(summary, /^k_0: {3}f_0: \(100 chars, peek the key to read it\)\n/);
	assert.match(summary, /\n\.\.\. \(showing \d+ of 300 fields, peek the key for the rest\)$/);
	assert.doesNotMatch(summary, /shared fields|names:/);
});

test('a list too long to show whole shows rows from its start and end, two thirds from the start, each under its real index', () => {
	const events = Array.from({ length: 60 }, (_, i) => ({ seq: i, message: 'm'.repeat(100) }));
	const summary = summarize(JSON.stringify({ events }));
	const shown = [...summary.matchAll(/row\[(\d+)\]:\n {4}seq: (\d+)/g)].map(([, row, seq]) => {
		assert.equal(row, seq, 'each row is labelled with its own index');
		return Number(row);
	});
	const last = shown.filter((i) => i >= 30).length;
	const first = shown.length - last;
	assert.ok(last >= 1 && Math.abs(first - 2 * last) <= 1, `first ${first}, last ${last}`);
	assert.deepEqual(shown, [...Array.from({ length: first }, (_, i) => i), ...Array.from({ length: last }, (_, i) => 60 - last + i)]);
	assert.match(summary, new RegExp(`^events:\\n60 items, fields: \\["seq","message"\\] \\(showing first ${first} and last ${last} of 60\\)\\n`));
});

// =============================================================================
// SECRETS — what a tool returns or throws, and what the user sends mid-run, is redacted before anything reads it
// =============================================================================

both('a key in a result, error, prepare error, refusal, late return or user message reaches no request, thinking line or finish rule', async (native) => {
	// Synthetic key shapes, one per way in, each with the words that must still reach the model without it.
	const leaks = {
		result: [`sk-${'r'.repeat(24)}`, 'connected with [redacted]'],
		error: [`ghp_${'e'.repeat(36)}`, 'auth rejected for [redacted]'],
		prepare: [`sk-${'p'.repeat(24)}`, 'the store said [redacted]'],
		refusal: [`ghp_${'d'.repeat(36)}`, 'The user declined: Schedule Nightly [redacted]'],
		late: [`xoxb-${'l'.repeat(24)}`, 'late with [redacted]'],
		message: [`sk-ant-api03-${'k'.repeat(24)}`, 'use this key instead: [redacted]'],
	};
	const key = (kind: keyof typeof leaks): string => leaks[kind][0];
	// Settled when the slow call ends: the second reply waits for that, not for a time that a busy host stretches.
	let slowEnded: () => void = () => {};
	const slowHasEnded = new Promise<void>((resolve) => {
		slowEnded = resolve;
	});
	const tools = [
		stub('leaky', () => `connected with ${key('result')}`),
		stub('failing', () => Promise.reject(new Error(`auth rejected for ${key('error')}`))),
		prepared('unreadable', () => Promise.reject(new Error(`Cannot read 'pipelines/x.pipe': the store said ${key('prepare')}`))),
		prepared('refused', async () => ({ act: { name: 'refused', params: [] }, run: async () => 'refused ran' })),
		// times out (limit 10 ms), then ends with its key while the next wave plans
		stub('slow', () =>
			sleep(30).then(() => {
				slowEnded();
				return `late with ${key('late')}`;
			})
		),
	];
	// The card's title, and so the refusal, is built from names the server holds.
	const approve: LoopOptions['approve'] = async (act, run) => {
		if (act.name === 'refused') throw new Error(`The user declined: Schedule Nightly ${key('refusal')}.`);
		return run;
	};
	const inbox: string[] = [];
	// The third reply fails after results were gathered, so the final answer is asked too.
	const model = scripted([plan(['leaky'], ['failing'], ['unreadable'], ['refused'], ['slow']), done('too soon'), new Error('The model provider failed'), raw('best effort')], native, async (step) => {
		// A mid-run message skips AgentSession.execute and its pasted-key check.
		if (step === 0) inbox.push(`use this key instead: ${key('message')}`);
		// The second reply waits until the slow call has ended, so the finish rule hears its late return:
		// for the call itself, then one turn of the timers, by which the loop has taken its result.
		if (step === 1) {
			await slowHasEnded;
			await sleep(0);
		}
	});
	const heard: RanCall[] = [];
	const status: string[] = [];
	const finish = satisfied(async (calls) => {
		heard.push(...calls);
	});
	await loop(model, tools, { approve, finish, emit: (_type, text) => status.push(text), takeQueued: () => inbox.splice(0), timeoutMs: (tool) => (tool === 'slow' ? 10 : 0) });
	const seen = { request: JSON.stringify(model.requests), 'thinking line': status.join('\n'), 'finish rule': JSON.stringify(heard) };
	for (const [kind, [secret, kept]] of Object.entries(leaks)) {
		for (const [where, text] of Object.entries(seen)) assert.ok(!text.includes(secret), `the ${kind} key reached a ${where}`);
		assert.ok(seen.request.includes(kept), `the ${kind} reached the model with its words, without the key`);
	}
	assert.equal(heard.find((call) => call.late)?.result, 'late with [redacted]', 'the finish rule heard the late return, redacted');
});

test('stepLabel names the first call that touched the work as going on, and never a secret, a token or an id', () => {
	const hide = (text: string): string => text.replace(/sk-[a-z0-9]{10,}/g, '[redacted]');
	assert.equal(stepLabel([{ tool: 'edit_file', args: { path: 'a.ts' } }, { tool: 'read_file', args: { path: 'b.ts' } }]), 'Editing a.ts and 1 more');
	assert.equal(stepLabel([{ tool: 'memory.peek', args: { ref: 'r1' } }, { tool: 'check_app', args: { app: 'apps/x-ui' } }]), 'Checking apps/x-ui and 1 more');
	assert.equal(stepLabel([{ tool: 'rocketride_client', args: { method: 'validate', params: [] } }]), 'Checking with validate');
	assert.equal(stepLabel([{ tool: 'toString', args: {} }]), 'Using toString', 'a tool the model made up');
	assert.equal(stepLabel([{ tool: 'ask_user', args: { question: 'Which key, sk-abcdefghijkl?' } }], hide), 'Asking you');
	assert.equal(stepLabel([{ tool: 'read_file', args: { path: 'keys/sk-abcdefghijklmnop.txt' } }], hide), 'Reading a file', 'a target the redaction changes is left out');
	assert.equal(stepLabel([{ tool: 'deploy_app', args: { task_token: 'tk_secret_run' } }]), 'Deploying an app', 'a token is never named');

	const write = (path: string) => ({ tool: 'write_file', args: { path } });
	const client = (method: string) => ({ tool: 'rocketride_client', args: { method, params: [] } });
	const check = { tool: 'check_app', args: { app: 'apps/x-ui' } };
	assert.equal(plainStepLabel([{ tool: 'read_file', args: { path: '.rocketride/docs/browser/RECIPE_UI.md' } }, { tool: 'read_file', args: { path: 'b.ts' } }]), 'Reading the guides');
	assert.equal(plainStepLabel([write('apps/x-ui/src/App.tsx')]), 'Building the main screen');
	assert.equal(plainStepLabel([write('apps/x-ui/src/HighScores.tsx')]), 'Building the high scores part');
	assert.equal(plainStepLabel([write('src/App.tsx'), write('src/app.css'), check]), 'Writing 2 files, then checking the app runs', 'the long call is named beside the quick ones');
	assert.equal(plainStepLabel([write('pipelines/x.pipe')]), 'Setting up the AI steps');
	assert.equal(plainStepLabel([client('validate')]), 'Checking the AI steps');
	assert.equal(plainStepLabel([client('toString')]), 'Working on it');
	assert.equal(plainStepLabel([{ tool: 'toString', args: {} }]), 'Working on it');
	assert.equal(plainStepLabel([write('src/sk-abcdefghijklmnop.tsx')], hide), 'Writing a file', 'a path the redaction changes is not read for a name');
});

test('a plain reader gets the thought and a plain step before the calls run, and the call lines apart after them', async () => {
	const emitted: string[] = [];
	const read = stub('read_file', () => {
		emitted.push('(runs)');
		throw new Error('No file.\nLook again.');
	});
	await loop(scripted([plan(['read_file', { path: 'a.ts' }]), done('ok')], false), [read], { plain: () => true, emit: (type, text) => emitted.push(`${type}: ${text}`) });
	const lines = '- read_file a.ts — error: No file.\nLook again.';
	assert.deepEqual(emitted, ['thinking: working', 'step: Looking through your files', '(runs)', `thinking: ${lines}`]);
	assert.deepEqual(splitThinking(`Looking first.\n${lines}`), { thought: 'Looking first.', lines }, "an error's own line breaks go with it");
	assert.deepEqual(splitThinking('- one\n- two'), { thought: '- one\n- two', lines: '' }, "the model's own list stays");
});

both('a model that only reads is told to act after 6 steps for a plain reader, a write starts the count over, and 18 steps end the turn', async (native) => {
	const read = (i: number): Step => plan(['read_file', { path: `${i}.ts` }]);
	const reads = (n: number): Step[] => Array.from({ length: n }, (_, i) => read(i));
	const tools = [stub('read_file', ({ path }) => `text of ${path}`), stub('write_file')];
	const told = (model: ScriptedModel): number[] => model.asked.flatMap((r, i) => (notesIn(r).some((n) => n.includes('You have only read for')) ? [i] : []));
	const run = (script: Step[], plain: boolean) => {
		const model = scripted(script, native);
		return loop(model, tools, { finish: satisfied(), plain: () => plain }).then((result) => ({ result, model }));
	};

	const acts = await run([...reads(6), plan(['write_file', { path: 'a.md' }]), ...reads(5), done('ok')], true);
	assert.equal(acts.result.stopReason, 'done');
	const stuck = await run(reads(30), true);
	assert.deepEqual([stuck.result.stopReason, stuck.result.waves], ['only_reading', 18]);
	assert.match(stuck.result.answer, /without making progress[^]*Keep going/);
	const developer = await run([...reads(41), done('found it')], false);
	assert.equal(developer.result.stopReason, 'done');
	if (native) assert.deepEqual([told(acts.model), told(developer.model)], [[6], []]);
});

both('a look repeated with the same result is answered in a line, and with its text once the file changed', async (native) => {
	let text = 'first text';
	const read = stub('read_file', () => text);
	const again = plan(['read_file', { path: 'a.ts' }]);
	const model = scripted([again, again, again, again, done('ok')], native, (step) => {
		if (step >= 2) text = step === 2 ? 'second text' : 'first text';
	});
	await loop(model, [read], { finish: satisfied() });
	const summaries = resultsIn(model.asked[4]).map((entry) => String(entry.summary));
	assert.deepEqual(summaries.slice(-4), ['first text', 'Already read this turn, and it has not changed: see wave-0.r0 above.', 'second text', 'first text']);
});
